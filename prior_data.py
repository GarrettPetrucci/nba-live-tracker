"""Share saved tracker history as one portable ZIP file."""

import json
import os
from datetime import date, datetime
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile

from stat_changes import KEY_ORDER

FOLDER = "Prior Data"
FILENAME = "NBA Tracker Data.zip"
MEMBER = "tracker-data.json"
FORMAT = "nba-live-tracker-data-v1"
MAX_BYTES = 256 * 1024 * 1024


def backup_date(value):
    try:
        day = date.fromisoformat(value)
        return day if day.isoformat() == value else None
    except (TypeError, ValueError):
        return None


def event_key(row):
    # Imported events can have a new local sequence number but keep their origin.
    key = row.get("backupKey")
    if isinstance(key, str) and len(key) == 64:
        return key
    payload = json.dumps(row, sort_keys=True, separators=(",", ":"))
    return sha256(payload.encode("utf-8")).hexdigest()


def valid_event(row, normal):
    try:
        donor, recipient = row.get("from"), row["to"]
        people = [recipient] if donor is None else [recipient, donor]
        return (type(row["id"]) is int and row["id"] >= 0
                and all(isinstance(row[key], str) for key in ("gameId", "matchup", "team"))
                and all(isinstance(person["id"], str) and isinstance(person["name"], str) for person in people)
                and datetime.fromisoformat(row["observedAt"]).tzinfo is not None
                and isinstance(row["stats"], list) and bool(row["stats"])
                and all(stat["label"] in KEY_ORDER and type(stat["amount"]) is int and stat["amount"] > 0
                        for stat in row["stats"])
                and (not normal or row.get("source") == "box" or type(row.get("playNumber")) is int))
    except (AttributeError, KeyError, TypeError, ValueError):
        return False


def valid_game(row):
    try:
        return (isinstance(row["gameId"], str) and isinstance(row["matchup"], str)
                and datetime.fromisoformat(row["observedAt"]).tzinfo is not None and type(row["final"]) is bool)
    except (KeyError, TypeError, ValueError):
        return False


class PriorData:
    def __init__(self, directory, store, archive):
        self.path = Path(directory) / FILENAME
        self.store = store
        self.archive = archive

    def snapshot(self):
        days = {day.isoformat(): {
            "changes": self.archive.load(day),
            "normalPlays": self.archive.load(day, normal=True, deduplicate=False),
            "trackedGames": list(self.archive.load_tracked_games(day).values()),
        } for day in self.archive.days(include_normal=True)}
        records = self.store.backup_rows()
        payload = json.dumps({"format": FORMAT, "saved": records, "days": days},
                             ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if len(payload) > MAX_BYTES:
            raise ValueError("The tracker history is too large for this backup format.")
        counts = {"bets": sum(kind == "bet" for kind, _, _ in records),
                  "rotations": sum(kind.startswith("rotations/") for kind, _, _ in records),
                  "stats": sum(len(day["changes"]) + len(day["normalPlays"]) for day in days.values())}
        return payload, counts

    def save(self, snapshot=None, before_replace=None):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload, counts = self.snapshot() if snapshot is None else snapshot
        temporary = None
        try:
            with NamedTemporaryFile(dir=self.path.parent, suffix=".tmp", delete=False) as target:
                temporary = Path(target.name)
                with ZipFile(target, "w", compression=ZIP_DEFLATED) as bundle:
                    bundle.writestr(MEMBER, payload)
                target.flush()
                os.fsync(target.fileno())
            if before_replace is not None:
                before_replace()
            os.replace(temporary, self.path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        return counts

    def read(self):
        try:
            with ZipFile(self.path) as bundle:
                if bundle.namelist() != [MEMBER] or bundle.getinfo(MEMBER).file_size > MAX_BYTES:
                    raise ValueError("This file is not a supported tracker backup.")
                data = json.loads(bundle.read(MEMBER))
        except (BadZipFile, UnicodeError, json.JSONDecodeError, NotImplementedError, RuntimeError) as error:
            raise ValueError("This file is not a readable tracker backup.") from error
        if (not isinstance(data, dict) or data.get("format") != FORMAT or
                not isinstance(data.get("saved"), list) or not isinstance(data.get("days"), dict)):
            raise ValueError("This file is not a supported tracker backup.")
        for key, day in data["days"].items():
            if (not backup_date(key) or not isinstance(day, dict) or
                    not all(isinstance(day.get(key), list) for key in ("changes", "normalPlays", "trackedGames"))):
                raise ValueError("The backup contains an invalid stat archive.")
            if (not all(valid_event(row, False) for row in day["changes"]) or
                    not all(valid_event(row, True) for row in day["normalPlays"]) or
                    not all(valid_game(row) for row in day["trackedGames"])):
                raise ValueError("The backup contains an invalid stat entry.")
        return data

    def restore(self, data):
        counts = self.store.restore_rows(data["saved"])
        counts["stats"] = 0
        for value, saved in sorted(data["days"].items()):
            day = backup_date(value)
            counts["stats"] += self.restore_day(day, saved)
        return counts

    def restore_day(self, day, saved):
        corrections = self.archive.load(day)
        normal_plays = self.archive.load(day, normal=True, deduplicate=False)
        sequence = max((row["id"] for row in (*corrections, *normal_plays)), default=0)
        count = 0
        for normal, existing, incoming in ((False, corrections, saved["changes"]),
                                           (True, normal_plays, saved["normalPlays"])):
            known = {event_key(row) for row in existing}
            added = []
            for row in sorted(incoming, key=lambda row: (row["observedAt"], row["id"])):
                key = event_key(row)
                if key not in known:
                    known.add(key)
                    sequence += 1
                    added.append({**row, "id": sequence, "backupKey": key})
            self.archive.append_rows(self.archive.file(day, normal=normal), added, strict=True)
            count += len(added)
        games = self.archive.load_tracked_games(day)
        updates = [game for game in saved["trackedGames"] if game["gameId"] not in games or
                   (game["final"] and not games[game["gameId"]].get("final"))]
        self.archive.append_rows(self.archive.game_file(day), updates, strict=True)
        return count
