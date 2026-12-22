"""Completed NBA player appearances for the dashboard's player search."""

import asyncio
import time
from datetime import datetime

import httpx

from nba_feed import NBA_ZONE, iso_datetime, retry_after, string
from season_averages import NBA_FIELDS, NBA_SHOTS, decimal, pair, season_label, season_year, shot_pair

ESPN_LOG = "https://site.api.espn.com/apis/common/v3/sports/basketball/nba/athletes/{}/gamelog"
NBA_LOG = "https://stats.nba.com/stats/playergamelog"
ESPN_FIELDS = {
    "min": "minutes", "pts": "points", "reb": "totalRebounds", "ast": "assists",
    "pf": "fouls", "stl": "steals", "blk": "blocks", "tov": "turnovers",
    "oreb": "offensiveRebounds", "dreb": "defensiveRebounds", "pm": "plusMinus",
}
ESPN_SHOTS = {
    "fg": "fieldGoalsMade-fieldGoalsAttempted",
    "three": "threePointFieldGoalsMade-threePointFieldGoalsAttempted",
    "ft": "freeThrowsMade-freeThrowsAttempted",
}
KEYS = (*ESPN_FIELDS, *ESPN_SHOTS)


def espn_games(payload, year):
    names = payload["names"]
    metadata = payload["events"]
    season = season_label(year) + " "
    matches = {}
    for group in payload["seasonTypes"]:
        label = string(group.get("displayName"))
        if not label.startswith(season) or "Preseason" in label or "Summer" in label or "All-Star" in label:
            continue
        for category in group.get("categories", []):
            for row in category.get("events", []):
                game_id = string(row.get("eventId"))
                event = metadata.get(game_id) or {}
                stamp = iso_datetime(event.get("gameDate"))
                side = string(event.get("atVs"))
                opponent = string((event.get("opponent") or {}).get("abbreviation"))
                if not stamp or event.get("gameResult") not in ("W", "L") or side not in ("@", "vs") or not opponent:
                    continue
                raw = dict(zip(names, row["stats"]))
                if decimal(raw.get("minutes")) is None or decimal(raw.get("points")) is None:
                    continue
                stats = {key: decimal(raw.get(field)) for key, field in ESPN_FIELDS.items()}
                stats.update({key: shot_pair(raw.get(field)) for key, field in ESPN_SHOTS.items()})
                matches[game_id] = game_row(game_id, stamp, f"{side} {opponent}", stats)
    return sorted(matches.values(), key=lambda game: game["startedAt"], reverse=True)


def nba_games(payload, _year):
    table = next((entry for entry in payload["resultSets"] if entry.get("name") == "PlayerGameLog"), None)
    if not table:
        return []
    matches = []
    for raw in table["rowSet"]:
        row = dict(zip(table["headers"], raw))
        if row.get("WL") not in ("W", "L") or decimal(row.get("MIN")) is None or decimal(row.get("PTS")) is None:
            continue
        try:
            stamp = datetime.strptime(row["GAME_DATE"], "%b %d, %Y").replace(tzinfo=NBA_ZONE)
        except (ValueError, KeyError, TypeError):
            continue
        matchup = string(row.get("MATCHUP")).split()
        if len(matchup) != 3 or not row.get("Game_ID"):
            continue
        stats = {key: decimal(row.get(field)) for key, field in NBA_FIELDS.items()}
        stats.update({key: pair(row.get(made), row.get(attempted)) for key, (made, attempted) in NBA_SHOTS.items()})
        matches.append({**game_row(str(row["Game_ID"]), stamp, " ".join(matchup[1:]), stats), "team": matchup[0]})
    return sorted(matches, key=lambda game: game["startedAt"], reverse=True)


def game_row(game_id, stamp, opponent, stats):
    eastern = stamp.astimezone(NBA_ZONE)
    return {
        "id": game_id, "startedAt": eastern.isoformat(), "date": eastern.date().isoformat(),
        "opponent": opponent, "stats": stats,
    }


def average_stats(games):
    if not games:
        return None
    stats = {}
    for key in KEYS:
        values = [game["stats"].get(key) for game in games]
        if any(value is None for value in values):
            stats[key] = None
        elif key in ESPN_SHOTS:
            stats[key] = [sum(part) / len(values) for part in zip(*values)]
        else:
            stats[key] = sum(values) / len(values)
    return stats


class RecentGames:
    def __init__(self, client: httpx.AsyncClient):
        self.client = client
        self.lock = asyncio.Lock()
        self.cached = {}
        self.blocked_until = {}

    async def find(self, mode, player_id, exclude, day=None, *, full=False, before=None):
        now = datetime.now(NBA_ZONE)
        year = season_year(day or now.date())
        key = (mode, year, player_id)
        async with self.lock:
            cached = self.cached.get(key)
            if cached and cached[0] > time.monotonic():
                rows, error = cached[1:]
            elif time.monotonic() < self.blocked_until.get(mode, 0):
                return {"games": [], "average": None, "error": "Recent games temporarily unavailable"}
            else:
                rows, error = await self.fetch(mode, player_id, year)
                if key not in self.cached and len(self.cached) >= 256:
                    self.cached.pop(next(iter(self.cached)))
                ttl = 60 if error else 300
                self.cached[key] = (time.monotonic() + ttl, rows, error)
        selected = [game for game in rows if game["id"] != exclude]
        if before:
            cutoff = before.isoformat()
            selected = [game for game in selected if game["date"] < cutoff]
        if not full:
            selected = selected[:3]
        return {"games": selected, "average": average_stats(selected), "error": error}

    async def fetch(self, mode, player_id, year):
        if mode == "espn":
            url, params, parse = ESPN_LOG.format(player_id), None, espn_games
        else:
            url = NBA_LOG
            params = {"LeagueID": "00", "Season": season_label(year), "SeasonType": "Regular Season", "PlayerID": player_id}
            parse = nba_games
        try:
            response = await self.client.get(url, params=params)
            if response.status_code == 404:
                return [], None
            if response.status_code in (403, 429):
                self.blocked_until[mode] = time.monotonic() + max(120, retry_after(response))
            response.raise_for_status()
            return parse(response.json(), year), None
        except (httpx.HTTPError, ValueError, TypeError, AttributeError, KeyError):
            return [], "Recent games temporarily unavailable"
