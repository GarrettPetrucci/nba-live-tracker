"""NBA liveData parsing and shared, in-memory refresh state."""

import asyncio
import logging
import math
import re
import sqlite3
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, time as local_time, timedelta
from email.utils import parsedate_to_datetime
from zoneinfo import ZoneInfo

import httpx

from stat_changes import StatChanges
from user_data import UserData

CDN = "https://cdn.nba.com/static/json/liveData"
SCOREBOARD = "scoreboard/todaysScoreboard_00.json"
BOX_SCORE = "boxscore/boxscore_{}.json"
NBA_ZONE = ZoneInfo("America/New_York")
SLATE_ROLLOVER_HOUR = 5
POLL_SECONDS = 10
SCOREBOARD_IDLE_SECONDS = 30
UPCOMING_SECONDS = 60
MAX_CONCURRENT = 4
GAME_ID = re.compile(r"[0-9]{10}")
LOG = logging.getLogger(__name__)

STAT_FIELDS = {
    "pts": "points", "reb": "reboundsTotal", "ast": "assists",
    "pf": "foulsPersonal", "stl": "steals", "blk": "blocks",
    "tov": "turnovers", "oreb": "reboundsOffensive",
    "dreb": "reboundsDefensive", "pm": "plusMinusPoints",
}
SHOT_FIELDS = {
    "fg": ("fieldGoalsMade", "fieldGoalsAttempted"),
    "three": ("threePointersMade", "threePointersAttempted"),
    "ft": ("freeThrowsMade", "freeThrowsAttempted"),
}


class FeedError(Exception):
    def __init__(self, message, retry=0):
        super().__init__(message)
        self.retry = retry


def slate_date(now=None):
    """Return the Eastern schedule date for the slate that starts at 5 a.m."""
    eastern = now.astimezone(NBA_ZONE) if now is not None else datetime.now(NBA_ZONE)
    return (eastern - timedelta(hours=SLATE_ROLLOVER_HOUR)).date()


def flag(value):
    if type(value) in (bool, int, str) and value in (True, "1"):
        return True
    if type(value) in (bool, int, str) and value in (False, "0"):
        return False
    return None


def number(value):
    return value if type(value) in (int, float) and math.isfinite(value) else None


def integer(value):
    return value if type(value) is int else None


def string(value):
    return value.strip() if isinstance(value, str) else ""


def iso_datetime(value):
    try:
        result = datetime.fromisoformat(string(value).replace("Z", "+00:00"))
        return result.astimezone(UTC) if result.tzinfo else None
    except ValueError:
        return None


def duration(value):
    match = re.fullmatch(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)(?:\.\d+)?S)?", string(value))
    if not match or not any(match.groups()):
        return None
    hours, minutes, seconds = (int(part or 0) for part in match.groups())
    return hours * 3600 + minutes * 60 + seconds


def game_clock(value):
    whole = duration(value)
    if whole is None:
        return None
    fraction = re.search(r"\.(\d)\d*S$", value.strip())
    return whole + int(fraction.group(1)) / 10 if fraction else whole


def scoreboard_payload(payload):
    if not isinstance(payload, dict):
        raise FeedError("Unexpected NBA scoreboard format")
    scoreboard = payload.get("scoreboard")
    if not isinstance(scoreboard, dict) or not isinstance(scoreboard.get("games"), list):
        raise FeedError("Unexpected NBA scoreboard format")
    try:
        day = datetime.strptime(scoreboard["gameDate"], "%Y-%m-%d").date()
    except (KeyError, TypeError, ValueError):
        raise FeedError("NBA scoreboard date is unavailable") from None
    games = {}
    for game in scoreboard["games"]:
        if (not isinstance(game, dict) or not GAME_ID.fullmatch(string(game.get("gameId")))
                or integer(game.get("gameStatus")) not in (1, 2, 3)
                or any(not isinstance(game.get(side), dict) for side in ("awayTeam", "homeTeam"))):
            raise FeedError("Unexpected NBA matchup format")
        games[game["gameId"]] = game
    return day, games


def box_payload(payload, game_id):
    game = payload.get("game") if isinstance(payload, dict) else None
    if not isinstance(game, dict) or game.get("gameId") != game_id:
        raise FeedError("Unexpected NBA box score format")
    if integer(game.get("gameStatus")) not in (1, 2, 3):
        raise FeedError("NBA box score game status is unavailable")
    for side in ("awayTeam", "homeTeam"):
        team = game.get(side)
        players = team.get("players") if isinstance(team, dict) else None
        if not isinstance(players, list) or any(
            not isinstance(player, dict)
            or not isinstance(player.get("personId"), (int, str))
            or not (string(player.get("name")) or string(player.get("familyName")))
            for player in players
        ):
            raise FeedError("Unexpected NBA player roster format")
        if not players and game["gameStatus"] >= 2:
            raise FeedError("NBA player roster is empty")
    return game


def reported_out(player):
    explicit = string(player.get("_outReason"))
    if explicit:
        return explicit
    if flag(player.get("oncourt")) is True:
        return None
    description = string(player.get("notPlayingDescription"))
    reason = string(player.get("notPlayingReason"))
    normalized = f"{reason} {description}".lower().replace("_", " ")
    if re.search(r"\binjur(?:y|ed)\b|\billness\b|\bout for (?:the )?game\b", normalized):
        return description or reason
    return None


def player_view(player, live_lineup):
    stats = player.get("statistics")
    stats = stats if isinstance(stats, dict) else {}
    started = flag(player.get("starter"))
    played = flag(player.get("played"))
    out_reason = reported_out(player)
    given = string(player.get("firstName"))
    family = string(player.get("familyName"))
    name = string(player.get("name")) or string(f"{given} {family}")
    short = string(player.get("nameI")) or (f"{given[0]}. {family}" if given and family else name)
    raw_jersey = player.get("jerseyNum")
    jersey = str(raw_jersey) if type(raw_jersey) is int else string(raw_jersey)
    values = {"min": duration(stats.get("minutesCalculated"))}
    if values["min"] is None:
        values["min"] = duration(stats.get("minutes"))
    values.update({key: number(stats.get(source)) for key, source in STAT_FIELDS.items()})
    for key, (made_field, attempts_field) in SHOT_FIELDS.items():
        made, attempts = number(stats.get(made_field)), number(stats.get(attempts_field))
        values[key] = [made, attempts] if made is not None and attempts is not None else None
    return {
        "id": str(player["personId"]), "name": name, "shortName": short,
        "jersey": jersey if re.fullmatch(r"[0-9]{1,2}", jersey) else None,
        "position": string(player.get("position")) or None,
        "starter": started, "played": played,
        "onCourt": False if out_reason else flag(player.get("oncourt")) if live_lineup else None,
        "out": bool(out_reason), "outReason": out_reason,
        "injuryOnly": player.get("_injuryOnly") is True,
        "outForGame": player.get("_outForGame") is True,
        "reason": string(player.get("notPlayingDescription")) or string(player.get("notPlayingReason")) or None,
        "stats": values, "wholeMinutes": player.get("_wholeMinutes") is True,
    }


def team_view(summary, box, status, box_status, box_stale, use_box_header):
    box = box or {}
    players = box.get("players", [])
    on_court_ids = {str(p["personId"]) for p in players
                    if flag(p.get("oncourt")) is True and not reported_out(p)}
    live_lineup = status == box_status == 2 and not box_stale and len(on_court_ids) == 5
    city = string(summary.get("teamCity")) or string(box.get("teamCity"))
    nickname = string(summary.get("teamName")) or string(box.get("teamName"))
    score = integer(summary.get("score"))
    if use_box_header:
        score = integer(box.get("score")) if integer(box.get("score")) is not None else score
    return {
        "id": integer(summary.get("teamId")) or integer(box.get("teamId")),
        "name": string(f"{city} {nickname}"),
        "logo": summary.get("_logo"),
        "nickname": nickname,
        "code": string(summary.get("teamTricode")) or string(box.get("teamTricode")),
        "score": score if status in (2, 3) else None,
        "players": [player_view(player, live_lineup) for player in players],
        "lineupAvailable": live_lineup,
    }


def retry_after(response):
    value = response.headers.get("retry-after", "").strip()
    try:
        return max(0, int(value))
    except ValueError:
        try:
            return max(0, (parsedate_to_datetime(value) - datetime.now(UTC)).total_seconds())
        except (TypeError, ValueError):
            return 0


@dataclass
class Slot:
    payload: object = None
    fetched: datetime | None = None
    fresh_at: float = 0
    due: float = 0
    failures: int = 0
    error: str | None = None

    def ask_again(self, delay):
        self.due = time.monotonic() + delay

    def save(self, payload, age=0):
        self.payload = payload
        self.fetched = datetime.now(UTC)
        self.fresh_at = time.monotonic() - age
        self.error = None
        self.failures = 0

    def fail(self, error, interval):
        self.failures += 1
        self.error = str(error)
        delay = min(300, interval * (2 ** min(5, self.failures - 1)))
        self.ask_again(max(delay, error.retry))

    def stale(self, limit):
        return bool(self.error or (self.fetched and time.monotonic() - self.fresh_at > limit))


@dataclass
class Tracker:
    live_box_interval = POLL_SECONDS
    min_live_box_interval = POLL_SECONDS

    client: httpx.AsyncClient
    scoreboard: Slot = field(default_factory=Slot)
    boxes: dict = field(default_factory=dict)
    changes: StatChanges = field(default_factory=StatChanges)
    limiter: asyncio.Semaphore = field(default_factory=lambda: asyncio.Semaphore(MAX_CONCURRENT))
    blocked_until: float = 0
    mode: str = "nba"
    source_note: str | None = None
    user_data: UserData | None = None

    async def fetch(self, url, parse, *, respect_cache=False):
        async with self.limiter:
            if self.blocked_until > time.monotonic():
                raise FeedError("NBA feed is rate limiting requests", self.blocked_until - time.monotonic())
            try:
                response = await self.client.get(url)
            except httpx.RequestError:
                raise FeedError("Could not connect to the NBA feed") from None
            if response.status_code == 429:
                wait = max(60, retry_after(response))
                self.blocked_until = time.monotonic() + wait
                raise FeedError("NBA feed returned HTTP 429", wait)
            if not response.is_success:
                wait = 120 if response.status_code in (401, 403, 404) else 0
                raise FeedError(f"NBA feed returned HTTP {response.status_code}", wait)
            try:
                payload = response.json()
            except (ValueError, UnicodeError):
                raise FeedError("NBA feed returned invalid JSON") from None
            age = response.headers.get("age", "")
            try:
                normalized = parse(payload)
            except (AttributeError, KeyError, TypeError, ValueError):
                raise FeedError("NBA data provider returned an unexpected format") from None
            age_seconds = int(age) if age.isascii() and age.isdecimal() and len(age) < 10 else 0
            if respect_cache:
                ttl = re.search(r'(?:^|,)\s*max-age="?(\d{1,6})', response.headers.get("cache-control", ""), re.I)
                if ttl:
                    normalized["_cacheSeconds"] = max(0, int(ttl[1]) - age_seconds)
            return normalized, age_seconds

    async def read_scoreboard(self):
        return await self.fetch(f"{CDN}/{SCOREBOARD}", scoreboard_payload)

    async def read_box(self, game_id):
        path = BOX_SCORE.format(game_id)
        return await self.fetch(f"{CDN}/{path}", lambda data: box_payload(data, game_id))

    async def refresh_scoreboard(self):
        if self.scoreboard.due > time.monotonic():
            return
        requested_day = slate_date()
        try:
            payload, age = await self.read_scoreboard()
            day, games = payload
            now = datetime.now(NBA_ZONE)
            if day != slate_date(now):
                if day == requested_day:
                    # The request started just before rollover. Fetch the new slate next.
                    self.scoreboard.ask_again(0)
                    return
                raise FeedError(f"NBA scoreboard is dated {day.isoformat()} ET", 30)
            # Keep both schedule and box cache when the scoreboard request fails.
            self.changes.begin(day)
            self.boxes = {game_id: self.boxes.get(game_id, Slot()) for game_id in games}
            self.scoreboard.save(payload, age)
            live = any(g["gameStatus"] == 2 for g in games.values())
            interval = POLL_SECONDS if live else SCOREBOARD_IDLE_SECONDS
            rollover = datetime.combine(day + timedelta(days=1), local_time(SLATE_ROLLOVER_HOUR), NBA_ZONE)
            until_rollover = (rollover.astimezone(UTC) - now.astimezone(UTC)).total_seconds()
            self.scoreboard.ask_again(min(interval, until_rollover))
        except FeedError as error:
            self.scoreboard.fail(error, POLL_SECONDS)

    @staticmethod
    def box_due(game, slot):
        if slot.due > time.monotonic() or (slot.payload and slot.payload["gameStatus"] == 3):
            return False
        if game["gameStatus"] == 1 and not slot.payload:
            starts = iso_datetime(game.get("gameTimeUTC"))
            return starts is not None and starts <= datetime.now(UTC) + timedelta(minutes=5)
        return True

    async def refresh_box(self, game_id, game, slot):
        if not self.box_due(game, slot):
            return
        status = game["gameStatus"]
        try:
            payload, age = await self.read_box(game_id)
            if self.scoreboard.payload and self.boxes.get(game_id) is not slot:
                return
            minimum = max(status, (slot.payload or {}).get("gameStatus", 1))
            if payload["gameStatus"] < minimum:
                raise FeedError("NBA box score is behind the scoreboard")
            if status == payload["gameStatus"] == 1 and not all(
                payload[side]["players"] for side in ("awayTeam", "homeTeam")
            ):
                slot.ask_again(UPCOMING_SECONDS)
                return
            previous = slot.payload
            if previous and previous["gameStatus"] == 2 and not slot.stale(35) and age <= 35:
                self.changes.record(previous, payload, player_view, datetime.now(UTC))
            elif payload["gameStatus"] == 3 and game_id in self.changes.tracked_games:
                coverage = self.changes.tracked_games[game_id]
                self.changes.track_game({**coverage, "observedAt": datetime.now(UTC).isoformat()}, True)
            self.changes.describe_saved_plays(game_id, payload.get("_credits"))
            slot.save(payload, age)
            interval = self.live_box_interval
            cache_seconds = payload.get("_cacheSeconds")
            if cache_seconds is not None:
                interval = max(self.min_live_box_interval, cache_seconds)
            if payload["gameStatus"] == 1:
                interval = max(UPCOMING_SECONDS, cache_seconds or 0)
            slot.ask_again(interval)
            if self.user_data and self.scoreboard.payload and payload["gameStatus"] >= 2:
                day = self.scoreboard.payload[0]
                view = self.game_view(game_id, game, slot)
                try:
                    await asyncio.to_thread(self.user_data.observe_rotations, day, view)
                except (OSError, sqlite3.Error):
                    LOG.warning("Could not save game rotations", exc_info=True)
        except FeedError as error:
            slot.fail(error, UPCOMING_SECONDS if status == 1 else self.live_box_interval)

    async def run(self):
        # Keep a slow schedule or game response from delaying all the other games.
        pending = {}
        try:
            while True:
                for key, task in list(pending.items()):
                    if not task.done():
                        continue
                    pending.pop(key)
                    try:
                        task.result()
                    except Exception:
                        LOG.exception("NBA refresh failed for %s", key or "scoreboard")
                if None not in pending and self.scoreboard.due <= time.monotonic():
                    pending[None] = asyncio.create_task(self.refresh_scoreboard())
                if self.scoreboard.payload:
                    _, games = self.scoreboard.payload
                    for game_id, game in games.items():
                        slot = self.boxes[game_id]
                        if game_id not in pending and self.box_due(game, slot):
                            pending[game_id] = asyncio.create_task(self.refresh_box(game_id, game, slot))
                await asyncio.sleep(.5)
        finally:
            for task in pending.values():
                task.cancel()
            await asyncio.gather(*pending.values(), return_exceptions=True)

    def snapshot(self):
        day, games = self.scoreboard.payload or (None, {})
        return {
            "mode": self.mode,
            "sourceNote": self.source_note,
            "date": day.isoformat() if day else None,
            "lastSuccess": self.scoreboard.fetched.isoformat() if self.scoreboard.fetched else None,
            "scoreboardStale": self.scoreboard.stale(75),
            "scoreboardError": self.scoreboard.error,
            **self.changes.snapshot(),
            "games": [self.game_view(game_id, game, self.boxes[game_id]) for game_id, game in games.items()],
        }

    def game_view(self, game_id, game, slot):
        box = slot.payload or {}
        score_status = game["gameStatus"]
        box_status = box.get("gameStatus")
        status = max(score_status, box_status or 1)
        use_box_header = bool(box_status and (
            box_status > score_status or (box_status == score_status and score_status >= 2
                                          and self.scoreboard.stale(75) and not slot.stale(35))
        ))
        game_header = box if use_box_header else game
        box_stale = slot.stale(35 if status >= 2 else 150) if box_status != 3 else False
        # A retained live box score never supplies lineups for a now-final game.
        box_error = slot.error if status >= 2 else None
        return {
            "id": game_id, "status": {1: "upcoming", 2: "live", 3: "final"}[status],
            "statusText": string(game_header.get("gameStatusText")),
            "period": integer(game_header.get("period")), "clock": game_clock(game_header.get("gameClock")),
            "boxPeriod": integer(box.get("period")), "boxClock": game_clock(box.get("gameClock")),
            "startsAt": game.get("gameTimeUTC") if iso_datetime(game.get("gameTimeUTC")) else None,
            "boxUpdated": slot.fetched.isoformat() if slot.fetched else None, "boxFinal": box_status == 3,
            "boxStale": bool(box_stale and (box or status >= 2)),
            "boxError": box_error,
            "substitutions": box.get("_substitutions", []),
            "personalFouls": box.get("_personalFouls"),
            "recentPlays": box.get("_recentPlays"),
            "away": team_view(game["awayTeam"], box.get("awayTeam"), status, box_status, box_stale, use_box_header),
            "home": team_view(game["homeTeam"], box.get("homeTeam"), status, box_status, box_stale, use_box_header),
        }
