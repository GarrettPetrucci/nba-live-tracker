"""Rank home scorekeeping crews from the local observation archive."""

from collections import defaultdict
from datetime import date, datetime

from scorekeeper_baseline import BASELINE, BASELINE_DATE


TEAMS = {
    "ATL": ("Hawks", "#e04c56"), "BKN": ("Nets", "#90949c"), "BOS": ("Celtics", "#319365"),
    "CHA": ("Hornets", "#237c92"), "CHI": ("Bulls", "#d43d51"), "CLE": ("Cavaliers", "#aa5273"),
    "DAL": ("Mavericks", "#3976b4"), "DEN": ("Nuggets", "#dda72d"), "DET": ("Pistons", "#d4455b"),
    "GSW": ("Warriors", "#e8b533"), "HOU": ("Rockets", "#c73c52"), "IND": ("Pacers", "#dbad36"),
    "LAC": ("Clippers", "#547cb9"), "LAL": ("Lakers", "#9066ba"), "MEM": ("Grizzlies", "#8097bf"),
    "MIA": ("Heat", "#d04a5f"), "MIL": ("Bucks", "#488f66"), "MIN": ("Timberwolves", "#5091bf"),
    "NOP": ("Pelicans", "#b49b71"), "NYK": ("Knicks", "#d27a35"), "OKC": ("Thunder", "#4c9ccb"),
    "ORL": ("Magic", "#3c8dc4"), "PHI": ("76ers", "#467fbf"), "PHX": ("Suns", "#e17a3b"),
    "POR": ("Trail Blazers", "#d74950"), "SAC": ("Kings", "#8c6bb8"), "SAS": ("Spurs", "#a4aeb8"),
    "TOR": ("Raptors", "#d34459"), "UTA": ("Jazz", "#9369cd"), "WAS": ("Wizards", "#d7475d"),
}
TEAM_ALIASES = {"GS": "GSW", "NO": "NOP", "NY": "NYK", "SA": "SAS", "UTAH": "UTA", "WSH": "WAS"}


def normalize_matchup(matchup):
    if not isinstance(matchup, str):
        return None
    teams = tuple(TEAM_ALIASES.get(team, team) for team in matchup.split(" @ "))
    return teams if len(teams) == 2 and all(team in TEAMS for team in teams) else None


def grade(score):
    return next((letter for threshold, letter in ((15, "F"), (13, "D"), (10, "C"), (8.5, "B"))
                 if score >= threshold), "A")


def correction_counts(change):
    confirmed = set()
    possible = set()
    for stat in change["stats"]:
        if not isinstance(stat, dict) or not isinstance(stat.get("label"), str):
            continue
        label = stat["label"]
        if stat.get("playRevised"):
            plays = {str(play["id"]) for play in (stat.get("plays") or []) if isinstance(play, dict) and "id" in play}
            confirmed.update(("play", play) for play in plays)
            if not plays:
                confirmed.add(("stat", "REB" if label in ("OREB", "DREB") else label))
        else:
            possible.add("REB" if label in ("OREB", "DREB") else label)
    return len(confirmed), len(possible)


def correction_delays(change, observed):
    delays = {}
    for stat in change["stats"]:
        if not isinstance(stat, dict) or not stat.get("playRevised"):
            continue
        for play in stat.get("plays") or []:
            if not isinstance(play, dict) or not play.get("id") or not play.get("recordedAt"):
                continue
            try:
                seconds = (observed - datetime.fromisoformat(play["recordedAt"])).total_seconds()
            except (TypeError, ValueError):
                continue
            if seconds >= 0:
                delays[str(play["id"])] = seconds
    return delays


class CorrectionTiming:
    def __init__(self):
        self.delays = {}
        self.latest = None
        self.latest_at = None
        self.corrections = 0

    def observe(self, day, matchup, change, observed, delays):
        self.corrections += 1
        for play_id, seconds in delays.items():
            # One revised play can affect multiple stat lines or player credits.
            self.delays[day, matchup, play_id, observed] = seconds
        possible = not any(isinstance(stat, dict) and stat.get("playRevised") for stat in change["stats"])
        if self.latest_at is None or observed > self.latest_at or (
            observed == self.latest_at and self.latest["possible"] and not possible
        ):
            self.latest_at = observed
            self.latest = {"observedAt": change["observedAt"], "possible": possible}

    def summary(self):
        sample_size = len(self.delays)
        return {"averageSeconds": sum(self.delays.values()) / sample_size if sample_size else None,
                "timedPlays": sample_size, "corrections": self.corrections, "latest": self.latest}


def final_times(coverage_rows):
    ends = {}
    for matchup, row in coverage_rows:
        if row.get("final") is not True:
            continue
        try:
            observed = datetime.fromisoformat(row.get("observedAt"))
        except (ValueError, TypeError):
            continue
        if observed.tzinfo is not None:
            # A later final snapshot must never reopen the recording window.
            ends[matchup] = min(observed, ends.get(matchup, observed))
    return ends


def scorekeeper_rankings(archive, through, today, *, slate=None, local_only=False, demo=False):
    season_start = date(through.year - (through.month < 10), 10, 1) if through.year > 1 else date.min
    use_baseline = bool(BASELINE) and not local_only and season_start <= BASELINE_DATE <= through
    slate = slate or through
    by_team = defaultdict(list)
    all_timing = CorrectionTiming()
    crew_timings = {code: CorrectionTiming() for code in TEAMS}
    slate_timings = defaultdict(CorrectionTiming)
    slate_ends = {}
    if archive:
        for day in archive.days():
            if not season_start <= day <= through:
                continue
            rank_day = not use_baseline or day > BASELINE_DATE
            coverage_rows = [(matchup, row) for row in archive.read_rows(archive.game_file(day))
                             if (matchup := normalize_matchup(row.get("matchup")))]
            ends = final_times(coverage_rows)
            if day == slate:
                slate_ends = ends
            coverage = {}
            if rank_day:
                for matchup, row in coverage_rows:
                    if matchup not in coverage or row.get("final") is True:
                        coverage[matchup] = row
            games = {matchup: {"fixes": 0, "score": 0, "startsAt": row.get("startsAt")}
                     for matchup, row in coverage.items() if row.get("final") is True}
            for change in archive.load(day):
                matchup = normalize_matchup(change.get("matchup"))
                if not matchup or not change["stats"]:
                    continue
                observed = datetime.fromisoformat(change["observedAt"])
                if matchup in ends and observed > ends[matchup]:
                    continue
                home = matchup[1]
                team = change.get("team")
                if TEAM_ALIASES.get(team, team) == home:
                    delays = correction_delays(change, observed)
                    all_timing.observe(day, matchup, change, observed, delays)
                    crew_timings[home].observe(day, matchup, change, observed, delays)
                    if day == slate:
                        slate_timings[matchup].observe(day, matchup, change, observed, delays)
                if not rank_day or (matchup not in games and (matchup in coverage or day >= today)):
                    continue
                # Older logs have correction rows but no separate game coverage file.
                game = games.setdefault(matchup, {"fixes": 0, "score": 0, "startsAt": None})
                confirmed, possible = correction_counts(change)
                game["fixes"] += confirmed + possible
                game["score"] += 2 * confirmed + possible
            for (away, home), game in sorted(games.items(), key=lambda entry: entry[1]["startsAt"] or ""):
                by_team[home].append({"date": day.isoformat(), "away": away, "fixes": game["fixes"],
                                      "score": game["score"], "grade": grade(game["score"])})

    crews = []
    for code, (name, color) in TEAMS.items():
        games = by_team[code]
        baseline_games, baseline_score, baseline_fixes, baseline_grade, baseline_recent = (
            BASELINE[code] if use_baseline else (0, 0, 0, None, ""))
        total = baseline_games + len(games)
        score = (sum(game["score"] for game in games) + baseline_score * baseline_games) / total if total else None
        fixes = (sum(game["fixes"] for game in games) + baseline_fixes * baseline_games) / total if total else None
        recent = [{"grade": letter} for letter in baseline_recent] + games
        crews.append({"code": code, "name": name, "color": color, "games": total, "score": score,
                      "fixes": fixes, "grade": grade(score) if games else baseline_grade, "recent": recent[-5:],
                      "timing": crew_timings[code].summary()})
    crews.sort(key=lambda crew: (crew["score"] is None, -(crew["score"] or 0), crew["name"]))
    for rank, crew in enumerate(crews, 1):
        crew["rank"] = rank if crew["games"] else None
    timing_games = {}
    for matchup in slate_timings.keys() | slate_ends.keys():
        final = slate_ends.get(matchup)
        timing_games[" @ ".join(matchup)] = {**slate_timings[matchup].summary(),
                                            "finalObservedAt": final.isoformat() if final else None}
    return {"date": through.isoformat(), "baselineDate": BASELINE_DATE.isoformat() if use_baseline else None,
            "recordedGames": sum(map(len, by_team.values())), "demo": demo,
            "games": sum(crew["games"] for crew in crews), "crews": crews,
            "timing": {"league": all_timing.summary(), "slateDate": slate.isoformat(), "games": timing_games}}
