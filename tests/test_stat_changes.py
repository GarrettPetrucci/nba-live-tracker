import unittest
from copy import deepcopy
from tempfile import TemporaryDirectory
from datetime import UTC, date, datetime, timedelta

from espn_feed import attach_injured_players
from nba_feed import player_view
from sample_feed import raw_sample, sample_snapshot
from stat_changes import ChangeArchive, StatChanges, espn_play_credits, revised_credits, team_moves


def player(pid, **stats):
    return {"id": pid, "name": f"Player {pid}", "stats": stats}


def assist(recipient=None, clock="7:45"):
    participants = [{"athlete": {"id": "30"}}]
    description = "Player 30 makes layup"
    if recipient is not None:
        participants.append({"athlete": {"id": recipient}})
        description += f" (Player {recipient} assists)"
    return {
        "id": "scoring-play-91",
        "sequenceNumber": "91",
        "wallclock": "2026-12-03T01:58:35Z",
        "period": {"number": 3},
        "clock": {"displayValue": clock},
        "team": {"id": "2"},
        "type": {"text": "Layup Shot"},
        "participants": participants,
        "scoringPlay": True,
        "scoreValue": 2,
        "text": description,
    }


class CorrectionTests(unittest.TestCase):
    def test_balanced_box_changes_are_possible_transfers(self):
        older = [player("1", ast=4, stl=2), player("2", ast=1, stl=0)]
        newer = [player("1", ast=3, stl=1), player("2", ast=2, stl=1)]
        entry, = team_moves(older, newer, {})
        self.assertEqual((entry["from"]["id"], entry["to"]["id"]), ("1", "2"))
        self.assertEqual([line["label"] for line in entry["stats"]], ["AST", "STL"])
        self.assertFalse(any(line["playRevised"] for line in entry["stats"]))
        self.assertEqual(entry["stats"][0]["fromValues"], [4, 3])
        self.assertEqual(entry["stats"][0]["toValues"], [1, 2])

    def test_normal_gains_and_ambiguous_revisions_do_not_generate_log(self):
        prior = [player("1", reb=4), player("2", reb=1), player("3", reb=1)]
        for actual in ([player("1", reb=4), player("2", reb=2), player("3", reb=1)],
                       [player("1", reb=2), player("2", reb=2), player("3", reb=2)],
                       [player("1", reb=3), player("2", reb=3), player("3", reb=1)],
                       [player("1", reb=3), player("2", reb=None), player("3", reb=1)]):
            with self.subTest(actual=actual):
                self.assertEqual(list(team_moves(prior, actual, {})), [])

    def test_revised_assist_is_supported_even_with_other_positive_stats(self):
        previous = espn_play_credits([assist("1")])
        current = espn_play_credits([assist("2")])
        revised = revised_credits(previous, current)
        earlier = [player("1", ast=4), player("2", ast=1), player("3", ast=1)]
        later = [player("1", ast=3), player("2", ast=3), player("3", ast=2)]
        entry, = team_moves(earlier, later, revised)
        self.assertEqual(entry["stats"][0]["amount"], 1)
        self.assertTrue(entry["stats"][0]["playRevised"])
        self.assertEqual(entry["stats"][0]["toValues"], [1, 3])
        self.assertEqual(entry["stats"][0]["plays"], [{
            "id": "scoring-play-91", "number": "91", "period": 3, "clock": "7:45",
            "type": "Layup Shot", "recordedAt": "2026-12-03T01:58:35Z",
            "description": "Player 30 makes layup (Player 2 assists)",
        }])

    def test_new_and_unrelated_plays_do_not_corroborate_transfer(self):
        older = espn_play_credits([assist("1")])
        self.assertEqual(revised_credits(older, espn_play_credits([assist("2", "7:35")])), {})
        self.assertEqual(revised_credits({}, older), {})
        self.assertEqual(espn_play_credits([None, {"id": 1, "participants": None}]), {})

    def test_same_play_can_add_a_late_player_credit(self):
        uncredited = assist()
        credited = assist("2")
        cases = [
            ("AST", uncredited, credited),
            ("STL",
             {**uncredited, "type": {"text": "Lost Ball Turnover"}, "scoringPlay": False,
              "text": "Player 30 lost ball turnover"},
             {**credited, "type": {"text": "Lost Ball Turnover"}, "scoringPlay": False,
              "text": "Player 30 lost ball turnover (Player 2 steals)"}),
            ("BLK",
             {**uncredited, "scoringPlay": False, "shootingPlay": True, "text": "Player 30 misses layup"},
             {**credited, "scoringPlay": False, "shootingPlay": True, "text": "Player 2 blocks Player 30's layup"}),
            ("REB",
             {**uncredited, "type": {"text": "Defensive Rebound"}, "scoringPlay": False,
              "participants": None, "text": "Celtics defensive team rebound"},
             {**credited, "type": {"text": "Defensive Rebound"}, "scoringPlay": False,
              "participants": [{"athlete": {"id": "2"}}], "text": "Player 2 defensive rebound"}),
        ]
        for label, before, after in cases:
            with self.subTest(label=label):
                previous = espn_play_credits([before])
                current = espn_play_credits([after])
                changes = revised_credits(previous, current)
                self.assertEqual(changes[(label, None, "2")]["amount"], 1)
                self.assertEqual(changes[(label, None, "2")]["plays"][0]["recordedAt"], before["wallclock"])
                self.assertEqual(revised_credits({}, current), {})
                self.assertEqual(revised_credits(current, previous), {})

    def test_demo_has_a_labeled_transfer_example(self):
        initial, later = sample_snapshot(0), sample_snapshot(1)
        self.assertEqual(initial["changes"], [])
        entry, = later["changes"]
        self.assertEqual(later["mode"], "mock")
        self.assertEqual((entry["stats"][0]["label"], entry["stats"][0]["amount"]), ("AST", 1))


class InjuryTests(unittest.TestCase):
    def test_coach_decision_does_not_show_as_out_but_injury_does(self):
        raw = {"personId": 1, "name": "Test Player", "played": "0", "oncourt": "0"}
        self.assertFalse(player_view({**raw, "notPlayingReason": "COACH_DECISION"}, True)["out"])
        injured = player_view({**raw, "notPlayingReason": "INJURY_ILLNESS"}, True)
        self.assertTrue(injured["out"])
        self.assertFalse(injured["onCourt"])

    def test_reported_out_player_missing_from_espn_box_is_searchable(self):
        game = {"gameStatus": 2, "gameTimeUTC": "2026-12-03T00:00Z",
                "homeTeam": {"teamId": 8, "players": []}, "awayTeam": {"teamId": 29, "players": []}}
        payload = {"injuries": [{"team": {"id": "8"}, "injuries": [
            {"status": "Out", "athlete": {"id": "5", "displayName": "Out Player"},
             "details": {"type": "Ankle", "detail": "Sprain"}},
            {"status": "Questionable", "athlete": {"id": "6", "displayName": "Questionable Player"}},
        ]}]}
        attach_injured_players(game, payload)
        listed, = game["homeTeam"]["players"]
        normalized = player_view(listed, True)
        self.assertTrue(normalized["out"])
        self.assertEqual(normalized["outReason"], "Ankle Sprain")
        self.assertIsNone(normalized["stats"]["pts"])

    def test_older_injury_report_does_not_override_a_playing_player(self):
        existing = {"personId": "5", "played": True, "oncourt": True, "name": "Active Player"}
        game = {"gameStatus": 2, "gameTimeUTC": "2026-12-03T00:00Z",
                "homeTeam": {"teamId": 8, "players": [existing]}, "awayTeam": {"teamId": 29, "players": []}}
        payload = {"injuries": [{"team": {"id": "8"}, "injuries": [
            {"status": "Out", "date": datetime(2026, 12, 2, 18, tzinfo=UTC).isoformat(),
             "athlete": {"id": "5", "displayName": "Active Player"}},
        ]}]}
        attach_injured_players(game, payload)
        self.assertTrue(player_view(existing, True)["onCourt"])
        self.assertFalse(player_view(existing, True)["out"])


class NightlyHistoryTests(unittest.TestCase):
    def test_late_assist_reconciles_without_a_donor_after_restart(self):
        observed = datetime(2026, 12, 3, 2, 0, tzinfo=UTC)
        day = date(2026, 12, 2)
        _, boxes = raw_sample(0, observed)
        earlier = next(iter(boxes.values()))["game"]
        recipient = earlier["awayTeam"]["players"][1]
        earlier["_credits"] = espn_play_credits([assist()])
        play_only = deepcopy(earlier)
        play_only["_credits"] = espn_play_credits([assist(str(recipient["personId"]))])
        with_totals = deepcopy(play_only)
        with_totals["awayTeam"]["players"][1]["statistics"]["assists"] += 1
        with_totals["awayTeam"]["players"][0]["statistics"]["assists"] -= 1

        with TemporaryDirectory() as folder:
            archive = ChangeArchive(folder)
            initial = StatChanges(archive)
            initial.begin(day)
            initial.record(earlier, play_only, player_view, observed)
            entry, = initial.snapshot()["changes"]
            self.assertIsNone(entry["from"])
            self.assertEqual(entry["to"]["id"], str(recipient["personId"]))
            stat, = entry["stats"]
            self.assertTrue(stat["boxPending"])
            self.assertEqual(stat["toBase"], 6)

            restarted = StatChanges(archive)
            restarted.begin(day)
            restarted.record(play_only, with_totals, player_view, observed + timedelta(seconds=7))
            settled, = restarted.snapshot()["changes"]
            self.assertFalse(settled["stats"][0]["boxPending"])
            self.assertEqual(settled["stats"][0]["toValues"], [6, 7])
            self.assertEqual(archive.load(day), [settled])

    def test_revised_play_appears_immediately_and_reconciles_after_restart(self):
        observed = datetime(2026, 12, 3, 2, 0, tzinfo=UTC)
        slate_day = date(2026, 12, 2)
        _, boxes = raw_sample(0, observed)
        earlier = next(iter(boxes.values()))["game"]
        donor, recipient = earlier["awayTeam"]["players"][:2]
        earlier["_credits"] = espn_play_credits([assist(str(donor["personId"]))])
        play_only = deepcopy(earlier)
        play_only["_credits"] = espn_play_credits([assist(str(recipient["personId"]))])
        later = deepcopy(play_only)
        later["awayTeam"]["players"][0]["statistics"]["assists"] -= 1
        later["awayTeam"]["players"][1]["statistics"]["assists"] += 1

        with TemporaryDirectory() as folder:
            archive = ChangeArchive(folder)
            running = StatChanges(archive)
            running.begin(slate_day)
            running.record(earlier, play_only, player_view, observed)
            pending, = running.snapshot()["changes"]
            self.assertTrue(pending["stats"][0]["playRevised"])
            self.assertTrue(pending["stats"][0]["boxPending"])
            self.assertIsNone(pending["stats"][0]["fromValues"])
            self.assertEqual(pending["stats"][0]["fromBase"], 7)
            self.assertEqual(pending["stats"][0]["plays"][0]["number"], "91")

            restarted = StatChanges(archive)
            restarted.begin(slate_day)
            self.assertEqual(restarted.snapshot()["changes"], [pending])
            restarted.record(play_only, later, player_view, observed + timedelta(seconds=7))
            settled, = restarted.snapshot()["changes"]
            self.assertFalse(settled["stats"][0]["boxPending"])
            self.assertEqual(settled["stats"][0]["fromValues"], [7, 6])
            self.assertEqual(settled["stats"][0]["toValues"], [6, 7])
            self.assertEqual(archive.load(slate_day), [settled])

            restarted.begin(slate_day + timedelta(days=1))
            self.assertEqual(restarted.snapshot()["changes"], [])
            self.assertEqual(archive.load(slate_day), [settled])