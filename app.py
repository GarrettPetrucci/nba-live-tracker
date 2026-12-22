"""Local web server for NBA Live Tracker."""

from hashlib import sha256
from datetime import timezone
import argparse
import asyncio
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import asynccontextmanager, suppress
from datetime import date, datetime
from itertools import takewhile
from typing import Annotated, Literal
from pathlib import Path
from uuid import UUID

import httpx
import uvicorn
from fastapi import FastAPI, HTTPException, Path as RoutePath, Query, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

from espn_feed import EspnHistory, EspnTracker
from nba_feed import FeedError, MAX_CONCURRENT, NBA_ZONE, Tracker, slate_date
from prior_data import FILENAME, FOLDER, MEMBER, PriorData
from zipfile import ZipFile
from recent_games import RecentGames
from sample_feed import sample_snapshot
from scorekeeper_baseline import BASELINE_DATE
from scorekeepers import TEAMS, normalize_matchup, scorekeeper_rankings
from season_averages import SeasonAverages, season_year
from stat_changes import ChangeArchive, StatChanges
from user_data import BetEditConflict, UserData, valid_bet

ROOT = Path(__file__).resolve().parent
APP_VERSION = "1.7.2"
BACKUP_INTERVAL_SECONDS = 600
RELEASE_VERSION = "v1.7.2"
APP_HEADER = {"X-Local-App": "nba-live-tracker", "Cache-Control": "no-store"}


class BetEdit(BaseModel):
    bet: dict
    revision: UUID
    previous_revision: UUID | None = None

    @field_validator("bet")
    @classmethod
    def validate_bet(cls, bet):
        if not valid_bet(bet):
            raise ValueError("Invalid bet")
        return bet


class UserDataUpdate(BaseModel):
    legacy_bets: list[dict] = Field(default_factory=list, max_length=10000)
    bets: list[dict] = Field(default_factory=list, max_length=10000)
    bet_edits: list[BetEdit] = Field(default_factory=list, max_length=10000)
    bet_labels: dict[str, Literal["Breast", "Sharpe"] | None] = Field(default_factory=dict, max_length=10000)
    bet_kalshi: dict[str, Literal["can-play", "cant-play"] | None] = Field(default_factory=dict, max_length=10000)
    checked: dict[str, bool] = Field(default_factory=dict, max_length=10000)
    deleted_bets: list[str] = Field(default_factory=list, max_length=10000)
    legacy_preferences: dict | None = None
    preferences: dict | None = None


async def saved_rotations(state, day):
    if day is None:
        return {}
    try:
        return await asyncio.to_thread(state.user_data.rotations, day)
    except (OSError, sqlite3.Error):
        return {}


def archive_history_games(store, day, games):
    for game in games:
        store.observe_rotations(day, game, reported_only=True)


def merge_saved_games(games, saved):
    def matchup(game):
        return normalize_matchup(f'{game["away"]["code"]} @ {game["home"]["code"]}')

    merged = {matchup(game) or game["id"]: game for game in games}
    for game in saved:
        key = matchup(game) or game["id"]
        current = merged.get(key)
        if current is None or not all(current[side]["players"] for side in ("away", "home")) or (
                game.get("boxFinal") and not current.get("boxFinal")):
            merged[key] = game if game.get("boxFinal") else {
                **game, "boxStale": True, "boxError": "Saved box score",
            }
    return list(merged.values())


def prior_summary(counts):
    return (f'{counts["bets"]:,} bets, {counts["rotations"]:,} team rotation records, '
            f'and {counts["stats"]:,} stat entries')


async def collect(app, client, source):
    tracker = app.state.tracker
    if source == "auto":
        await tracker.refresh_scoreboard()
        if tracker.scoreboard.payload is None and tracker.scoreboard.error:
            app.state.tracker = tracker = EspnTracker(
                client, changes=tracker.changes, user_data=tracker.user_data, mode="espn",
                source_note=f"{tracker.scoreboard.error}. Using ESPN public game data."
            )
    await tracker.run()


async def change_events(app, include_plays=False):
    last = None
    play_slate = None
    last_play_id = 0
    while True:
        ledger = app.state.tracker.changes
        wake = ledger.activity_updated if include_plays else ledger.updated
        stamp = (ledger.session, ledger.revision)
        if stamp != last:
            last = stamp
            yield "data: " + json.dumps(ledger.snapshot(), separators=(",", ":")) + "\n\n"
        if include_plays:
            slate = (ledger.session, ledger.day)
            reset = slate != play_slate
            if reset:
                play_slate, last_play_id = slate, 0
            plays = list(takewhile(lambda row: row["id"] > last_play_id, ledger.normal_entries))
            if reset or plays:
                if plays:
                    last_play_id = plays[0]["id"]
                payload = json.dumps({"reset": reset, "plays": plays}, separators=(",", ":"))
                yield "event: normal-plays\ndata: " + payload + "\n\n"
        try:
            await asyncio.wait_for(wake.wait(), timeout=12)
        except TimeoutError:
            yield ": keep-alive\n\n"


def prior_backup_stamp(path):
    try:
        info = path.stat()
    except FileNotFoundError:
        return None
    return info.st_ino, info.st_size, info.st_mtime_ns


def open_prior_folder(directory):
    if not hasattr(os, "startfile"):
        raise OSError("Opening a folder is only supported on Windows.")
    directory.mkdir(parents=True, exist_ok=True)
    os.startfile(str(directory))


def backup_time(stamp):
    return datetime.fromtimestamp(stamp[2] / 1e9, timezone.utc).isoformat() if stamp else None


def auto_save_prior(prior, expected_stamp, previous_digest):
    def verify_stamp():
        if prior_backup_stamp(prior.path) != expected_stamp:
            raise ValueError("Backup changed outside the tracker. Load it before automatic saving.")
    verify_stamp()
    payload, counts = prior.snapshot()
    digest = sha256(payload).digest()
    if digest == previous_digest or (expected_stamp is None and not (prior.store.path.is_file() or prior.archive.days(include_normal=True))):
        return None
    prior.save((payload, counts), before_replace=verify_stamp)
    return prior_backup_stamp(prior.path), digest, counts


async def checkpoint_prior(state):
    if not state.prior_auto_save:
        return
    async with state.prior_lock:
        write = asyncio.create_task(asyncio.to_thread(auto_save_prior, state.prior, state.prior_stamp, state.prior_digest))
        try:
            try:
                saved = await asyncio.shield(write)
            except asyncio.CancelledError:
                saved = await write
                if saved:
                    state.prior_stamp, state.prior_digest, _ = saved
                raise
        except (OSError, sqlite3.Error, ValueError) as error:
            state.prior_error = "Automatic backup failed: " + str(error)
            return
        if saved:
            state.prior_stamp, state.prior_digest, counts = saved
            state.prior_status = "Automatic backup saved. Included " + prior_summary(counts) + "."
        state.prior_error = ""


async def run_prior_backups(state, interval):
    while True:
        await asyncio.sleep(interval)
        await checkpoint_prior(state)


def tracker_prior_directory(executable=None, source_root=ROOT):
    if executable is not None:
        return Path(executable).resolve().parent / FOLDER
    legacy_dist = Path(source_root).resolve().with_name("nba_live_tracker") / "dist"
    if (legacy_dist / FOLDER).is_dir():
        return legacy_dist / FOLDER
    return Path(source_root) / FOLDER


def create_app(source="auto", prior_directory=None, *, backup_interval=BACKUP_INTERVAL_SECONDS, offline=False, profile_directory=None):
    @asynccontextmanager
    async def lifespan(app):
        limits = httpx.Limits(max_connections=MAX_CONCURRENT, max_keepalive_connections=MAX_CONCURRENT)
        headers = {"Accept": "application/json", "User-Agent": f"NBA-Live-Tracker/{APP_VERSION}"}
        async with (
            httpx.AsyncClient(timeout=6, limits=limits, headers=headers) as client,
            httpx.AsyncClient(timeout=4, headers=headers, limits=httpx.Limits(max_connections=2)) as averages_client,
        ):
            app.state.averages = SeasonAverages(averages_client)
            app.state.recent_games = RecentGames(averages_client)
            app.state.archive = ChangeArchive(profile_directory / "stat-changes" if profile_directory else None)
            app.state.user_data = UserData(app.state.archive.root.parent / "user-data.sqlite3")
            app.state.prior = PriorData(prior_directory, app.state.user_data, app.state.archive) if prior_directory else None
            app.state.prior_lock = asyncio.Lock()
            app.state.prior_status = ""
            app.state.prior_stamp = None
            app.state.prior_auto_save = False
            app.state.prior_digest = None
            app.state.prior_error = ""
            prior = app.state.prior
            if prior:
                try:
                    prior.path.parent.mkdir(parents=True, exist_ok=True)
                    app.state.prior_stamp = prior_backup_stamp(prior.path)
                    if app.state.prior_stamp is not None:
                        app.state.prior_status = "Backup found. Choose Load Backup to import it."
                        # Never replace an existing but unimported ZIP through a periodic/final save.
                        app.state.prior_auto_save = False
                    else:
                        app.state.prior_auto_save = True
                except OSError:
                    app.state.prior_status = app.state.prior_error = "Could not inspect the Prior Data folder."
            changes = StatChanges(app.state.archive)
            changes.begin(slate_date())
            app.state.tracker = (EspnTracker(client, changes=changes, user_data=app.state.user_data, mode="espn")
                                 if source == "espn" else Tracker(client, changes=changes, user_data=app.state.user_data))
            app.state.history = EspnHistory()
            app.state.espn_history_feed = EspnTracker(client, mode="espn", limiter=app.state.tracker.limiter)
            app.state.preview_started = time.monotonic()
            worker = None if offline else asyncio.create_task(collect(app, client, source))
            backups = asyncio.create_task(run_prior_backups(app.state, backup_interval)) if prior else None
            try:
                yield
            finally:
                if worker:
                    worker.cancel()
                    with suppress(asyncio.CancelledError):
                        await worker
                if backups:
                    backups.cancel()
                    with suppress(asyncio.CancelledError):
                        await backups
                    await checkpoint_prior(app.state)

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")

    @app.get("/")
    async def index():
        return FileResponse(ROOT / "static" / "index.html", headers=APP_HEADER)

    @app.get("/api/snapshot")
    async def snapshot(request: Request, demo: int = 0):
        if demo == 1:
            elapsed = time.monotonic() - request.app.state.preview_started
            data = sample_snapshot(int(elapsed / 10))
        else:
            now = datetime.now(NBA_ZONE)
            data = {**request.app.state.tracker.snapshot(), "calendarDate": now.date().isoformat(),
                    "liveDate": slate_date(now).isoformat()}
            data["rotations"] = await saved_rotations(request.app.state, data["date"])
        return JSONResponse(data, headers=APP_HEADER)

    @app.get("/api/history")
    async def history(request: Request, day: Annotated[date, Query(alias="date")]):
        current = datetime.now(NBA_ZONE).date()
        if day > current:
            raise HTTPException(status_code=422, detail="Choose a date on or before today in Eastern Time.")
        state = request.app.state
        feed = state.tracker if isinstance(state.tracker, EspnTracker) else state.espn_history_feed
        data = await state.history.find(day, feed)
        try:
            await asyncio.to_thread(archive_history_games, state.user_data, day, data["games"])
            saved = await asyncio.to_thread(state.user_data.game_views, day)
            if saved:
                data = {**data, "games": merge_saved_games(data["games"], saved)}
        except (OSError, sqlite3.Error):
            pass
        return JSONResponse({
            **data, "mode": "espn", "date": day.isoformat(), "calendarDate": current.isoformat(),
            "changes": state.archive.load(day),
            "normalPlays": state.archive.load(day, normal=True),
            "rotations": await saved_rotations(state, day),
        }, headers=APP_HEADER)

    @app.get("/api/user-data")
    async def read_user_data(request: Request):
        try:
            data = await asyncio.to_thread(request.app.state.user_data.snapshot)
        except (OSError, sqlite3.Error) as error:
            raise HTTPException(status_code=503, detail="Could not open saved tracker data.") from error
        return JSONResponse(data, headers=APP_HEADER)

    @app.put("/api/user-data")
    async def write_user_data(request: Request, update: UserDataUpdate):
        origin = request.headers.get("origin")
        if origin is not None and origin != f"{request.url.scheme}://{request.url.netloc}":
            raise HTTPException(status_code=403, detail="Save tracker data from the local dashboard.")
        try:
            await asyncio.to_thread(request.app.state.user_data.save, update)
        except BetEditConflict as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except (OSError, sqlite3.Error) as error:
            raise HTTPException(status_code=503, detail="Could not save tracker data.") from error
        return JSONResponse({"saved": True}, headers=APP_HEADER)

    @app.get("/api/prior-data")
    async def prior_data_status(request: Request):
        state = request.app.state
        if state.prior is None:
            raise HTTPException(status_code=503, detail="The Prior Data folder is unavailable.")
        return JSONResponse({"folder": str(state.prior.path.parent), "filename": FILENAME,
                             "status": state.prior_status, "exists": state.prior.path.is_file(),
                             "lastBackupAt": backup_time(state.prior_stamp) if state.prior_digest else None, "backupError": state.prior_error}, headers=APP_HEADER)

    @app.post("/api/prior-data/open-folder")
    async def show_prior_folder(request: Request):
        # Only the local dashboard can open its fixed folder; no client-supplied path.
        if (request.url.hostname not in {"127.0.0.1", "localhost", "::1"}
                or request.headers.get("origin") != f"{request.url.scheme}://{request.url.netloc}"
                or request.headers.get("x-nba-tracker-action") != "open-folder"):
            raise HTTPException(status_code=403, detail="Open Prior Data from the local dashboard.")
        prior = request.app.state.prior
        if prior is None:
            raise HTTPException(status_code=503, detail="The Prior Data folder is unavailable.")
        try:
            await asyncio.to_thread(open_prior_folder, prior.path.parent)
        except OSError as error:
            raise HTTPException(status_code=503, detail="Could not open the folder in Windows Explorer.") from error
        return JSONResponse({"folder": str(prior.path.parent)}, headers=APP_HEADER)

    @app.post("/api/prior-data/{action}")
    async def modify_prior_data(request: Request, action: Literal["save", "load"]):
        origin = request.headers.get("origin")
        if origin is not None and origin != f"{request.url.scheme}://{request.url.netloc}":
            raise HTTPException(status_code=403, detail="Use Prior Data from the local dashboard.")
        state = request.app.state
        prior = state.prior
        if prior is None:
            raise HTTPException(status_code=503, detail="The Prior Data folder is unavailable.")
        async with state.prior_lock:
            try:
                if action == "save":
                    counts = await asyncio.to_thread(prior.save)
                    state.prior_status = "Backup saved. Included " + prior_summary(counts) + "."
                else:
                    data = await asyncio.to_thread(prior.read)
                    try:
                        counts = prior.restore(data)
                    finally:
                        state.tracker.changes.reload_archive()
                    state.prior_status = "Backup loaded. Added " + prior_summary(counts) + "."
                state.prior_stamp = prior_backup_stamp(prior.path)
                with ZipFile(prior.path) as bundle:
                    state.prior_digest = sha256(bundle.read(MEMBER)).digest()
                state.prior_error = ""
                state.prior_auto_save = True
            except FileNotFoundError as error:
                raise HTTPException(status_code=404, detail=f"Place {FILENAME} in the Prior Data folder first.") from error
            except ValueError as error:
                raise HTTPException(status_code=422, detail=str(error)) from error
            except (OSError, sqlite3.Error) as error:
                raise HTTPException(status_code=503, detail="Could not access the backup or the saved tracker data.") from error
        return JSONResponse({"status": state.prior_status, "counts": counts}, headers=APP_HEADER)

    @app.get("/api/averages/{player_id}")
    async def averages(request: Request, player_id: Annotated[str, RoutePath(pattern=r"^[0-9]{1,12}$")],
                       day: Annotated[date | None, Query(alias="date")] = None,
                       source: Literal["nba", "espn"] | None = None):
        data = await request.app.state.averages.lookup(source or request.app.state.tracker.mode, player_id, day)
        return JSONResponse(data, headers=APP_HEADER)

    @app.get("/api/scorekeepers")
    async def scorekeepers(request: Request, day: Annotated[date | None, Query(alias="date")] = None,
                           local: bool = False, demo: bool = False):
        today = datetime.now(NBA_ZONE).date()
        if day and day > today:
            raise HTTPException(status_code=422, detail="Choose a date on or before today in Eastern Time.")
        archive = None if demo else request.app.state.archive
        through = day or (BASELINE_DATE if demo else today)
        slate = day or (BASELINE_DATE if demo else slate_date())
        result = await asyncio.to_thread(scorekeeper_rankings, archive, through, today,
                                         slate=slate, local_only=local, demo=demo)
        return JSONResponse(result, headers=APP_HEADER)

    @app.get("/api/stat-archive")
    async def stat_archive(request: Request, day: Annotated[date | None, Query(alias="date")] = None,
                           corrections_only: bool = False):
        archive = request.app.state.archive
        if day is None:
            days = await asyncio.to_thread(archive.days, include_normal=True)
            return JSONResponse({"dates": [saved.isoformat() for saved in reversed(days)]}, headers=APP_HEADER)
        if day > datetime.now(NBA_ZONE).date():
            raise HTTPException(status_code=422, detail="Choose a date on or before today in Eastern Time.")
        if corrections_only:
            return JSONResponse({"date": day.isoformat(), "changes": await asyncio.to_thread(archive.load, day)},
                                headers=APP_HEADER)
        changes, normal = await asyncio.gather(asyncio.to_thread(archive.load, day),
                                               asyncio.to_thread(archive.load, day, normal=True))
        return JSONResponse({"date": day.isoformat(), "changes": changes, "normalPlays": normal},
                            headers={**APP_HEADER, "Content-Disposition": f'attachment; filename="nba-stats-{day}.json"'})

    @app.get("/api/recent-games/{player_id}")
    async def recent_games(request: Request, player_id: Annotated[str, RoutePath(pattern=r"^[0-9]{1,12}$")],
                           exclude: Annotated[str | None, Query(pattern=r"^[0-9]{1,12}$")] = None,
                           day: Annotated[date | None, Query(alias="date")] = None,
                           before: date | None = None, source: Literal["nba", "espn"] | None = None,
                           scope: Literal["recent", "season"] = "recent"):
        data = await request.app.state.recent_games.find(source or request.app.state.tracker.mode, player_id, exclude,
                                                        day or before, full=scope == "season", before=before)
        return JSONResponse(data, headers=APP_HEADER)

    @app.get("/api/rotation-schedule/{team}")
    async def rotation_schedule(request: Request, team: Annotated[str, RoutePath(pattern=r"^[A-Z]{2,4}$")],
                                day: Annotated[date, Query(alias="date")], demo: bool = False):
        if team not in TEAMS or day > datetime.now(NBA_ZONE).date():
            raise HTTPException(status_code=422, detail="Choose a team and a valid slate date.")
        if demo:
            return JSONResponse({"games": [], "error": None}, headers=APP_HEADER)
        state = request.app.state
        feed = state.tracker if isinstance(state.tracker, EspnTracker) else state.espn_history_feed
        data = await state.history.team_schedule(feed, team, day, season_year(day))
        return JSONResponse(data, headers=APP_HEADER)

    @app.get("/api/rotation-game/{game_id}")
    async def rotation_game(request: Request, game_id: Annotated[str, RoutePath(pattern=r"^[0-9]{1,12}$")],
                            day: Annotated[date, Query(alias="date")],
                            source: Literal["nba", "espn"],
                            team: Annotated[str | None, Query(pattern=r"^[A-Z]{2,4}$")] = None,
                            opponent: Annotated[str | None, Query(pattern=r"^[A-Z]{2,4}$")] = None,
                            away: bool = False):
        if day > datetime.now(NBA_ZONE).date() or (source == "nba" and not (team and opponent)):
            raise HTTPException(status_code=422, detail="Choose a completed game.")
        state = request.app.state
        feed = state.tracker if isinstance(state.tracker, EspnTracker) else state.espn_history_feed
        try:
            game = await state.history.completed_game(day, feed, game_id, team=team if source == "nba" else None,
                                                       opponent=opponent, away=away)
        except FeedError as error:
            game = None
            unavailable = error
        else:
            unavailable = None
        if not game:
            related = (opponent, team) if team and not away else (team, opponent)
            try:
                saved = await asyncio.to_thread(state.user_data.game_views, day)
            except (OSError, sqlite3.Error):
                saved = []
            game = next((game for game in saved if game.get("boxFinal") and (
                game["id"] == game_id or (game["away"]["code"], game["home"]["code"]) == related)), None)
        if not game and unavailable:
            raise HTTPException(status_code=503, detail="Play-by-play is temporarily unavailable.") from unavailable
        if not game:
            raise HTTPException(status_code=404, detail="No completed game was found.")
        try:
            await asyncio.to_thread(archive_history_games, state.user_data, day, (game,))
        except (OSError, sqlite3.Error):
            pass
        return JSONResponse(game, headers=APP_HEADER)

    @app.get("/api/stat-changes/stream")
    async def stat_change_stream(request: Request, plays: bool = False):
        return StreamingResponse(change_events(request.app, include_plays=plays), media_type="text/event-stream",
                                 headers={**APP_HEADER, "X-Accel-Buffering": "no"})

    @app.get("/api/health")
    async def health():
        return JSONResponse({"app": "nba-live-tracker", "source": source, "version": APP_VERSION}, headers=APP_HEADER)

    return app


app = create_app()


def open_chrome(url):
    exe = shutil.which("chrome")
    for key in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        base = os.environ.get(key)
        if not exe and base:
            candidate = Path(base) / "Google" / "Chrome" / "Application" / "chrome.exe"
            if candidate.is_file():
                exe = str(candidate)
    if exe:
        subprocess.Popen([exe, "--new-window", url])
        print(f"Opened Google Chrome at {url}", flush=True)
    else:
        print(f"Google Chrome was not found. Open {url} in Chrome.", flush=True)


def existing_app(port, source, prior_directory=None):
    try:
        with httpx.Client(timeout=0.7, trust_env=False) as client:
            response = client.get(f"http://127.0.0.1:{port}/api/health")
            if not response.is_success or response.headers.get("X-Local-App") != APP_HEADER["X-Local-App"]:
                return False
            health = response.json()
            if health.get("source") != source or health.get("version") != APP_VERSION:
                return False
            if prior_directory is None:
                return True
            response = client.get(f"http://127.0.0.1:{port}/api/prior-data")
            return response.is_success and Path(response.json().get("folder", "")).resolve() == prior_directory.resolve()
    except (httpx.HTTPError, ValueError):
        return False


def open_when_ready(port, source, demo):
    for _ in range(40):
        if existing_app(port, source):
            open_chrome(f"http://127.0.0.1:{port}/" + ("?demo=1" if demo else ""))
            return
        time.sleep(0.25)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8019)
    parser.add_argument("--source", choices=("auto", "nba", "espn"), default="auto")
    parser.add_argument("--open", action="store_true", help="Open the server in installed Chrome")
    parser.add_argument("--demo", action="store_true", help="Open the labeled fixture preview")
    parser.add_argument("--offline", action="store_true", help="Start without the live collector for local testing")
    parser.add_argument("--no-browser", action="store_true", help="Do not open Chrome; still allow --open to reuse the existing verified server")
    args = parser.parse_args()
    if not 0 <= args.port <= 65535:
        parser.error("--port must be between 0 and 65535")
    release_directory = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else ROOT
    profile_directory = release_directory / "NBA Live Tracker v1.7.2 Data"
    prior_directory = profile_directory / FOLDER
    # Refuse reparse points that might redirect this side-by-side build to the older profile.
    if any(path.exists() and (path.is_symlink() or (
        os.name == "nt" and getattr(path.lstat(), "st_file_attributes", 0) & 1024
    )) for path in (profile_directory, prior_directory, profile_directory / "stat-changes",
                    profile_directory / "user-data.sqlite3", prior_directory / FILENAME)):
        parser.error("Version-specific storage must not be a symlink or directory junction")

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            listener.bind(("127.0.0.1", args.port))
        except OSError:
            if args.open and existing_app(args.port, args.source, prior_directory):
                if not args.no_browser:
                    open_chrome(f"http://127.0.0.1:{args.port}/" + ("?demo=1" if args.demo else ""))
                return
            parser.error("Requested loopback port is occupied by another app or NBA installation; no duplicate server started")
        port = listener.getsockname()[1]
        print(f"NBA Live Tracker {RELEASE_VERSION} | http://127.0.0.1:{port}/", flush=True)
        if args.open and not args.no_browser:
            threading.Thread(target=open_when_ready, args=(port, args.source, args.demo), daemon=True).start()
        config = uvicorn.Config(create_app(args.source, prior_directory, offline=args.offline, profile_directory=profile_directory), host="127.0.0.1", port=port, access_log=False)
        uvicorn.Server(config).run(sockets=[listener])


if __name__ == "__main__":
    main()
