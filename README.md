# NBA Live Tracker

NBA Live Tracker is a local dashboard for following several NBA games at once. It shows scores, game clocks, player box scores, and reported lineups, and records stat changes it observes during a game. The project runs on Python and serves the dashboard directly to Chrome. No API keys are required.

![NBA Live Tracker dashboard showing synthetic scores and player box scores for six games](docs/dashboard.png)

*The dashboard preview uses synthetic game and player data.*

## Features

- Follow live, upcoming, and final games. Pin matchups, choose a two-, three-, or four-column grid, and customize visible stats, theme, and browser refresh interval.
- Switch between players currently on court, starters, and full rosters. Expand each team's bench and see reported **OUT** and **DNP** statuses when the feed provides them.
- Search across rosters by full or abbreviated player name. Narrow results show regular-season averages, and a single match can show up to three completed games and their average.
- Browse earlier schedules and box scores with the date picker. The live slate rolls over at 5 a.m. Eastern so late games remain together after midnight.
- Watch box-score increases and decreases and review observed stat transfers and late credits in the **Stat Changes** view. The tracker saves these entries locally by slate date.

## v1.7.2 public source update

- Dedicated player jersey numbers, full-name display and wrapping, and a single-game Locked In view with expanded score, rosters and recent plays.
- Local-only tracker state, including rotation views and prior-data backups. Personal history is intentionally not included with a clone.
- Scorekeeper rankings begin with locally observed games: the privately supplied starting table and bundled third-party logo files are intentionally excluded. Team names remain visible even when logo assets are unavailable.
- This repository is a Python application that runs on your own machine; GitHub Pages alone cannot provide its Python live-data server. No public live-data relay or Discord account credentials are included.
- For synthetic testing, run app.py with both --offline and --demo and an isolated copy of this repository. The version-specific local profile is created in the copy. Consult --help for the accepted flags. Do not call historical/player lookups when testing offline.

## Stack and architecture

- **Backend** — Python 3.11+, FastAPI, Uvicorn, HTTPX, and tzdata. The server listens on loopback and shares an in-memory feed snapshot across browser tabs.
- **Feeds** — `nba_feed.py` polls and normalizes the NBA feed. `espn_feed.py` normalizes ESPN data and serves historical slates. `season_averages.py` and `recent_games.py` cache player lookups independently.
- **Stat changes** — `stat_changes.py` compares consecutive box scores and checks ESPN play credits for supporting evidence. It stores observations as local JSON Lines files outside the project folder.
- **Dashboard** — `static/` contains plain HTML, CSS, and JavaScript. It polls FastAPI for game snapshots, receives live stat changes via Server-Sent Events, and saves display preferences in browser local storage.
- **Demo and tests** — `sample_feed.py` builds a nine-game synthetic slate from `tests/fixtures/slate.json`. The same fixture supports the dashboard preview and repeatable browser checks.

## Install and run on Windows

Install Python 3.11 or newer and Google Chrome. Clone the repository and run the included launcher from PowerShell.

```powershell
git clone https://github.com/GarrettPetrucci/nba-live-tracker.git
cd nba-live-tracker
& '.\NBA Live Tracker.cmd'
```

You can also double-click **NBA Live Tracker.cmd**. On first launch it creates `.venv`, installs the dependencies, and opens Chrome at <http://127.0.0.1:8019/>. If port 8019 is busy, read the address printed in the terminal. Press Ctrl+C to stop the server.

To install and start the server manually, run the following from the repository root and open the printed address.

```powershell
py -3 -m venv .venv
& .\.venv\Scripts\python.exe -m pip install -r requirements.txt
& .\.venv\Scripts\python.exe app.py
```

Choose a provider explicitly or open the synthetic preview with the launcher. You can also append `?demo=1` to a running dashboard URL.

```powershell
& '.\NBA Live Tracker.cmd' --source nba
& '.\NBA Live Tracker.cmd' --source espn
& '.\NBA Live Tracker.cmd' --demo
```

## Data sources

| Source | Used for |
| --- | --- |
| [NBA CDN](https://cdn.nba.com/static/json/liveData/scoreboard/todaysScoreboard_00.json) | Live scoreboard and per-game box scores |
| [NBA Stats](https://www.nba.com/stats) | Player season averages and game logs when the NBA feed is active |
| [ESPN](https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard) | Fallback scoreboard, game summaries, and play credit revisions. The date picker also uses ESPN for historical schedules and box scores. |
| [ESPN player endpoints](https://site.api.espn.com/apis/common/v3/sports/basketball/nba/athletes/4065648/stats) | Player season averages and game logs when the ESPN feed is active |

By default, the tracker tries the NBA scoreboard at startup and switches to ESPN if the NBA scoreboard is unavailable. It keeps the selected provider for that server session. The collector backs off on upstream failures and retains the most recent successful snapshot in memory.

## Testing

Run the Python suite from the repository root after installing dependencies. Chrome cases are skipped unless `NBA_TRACKER_TEST_URL` is set.

```powershell
& .\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

For the full suite, leave the tracker running in a separate terminal, install Playwright, and set the URL to the server's printed address. Playwright uses your installed Chrome.

```powershell
& .\.venv\Scripts\python.exe -m pip install playwright
$env:NBA_TRACKER_TEST_URL = 'http://127.0.0.1:8019'
& .\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

Verified on December 4, 2026 with Python 3.11 and installed Chrome. All 71 tests passed, including 19 browser tests. The default launch fell back to ESPN after NBA returned HTTP 403 and loaded the current schedule.

## Known limitations

- The dashboard depends on public upstream endpoints. Availability and latency vary, and NBA endpoints may return HTTP 403 on some networks. ESPN history and player lookups depend on the provider's coverage.
- On-court status appears only for fresh live box scores with a consistent five-player lineup. Missing or stale lineup information appears as unknown. Some stats and player positions can be absent, and ESPN may report minutes as whole numbers.
- The stat-change log captures changes the tracker sees while running. ESPN play revisions can support a transfer or late credit. Matching drops and gains without play evidence are labeled **Possible transfer**.
- The fixture preview covers layout and game states. Player averages, recent games, and historical slates require provider data.

## License

The project code is available under the [MIT License](LICENSE). NBA and team names, logos, and provider data remain subject to their respective owners' rights and terms. NBA Live Tracker is an independent project.
