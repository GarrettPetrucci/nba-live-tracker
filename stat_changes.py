"""Detect new plays and revised player credits in successive feed updates."""

import asyncio
import json
import logging
import os
from collections import Counter, deque
from datetime import datetime
from pathlib import Path
from uuid import uuid4

LOG = logging.getLogger(__name__)
PENDING_SECONDS = 45
BOX_DUPLICATE_SECONDS = 12

COUNT_KEYS = {
    "pts": "PTS", "reb": "REB", "ast": "AST", "pf": "PF",
    "stl": "STL", "blk": "BLK", "tov": "TO", "oreb": "OREB", "dreb": "DREB",
}
SHOT_KEYS = {"fg": ("FGM", "FGA"), "three": ("3PM", "3PA"), "ft": ("FTM", "FTA")}
KEY_ORDER = (*COUNT_KEYS.values(), *(label for pair in SHOT_KEYS.values() for label in pair))
PLAY_STATS = {"PTS", "REB", "OREB", "DREB", "AST", "STL", "BLK"}


def counts(player):
    result = {label: player["stats"].get(key) for key, label in COUNT_KEYS.items()}
    for key, labels in SHOT_KEYS.items():
        pair = player["stats"].get(key)
        if isinstance(pair, list) and len(pair) == 2:
            result.update(zip(labels, pair))
    return {key: int(value) for key, value in result.items()
            if (type(value) is int or (type(value) is float and value.is_integer())) and value >= 0}


def box_comparisons(previous, current):
    for player_id in sorted(previous.keys() & current.keys()):
        before, after = previous[player_id], current[player_id]
        if before["played"] is False and after["played"] is True:
            # Some feeds leave a player's line blank until their first appearance.
            prior = dict.fromkeys(KEY_ORDER, 0) | counts(before)
        else:
            prior = counts(before)
        totals = counts(after)
        for stat in KEY_ORDER:
            if stat in prior:
                yield (stat, player_id), (prior[stat], totals.get(stat))


def field(value, key):
    return value.get(key) if isinstance(value, dict) else None


def play_number(play):
    number = str(field(play, "sequenceNumber"))
    return int(number) if number.isdecimal() else 0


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
        description = " ".join(description.split()) if isinstance(description, str) else ""
        anchor = (period, clock, team_id, play_type)
        location = {"id": str(play_id), "period": period, "clock": clock, "type": play_type}
        if description:
            location["description"] = description[:240]
        if sequence := play_number(play):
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


def new_play_credits(previous, current, last_number):
    if not last_number:
        return []
    known_plays = {str(play_id) for play_id, _ in previous}
    plays = {}
    for (play_id, stat), (_, recipient, amount, location) in current.items():
        number = int(location.get("number", 0))
        if recipient is None or number <= last_number or str(play_id) in known_plays:
            continue
        plays.setdefault((number, str(play_id), recipient), []).append({
            "label": stat, "amount": amount, "plays": [location],
        })
    return [(number, recipient, stats) for (number, _, recipient), stats in sorted(plays.items())]


def box_totals(prior, current, amount, direction):
    if prior is not None and current is not None and direction * (current - prior) >= amount:
        return [prior, current]
    return None


def team_moves(previous, current, revised, new_credits=None):
    new_credits = new_credits or {}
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
            candidates = [recipient for recipient in gains if
                          pairs[recipient][1] - pairs[recipient][0] - new_credits.get((stat, recipient), 0) == amount]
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
            to_values = box_totals(recipient_base, after[recipient].get(stat),
                                   amount + new_credits.get((stat, recipient), 0), 1)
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

    def file(self, day, *, normal=False):
        root = self.root / "normal-plays" if normal else self.root
        return root / (day.isoformat() + ".jsonl")

    def game_file(self, day):
        return self.root / "tracked-games" / (day.isoformat() + ".jsonl")

    def load_tracked_games(self, day):
        return {game["gameId"]: game for game in self.read_rows(self.game_file(day))
                if isinstance(game.get("gameId"), str)}

    def days(self, *, include_normal=False):
        folders = [self.root, self.root / "tracked-games"]
        if include_normal:
            folders.append(self.root / "normal-plays")
        days = set()
        for folder in folders:
            for path in folder.glob("????-??-??.jsonl"):
                try:
                    days.add(datetime.strptime(path.stem, "%Y-%m-%d").date())
                except ValueError:
                    continue
        return sorted(days)

    def read_rows(self, filename):
        try:
            with filename.open(encoding="utf-8") as source:
                for line in source:
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(row, dict):
                        yield row
        except FileNotFoundError:
            pass
        except OSError:
            LOG.warning("Could not read %s", filename, exc_info=True)

    def load(self, day, *, normal=False, deduplicate=True):
        rows = {}
        for row in self.read_rows(self.file(day, normal=normal)):
            if type(row.get("id")) is not int or not isinstance(row.get("stats"), list):
                continue
            if normal and (not isinstance(row.get("gameId"), str) or
                           (row.get("source") != "box" and type(row.get("playNumber")) is not int)):
                continue
            timestamp = row.get("observedAt")
            try:
                if isinstance(timestamp, str) and datetime.fromisoformat(timestamp).tzinfo is not None:
                    rows[(row["id"], timestamp)] = row
            except ValueError:
                continue
        if normal and deduplicate:
            return NormalPlayFilter().load(rows.values())
        return sorted(rows.values(), key=lambda row: row["id"], reverse=True)

    def append(self, day, rows, *, normal=False):
        if day:
            self.append_rows(self.file(day, normal=normal), rows)

    def append_rows(self, filename, rows, *, strict=False):
        if not rows:
            return
        try:
            filename.parent.mkdir(parents=True, exist_ok=True)
            # A leading newline separates a new batch from an interrupted final write.
            with filename.open("a", encoding="utf-8") as target:
                target.write("\n" + "\n".join(json.dumps(row, separators=(",", ":")) for row in rows) + "\n")
        except OSError:
            if strict:
                raise
            LOG.warning("Could not write %s", filename, exc_info=True)


class NormalPlayFilter:
    """Keep one observation of a play or box-score transition."""

    def __init__(self):
        self.plays = set()
        self.box_times = {}

    def load(self, rows):
        ordered = [(datetime.fromisoformat(row["observedAt"]).timestamp(), row) for row in rows]
        ordered.sort(key=lambda entry: (entry[0], entry[1]["id"]))
        unique = [kept for time, row in ordered if (kept := self.keep(row, time)) is not None]
        return sorted(unique, key=lambda row: row["id"], reverse=True)

    def keep(self, row, observed):
        player = (row.get("to") or {}).get("id")
        if not player:
            return row
        stats = []
        for stat in row["stats"]:
            key = (row["gameId"], player, stat.get("label"))
            if row.get("source") == "box":
                values = stat.get("toValues")
                if isinstance(values, (list, tuple)) and len(values) == 2 and all(type(value) is int for value in values):
                    totals = tuple(values)
                elif type(stat.get("toTotal")) is int:
                    totals = (None, stat["toTotal"])
                else:
                    # The same delta by itself could describe different plays.
                    stats.append(stat)
                    continue
                box_key = (*key, stat.get("amount"), totals)
                when = self.box_times.get(box_key)
                if when is not None and abs(observed - when) <= BOX_DUPLICATE_SECONDS:
                    continue
                self.box_times[box_key] = observed
            elif type(row.get("playNumber")) is int:
                play_key = (*key, row["playNumber"])
                if play_key in self.plays:
                    continue
                self.plays.add(play_key)
            stats.append(stat)
        if not stats:
            return None
        return row if len(stats) == len(row["stats"]) else {**row, "stats": stats}


class StatChanges:
    def __init__(self, archive=None):
        self.archive = archive
        self.day = None
        self.entries = deque()
        self.normal_entries = deque()
        self.normal_filter = NormalPlayFilter()
        self.play_numbers = {}
        self.credit_offsets = {}
        self.tracked_games = {}
        self.sequence = 0
        self.revision = 0
        self.session = uuid4().hex
        self.updated = asyncio.Event()
        self.activity_updated = asyncio.Event()

    def snapshot(self):
        return {"changes": list(self.entries), "changeRevision": self.revision, "changeSession": self.session}

    def wake(self):
        previous = self.updated
        self.updated = asyncio.Event()
        previous.set()
        self.wake_activity()

    def wake_activity(self):
        previous = self.activity_updated
        self.activity_updated = asyncio.Event()
        previous.set()

    def publish(self):
        self.revision += 1
        self.wake()

    def begin(self, day):
        if self.day == day:
            return
        self.day = day
        self.sequence = 0
        self.play_numbers = {}
        self.credit_offsets = {}
        self.reload_archive()

    def reload_archive(self):
        day = self.day
        self.entries = deque(self.archive.load(day) if self.archive and day else ())
        observations = self.archive.load(day, normal=True, deduplicate=False) if self.archive and day else ()
        self.normal_filter = NormalPlayFilter()
        self.normal_entries = deque(self.normal_filter.load(observations))
        self.sequence = max(self.sequence, max((rows[0]["id"] for rows in (self.entries, observations) if rows), default=0))
        self.tracked_games = self.archive.load_tracked_games(day) if self.archive and day else {}
        for entry in observations:
            if type(entry.get("playNumber")) is int:
                game_id = entry["gameId"]
                self.play_numbers[game_id] = max(self.play_numbers.get(game_id, 0), entry["playNumber"])
        self.publish()

    def track_game(self, metadata, final):
        game_id = metadata["gameId"]
        previous = self.tracked_games.get(game_id)
        if previous and (previous.get("final") or not final):
            return
        game = {**metadata, "final": final}
        self.tracked_games[game_id] = game
        if self.archive and self.day:
            self.archive.append_rows(self.archive.game_file(self.day), [game])

    def clear(self):
        if self.entries:
            self.entries.clear()
            self.publish()

    def describe_saved_plays(self, game_id, credits):
        """Fill older correction rows only when the feed still credits the same player."""
        if not credits:
            return
        missing = [(entry, stat, play) for entry in self.entries if entry.get("gameId") == game_id
                   for stat in entry["stats"] for play in stat.get("plays", ()) if not play.get("description")]
        if not missing:
            return
        descriptions = {(str(play_id), stat, recipient): location.get("description")
                        for (play_id, stat), (_, recipient, _, location) in credits.items()}
        updated = {}
        for entry, stat, play in missing:
            key = (play["id"], stat["label"], str(entry["to"]["id"]))
            if text := descriptions.get(key):
                play["description"] = text
                updated[(entry["id"], entry["observedAt"])] = entry
        if updated:
            if self.archive:
                self.archive.append(self.day, updated.values())
            self.publish()

    def settle(self, game_id, current, observed_at, final, gained_corrections):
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
                        if role == "to" and age <= PENDING_SECONDS:
                            gained_corrections[(label, aid)] += stat["amount"]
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

    def add_entry(self, entries, entry):
        self.sequence += 1
        row = {**entry, "id": self.sequence}
        entries.appendleft(row)
        return row

    def add_normal(self, batch, entry, observed_at):
        kept = self.normal_filter.keep(entry, observed_at.timestamp())
        if kept is not None:
            batch.append(self.add_entry(self.normal_entries, kept))

    def record(self, older, newer, player_view, observed_at):
        if older["gameId"] != newer["gameId"]:
            return
        game_id = newer["gameId"]
        earlier_credits, current_credits = older.get("_credits", {}), newer.get("_credits", {})
        revised = revised_credits(earlier_credits, current_credits)
        last_number = max(older.get("_playNumber", 0), self.play_numbers.get(game_id, 0))
        plays = new_play_credits(earlier_credits, current_credits, last_number)
        self.play_numbers[game_id] = max(last_number, newer.get("_playNumber", 0))
        offsets = self.credit_offsets.setdefault(game_id, {})
        balance = Counter({key: amount for key, (amount, when) in offsets.items()
                           if (observed_at - when).total_seconds() <= PENDING_SECONDS})
        new_totals = Counter()
        for _, recipient, stats in plays:
            for stat in stats:
                new_totals[stat["label"], recipient] += stat["amount"]
        # A positive balance means the play feed is ahead of the box. A negative
        # balance means the gain has already been shown from the box score.
        play_ahead = balance + new_totals
        matchup = " @ ".join(newer[side].get("teamTricode", "") for side in ("awayTeam", "homeTeam"))
        metadata = {"gameId": game_id, "matchup": matchup, "observedAt": observed_at.isoformat()}
        final = newer["gameStatus"] == 3
        players = {}
        stored = []
        corrected = Counter()
        box_counts = {}
        for side in ("awayTeam", "homeTeam"):
            prior_team, next_team = older[side], newer[side]
            if prior_team.get("teamId") != next_team.get("teamId"):
                continue
            previous = [player_view(p, False) for p in prior_team["players"]]
            current = [player_view(p, False) for p in next_team["players"]]
            team = next_team.get("teamTricode", "")
            players.update((p["id"], (p["name"], team)) for p in current)
            box_counts.update(box_comparisons({p["id"]: p for p in previous}, {p["id"]: p for p in current}))
            watched, changes = self.settle(game_id, current, observed_at, final, corrected)
            stored.extend(changes)
            for move in team_moves(previous, current, revised, play_ahead):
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
                    if stat["toValues"] is not None:
                        corrected[stat["label"], recipient] += stat["amount"]
                    details.append(stat)
                move["stats"] = details
                if not move["stats"]:
                    continue
                stored.append(self.add_entry(self.entries, {**move, **metadata, "team": team}))
        normal = []
        box_stats = {}
        gains = set()
        # Previously reported plays can be ahead of the prior box score.
        play_totals = {key: before + max(0, balance[key]) for key, (before, after) in box_counts.items()
                       if key in new_totals and (after is None or after >= before)}
        for key, (before, after) in box_counts.items():
            if after is None or after <= before:
                continue
            label, recipient = key
            gains.add(key)
            gain = max(0, after - before - corrected[key])
            reflected_plays = min(gain, play_ahead[key])
            if key in play_totals:
                # The box can include corrections or gains without a matching new play.
                play_totals[key] += after - before - reflected_plays
            remaining = gain - reflected_plays
            if remaining:
                stat = {"label": label, "amount": remaining}
                if remaining == after - before:
                    stat["toValues"] = [before, after]
                else:
                    stat["toTotal"] = after
                box_stats.setdefault(recipient, []).append(stat)
            if last_number and label in PLAY_STATS:
                if pending := balance[key] + new_totals[key] - gain:
                    if key not in offsets or pending != balance[key]:
                        offsets[key] = (pending, observed_at)
                else:
                    offsets.pop(key, None)
        for recipient, stats in box_stats.items():
            name, team = players[recipient]
            self.add_normal(normal, {
                **metadata, "kind": "normal", "source": "box", "team": team, "from": None,
                "to": {"id": recipient, "name": name}, "stats": stats,
            }, observed_at)
        box_ahead = -balance
        for number, recipient, stats in plays:
            if recipient in players:
                details = []
                for stat in stats:
                    key = (stat["label"], recipient)
                    covered = min(box_ahead[key], stat["amount"])
                    box_ahead[key] -= covered
                    amount = stat["amount"] - covered
                    if not amount:
                        continue
                    detail = {**stat, "amount": amount}
                    if key in play_totals:
                        before = play_totals[key]
                        play_totals[key] += amount
                        detail["toValues"] = [before, play_totals[key]]
                    details.append(detail)
                if not details:
                    continue
                name, team = players[recipient]
                self.add_normal(normal, {
                    **metadata, "kind": "normal", "playNumber": number, "team": team, "from": None,
                    "to": {"id": recipient, "name": name}, "stats": details,
                }, observed_at)
        for key, amount in new_totals.items():
            if key not in gains:
                if pending := balance[key] + amount:
                    offsets[key] = (pending, observed_at)
                else:
                    offsets.pop(key, None)
        if self.archive:
            self.archive.append(self.day, stored)
            self.archive.append(self.day, normal, normal=True)
        self.track_game({**metadata, "startsAt": newer.get("gameTimeUTC")}, final)
        if stored:
            self.publish()
        elif normal:
            self.wake_activity()
