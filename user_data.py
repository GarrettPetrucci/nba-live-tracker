"""User data shared by all local tracker versions and browser ports."""

import json
import re
import sqlite3
from contextlib import closing, contextmanager
from datetime import date, datetime

from scorekeepers import normalize_matchup


class BetEditConflict(Exception):
    pass


def timestamp(value):
    try:
        return datetime.fromisoformat(value).timestamp()
    except (TypeError, ValueError, OverflowError, OSError):
        return 0


def valid_bet(bet):
    try:
        return (bool(re.fullmatch(r"[\w-]{1,80}", bet["id"], re.ASCII))
                and date.fromisoformat(bet["day"]).isoformat() == bet["day"]
                and bool(timestamp(bet["placedAt"]))
                and isinstance(bet["name"], str) and isinstance(bet["stat"], str)
                and type(bet["line"]) in (float, int))
    except (KeyError, TypeError, ValueError):
        return False


def accepts_box_update(saved, incoming):
    before, after = saved.get("box") or {}, incoming.get("box") or {}
    settled = ("final", "dnp")
    return (timestamp(after.get("at")) >= timestamp(before.get("at"))
            and (before.get("status") not in settled or after.get("status") in settled))


def portable_kind(kind):
    if kind in ("bet", "bet-label", "bet-kalshi", "preferences"):
        return True
    category, _, day = kind.partition("/")
    if category not in ("rotations", "game-views"):
        return False
    try:
        return date.fromisoformat(day).isoformat() == day
    except ValueError:
        return False


def merge_rotation(saved, incoming):
    if saved == incoming or (saved.get("gameId") and incoming.get("gameId") and saved["gameId"] != incoming["gameId"]):
        return saved
    merged = {**incoming, **saved}
    for key in ("reported", "fouls"):
        rows = {row["id"]: row for row in (*incoming.get(key, ()), *saved.get(key, ())) if "id" in row}
        if rows:
            merged[key] = sorted(rows.values(), key=lambda row: row.get("sequence", 0))
    if saved.get("events") and incoming.get("events"):
        events = {json.dumps(row, sort_keys=True): row for row in (*incoming["events"], *saved["events"])}
        def event_clock(row):
            parts = str(row.get("clock", "0")).split(":")
            try:
                seconds = float(parts[-1]) + (int(parts[0]) * 60 if len(parts) == 2 else 0)
            except ValueError:
                seconds = 0
            return row.get("period") or 0, -seconds
        merged["events"] = sorted(events.values(), key=event_clock)
    return merged


def valid_game_view(game):
    try:
        return (isinstance(game["id"], str) and game["status"] in ("live", "final")
                and all(isinstance(game[side]["code"], str) and isinstance(game[side]["players"], list)
                        and all(isinstance(player.get("stats"), dict) for player in game[side]["players"])
                        for side in ("away", "home")))
    except (AttributeError, KeyError, TypeError):
        return False


class UserData:
    def __init__(self, path):
        self.path = path

    @contextmanager
    def connect(self, write=False):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS saved (kind TEXT, key TEXT, value TEXT, PRIMARY KEY (kind, key))")
            # Earlier executables share this database and write observations with INSERT OR REPLACE.
            db.execute("""
                CREATE TRIGGER IF NOT EXISTS keep_bet_edit_revision
                BEFORE INSERT ON saved
                WHEN NEW.kind = 'bet' AND NEW.value IS NOT NULL AND EXISTS (
                    SELECT 1 FROM saved AS current WHERE current.kind = 'bet' AND current.key = NEW.key
                    AND json_extract(current.value, '$.editRevision') IS NOT NULL
                    AND json_extract(current.value, '$.editRevision') IS NOT json_extract(NEW.value, '$.editRevision')
                )
                BEGIN SELECT RAISE(IGNORE); END
                """)
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield db

    def write(self, db, kind, key, value, *, import_only=False):
        mode = "IGNORE" if import_only else "REPLACE"
        payload = None if value is None else json.dumps(value, separators=(",", ":"))
        db.execute(f"INSERT OR {mode} INTO saved VALUES (?, ?, ?)", (kind, key, payload))

    def snapshot(self):
        with self.connect() as db:
            rows = db.execute("""
                SELECT item.kind, item.value, label.value, kalshi.value
                FROM saved AS item
                LEFT JOIN saved AS label ON item.kind = 'bet' AND label.kind = 'bet-label' AND label.key = item.key
                LEFT JOIN saved AS kalshi ON item.kind = 'bet' AND kalshi.kind = 'bet-kalshi' AND kalshi.key = item.key
                WHERE item.kind IN ('bet', 'preferences') AND item.value IS NOT NULL
                """)
            result = {"bets": [], "preferences": None}
            for kind, value, label, kalshi in rows:
                if kind == "bet":
                    bet = json.loads(value)
                    if label is not None:
                        bet["playLabel"] = json.loads(label)
                    if kalshi is not None:
                        bet["kalshiAvailability"] = json.loads(kalshi)
                    result["bets"].append(bet)
                else:
                    result["preferences"] = json.loads(value)
            return result

    def backup_rows(self):
        if not self.path.is_file():
            return []
        with closing(sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            rows = db.execute("SELECT kind, key, value FROM saved WHERE value IS NOT NULL ORDER BY kind, key")
            return [(kind, key, json.loads(value)) for kind, key, value in rows if portable_kind(kind)]

    def restore_rows(self, rows):
        counts = {"bets": 0, "rotations": 0, "games": 0}
        with self.connect(write=True) as db:
            for record in rows:
                if (not isinstance(record, (list, tuple)) or len(record) != 3 or
                        not isinstance(record[0], str) or not isinstance(record[1], str)):
                    raise ValueError("The backup contains an invalid saved record.")
                kind, key, value = record
                if not portable_kind(kind):
                    raise ValueError("The backup contains an unsupported saved record.")
                if kind == "bet" and (not isinstance(value, dict) or not valid_bet(value) or value.get("id") != key):
                    raise ValueError("The backup contains an invalid bet.")
                if kind == "bet-label" and value not in ("Breast", "Sharpe"):
                    raise ValueError("The backup contains an invalid bet label.")
                if kind == "bet-kalshi" and value not in ("can-play", "cant-play"):
                    raise ValueError("The backup contains invalid Kalshi availability.")
                if kind == "preferences" and (key != "dashboard" or not isinstance(value, dict)):
                    raise ValueError("The backup contains invalid preferences.")
                if kind.startswith("rotations/") and (not isinstance(value, dict) or any(
                    not isinstance(value.get(field, []), list) or any(not isinstance(row, dict) for row in value.get(field, []))
                    for field in ("events", "reported", "fouls"))):
                    raise ValueError("The backup contains an invalid rotation.")
                if kind.startswith("game-views/") and not valid_game_view(value):
                    raise ValueError("The backup contains an invalid saved game.")
                current = db.execute("SELECT value FROM saved WHERE kind = ? AND key = ?", (kind, key)).fetchone()
                if current is None:
                    self.write(db, kind, key, value)
                    if kind == "bet":
                        counts["bets"] += 1
                    elif kind.startswith("rotations/"):
                        counts["rotations"] += 1
                    elif kind.startswith("game-views/"):
                        counts["games"] += 1
                elif current[0] is not None and kind.startswith("rotations/"):
                    saved = json.loads(current[0])
                    merged = merge_rotation(saved, value)
                    if merged != saved:
                        self.write(db, kind, key, merged)
                        counts["rotations"] += 1
                elif current[0] is not None and kind.startswith("game-views/") and value.get("boxFinal"):
                    if not json.loads(current[0]).get("boxFinal"):
                        self.write(db, kind, key, value)
                        counts["games"] += 1
        return counts

    def save(self, update):
        with self.connect(write=True) as db:
            for bet in (*update.legacy_bets, *update.bets):
                if valid_bet(bet):
                    data = dict(bet)
                    data.pop("playLabel", None)
                    data.pop("kalshiAvailability", None)
                    self.write(db, "bet", bet["id"], data, import_only=True)
            for bet in update.bets:
                if not valid_bet(bet):
                    continue
                row = db.execute("SELECT value FROM saved WHERE kind = 'bet' AND key = ?", (bet["id"],)).fetchone()
                if not row or row[0] is None:
                    continue
                saved = json.loads(row[0])
                if saved.get("editRevision") != bet.get("editRevision") or not accepts_box_update(saved, bet):
                    continue
                bet = {**bet, "checked": saved.get("checked", False)}
                bet.pop("playLabel", None)
                bet.pop("kalshiAvailability", None)
                if saved.get("correctedAt"):
                    bet["correctedAt"] = saved["correctedAt"]
                self.write(db, "bet", bet["id"], bet)
            for edit in update.bet_edits:
                self.edit_bet(db, edit)
            for kind, labels in (("bet-label", update.bet_labels), ("bet-kalshi", update.bet_kalshi)):
                for bet_id, label in labels.items():
                    if label is None:
                        db.execute("DELETE FROM saved WHERE kind = ? AND key = ?", (kind, bet_id))
                    elif db.execute("SELECT 1 FROM saved WHERE kind = 'bet' AND key = ? AND value IS NOT NULL", (bet_id,)).fetchone():
                        self.write(db, kind, bet_id, label)
            for bet_id, checked in update.checked.items():
                row = db.execute("SELECT value FROM saved WHERE kind = 'bet' AND key = ?", (bet_id,)).fetchone()
                if row and row[0] is not None:
                    self.write(db, "bet", bet_id, {**json.loads(row[0]), "checked": checked})
            for bet_id in update.deleted_bets:
                self.write(db, "bet", bet_id, None)
                db.execute("DELETE FROM saved WHERE kind IN ('bet-label', 'bet-kalshi') AND key = ?", (bet_id,))
            if update.legacy_preferences is not None:
                self.write(db, "preferences", "dashboard", update.legacy_preferences, import_only=True)
            if update.preferences is not None:
                self.write(db, "preferences", "dashboard", update.preferences)

    def edit_bet(self, db, edit):
        bet = dict(edit.bet)
        bet_id = bet["id"]
        row = db.execute("SELECT value FROM saved WHERE kind = 'bet' AND key = ?", (bet_id,)).fetchone()
        if not row or row[0] is None:
            raise BetEditConflict("This bet was removed. Reload Bets and try again.")
        saved = json.loads(row[0])
        revision = str(edit.revision)
        previous = str(edit.previous_revision) if edit.previous_revision else None
        if saved.get("editRevision") == revision:
            return
        if saved.get("editRevision") != previous:
            raise BetEditConflict("This bet was edited elsewhere. Reload Bets and try again.")
        bet.update(day=saved["day"], placedAt=saved["placedAt"], editRevision=revision,
                   checked=saved.get("checked", False))
        bet.pop("playLabel", None)
        bet.pop("kalshiAvailability", None)
        same_stat = all(bet.get(key) == saved.get(key) for key in ("gameId", "matchup", "player", "stat"))
        if same_stat and not accepts_box_update(saved, bet):
            bet["box"] = saved["box"]
        if same_stat and saved.get("correctedAt"):
            bet["correctedAt"] = saved["correctedAt"]
        db.execute("UPDATE saved SET value = ? WHERE kind = 'bet' AND key = ?",
                   (json.dumps(bet, separators=(",", ":")), bet_id))

    def rotations(self, day):
        with self.connect() as db:
            rows = db.execute("SELECT key, value FROM saved WHERE kind = ?", (f"rotations/{day}",))
            return {key: json.loads(value) for key, value in rows}

    def game_views(self, day):
        with self.connect() as db:
            return [json.loads(value) for value, in db.execute("SELECT value FROM saved WHERE kind = ?", (f"game-views/{day}",))]

    def observe_rotations(self, day, game, reported_only=False):
        teams = normalize_matchup(f'{game["away"]["code"]} @ {game["home"]["code"]}')
        if not teams or game["status"] == "upcoming" or not game.get("boxUpdated"):
            return
        kind = f"rotations/{day}"
        with self.connect(write=True) as db:
            if not game.get("boxStale") and all(game[side]["players"] for side in ("away", "home")):
                self.save_game_view(db, day, " @ ".join(teams), game)
            for code, team in zip(teams, (game["away"], game["home"])):
                key = f'{" @ ".join(teams)}/{code}'
                row = db.execute("SELECT value FROM saved WHERE kind = ? AND key = ?", (kind, key)).fetchone()
                saved = json.loads(row[0]) if row else {}
                self.observe_team(db, kind, key, saved, game, team, reported_only)

    def save_game_view(self, db, day, key, game):
        kind = f"game-views/{day}"
        row = db.execute("SELECT value FROM saved WHERE kind = ? AND key = ?", (kind, key)).fetchone()
        saved = json.loads(row[0]) if row else None
        if saved and (timestamp(saved.get("boxUpdated")) >= timestamp(game["boxUpdated"]) or
                      (saved.get("boxFinal") and not game.get("boxFinal"))):
            return
        self.write(db, kind, key, game)

    def observe_team(self, db, kind, key, saved, game, team, reported_only):
        observed_at = game["boxUpdated"]
        if not reported_only and timestamp(observed_at) <= timestamp(saved.get("updated")):
            return
        observed = dict(saved)
        reported = [play for play in game.get("substitutions", ()) if play["teamId"] == team["id"]]
        if reported:
            archived = {play["id"]: play for play in saved.get("reported", ())}
            archived.update((play["id"], play) for play in reported)
            observed["reported"] = sorted(archived.values(), key=lambda play: play["sequence"])
        if game.get("personalFouls") is not None:
            observed["fouls"] = [play for play in game["personalFouls"] if play["teamId"] == team["id"]]
        five = sorted(player["id"] for player in team["players"] if player["onCourt"] is True and not player["out"])
        if not reported_only and game["status"] == "live" and team["lineupAvailable"] and not game["boxStale"] and len(five) == 5:
            period = game["boxPeriod"] if game["boxPeriod"] is not None else game["period"]
            clock = game["boxClock"] if game["boxClock"] is not None else game["clock"]
            previous = saved.get("five", []) if saved.get("gameId") == game["id"] else []
            observed.update(gameId=game["id"], five=five, updated=observed_at, period=period, clock=clock, gap=False)
            if previous and previous != five:
                names = {player["id"]: player["name"] for player in team["players"]}
                events = [*saved.get("events", ()), {"period": period, "clock": clock, "names": names,
                          "in": sorted(set(five) - set(previous)), "out": sorted(set(previous) - set(five)),
                          "gap": saved.get("gap", False) or timestamp(observed_at) - timestamp(saved["updated"]) > 45}]
                observed["events"] = events
        elif not reported_only and saved.get("five"):
            observed["gap"] = True
        if observed != saved:
            self.write(db, kind, key, observed)
