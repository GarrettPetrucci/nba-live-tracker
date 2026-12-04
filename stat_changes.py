"""Detect reassigned and late player credits in successive feed updates."""

import asyncio
import json
import logging
import os
from collections import deque
from datetime import datetime
from pathlib import Path
from uuid import uuid4

LOG = logging.getLogger(__name__)
PENDING_SECONDS = 45

COUNT_KEYS = {
    "pts": "PTS", "reb": "REB", "ast": "AST", "pf": "PF",
    "stl": "STL", "blk": "BLK", "tov": "TO", "oreb": "OREB", "dreb": "DREB",
}
SHOT_KEYS = {"fg": ("FGM", "FGA"), "three": ("3PM", "3PA"), "ft": ("FTM", "FTA")}
KEY_ORDER = (*COUNT_KEYS.values(), *(label for pair in SHOT_KEYS.values() for label in pair))


def counts(player):
    result = {label: player["stats"].get(key) for key, label in COUNT_KEYS.items()}
    for key, labels in SHOT_KEYS.items():
        pair = player["stats"].get(key)
        if isinstance(pair, list) and len(pair) == 2:
            result.update(zip(labels, pair))
    return {key: int(value) for key, value in result.items()
            if (type(value) is int or (type(value) is float and value.is_integer())) and value >= 0}


def field(value, key):
    return value.get(key) if isinstance(value, dict) else None


def espn_play_credits(plays):
    """Keep player credits with stable play identifiers from the ESPN summary."""
    credits = {}
    if not isinstance(plays, list):
        return credits
    for play in plays:
        if not isinstance(play, dict):
            continue
        play_id = play.get("id")
        period = field(play.get("period"), "number")
        clock = field(play.get("clock"), "displayValue")
        team_id = field(play.get("team"), "id")
        play_type = field(play.get("type"), "text")
        participants = play.get("participants")
        if not isinstance(play_type, str) or not isinstance(play_id, (str, int)):
            continue
        if participants is None:
            participants = []
        if not isinstance(participants, list):
            continue
        actors = [field(field(entry, "athlete"), "id") for entry in participants]
        if not all((play_id, period, clock, team_id, play_type)) or not all(actors):
            continue
        description = play.get("text")
        description = description if isinstance(description, str) else ""
        anchor = (period, clock, team_id, play_type)
        location = {"id": str(play_id), "period": period, "clock": clock, "type": play_type}
        if (sequence := play.get("sequenceNumber")) is not None and str(sequence).isdigit():
            location["number"] = str(sequence)
        if isinstance(play.get("wallclock"), str):
            location["recordedAt"] = play["wallclock"]
        if play_type in ("Offensive Rebound", "Defensive Rebound"):
            if len(actors) == 1 or (not actors and description.endswith(" team rebound")):
                rebounder = str(actors[0]) if actors else None
                for stat in ("REB", "OREB" if play_type == "Offensive Rebound" else "DREB"):
                    credits[(play_id, stat)] = (anchor, rebounder, 1, location)
        if not actors:
            continue
        subject = str(actors[0])
        if play.get("scoringPlay") is True and play.get("scoreValue") in (1, 2, 3):
            credits[(play_id, "PTS")] = (anchor, subject, play["scoreValue"], location)
            secondary = ("AST", description.endswith(" assists)"))
        elif play_type.endswith("Turnover"):
            secondary = ("STL", description.endswith(" steals)"))
        elif play.get("shootingPlay") is True and play.get("scoringPlay") is False:
            secondary = ("BLK", " blocks " in description)
        else:
            continue
        stat, credited = secondary
        if len(actors) == 2 and credited:
            credits[(play_id, stat)] = (anchor + (subject,), str(actors[1]), 1, location)
        elif len(actors) == 1 and description and not credited:
            # Keep a baseline for a play that has no secondary player credit yet.
            credits[(play_id, stat)] = (anchor + (subject,), None, 1, location)
    return credits


def revised_credits(previous, current):
    changes = {}
    for (play_id, stat), (anchor, recipient, amount, location) in current.items():
        original = previous.get((play_id, stat))
        if recipient is not None and original and original[0] == anchor and original[1] != recipient and original[2] == amount:
            match = changes.setdefault((stat, original[1], recipient), {"amount": 0, "plays": []})
            match["amount"] += amount
            # Use the original play timestamp to measure how long the correction took to appear.
            play = {key: value for key, value in location.items() if key != "recordedAt"}
            if recorded_at := original[3].get("recordedAt"):
                play["recordedAt"] = recorded_at
            match["plays"].append(play)
    return changes


def box_totals(prior, current, amount, direction):
    if prior is not None and current is not None and direction * (current - prior) >= amount:
        return [prior, current]
    return None


def team_moves(previous, current, revised):
    players = {p["id"]: p for p in current}
    before = {p["id"]: counts(p) for p in previous}
    after = {p["id"]: counts(p) for p in current}
    known = before.keys() & after.keys()
    moves = {}
    for stat in KEY_ORDER:
        pairs = {pid: (before[pid][stat], after[pid][stat]) for pid in known
                 if stat in before[pid] and stat in after[pid] and before[pid][stat] != after[pid][stat]}
        gains = {pid for pid, values in pairs.items() if values[1] > values[0]}
        losses = pairs.keys() - gains
        matches = [(giver, recipient, detail["amount"], detail["plays"])
                   for (key, giver, recipient), detail in revised.items()
                   if key == stat and (giver is None or giver in known) and recipient in known]
        if not matches and len(losses) == 1:
            giver = next(iter(losses))
            amount = pairs[giver][0] - pairs[giver][1]
            candidates = [recipient for recipient in gains if pairs[recipient][1] - pairs[recipient][0] == amount]
            if len(candidates) == 1:
                matches = [(giver, candidates[0], amount, [])]
        for giver, recipient, amount, plays in matches:
            entry = moves.setdefault((giver, recipient), {
                "from": {"id": giver, "name": players[giver]["name"]} if giver is not None else None,
                "to": {"id": recipient, "name": players[recipient]["name"]},
                "stats": [],
            })
            donor_base = before.get(giver, {}).get(stat)
            recipient_base = before[recipient].get(stat)
            from_values = box_totals(donor_base, after.get(giver, {}).get(stat), amount, -1)
            to_values = box_totals(recipient_base, after[recipient].get(stat), amount, 1)
            detail = {
                "label": stat, "amount": amount, "fromValues": from_values, "toValues": to_values,
                "playRevised": bool(plays),
            }
            if plays:
                detail["plays"] = plays
            if to_values is None or (giver is not None and from_values is None):
                detail.update(boxPending=True, fromBase=donor_base, toBase=recipient_base)
            entry["stats"].append(detail)
    return moves.values()


class ChangeArchive:
    def __init__(self, root=None):
        local = os.environ.get("LOCALAPPDATA")
        default = (Path(local) if local else Path.home() / ".local" / "share") / "NBA Live Tracker"
        self.root = Path(root) if root else default / "stat-changes"

    def file(self, day):
        return self.root / (day.isoformat() + ".jsonl")

    def load(self, day):
        rows = {}
        try:
            with self.file(day).open(encoding="utf-8") as source:
                for line in source:
                    try:
                        row = json.loads(line)
                        if isinstance(row, dict) and type(row.get("id")) is int and isinstance(row.get("stats"), list):
                            timestamp = row.get("observedAt")
                            if isinstance(timestamp, str) and datetime.fromisoformat(timestamp).tzinfo is not None:
                                rows[(row["id"], timestamp)] = row
                    except (ValueError, TypeError):
                        continue
        except FileNotFoundError:
            pass
        except OSError:
            LOG.warning("Could not read stat changes for %s", day, exc_info=True)
        return sorted(rows.values(), key=lambda row: row["id"], reverse=True)

    def append(self, day, rows):
        if not day or not rows:
            return
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            # A leading newline separates a new batch from an interrupted final write.
            with self.file(day).open("a", encoding="utf-8") as target:
                target.write("\n" + "\n".join(json.dumps(row, separators=(",", ":")) for row in rows) + "\n")
        except OSError:
            LOG.warning("Could not save stat changes for %s", day, exc_info=True)

class StatChanges:
    def __init__(self, archive=None):
        self.archive = archive
        self.day = None
        self.entries = deque()
        self.sequence = 0
        self.revision = 0
        self.session = uuid4().hex
        self.updated = asyncio.Event()

    def snapshot(self):
        return {"changes": list(self.entries), "changeRevision": self.revision, "changeSession": self.session}

    def wake(self):
        previous = self.updated
        self.updated = asyncio.Event()
        previous.set()

    def publish(self):
        self.revision += 1
        self.wake()

    def begin(self, day):
        if self.day == day:
            return
        self.day = day
        self.entries = deque(self.archive.load(day) if self.archive else ())
        self.sequence = self.entries[0]["id"] if self.entries else 0
        self.publish()

    def clear(self):
        if self.entries:
            self.entries.clear()
            self.publish()

    def settle(self, game_id, current, observed_at, final):
        watched = set()
        changed = []
        counts_by_player = {p["id"]: counts(p) for p in current}
        for entry in self.entries:
            if entry["gameId"] != game_id:
                continue
            age = (observed_at - datetime.fromisoformat(entry["observedAt"])).total_seconds()
            giver, recipient = (entry["from"] or {}).get("id"), entry["to"]["id"]
            roles = [("to", recipient, 1)]
            if giver is not None:
                roles.append(("from", giver, -1))
            if any(aid not in counts_by_player for _, aid, _ in roles):
                continue
            touched = False
            for stat in entry["stats"]:
                if not stat["playRevised"]:
                    continue
                label = stat["label"]
                if age <= PENDING_SECONDS:
                    watched.add((label, giver, recipient))
                if not stat.get("boxPending"):
                    continue
                for role, aid, direction in roles:
                    key = role + "Values"
                    if stat.get(key) is not None:
                        continue
                    numbers = box_totals(stat.get(role + "Base"),
                                         counts_by_player[aid].get(label), stat["amount"], direction)
                    if numbers is not None:
                        stat[key] = numbers
                        touched = True
                totals_ready = all(stat.get(role + "Values") is not None for role, _, _ in roles)
                if final or age > PENDING_SECONDS or totals_ready:
                    stat["boxPending"] = False
                    touched = True
            if touched:
                changed.append(entry)
        return watched, changed

    def corroborate(self, game_id, giver, recipient, revised, observed_at):
        for entry in self.entries:
            if entry["gameId"] != game_id or (entry["from"] or {}).get("id") != giver or entry["to"]["id"] != recipient:
                continue
            if (observed_at - datetime.fromisoformat(entry["observedAt"])).total_seconds() > PENDING_SECONDS:
                continue
            for detail in entry["stats"]:
                if not detail["playRevised"] and detail["label"] == revised["label"] and detail["amount"] == revised["amount"]:
                    detail.update(playRevised=True, plays=revised["plays"])
                    return entry
        return None

    def record(self, older, newer, player_view, observed_at):
        if older["gameId"] != newer["gameId"]:
            return
        game_id = newer["gameId"]
        revised = revised_credits(older.get("_credits", {}), newer.get("_credits", {}))
        matchup = " @ ".join(newer[side].get("teamTricode", "") for side in ("awayTeam", "homeTeam"))
        stored = []
        for side in ("awayTeam", "homeTeam"):
            prior_team, next_team = older[side], newer[side]
            if prior_team.get("teamId") != next_team.get("teamId"):
                continue
            previous = [player_view(p, False) for p in prior_team["players"]]
            current = [player_view(p, False) for p in next_team["players"]]
            watched, changes = self.settle(game_id, current, observed_at, newer["gameStatus"] == 3)
            stored.extend(changes)
            for move in team_moves(previous, current, revised):
                giver, recipient = (move["from"] or {}).get("id"), move["to"]["id"]
                details = []
                for stat in move["stats"]:
                    if stat["playRevised"] and giver is not None:
                        previous_entry = self.corroborate(game_id, giver, recipient, stat, observed_at)
                        if previous_entry:
                            stored.append(previous_entry)
                            continue
                    elif not stat["playRevised"] and (
                        (stat["label"], giver, recipient) in watched or (stat["label"], None, recipient) in watched
                    ):
                        continue
                    details.append(stat)
                move["stats"] = details
                if not move["stats"]:
                    continue
                self.sequence += 1
                entry = {
                    **move, "id": self.sequence, "gameId": game_id, "matchup": matchup,
                    "team": next_team.get("teamTricode", ""), "observedAt": observed_at.isoformat(),
                }
                self.entries.appendleft(entry)
                stored.append(entry)
        if stored:
            self.publish()
            if self.archive:
                self.archive.append(self.day, stored)