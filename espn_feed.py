"""Adapter for ESPN's public scoreboard and game summary feeds."""

import asyncio
import re
import time
from collections import OrderedDict
from datetime import UTC, datetime

from nba_feed import FeedError, SHOT_FIELDS, STAT_FIELDS, Slot, Tracker, iso_datetime, slate_date, string
from stat_changes import espn_play_credits

ESPN = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba"
NUMERIC_ID = re.compile(r"[0-9]{1,12}")
LOGO = re.compile(r"https://a\.espncdn\.com/i/teamlogos/nba/[a-z0-9_/-]+\.png")
KEYS = {
    "pts": "points", "reb": "rebounds", "ast": "assists", "pf": "fouls",
    "stl": "steals", "blk": "blocks", "tov": "turnovers", "oreb": "offensiveRebounds",
    "dreb": "defensiveRebounds", "pm": "plusMinus",
}
SHOTS = {
    "fg": "fieldGoalsMade-fieldGoalsAttempted",
    "three": "threePointFieldGoalsMade-threePointFieldGoalsAttempted",
    "ft": "freeThrowsMade-freeThrowsAttempted",
}


def as_integer(value):
    return int(value) if re.fullmatch(r"[+-]?\d{1,8}", str(value)) else None


def as_duration(value):
    match = re.fullmatch(r"(\d{1,3})(?::(\d{2})(?:\.\d+)?)?", string(value))
    if not match:
        return ""
    minutes, seconds = match.groups()
    return f"PT{minutes}M{seconds or 0}S"


def clock_value(value):
    clock = string(value)
    seconds = re.fullmatch(r"\d{1,2}\.\d+", clock)
    if seconds:
        return f"PT{clock}S"
    if re.fullmatch(r"\d{1,2}:\d{2}(?:\.\d+)?", clock):
        minutes, seconds = clock.split(":")
        return f"PT{minutes}M{seconds}S"
    return ""


def competition_game(competition, game_id):
    if not isinstance(competition, dict) or not NUMERIC_ID.fullmatch(string(game_id)):
        raise FeedError("Unexpected ESPN matchup format")
    status = competition.get("status", {})
    detail = status.get("type", {})
    state = {"pre": 1, "in": 2, "post": 3}.get(detail.get("state"))
    if not state:
        raise FeedError("ESPN game status is unavailable")
    # Delayed, postponed and canceled games can have a post state with no result.
    if state == 3 and not detail.get("completed"):
        state = 1
    game = {
        "gameId": game_id, "gameStatus": state, "gameTimeUTC": competition.get("date"),
        "gameStatusText": string(detail.get("description")),
        "period": as_integer(status.get("period")),
        "gameClock": clock_value(status.get("displayClock")),
    }

    for competitor in competition.get("competitors", []):
        side = competitor.get("homeAway")
        if side not in ("home", "away"):
            continue
        team = competitor.get("team", {})
        logo = string(team.get("logo"))
        game[f"{side}Team"] = {
            "teamId": as_integer(team.get("id")),
            "teamCity": string(team.get("location")),
            "teamName": string(team.get("name")),
            "teamTricode": string(team.get("abbreviation")),
            "score": as_integer(competitor.get("score")),
            "_logo": logo if LOGO.fullmatch(logo) else None,
        }
    if "homeTeam" not in game or "awayTeam" not in game:
        raise FeedError("ESPN matchup is missing teams")
    return game


def scoreboard_payload(payload, day):
    if not isinstance(payload, dict) or not isinstance(payload.get("events"), list):
        raise FeedError("Unexpected ESPN scoreboard format")
    games = {}
    for event in payload["events"]:
        competitions = event.get("competitions") if isinstance(event, dict) else None
        if not isinstance(competitions, list) or not competitions:
            raise FeedError("Unexpected ESPN matchup format")
        game = competition_game(competitions[0], event.get("id"))
        games[game["gameId"]] = game
    return day, games


def player_view(entry, keys, live):
    athlete = entry.get("athlete", {})
    player_id = string(athlete.get("id"))
    name = string(athlete.get("displayName"))
    if not NUMERIC_ID.fullmatch(player_id) or not name:
        raise FeedError("Unexpected ESPN player format")
    values = dict(zip(keys, entry.get("stats", [])))
    stats = {dest: as_integer(values.get(KEYS[key])) for key, dest in STAT_FIELDS.items()}
    stats["minutes"] = as_duration(values.get("minutes"))
    for key, (made_field, attempts_field) in SHOT_FIELDS.items():
        match = re.fullmatch(r"(\d{1,3})-(\d{1,3})", string(values.get(SHOTS[key])))
        if match:
            stats[made_field], stats[attempts_field] = map(int, match.groups())
    position = athlete.get("position") or {}
    did_not_play = entry.get("didNotPlay")
    return {
        "personId": player_id, "name": name, "nameI": string(athlete.get("shortName")),
        "position": string(position.get("abbreviation")), "jerseyNum": athlete.get("jersey"),
        "starter": entry.get("starter"), "oncourt": entry.get("active") if live else None,
        "played": not did_not_play if isinstance(did_not_play, bool) else None,
        "notPlayingDescription": string(entry.get("reason")) if did_not_play is True else "",
        "statistics": stats,
        "_wholeMinutes": bool(re.fullmatch(r"\d{1,3}", string(values.get("minutes")))),
    }


def injury_outs(payload):
    teams = {}
    groups = payload.get("injuries")
    if not isinstance(groups, list):
        return teams
    for group in groups:
        if not isinstance(group, dict) or not isinstance(group.get("team"), dict):
            continue
        team_id = as_integer(group["team"].get("id"))
        if team_id is None:
            continue
        entries = {}
        injuries = group.get("injuries")
        if not isinstance(injuries, list):
            continue
        for injury in injuries:
            if not isinstance(injury, dict) or not isinstance(injury.get("athlete"), dict):
                continue
            kind = injury["type"].get("name") if isinstance(injury.get("type"), dict) else None
            if string(injury.get("status")).lower() != "out" and kind != "INJURY_STATUS_OUT":
                continue
            athlete = injury.get("athlete") or {}
            player_id = string(athlete.get("id"))
            name = string(athlete.get("displayName")) or string(athlete.get("fullName"))
            if NUMERIC_ID.fullmatch(player_id) and name:
                details = injury["details"] if isinstance(injury.get("details"), dict) else {}
                reason = " ".join(part for part in (string(details.get("type")), string(details.get("detail")))
                                  if part and part.lower() != "not specified")
                entries[player_id] = (athlete, name, iso_datetime(injury.get("date")), reason or "Reported out")
        teams[team_id] = entries
    return teams


def attach_injured_players(game, payload):
    teams = injury_outs(payload)
    tip = iso_datetime(game.get("gameTimeUTC"))
    for side in ("awayTeam", "homeTeam"):
        team = game[side]
        out_players = teams.get(team["teamId"], {})
        roster = {player["personId"]: player for player in team.setdefault("players", [])}
        for player_id, (athlete, name, reported_at, reason) in out_players.items():
            existing = roster.get(player_id)
            if existing is None:
                team["players"].append({
                    "personId": player_id, "name": name, "nameI": string(athlete.get("shortName")),
                    "position": string((athlete.get("position") or {}).get("abbreviation")),
                    "jerseyNum": athlete.get("jersey"),
                    "starter": None, "played": False, "oncourt": False, "_outReason": reason,
                })
            elif existing["oncourt"] is not True and (
                game["gameStatus"] == 1 or existing["played"] is False
                or (tip and reported_at and reported_at >= tip)
            ):
                existing["_outReason"] = reason


def box_payload(payload, game_id):
    if not isinstance(payload, dict):
        raise FeedError("Unexpected ESPN box score format")
    header = payload.get("header", {})
    competitions = header.get("competitions", [])
    if header.get("id") != game_id or not competitions:
        raise FeedError("Unexpected ESPN box score format")
    game = competition_game(competitions[0], game_id)
    game["_credits"] = espn_play_credits(payload.get("plays"))
    box = payload.get("boxscore", {})
    for team in box.get("players", []):
        team_id = as_integer(team.get("team", {}).get("id"))
        groups = team.get("statistics") or []
        if team_id is None or not groups:
            continue
        for side in ("awayTeam", "homeTeam"):
            if game[side]["teamId"] == team_id:
                # Summary rows provide the full game roster including listed DNPs.
                entries = groups[0].get("athletes", [])
                keys = groups[0].get("keys", [])
                game[side]["players"] = [player_view(entry, keys, game["gameStatus"] == 2) for entry in entries]
    for side in ("awayTeam", "homeTeam"):
        if not game[side].setdefault("players", []) and game["gameStatus"] >= 2:
            raise FeedError("ESPN player roster is unavailable")
    attach_injured_players(game, payload)
    return game


class EspnTracker(Tracker):
    live_box_interval = 8
    min_live_box_interval = 5

    async def read_scoreboard(self, day=None):
        day = day or slate_date()
        url = f"{ESPN}/scoreboard?dates={day:%Y%m%d}"
        return await self.fetch(url, lambda payload: scoreboard_payload(payload, day))

    async def read_box(self, game_id):
        return await self.fetch(f"{ESPN}/summary?event={game_id}", lambda payload: box_payload(payload, game_id), respect_cache=True)



class EspnHistory:
    """Fetch a dated schedule and box scores without replacing the live slate."""

    def __init__(self):
        self.cache = OrderedDict()
        self.limiter = asyncio.Semaphore(2)

    async def find(self, day, feed):
        cached = self.cache.get(day)
        if cached and time.monotonic() - cached[0] < 300:
            self.cache.move_to_end(day)
            return cached[1]

        try:
            (day, games), _ = await feed.read_scoreboard(day)
        except FeedError as error:
            return {"games": [], "scoreboardError": str(error), "lastSuccess": None}

        async def game_with_box(game_id, game):
            slot = Slot()
            if game["gameStatus"] >= 2:
                try:
                    async with self.limiter:
                        box, age = await feed.read_box(game_id)
                    if box["gameStatus"] < game["gameStatus"]:
                        raise FeedError("The box score is behind the schedule")
                    slot.save(box, age)
                except FeedError as error:
                    slot.fail(error, 10)
            return feed.game_view(game_id, game, slot)

        slate = await asyncio.gather(*(game_with_box(game_id, game) for game_id, game in games.items()))
        result = {"games": slate, "lastSuccess": datetime.now(UTC).isoformat()}
        if day < slate_date() and all(game["status"] != "live" and not game["boxError"] for game in slate):
            self.cache[day] = (time.monotonic(), result)
            self.cache.move_to_end(day)
            if len(self.cache) > 8:
                self.cache.popitem(last=False)
        return result
