import asyncio
import json
import time
import unittest
from contextlib import suppress
from datetime import date, datetime
from types import SimpleNamespace

import httpx

from app import change_events
from espn_feed import EspnTracker
from nba_feed import NBA_ZONE, Slot, Tracker, scoreboard_payload
from recent_games import RecentGames, espn_games
from sample_feed import raw_sample
from stat_changes import StatChanges


def log_payload():
    def appearance(game_id, points):
        return {"eventId": game_id, "stats": ["28", str(points), "4-9"]}

    def game(day, result):
        return {"gameDate": f"2026-12-{day:02d}T01:00:00Z", "gameResult": result,
                "atVs": "@", "opponent": {"abbreviation": "CHI"}}

    return {
        "names": ["minutes", "points", "fieldGoalsMade-fieldGoalsAttempted"],
        "events": {"10": game(2, "L"), "11": game(1, "W"), "12": game(3, "W"),
                   "13": game(4, None), "14": game(5, "W"), "15": game(6, "W")},
        "seasonTypes": [
            {"displayName": "2026-27 Regular Season", "categories": [{"events": [
                appearance("11", 9), appearance("12", 14), appearance("10", 7),
                appearance("13", 20), appearance("14", 16),
            ]}]},
            {"displayName": "2026-27 Preseason", "categories": [{"events": [appearance("15", 30)]}]},
        ],
    }


class RecentGameTests(unittest.IsolatedAsyncioTestCase):
    async def test_completed_appearances_and_exclusion(self):
        calls = []

        def respond(request):
            calls.append(request.url.path)
            return httpx.Response(200, json=log_payload())

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            logs = RecentGames(client)
            result = await logs.find("espn", "3914044", "14", date(2026, 12, 2))
            other = await logs.find("espn", "3914044", "12", date(2026, 12, 2))
        self.assertEqual(len(calls), 1)
        self.assertEqual([game["id"] for game in result["games"]], ["12", "10", "11"])
        self.assertEqual([game["id"] for game in other["games"]], ["14", "10", "11"])
        self.assertEqual(result["games"][1]["date"], "2026-12-01")
        self.assertEqual(result["average"]["pts"], 10)
        self.assertEqual(result["average"]["fg"], [4, 9])
        self.assertIsNone(result["average"]["pm"])

    async def test_previous_season_does_not_fill_current_game_log(self):
        self.assertEqual(espn_games(log_payload(), 2026), [])


class ChangeDeliveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_push_delivers_new_changes_without_waiting_for_polling(self):
        ledger = StatChanges()
        app = SimpleNamespace(state=SimpleNamespace(tracker=SimpleNamespace(changes=ledger)))
        stream = change_events(app)
        try:
            initial = json.loads((await anext(stream))[6:])
            self.assertEqual(initial["changes"], [])
            next_message = asyncio.create_task(anext(stream))
            await asyncio.sleep(0)
            ledger.entries.append({"id": 1})
            ledger.publish()
            event = json.loads((await asyncio.wait_for(next_message, .3))[6:])
            self.assertEqual(event["changeRevision"], 1)
            self.assertEqual(event["changes"], [{"id": 1}])
        finally:
            await stream.aclose()

    async def test_provider_cache_header_bounds_shorter_box_interval(self):
        now = datetime.now(NBA_ZONE)
        scoreboard, boxes = raw_sample(0, now)
        game = scoreboard["scoreboard"]["games"][0]
        game_id = game["gameId"]

        def respond(_request):
            return httpx.Response(200, json=boxes[game_id], headers={"Cache-Control": "public, max-age=14", "Age": "2"})

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            tracker = EspnTracker(client, mode="espn")
            tracker.read_box = lambda _: tracker.fetch(
                "https://example.invalid/box", lambda raw: raw["game"], respect_cache=True)
            slot = Slot()
            await tracker.refresh_box(game_id, game, slot)
        self.assertEqual(tracker.live_box_interval, 8)
        self.assertEqual(tracker.min_live_box_interval, 5)
        self.assertGreater(slot.due - time.monotonic(), 11)

    async def test_slow_scoreboard_does_not_hold_up_live_boxes(self):
        now = datetime.now(NBA_ZONE)
        raw_board, boxes = raw_sample(0, now)
        day, games = scoreboard_payload(raw_board)
        tracker = Tracker(client=None)
        tracker.scoreboard.save((day, games))
        tracker.boxes = {game_id: Slot() for game_id in games}
        scoreboard_started, box_received = asyncio.Event(), asyncio.Event()

        async def slow_scoreboard():
            scoreboard_started.set()
            await asyncio.Event().wait()

        async def fast_box(game_id):
            box_received.set()
            return boxes[game_id]["game"], 0

        tracker.read_scoreboard = slow_scoreboard
        tracker.read_box = fast_box
        running = asyncio.create_task(tracker.run())
        try:
            await asyncio.wait_for(scoreboard_started.wait(), .5)
            await asyncio.wait_for(box_received.wait(), .5)
        finally:
            running.cancel()
            with suppress(asyncio.CancelledError):
                await running
