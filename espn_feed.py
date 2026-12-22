"""Adapter for ESPN's public scoreboard and game summary feeds."""

import asyncio
import re
import time
from collections import OrderedDict
from datetime import UTC, datetime

from nba_feed import FeedError, NBA_ZONE, SHOT_FIELDS, STAT_FIELDS, Slot, Tracker, iso_datetime, slate_date, string
from scorekeepers import TEAM_ALIASES
from stat_changes import espn_play_credits, field, play_number

ESPN = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba"
ESPN_TEAM_CODES = {code: alias for alias, code in TEAM_ALIASES.items()}
NUMERIC_ID = re.compile(r"[0-9]{1,12}")
LOGO = re.compile(r"https://a\.espncdn\.com/i/teamlogos/nba/[a-z0-9_/-]+\.png")
PLAY_CLOCK = re.compile(r"(?:\d{1,2}:)?\d{1,2}(?:\.\d+)?")
PERSONAL_FOUL = re.compile(
    r"(?:personal(?: take)?|shooting|offensive|loose ball|clear[- ]path|away[- ]from[- ]play|"
    r"transition take|take|flagrant) foul(?: (?:type )?[12])?", re.IGNORECASE)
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


def completed_team_games(payload, team):
    if not isinstance(payload, dict) or not isinstance(payload.get("events"), list):
        raise FeedError("Unexpected ESPN team schedule format")
    games = {}
    for event in payload["events"]:
        for competition in event.get("competitions", []):
            status = competition.get("status", {}).get("type", {})
            if status.get("state") != "post" or status.get("completed") is not True:
                continue
            game_id = competition.get("id") or event.get("id")
            game = competition_game(competition, game_id)
            codes = [game[side]["teamTricode"] for side in ("awayTeam", "homeTeam")]
            away, home = (TEAM_ALIASES.get(code, code) for code in codes)
            starts = iso_datetime(game["gameTimeUTC"])
            if starts and team in (away, home):
                games[game_id] = {"id": game_id, "date": starts.astimezone(NBA_ZONE).date().isoformat(),
                                  "startedAt": starts.isoformat(), "away": away, "home": home}
    return games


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
            dated_out = bool(tip and reported_at and
                             reported_at.astimezone(NBA_ZONE).date() == tip.astimezone(NBA_ZONE).date())
            if existing is None:
                team["players"].append({
                    "personId": player_id, "name": name, "nameI": string(athlete.get("shortName")),
                    "position": string((athlete.get("position") or {}).get("abbreviation")),
                    "jerseyNum": athlete.get("jersey"),
                    "starter": None, "played": False, "oncourt": False, "_outReason": reason, "_injuryOnly": True,
                    "_outForGame": dated_out,
                })
            elif existing["oncourt"] is not True and (
                game["gameStatus"] == 1 or existing["played"] is False
                or (tip and reported_at and reported_at >= tip)
            ):
                existing["_outReason"] = reason


def espn_substitutions(plays):
    substitutions = {}
    for play in plays if isinstance(plays, list) else []:
        if field(field(play, "type"), "text") != "Substitution":
            continue
        play_id = string(field(play, "id"))
        team = as_integer(field(field(play, "team"), "id"))
        period = as_integer(field(field(play, "period"), "number"))
        clock = string(field(field(play, "clock"), "displayValue"))
        participants = field(play, "participants")
        if (not play_id or team is None or not period or
                not PLAY_CLOCK.fullmatch(clock)
                or not isinstance(participants, list) or len(participants) != 2):
            continue
        incoming, outgoing = (str(field(field(entry, "athlete"), "id")) for entry in participants)
        if incoming == outgoing or not all(NUMERIC_ID.fullmatch(pid) for pid in (incoming, outgoing)):
            continue
        in_name, _, out_name = string(field(play, "text")).partition(" enters the game for ")
        substitutions[play_id] = {
            "id": play_id, "sequence": play_number(play), "teamId": team,
            "period": period, "clock": clock, "in": incoming, "out": outgoing,
            "inName": in_name if out_name else "", "outName": out_name,
        }
    return sorted(substitutions.values(), key=lambda row: row["sequence"])


def espn_personal_fouls(plays):
    if not isinstance(plays, list) or not plays:
        return None
    fouls = {}
    for play in plays:
        kind = string(field(field(play, "type"), "text"))
        if not PERSONAL_FOUL.fullmatch(kind):
            description = string(field(play, "text")).split("(", 1)[0].strip()
            if kind.lower() != "foul" or not any(match.end() == len(description)
                                                 for match in PERSONAL_FOUL.finditer(description)):
                continue
        play_id = string(field(play, "id"))
        team = as_integer(field(field(play, "team"), "id"))
        period = as_integer(field(field(play, "period"), "number"))
        clock = string(field(field(play, "clock"), "displayValue"))
        participants = field(play, "participants")
        if not play_id or team is None or not period or not PLAY_CLOCK.fullmatch(clock):
            continue
        if not isinstance(participants, list) or not participants:
            continue
        player = str(field(field(participants[0], "athlete"), "id"))
        if NUMERIC_ID.fullmatch(player):
            fouls[play_id] = {"id": play_id, "teamId": team, "playerId": player, "period": period, "clock": clock}
    return list(fouls.values())


def recent_espn_plays(plays):
    """Read-only timeline from the same ESPN summary used for the current box score."""
    if not isinstance(plays, list):
        return []
    found = {}
    for play in plays:
        if not isinstance(play, dict):
            continue
        pid = play.get("id")
        description = play.get("text")
        period = as_integer(field(play.get("period"), "number"))
        clock = field(play.get("clock"), "displayValue")
        if not isinstance(pid, (int, str)) or not str(pid) or not isinstance(description, str):
            continue
        description = " ".join(description.split())[:240]
        if not description:
            continue
        found[str(pid)] = {"id": str(pid)[:80], "description": description,
                           "period": period, "clock": clock[:16] if isinstance(clock, str) else None,
                           "sequence": play_number(play)}
    return sorted(found.values(), key=lambda row: (row["period"] or 0, row["sequence"]), reverse=True)[:12]


def box_payload(payload, game_id):
    if not isinstance(payload, dict):
        raise FeedError("Unexpected ESPN box score format")
    header = payload.get("header", {})
    competitions = header.get("competitions", [])
    if header.get("id") != game_id or not competitions:
        raise FeedError("Unexpected ESPN box score format")
    game = competition_game(competitions[0], game_id)
    plays = payload.get("plays")
    game["_recentPlays"] = recent_espn_plays(plays)
    game["_credits"] = espn_play_credits(plays)
    game["_substitutions"] = espn_substitutions(plays)
    game["_personalFouls"] = espn_personal_fouls(plays)
    game["_playNumber"] = max(map(play_number, plays), default=0) if isinstance(plays, list) else 0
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

    async def read_team_schedule(self, team, year, season_type):
        code = ESPN_TEAM_CODES.get(team, team)
        url = f"{ESPN}/teams/{code}/schedule?season={year}&seasontype={season_type}"
        return await self.fetch(url, lambda payload: completed_team_games(payload, team))



class EspnHistory:
    """Fetch a dated schedule and box scores without replacing the live slate."""

    def __init__(self):
        self.cache = OrderedDict()
        self.games = OrderedDict()
        self.team_schedules = OrderedDict()
        self.limiter = asyncio.Semaphore(2)

    async def team_schedule(self, feed, team, day, year):
        games = {}
        errors = 0
        for season_type in ((2, 3) if 4 <= day.month <= 9 else (2,)):
            key = (team, year, season_type)
            cached = self.team_schedules.get(key)
            if cached and cached[0] > time.monotonic():
                rows = cached[1]
                self.team_schedules.move_to_end(key)
            else:
                try:
                    async with self.limiter:
                        rows, _ = await feed.read_team_schedule(team, year, season_type)
                except FeedError:
                    errors += 1
                    continue
                self.team_schedules[key] = (time.monotonic() + 300, rows)
                self.team_schedules.move_to_end(key)
                if len(self.team_schedules) > 120:
                    self.team_schedules.popitem(last=False)
            games.update(rows)
        cutoff = day.isoformat()
        return {"games": sorted((row for row in games.values() if row["date"] <= cutoff),
                                key=lambda row: row["startedAt"], reverse=True),
                "error": "Some of the team schedule could not be loaded." if errors and games else
                         "Team schedule temporarily unavailable." if errors else None}

    async def completed_game(self, day, feed, game_id, *, team=None, opponent=None, away=False):
        if team:
            (day, schedule), _ = await feed.read_scoreboard(day)
            side, other = ("awayTeam", "homeTeam") if away else ("homeTeam", "awayTeam")
            def matches(game):
                club, rival = game[side]["teamTricode"], game[other]["teamTricode"]
                return (TEAM_ALIASES.get(club, club), TEAM_ALIASES.get(rival, rival)) == (team, opponent)

            ids = [id_ for id_, game in schedule.items() if matches(game)]
            if len(ids) != 1:
                return None
            game_id = ids[0]
        if game_id in self.games:
            self.games.move_to_end(game_id)
            return self.games[game_id]
        async with self.limiter:
            box, age = await feed.read_box(game_id)
        if box["gameStatus"] != 3:
            return None
        slot = Slot()
        slot.save(box, age)
        game = feed.game_view(game_id, box, slot)
        self.games[game_id] = game
        if len(self.games) > 256:
            self.games.popitem(last=False)
        return game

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
