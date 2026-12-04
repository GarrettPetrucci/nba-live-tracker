import asyncio
import unittest
from datetime import date

import httpx

from season_averages import SeasonAverages, espn_averages, nba_averages, season_year


def espn_payload():
    return {"categories": [{
        "name": "averages",
        "names": ["avgPoints", "avgRebounds", "avgSteals", "avgFieldGoalsMade-avgFieldGoalsAttempted",
                  "gamesPlayed", "avgMinutes"],
        "statistics": [
            {"teamId": "2", "season": {"year": 2026}, "stats": ["30.5", "6.5", "1.1", "10.0-21.5", "70", "35.0"]},
            {"teamId": "2", "season": {"year": 2027}, "stats": ["26.4", "6.9", "1.0", "8.5-20.0", "19", "34.5"]},
        ],
    }]}


class SeasonNormalizationTests(unittest.TestCase):
    def test_league_season_rollover(self):
        self.assertEqual(season_year(date(2026, 9, 30)), 2026)
        self.assertEqual(season_year(date(2026, 10, 1)), 2027)

    def test_espn_current_per_game_row_uses_named_fields(self):
        average = espn_averages(espn_payload(), 2027)
        self.assertEqual(average["season"], "2026-27")
        self.assertEqual(average["games"], 19)
        self.assertEqual(average["stats"]["pts"], 26.4)
        self.assertEqual(average["stats"]["min"], 34.5)
        self.assertEqual(average["stats"]["fg"], [8.5, 20.0])
        self.assertIsNone(average["stats"]["pm"])

    def test_traded_player_uses_the_reported_espn_total(self):
        raw = espn_payload()
        rows = raw["categories"][0]["statistics"]
        rows.append({"teamId": "3", "season": {"year": 2027}, "stats": ["22.0", "6.0", "0.8", "6.0-15.0", "11", "30.0"]})
        self.assertIsNone(espn_averages(raw, 2027))
        rows.append({"teamSlug": "2026-27 Totals", "season": {"year": 2027},
                     "stats": ["24.8", "6.6", "0.9", "7.6-18.2", "30", "32.9"]})
        average = espn_averages(raw, 2027)
        self.assertEqual((average["games"], average["stats"]["pts"]), (30, 24.8))

    def test_missing_current_season_stays_empty(self):
        self.assertIsNone(espn_averages(espn_payload(), 2028))

    def test_nba_current_regular_season_uses_combined_row(self):
        raw = {"resultSets": [{
            "name": "SeasonTotalsRegularSeason",
            "headers": ["SEASON_ID", "TEAM_ID", "TEAM_ABBREVIATION", "GP", "PTS", "FG3M", "FG3A"],
            "rowSet": [["2025-26", 2, "BOS", 72, 22.5, 2.2, 7.6],
                       ["2026-27", 2, "BOS", 15, 19.5, 2.5, 7.5],
                       ["2026-27", 8, "DET", 5, 15.5, 1.5, 5.5],
                       ["2026-27", 0, "TOT", 20, 18.5, 2.3, 7.0]],
        }]}
        average = nba_averages(raw, 2027)
        self.assertEqual((average["games"], average["stats"]["pts"]), (20, 18.5))
        self.assertEqual(average["stats"]["three"], [2.3, 7.0])


class SeasonLookupTests(unittest.IsolatedAsyncioTestCase):
    async def test_concurrent_searches_share_a_cached_result(self):
        calls = []

        async def stats(request):
            calls.append(request.url.path)
            await asyncio.sleep(0)
            return httpx.Response(200, json=espn_payload())

        async with httpx.AsyncClient(transport=httpx.MockTransport(stats)) as client:
            service = SeasonAverages(client)
            day = date(2026, 12, 2)
            results = await asyncio.gather(*(service.lookup("espn", "4065648", day) for _ in range(4)))
        self.assertEqual(len(calls), 1)
        self.assertTrue(all(entry["average"]["games"] == 19 for entry in results))

    async def test_throttled_averages_leave_other_searches_safe(self):
        calls = []

        def restricted(request):
            calls.append(request.url.path)
            return httpx.Response(429, headers={"Retry-After": "120"})

        async with httpx.AsyncClient(transport=httpx.MockTransport(restricted)) as client:
            service = SeasonAverages(client)
            day = date(2026, 12, 2)
            first = await service.lookup("espn", "4065648", day)
            second = await service.lookup("espn", "3945274", day)
        self.assertIsNone(first["average"])
        self.assertEqual(first, second)
        self.assertEqual(len(calls), 1)
