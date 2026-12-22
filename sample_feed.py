"""Clearly labeled synthetic slate for the UI preview and tests."""

import json
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path

from nba_feed import Slot, Tracker, box_payload, player_view, scoreboard_payload
from stat_changes import espn_play_credits

FIXTURE = Path(__file__).resolve().parent / "tests" / "fixtures" / "slate.json"


def mock_team(data, game_key, side, status, index, tick):
    team_id, city, name, code = data
    roster = game_key["players"]
    logo_code = {"NYK": "ny", "GSW": "gs", "SAS": "sa"}.get(code, code.lower())
    team = {
        "teamId": team_id, "teamCity": city, "teamName": name, "teamTricode": code,
        "score": 0 if status == 1 else (101 if status == 3 else 72) + index * 3 + side * 2 + tick % 6,
        "players": [],
        "_logo": f"https://a.espncdn.com/i/teamlogos/nba/500/scoreboard/{logo_code}.png",
    }
    if status == 1:
        return team
    on_court = {0, 1, 2, 4, 6} if tick % 2 == 0 else {0, 2, 3, 4, 6}
    for offset, full_name in enumerate(roster[side]):
        first, last = full_name.split(" ", 1)
        dnp = offset == len(roster[side]) - 1
        points = (20, 17, 14, 13, 8, 6, 3, 0)[offset] + (tick % 6 if offset == 0 else 0)
        team["players"].append({
            "personId": 900000 + index * 100 + side * 10 + offset,
            "name": full_name, "nameI": f"{first[0]}. {last}",
            "jerseyNum": str((offset * 7 + index * 9 + side * 3) % 100),
            "position": ("PG", "SG", "SF", "PF", "C", "G", "F", "C")[offset],
            "starter": str(int(offset < 5)), "oncourt": str(int(status == 2 and offset in on_court)),
            "played": str(int(not dnp)), "notPlayingDescription": "Coach's decision" if dnp else "",
            "statistics": {} if dnp else {
                "minutes": f"PT{26 - offset * 3}M{(offset * 7 + tick) % 60:02d}S",
                "points": points, "reboundsTotal": (offset + 2 + side) % 9,
                "assists": (7 - offset + side) % 8, "foulsPersonal": (offset + tick) % 5,
                "steals": offset % 4, "blocks": offset % 3, "turnovers": offset % 3,
                "reboundsOffensive": offset % 3, "reboundsDefensive": offset % 5,
                "fieldGoalsMade": points // 3, "fieldGoalsAttempted": points // 3 + 4,
                "threePointersMade": offset % 3, "threePointersAttempted": offset % 3 + 2,
                "freeThrowsMade": points % 3, "freeThrowsAttempted": points % 3 + 1,
                "plusMinusPoints": (6 - offset) * (1 if side else -1) - tick % 6,
            },
        })
    return team


def raw_sample(tick, now):
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    games, boxes = [], {}
    for i, (status, away, home) in enumerate(data["games"]):
        game_id = f"00000000{i:02d}"
        frame = tick if status == 2 else 0
        seconds = max(0, 410 - frame % 35 * 10 - i * 6)
        game = {
            "gameId": game_id, "gameStatus": status, "gameStatusText": {1: "Scheduled", 2: "In Progress", 3: "Final"}[status],
            "gameTimeUTC": (now + timedelta(minutes=i * 15)).replace(second=0, microsecond=0).isoformat(),
            "period": {1: 0, 2: 3, 3: 4}[status],
            "gameClock": f"PT{seconds // 60}M{seconds % 60}S" if status == 2 else "PT0S",
            "awayTeam": mock_team(away, data, 0, status, i, frame),
            "homeTeam": mock_team(home, data, 1, status, i, frame),
        }
        if status >= 2:
            boxes[game_id] = {"game": game}
        games.append({**game, **{
            side: {key: value for key, value in game[side].items() if key != "players"}
            for side in ("awayTeam", "homeTeam")
        }})
    return {"scoreboard": {"gameDate": now.date().isoformat(), "games": games}}, boxes


def sample_snapshot(tick):
    now = datetime(2026, 1, 15, 18, 0, tzinfo=UTC)
    raw_board, raw_boxes = raw_sample(tick, now)
    tracker = Tracker(client=None, mode="mock")
    tracker.scoreboard.save(scoreboard_payload(raw_board))
    for game in raw_board["scoreboard"]["games"]:
        game_id = game["gameId"]
        slot = tracker.boxes[game_id] = Slot()
        if game_id in raw_boxes:
            slot.save(box_payload(raw_boxes[game_id], game_id))
    tracker.boxes["0000000000"].payload["awayTeam"]["players"][-1]["_outReason"] = "Fixture injury"
    if tick:
        current = tracker.boxes["0000000000"].payload
        previous = deepcopy(current)
        donor, recipient = previous["awayTeam"]["players"][:2]
        donor["statistics"]["assists"] += 1
        recipient["statistics"]["assists"] -= 1
        home = current["homeTeam"]
        rebounder = home["players"][0]
        previous["_playNumber"], current["_playNumber"] = 91, 92
        current["_credits"] = espn_play_credits([{
            "id": "sample-92", "sequenceNumber": "92", "wallclock": (now - timedelta(seconds=3)).isoformat(),
            "period": {"number": 3}, "clock": {"displayValue": "6:40"},
            "team": {"id": str(home["teamId"])}, "participants": [{"athlete": {"id": str(rebounder["personId"])}}],
            "type": {"text": "Defensive Rebound"},
            "text": f"{rebounder['name']} defensive rebound",
        }])
        tracker.changes.record(previous, current, player_view, now)
    return {**tracker.snapshot(), "normalPlays": list(tracker.changes.normal_entries)}
