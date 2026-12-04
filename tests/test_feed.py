import asyncio
import copy
import time
import unittest
from datetime import UTC, date, datetime, timedelta
from tempfile import TemporaryDirectory

import httpx
from unittest.mock import patch

from app import create_app
from espn_feed import EspnTracker, box_payload as espn_box, scoreboard_payload as espn_scoreboard
from nba_feed import (
    BOX_SCORE, MAX_CONCURRENT, NBA_ZONE, SCOREBOARD, FeedError, Slot, Tracker,
    box_payload, duration, flag, game_clock, player_view, scoreboard_payload, slate_date,
)
from sample_feed import raw_sample, sample_snapshot
from stat_changes import ChangeArchive


def espn_sample():
    competition = {
        "id": "401910076", "date": "2026-12-03T00:00Z",
        "status": {"displayClock": "4:40", "period": 2,
                   "type": {"state": "in", "completed": False, "description": "In Progress"}},
        "competitors": [
            {"homeAway": side, "score": "44",
             "team": {"id": str(index), "location": side, "name": "Team", "abbreviation": side.upper()}}
            for side, index in (("away", 1), ("home", 2))
        ],
    }
    teams = []
    for team in competition["competitors"]:
        entries = [
            {"athlete": {"id": str(101 + i), "displayName": f"Player {i}", "position": {"abbreviation": "G"}},
             "active": 0 < i < 6, "starter": i < 5, "didNotPlay": i == 6,
             "stats": ["12", str(i), "4-5", "+2"] if i < 6 else []}
            for i in range(7)
        ]
        teams.append({"team": team["team"], "statistics": [{
            "keys": ["minutes", "points", "fieldGoalsMade-fieldGoalsAttempted", "plusMinus"],
            "athletes": entries,
        }]})
    return {"header": {"id": competition["id"], "competitions": [competition]}, "boxscore": {"players": teams}}


class ParserTests(unittest.TestCase):
    def test_slate_rolls_over_at_five_eastern_in_winter_and_summer(self):
        cases = [
            (datetime(2026, 12, 3, 5, tzinfo=UTC), date(2026, 12, 2)),
            (datetime(2026, 12, 3, 9, 59, 59, tzinfo=UTC), date(2026, 12, 2)),
            (datetime(2026, 12, 3, 10, tzinfo=UTC), date(2026, 12, 3)),
            (datetime(2026, 7, 3, 8, 59, 59, tzinfo=UTC), date(2026, 7, 2)),
            (datetime(2026, 7, 3, 9, tzinfo=UTC), date(2026, 7, 3)),
        ]
        for instant, expected in cases:
            with self.subTest(instant=instant):
                self.assertEqual(slate_date(instant), expected)

    def test_duration_handles_nba_and_missing_values(self):
        for value, expected in (("PT06M02.30S", 362), ("PT1H1M", 3660), ("PT0S", 0),
                                ("PT", None), ("06:02", None), (None, None)):
            with self.subTest(value=value):
                self.assertEqual(duration(value), expected)

    def test_jersey_numbers_preserve_zero_and_double_zero(self):
        for raw, expected in (("00", "00"), (0, "0"), ("17", "17"), (None, None), (False, None)):
            with self.subTest(raw=raw):
                self.assertEqual(player_view({"personId": 1, "jerseyNum": raw}, False)["jersey"], expected)
        sample = espn_sample()
        sample["boxscore"]["players"][0]["statistics"][0]["athletes"][0]["athlete"]["jersey"] = "00"
        player = espn_box(sample, "401910076")["awayTeam"]["players"][0]
        self.assertEqual(player_view(player, True)["jersey"], "00")

    def test_clock_preserves_subsecond_time(self):
        sample = espn_sample()
        sample["header"]["competitions"][0]["status"]["displayClock"] = "2.6"
        self.assertEqual(game_clock(espn_box(sample, "401910076")["gameClock"]), 2.6)
        self.assertEqual(game_clock("PT06M02.30S"), 362.3)
        self.assertEqual(game_clock("PT0.0S"), 0)
        self.assertIsNone(game_clock(None))

    def test_flags_preserve_unknown(self):
        self.assertEqual([flag(item) for item in ("1", "0", True, False, 1, 0, None, "", 42, 1.0)],
                         [True, False, True, False, True, False, None, None, None, None])

    def test_reject_malformed_scoreboard(self):
        for payload in ([], {}, {"scoreboard": {"games": [], "gameDate": "wrong"}}):
            with self.subTest(payload=payload), self.assertRaises(FeedError):
                scoreboard_payload(payload)

    def test_reject_mismatched_box_score(self):
        with self.assertRaises(FeedError):
            box_payload({"game": {"gameId": "0022400001", "gameStatus": 2}}, "0022400002")

    def test_stats_and_lineup_are_separate_from_starters(self):
        snapshot = sample_snapshot(0)
        team = snapshot["games"][0]["away"]
        starters = [p for p in team["players"] if p["starter"]]
        court = [p for p in team["players"] if p["onCourt"]]
        self.assertEqual(snapshot["mode"], "mock")
        self.assertEqual(len(starters), 5)
        self.assertEqual(len(court), 5)
        self.assertTrue(any(p["starter"] and p["onCourt"] is False for p in starters))
        self.assertTrue(any(not p["starter"] for p in court))
        self.assertEqual(court[0]["stats"]["min"], 26 * 60)

    def test_upcoming_has_no_score_and_final_has_no_lineup(self):
        games = sample_snapshot(0)["games"]
        self.assertIsNone(games[-1]["away"]["score"])
        self.assertEqual(games[-1]["away"]["players"], [])
        final = next(game for game in games if game["status"] == "final")
        self.assertTrue(all(p["onCourt"] is None for p in final["away"]["players"]))
        dnp = final["away"]["players"][-1]
        self.assertFalse(dnp["played"])
        self.assertIsNone(dnp["stats"]["pts"])

    def test_zero_placeholders_do_not_confirm_off_court(self):
        now = datetime.now(NBA_ZONE)
        board, boxes = raw_sample(0, now)
        day, games = scoreboard_payload(board)
        game_id = next(iter(games))
        box = boxes[game_id]["game"]
        for player in box["awayTeam"]["players"]:
            player["oncourt"] = "0"
        tracker = Tracker(client=None)
        tracker.scoreboard.save((day, games))
        tracker.boxes = {key: Slot() for key in games}
        tracker.boxes[game_id].save(box)
        away = tracker.snapshot()["games"][0]["away"]
        self.assertFalse(away["lineupAvailable"])
        self.assertTrue(all(p["onCourt"] is None for p in away["players"]))

    def test_espn_scoreboard_parses_et_date_and_competitors(self):
        sample = espn_sample()
        competition = sample["header"]["competitions"][0]
        day = datetime(2026, 12, 2).date()
        actual, games = espn_scoreboard({"events": [{"id": "401910076", "competitions": [competition]}]}, day)
        self.assertEqual(actual, day)
        self.assertEqual(games["401910076"]["awayTeam"]["score"], 44)
        self.assertEqual(games["401910076"]["gameTimeUTC"], "2026-12-03T00:00Z")

    def test_espn_joins_box_to_team_and_maps_keyed_stats(self):
        box = espn_box(espn_sample(), "401910076")
        player = box["homeTeam"]["players"][0]
        self.assertEqual(player["statistics"]["fieldGoalsAttempted"], 5)
        self.assertEqual(player["statistics"]["plusMinusPoints"], 2)
        self.assertEqual(player["position"], "G")
        self.assertIs(player["starter"], True)
        self.assertIs(player["oncourt"], False)
        self.assertIs(box["homeTeam"]["players"][5]["oncourt"], True)
        self.assertIs(box["homeTeam"]["players"][6]["played"], False)

    def test_espn_final_discards_active_flags(self):
        raw = espn_sample()
        raw["header"]["competitions"][0]["status"]["type"].update(state="post", completed=True)
        box = espn_box(raw, "401910076")
        self.assertEqual(box["gameStatus"], 3)
        self.assertTrue(all(player["oncourt"] is None for player in box["awayTeam"]["players"]))


class CacheTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.now = datetime.now(NBA_ZONE)
        self.board, self.boxes = raw_sample(0, self.now)
        self.board["scoreboard"]["gameDate"] = slate_date(self.now).isoformat()
        self.first = self.board["scoreboard"]["games"][0]
        self.game_id = self.first["gameId"]
        self.denied = set()
        self.calls = []
        self.in_flight = 0
        self.peak = 0
        self.age = 0
        self.throttle = False
        self.client = httpx.AsyncClient(transport=httpx.MockTransport(self.mock))
        self.tracker = Tracker(self.client)
        self.addAsyncCleanup(self.client.aclose)

    async def mock(self, request):
        path = request.url.path.split("/liveData/")[1]
        self.calls.append(path)
        self.in_flight += 1
        self.peak = max(self.peak, self.in_flight)
        await asyncio.sleep(0.005)
        self.in_flight -= 1
        if self.throttle:
            return httpx.Response(429, headers={"Retry-After": "89"})
        if path in self.denied:
            return httpx.Response(403)
        if path == SCOREBOARD:
            return httpx.Response(200, json=self.board)
        game_id = path.split("_")[-1].split(".")[0]
        return httpx.Response(200, json=self.boxes[game_id], headers={"Age": str(self.age)})

    async def refresh_first(self):
        await self.tracker.refresh_scoreboard()
        slot = self.tracker.boxes[self.game_id]
        await self.tracker.refresh_box(self.game_id, self.first, slot)
        return slot

    async def test_box_caching_and_scoreboard_caching(self):
        await self.refresh_first()
        await self.refresh_first()
        self.assertEqual(self.calls, [SCOREBOARD, BOX_SCORE.format(self.game_id)])

    async def test_scoreboard_failure_preserves_existing_slate(self):
        await self.refresh_first()
        successful = self.tracker.snapshot()["lastSuccess"]
        self.tracker.scoreboard.due = 0
        self.denied.add(SCOREBOARD)
        await self.tracker.refresh_scoreboard()
        result = self.tracker.snapshot()
        self.assertTrue(result["scoreboardStale"])
        self.assertEqual(result["lastSuccess"], successful)
        self.assertEqual(len(result["games"]), 9)
        self.assertIn("403", result["scoreboardError"])

    async def test_box_failure_keeps_stats_and_clears_lineup(self):
        slot = await self.refresh_first()
        score = self.tracker.snapshot()["games"][0]["away"]["players"][0]["stats"]["pts"]
        slot.due = 0
        self.denied.add(BOX_SCORE.format(self.game_id))
        await self.refresh_first()
        result = self.tracker.snapshot()["games"][0]
        self.assertTrue(result["boxStale"])
        self.assertFalse(result["away"]["lineupAvailable"])
        self.assertEqual(result["away"]["players"][0]["stats"]["pts"], score)
        self.assertGreater(slot.due - time.monotonic(), 100)

    async def test_box_age_can_mark_successful_response_stale(self):
        self.age = 41
        await self.refresh_first()
        result = self.tracker.snapshot()["games"][0]
        self.assertTrue(result["boxStale"])
        self.assertIsNone(result["boxError"])
        self.assertIsNone(result["away"]["players"][0]["onCourt"])

    async def test_outdated_slate_is_not_presented_as_today(self):
        self.board["scoreboard"]["gameDate"] = (slate_date(self.now) - timedelta(days=1)).isoformat()
        await self.tracker.refresh_scoreboard()
        view = self.tracker.snapshot()
        self.assertEqual(view["games"], [])
        self.assertIn("is dated", view["scoreboardError"])

    async def test_espn_keeps_previous_night_and_changes_until_rollover(self):
        queries = []
        competition = espn_sample()["header"]["competitions"][0]
        game_id = competition["id"]
        saved_change, = sample_snapshot(1)["changes"]

        def mock(request):
            requested = request.url.params["dates"]
            queries.append(requested)
            events = [{"id": game_id, "competitions": [competition]}] if requested == "20261202" else []
            return httpx.Response(200, json={"events": events})

        async with httpx.AsyncClient(transport=httpx.MockTransport(mock)) as client:
            tracker = EspnTracker(client, mode="espn")
            with patch("nba_feed.datetime", wraps=datetime) as clock:
                clock.now.side_effect = lambda zone: instant.astimezone(zone)
                instant = datetime(2026, 12, 2, 23, 59, 59, tzinfo=NBA_ZONE)
                await tracker.refresh_scoreboard()
                tracker.changes.entries.append(saved_change)
                cached_box = tracker.boxes[game_id]

                instant = datetime(2026, 12, 3, 4, 59, 59, tzinfo=NBA_ZONE)
                tracker.scoreboard.due = 0
                await tracker.refresh_scoreboard()
                self.assertEqual(tracker.snapshot()["date"], "2026-12-02")
                self.assertEqual(tracker.snapshot()["changes"], [saved_change])
                self.assertIs(tracker.boxes[game_id], cached_box)
                self.assertLessEqual(tracker.scoreboard.due - time.monotonic(), 1)

                instant = datetime(2026, 12, 3, 5, tzinfo=NBA_ZONE)
                tracker.scoreboard.due = 0
                await tracker.refresh_scoreboard()
                self.assertEqual(tracker.snapshot()["date"], "2026-12-03")
                self.assertEqual(tracker.snapshot()["games"], [])
                self.assertEqual(tracker.snapshot()["changes"], [])
        self.assertEqual(queries, ["20261202", "20261202", "20261203"])

    async def test_nba_early_next_day_response_keeps_previous_night(self):
        with patch("nba_feed.datetime", wraps=datetime) as clock:
            instant = datetime(2026, 12, 3, 1, tzinfo=NBA_ZONE)
            clock.now.side_effect = lambda zone: instant.astimezone(zone)
            self.board["scoreboard"]["gameDate"] = "2026-12-02"
            await self.tracker.refresh_scoreboard()
            self.board["scoreboard"]["gameDate"] = "2026-12-03"
            self.tracker.scoreboard.due = 0
            await self.tracker.refresh_scoreboard()
            view = self.tracker.snapshot()
            self.assertEqual(view["date"], "2026-12-02")
            self.assertEqual(len(view["games"]), 9)

    async def test_far_future_game_skips_box_request(self):
        await self.tracker.refresh_scoreboard()
        upcoming = next(game for game in self.board["scoreboard"]["games"] if game["gameStatus"] == 1)
        game_id = upcoming["gameId"]
        await self.tracker.refresh_box(game_id, upcoming, self.tracker.boxes[game_id])
        self.assertEqual(self.calls, [SCOREBOARD])

    async def test_final_stops_box_requests(self):
        await self.tracker.refresh_scoreboard()
        final = next(game for game in self.board["scoreboard"]["games"] if game["gameStatus"] == 3)
        game_id = final["gameId"]
        slot = self.tracker.boxes[game_id]
        await self.tracker.refresh_box(game_id, final, slot)
        slot.due = 0
        await self.tracker.refresh_box(game_id, final, slot)
        self.assertEqual(self.calls.count(BOX_SCORE.format(game_id)), 1)

    async def test_live_to_final_keeps_live_box_until_final_arrives(self):
        slot = await self.refresh_first()
        self.first["gameStatus"] = 3
        self.tracker.scoreboard.due = 0
        slot.due = 0
        await self.refresh_first()
        self.assertIn("behind", slot.error)
        self.assertEqual(slot.payload["gameStatus"], 2)
        self.assertEqual(self.tracker.snapshot()["games"][0]["status"], "final")
        self.assertFalse(self.tracker.snapshot()["games"][0]["away"]["lineupAvailable"])
        self.boxes[self.game_id] = copy.deepcopy(self.boxes[self.game_id])
        self.boxes[self.game_id]["game"]["gameStatus"] = 3
        slot.due = 0
        await self.refresh_first()
        self.assertEqual(slot.payload["gameStatus"], 3)
        self.assertIsNone(slot.error)

    async def test_simultaneous_fetch_is_bounded(self):
        await self.tracker.refresh_scoreboard()
        games = [g for g in self.board["scoreboard"]["games"] if g["gameStatus"] >= 2]
        await asyncio.gather(*(self.tracker.refresh_box(game["gameId"], game, self.tracker.boxes[game["gameId"]])
                               for game in games))
        self.assertEqual(self.peak, MAX_CONCURRENT)

    async def test_429_pauses_other_requests_with_retry_after(self):
        self.throttle = True
        await self.tracker.refresh_scoreboard()
        self.assertGreater(self.tracker.blocked_until - time.monotonic(), 85)
        await self.tracker.refresh_box(self.game_id, self.first, Slot())
        self.assertEqual(self.calls, [SCOREBOARD])

    async def test_source_denial_does_not_synthesize_live_data(self):
        self.denied.add(SCOREBOARD)
        await self.tracker.refresh_scoreboard()
        self.assertEqual(self.tracker.snapshot()["games"], [])
        self.assertIn("403", self.tracker.snapshot()["scoreboardError"])


class ApiTests(unittest.IsolatedAsyncioTestCase):
    async def test_history_fetches_final_boxes_and_keeps_saved_changes_if_espn_fails(self):
        app = create_app("nba")
        day = slate_date() - timedelta(days=1)
        unavailable_day = day - timedelta(days=1)
        sample = espn_sample()
        game = sample["header"]["competitions"][0]
        game["status"]["type"].update(state="post", completed=True)
        game_id = game["id"]
        calls = []

        def mock(request):
            calls.append(str(request.url))
            if request.url.path.endswith("/scoreboard"):
                if request.url.params["dates"] == day.strftime("%Y%m%d"):
                    return httpx.Response(200, json={"events": [{"id": game_id, "competitions": [game]}]})
                return httpx.Response(503)
            self.assertEqual(request.url.params["event"], game_id)
            return httpx.Response(200, json=sample)

        correction, = sample_snapshot(1)["changes"]
        with TemporaryDirectory() as folder, patch("app.collect"):
            async with app.router.lifespan_context(app), httpx.AsyncClient(transport=httpx.MockTransport(mock)) as feed:
                app.state.archive = ChangeArchive(folder)
                app.state.archive.append(day, [correction])
                app.state.archive.append(unavailable_day, [correction])
                app.state.espn_history_feed.client = feed
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                    response = await client.get("/api/history", params={"date": day.isoformat()})
                    self.assertEqual(response.status_code, 200)
                    saved = response.json()
                    final, = saved["games"]
                    self.assertEqual((saved["date"], final["status"]), (day.isoformat(), "final"))
                    self.assertEqual(len(final["away"]["players"]), 7)
                    self.assertEqual(final["away"]["players"][0]["starter"], True)
                    self.assertEqual(saved["changes"], [correction])
                    self.assertEqual(app.state.tracker.changes.day, slate_date())

                    another = {**correction, "id": correction["id"] + 1}
                    app.state.archive.append(day, [another])
                    cached = await client.get("/api/history", params={"date": day.isoformat()})
                    self.assertEqual(len(calls), 2)
                    self.assertEqual(cached.json()["changes"], [another, correction])

                    unavailable = await client.get("/api/history", params={"date": unavailable_day.isoformat()})
                    self.assertIn("503", unavailable.json()["scoreboardError"])
                    self.assertEqual(unavailable.json()["changes"], [correction])
                    rejected = await client.get("/api/history", params={"date": (datetime.now(NBA_ZONE).date() + timedelta(days=1)).isoformat()})
                    self.assertEqual(rejected.status_code, 422)

    async def test_history_shows_calendar_days_upcoming_games_before_rollover(self):
        app = create_app("nba")
        sample = espn_sample()
        game = sample["header"]["competitions"][0]
        game["status"]["type"].update(state="pre", completed=False)
        game["date"] = "2026-12-04T00:30Z"

        def mock(request):
            self.assertTrue(request.url.path.endswith("/scoreboard"))
            self.assertEqual(request.url.params["dates"], "20261203")
            return httpx.Response(200, json={"events": [{"id": game["id"], "competitions": [game]}]})

        instant = datetime(2026, 12, 3, 1, tzinfo=NBA_ZONE)
        with patch("app.collect"), patch("app.datetime", wraps=datetime) as app_clock, patch(
            "nba_feed.datetime", wraps=datetime
        ) as feed_clock:
            app_clock.now.side_effect = feed_clock.now.side_effect = lambda zone: instant.astimezone(zone)
            async with app.router.lifespan_context(app), httpx.AsyncClient(transport=httpx.MockTransport(mock)) as feed:
                app.state.espn_history_feed.client = feed
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                    current = (await client.get("/api/snapshot")).json()
                    self.assertEqual(current["calendarDate"], "2026-12-03")
                    self.assertEqual(app.state.tracker.changes.day, date(2026, 12, 2))
                    response = await client.get("/api/history", params={"date": "2026-12-03"})
                    self.assertEqual(response.status_code, 200)
                    upcoming, = response.json()["games"]
                    self.assertEqual(upcoming["status"], "upcoming")

    async def test_static_dashboard_health_and_labeled_preview(self):
        app = create_app("nba")
        with patch("app.collect"):
            async with app.router.lifespan_context(app):
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                    index = await client.get("/")
                    health = await client.get("/api/health")
                    preview = await client.get("/api/snapshot?demo=1")
        self.assertIn("NBA Live Tracker", index.text)
        self.assertEqual(health.headers["X-Local-App"], "nba-live-tracker")
        self.assertEqual(preview.headers["Cache-Control"], "no-store")
        self.assertEqual(preview.json()["mode"], "mock")
        self.assertEqual(len(preview.json()["games"]), 9)


if __name__ == "__main__":
    unittest.main()
