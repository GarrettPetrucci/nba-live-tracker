"""Per-game regular-season stats, loaded only for an individually searched player."""

import asyncio
import re
import time
from datetime import date, datetime

import httpx

from nba_feed import NBA_ZONE, number, retry_after

ESPN_STATS = "https://site.api.espn.com/apis/common/v3/sports/basketball/nba/athletes/{}/stats"
NBA_STATS = "https://stats.nba.com/stats/playercareerstats"
ESPN_FIELDS = {
    "min": "avgMinutes", "pts": "avgPoints", "reb": "avgRebounds",
    "ast": "avgAssists", "pf": "avgFouls", "stl": "avgSteals",
    "blk": "avgBlocks", "tov": "avgTurnovers", "oreb": "avgOffensiveRebounds",
    "dreb": "avgDefensiveRebounds", "pm": "avgPlusMinus",
}
ESPN_SHOTS = {
    "fg": "avgFieldGoalsMade-avgFieldGoalsAttempted",
    "three": "avgThreePointFieldGoalsMade-avgThreePointFieldGoalsAttempted",
    "ft": "avgFreeThrowsMade-avgFreeThrowsAttempted",
}
NBA_FIELDS = {
    "min": "MIN", "pts": "PTS", "reb": "REB", "ast": "AST", "pf": "PF",
    "stl": "STL", "blk": "BLK", "tov": "TOV", "oreb": "OREB", "dreb": "DREB",
    "pm": "PLUS_MINUS",
}
NBA_SHOTS = {"fg": ("FGM", "FGA"), "three": ("FG3M", "FG3A"), "ft": ("FTM", "FTA")}


def season_year(day: date):
    return day.year + (day.month >= 10)


def season_label(year):
    return f"{year - 1}-{year % 100:02d}"


def decimal(value):
    observed = number(value)
    if observed is not None:
        return observed
    if isinstance(value, str) and re.fullmatch(r"[+-]?\d{1,4}(?:\.\d{1,4})?", value.strip()):
        return float(value)
    return None


def pair(made, attempted):
    made, attempted = decimal(made), decimal(attempted)
    return [made, attempted] if made is not None and attempted is not None else None


def shot_pair(value):
    if not isinstance(value, str):
        return None
    parts = value.split("-")
    return pair(*parts) if len(parts) == 2 else None


def result(year, games, stats, source):
    games = decimal(games)
    if games is None or games <= 0 or not float(games).is_integer():
        return None
    if not any(value is not None for value in stats.values()):
        return None
    return {"season": season_label(year), "games": int(games), "stats": stats, "source": source}


def espn_averages(payload, year):
    category = next((entry for entry in payload["categories"] if entry.get("name") == "averages"), None)
    if not category:
        return None
    rows = [row for row in category["statistics"] if row.get("season", {}).get("year") == year]
    if not rows:
        return None
    # ESPN labels a traded player's combined row "<season> Totals" and omits teamId.
    totals = next((row for row in rows if not row.get("teamId")
                   and str(row.get("teamSlug", "")).endswith(" Totals")), None)
    row = totals or (rows[0] if len(rows) == 1 else None)
    if row is None:
        return None
    raw = dict(zip(category["names"], row["stats"]))
    stats = {key: decimal(raw.get(field)) for key, field in ESPN_FIELDS.items()}
    stats.update({key: shot_pair(raw.get(field)) for key, field in ESPN_SHOTS.items()})
    return result(year, raw.get("gamesPlayed"), stats, "ESPN")


def nba_averages(payload, year):
    category = next((entry for entry in payload["resultSets"]
                     if entry.get("name") == "SeasonTotalsRegularSeason"), None)
    if not category:
        return None
    rows = [dict(zip(category["headers"], row)) for row in category["rowSet"]]
    rows = [row for row in rows if row.get("SEASON_ID") == season_label(year)]
    totals = next((row for row in rows if row.get("TEAM_ID") == 0 or row.get("TEAM_ABBREVIATION") == "TOT"), None)
    row = totals or (rows[0] if len(rows) == 1 else None)
    if row is None:
        return None
    stats = {key: decimal(row.get(field)) for key, field in NBA_FIELDS.items()}
    stats.update({key: pair(row.get(made), row.get(attempts)) for key, (made, attempts) in NBA_SHOTS.items()})
    return result(year, row.get("GP"), stats, "NBA Stats")


class SeasonAverages:
    def __init__(self, client: httpx.AsyncClient):
        self.client = client
        self.lock = asyncio.Lock()
        self.cached = {}
        self.blocked_until = {}

    async def lookup(self, mode, player_id, day=None):
        year = season_year(day or datetime.now(NBA_ZONE).date())
        key = (mode, year, player_id)
        async with self.lock:
            now = time.monotonic()
            cached = self.cached.get(key)
            if cached and now < cached[0]:
                return cached[1]
            if now < self.blocked_until.get(mode, 0):
                return {"average": None, "error": "Season averages temporarily unavailable"}

            value, ttl = await self.fetch(mode, player_id, year)
            if key not in self.cached and len(self.cached) >= 256:
                self.cached.pop(next(iter(self.cached)))
            self.cached[key] = (time.monotonic() + ttl, value)
            return value

    async def fetch(self, mode, player_id, year):
        if mode == "espn":
            url, params, parse = ESPN_STATS.format(player_id), None, espn_averages
        else:
            url = NBA_STATS
            params = {"LeagueID": "00", "PerMode": "PerGame", "PlayerID": player_id}
            parse = nba_averages
        try:
            response = await self.client.get(url, params=params)
            if response.status_code == 404:
                return {"average": None}, 300
            if response.status_code in (403, 429):
                wait = max(120, retry_after(response))
                self.blocked_until[mode] = time.monotonic() + wait
            response.raise_for_status()
            average = parse(response.json(), year)
            return {"average": average}, 1800 if average else 300
        except (httpx.HTTPError, ValueError, TypeError, AttributeError, KeyError):
            return {"average": None, "error": "Season averages temporarily unavailable"}, 60
