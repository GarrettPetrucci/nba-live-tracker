"""Local web server for NBA Live Tracker."""

import argparse
import asyncio
import json
import os
import shutil
import socket
import subprocess
import threading
import time
from contextlib import asynccontextmanager, suppress
from datetime import date, datetime
from typing import Annotated
from pathlib import Path

import httpx
import uvicorn
from fastapi import FastAPI, HTTPException, Path as RoutePath, Query, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from espn_feed import EspnHistory, EspnTracker
from nba_feed import MAX_CONCURRENT, NBA_ZONE, Tracker, slate_date
from recent_games import RecentGames
from sample_feed import sample_snapshot
from season_averages import SeasonAverages
from stat_changes import ChangeArchive, StatChanges

ROOT = Path(__file__).resolve().parent
APP_VERSION = "1.5.13"
APP_HEADER = {"X-Local-App": "nba-live-tracker", "Cache-Control": "no-store"}


async def collect(app, client, source):
    tracker = app.state.tracker
    if source == "auto":
        await tracker.refresh_scoreboard()
        if tracker.scoreboard.payload is None and tracker.scoreboard.error:
            app.state.tracker = tracker = EspnTracker(
                client, changes=tracker.changes, mode="espn",
                source_note=f"{tracker.scoreboard.error}. Using ESPN public game data."
            )
    await tracker.run()


async def change_events(app):
    last = None
    while True:
        ledger = app.state.tracker.changes
        wake = ledger.updated
        stamp = (ledger.session, ledger.revision)
        if stamp != last:
            last = stamp
            yield "data: " + json.dumps(ledger.snapshot(), separators=(",", ":")) + "\n\n"
        try:
            await asyncio.wait_for(wake.wait(), timeout=12)
        except TimeoutError:
            yield ": keep-alive\n\n"


def create_app(source="auto"):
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
            app.state.archive = ChangeArchive()
            changes = StatChanges(app.state.archive)
            changes.begin(slate_date())
            app.state.tracker = (EspnTracker(client, changes=changes, mode="espn") if source == "espn"
                                 else Tracker(client, changes=changes))
            app.state.history = EspnHistory()
            app.state.espn_history_feed = EspnTracker(client, mode="espn", limiter=app.state.tracker.limiter)
            app.state.preview_started = time.monotonic()
            worker = asyncio.create_task(collect(app, client, source))
            try:
                yield
            finally:
                worker.cancel()
                with suppress(asyncio.CancelledError):
                    await worker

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
            data = {**request.app.state.tracker.snapshot(), "calendarDate": datetime.now(NBA_ZONE).date().isoformat()}
        return JSONResponse(data, headers=APP_HEADER)

    @app.get("/api/history")
    async def history(request: Request, day: Annotated[date, Query(alias="date")]):
        current = datetime.now(NBA_ZONE).date()
        if day > current:
            raise HTTPException(status_code=422, detail="Choose a date on or before today in Eastern Time.")
        state = request.app.state
        feed = state.tracker if isinstance(state.tracker, EspnTracker) else state.espn_history_feed
        data = await state.history.find(day, feed)
        return JSONResponse({
            **data, "mode": "espn", "date": day.isoformat(), "calendarDate": current.isoformat(),
            "changes": state.archive.load(day),
        }, headers=APP_HEADER)

    @app.get("/api/averages/{player_id}")
    async def averages(request: Request, player_id: Annotated[str, RoutePath(pattern=r"^[0-9]{1,12}$")]):
        data = await request.app.state.averages.lookup(request.app.state.tracker.mode, player_id)
        return JSONResponse(data, headers=APP_HEADER)

    @app.get("/api/recent-games/{player_id}")
    async def recent_games(request: Request, player_id: Annotated[str, RoutePath(pattern=r"^[0-9]{1,12}$")],
                           exclude: Annotated[str | None, Query(pattern=r"^[0-9]{1,12}$")] = None):
        data = await request.app.state.recent_games.find(request.app.state.tracker.mode, player_id, exclude)
        return JSONResponse(data, headers=APP_HEADER)

    @app.get("/api/stat-changes/stream")
    async def stat_change_stream(request: Request):
        return StreamingResponse(change_events(request.app), media_type="text/event-stream",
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


def existing_app(port, source):
    try:
        with httpx.Client(timeout=0.7, trust_env=False) as client:
            response = client.get(f"http://127.0.0.1:{port}/api/health")
            if not response.is_success or response.headers.get("X-Local-App") != APP_HEADER["X-Local-App"]:
                return False
            health = response.json()
            return health.get("source") == source and health.get("version") == APP_VERSION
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
    parser.add_argument("--port", type=int, default=8001)
    parser.add_argument("--source", choices=("auto", "nba", "espn"), default="auto")
    parser.add_argument("--open", action="store_true", help="Open the server in installed Chrome")
    parser.add_argument("--demo", action="store_true", help="Open the labeled fixture preview")
    args = parser.parse_args()
    if not 0 <= args.port <= 65535:
        parser.error("--port must be between 0 and 65535")

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            listener.bind(("127.0.0.1", args.port))
        except OSError:
            if args.open and existing_app(args.port, args.source):
                open_chrome(f"http://127.0.0.1:{args.port}/" + ("?demo=1" if args.demo else ""))
                return
            listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        print(f"NBA Live Tracker | http://127.0.0.1:{port}/", flush=True)
        if args.open:
            threading.Thread(target=open_when_ready, args=(port, args.source, args.demo), daemon=True).start()
        config = uvicorn.Config(create_app(args.source), host="127.0.0.1", port=port, access_log=False)
        uvicorn.Server(config).run(sockets=[listener])


if __name__ == "__main__":
    main()
