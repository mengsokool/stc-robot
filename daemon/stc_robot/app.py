"""FastAPI app: serves the kiosk UI, the media files, a state WebSocket, and a
narrow proxy to STC Link's live agent API (so the kiosk token stays on the daemon)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from collections import deque
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from .config import Config
from .media import scan_playlist
from .presence import Detection, PresenceWorker
from .state import Command, RobotState, Timing

log = logging.getLogger(__name__)

# Only the endpoints the live agent UI needs, with the methods it uses.
PROXY_ROUTES: dict[str, set[str]] = {
    "live-token": {"POST"},
    "live-instructions": {"POST"},
    "live-tools": {"GET", "POST"},
    "live-config": {"GET"},
}


class Hub:
    """Owns the state machine and fans state out to connected UI clients."""

    def __init__(self, config: Config):
        p = config.presence
        self.config = config
        self.state = RobotState(
            timing=Timing(
                dwell_seconds=p.dwell_seconds,
                absent_seconds=p.absent_seconds,
                cooldown_seconds=p.cooldown_seconds,
                session_start_timeout_seconds=p.session_start_timeout_seconds,
            ),
            mode_since=time.monotonic(),
        )
        self.clients: set[WebSocket] = set()
        self.playlist: list[dict] = []
        self.last_detection: Detection | None = None
        self.presence_error: str | None = None
        self._recent: deque[bool] = deque(maxlen=3)

    def snapshot(self) -> dict:
        now = time.monotonic()
        snap = self.state.snapshot(now)
        snap["faces"] = self.last_detection.faces if self.last_detection else 0
        snap["presenceError"] = self.presence_error
        return snap

    async def broadcast(self, message: dict) -> None:
        data = json.dumps(message, ensure_ascii=False)
        dead = []
        for ws in self.clients:
            try:
                await ws.send_text(data)
            except Exception:  # noqa: BLE001 - drop clients that went away
                dead.append(ws)
        for ws in dead:
            self.clients.discard(ws)

    async def _apply(self, commands: list[Command], force_state: bool = False) -> None:
        for command in commands:
            log.info("command: %s", command.value)
            await self.broadcast({"type": "command", "command": command.value})
        if commands or force_state:
            await self.broadcast({"type": "state", "state": self.snapshot()})

    async def on_detection(self, detection: Detection) -> None:
        self.last_detection = detection
        # Smooth single-frame flicker: present when 2 of the last 3 frames saw a face.
        self._recent.append(detection.present)
        present = sum(self._recent) >= 2
        changed = present != self.state.person_present
        await self._apply(self.state.on_presence(present, time.monotonic()), force_state=changed)

    async def on_client_message(self, message: dict) -> None:
        now = time.monotonic()
        kind = message.get("type")
        if kind == "session_started":
            commands = self.state.on_session_started(now)
        elif kind == "session_ended":
            commands = self.state.on_session_ended(now)
        elif kind == "manual_start":
            commands = self.state.on_manual_start(now)
        else:
            return
        await self._apply(commands, force_state=True)

    async def tick(self) -> None:
        before = self.state.mode
        commands = self.state.tick(time.monotonic())
        await self._apply(commands, force_state=self.state.mode is not before)


def create_app(config: Config) -> FastAPI:
    hub = Hub(config)
    http = httpx.AsyncClient(base_url=config.stc_link.base_url, timeout=60)
    worker: PresenceWorker | None = None

    async def tick_loop() -> None:
        while True:
            await asyncio.sleep(0.5)
            await hub.tick()
            if worker and worker.error and hub.presence_error != worker.error:
                hub.presence_error = worker.error
                await hub.broadcast({"type": "state", "state": hub.snapshot()})

    async def media_loop() -> None:
        while True:
            playlist = scan_playlist(config.media.dir, config.media.image_seconds)
            if playlist != hub.playlist:
                hub.playlist = playlist
                log.info("playlist: %d item(s) from %s", len(playlist), config.media.dir)
                await hub.broadcast({"type": "playlist", "items": playlist})
            await asyncio.sleep(config.media.rescan_seconds)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        nonlocal worker
        loop = asyncio.get_running_loop()
        config.media.dir.mkdir(parents=True, exist_ok=True)
        if config.presence.camera.strip().lower() != "none":
            worker = PresenceWorker(
                config.presence,
                lambda det: asyncio.run_coroutine_threadsafe(hub.on_detection(det), loop),
            )
            worker.start()
        tasks = [asyncio.create_task(tick_loop()), asyncio.create_task(media_loop())]
        if not config.stc_link.kiosk_token:
            log.warning("stc_link.kiosk_token is empty: the live agent cannot connect")
        try:
            yield
        finally:
            for task in tasks:
                task.cancel()
            for task in tasks:
                with contextlib.suppress(asyncio.CancelledError):
                    await task
            if worker:
                worker.stop()
            await http.aclose()

    app = FastAPI(title="STC Robot", lifespan=lifespan)
    app.state.hub = hub

    @app.get("/api/robot/config")
    async def robot_config() -> dict:
        a = config.agent
        return {
            "agentName": a.agent_name,
            "visitorType": a.visitor_type,
            "voiceName": a.voice_name,
            "model": a.model,
            "bargeIn": a.barge_in,
            "bargeInMinRms": a.barge_in_min_rms,
            "hasKioskToken": bool(config.stc_link.kiosk_token),
        }

    @app.get("/api/robot/state")
    async def robot_state() -> dict:
        return {"state": hub.snapshot(), "playlist": hub.playlist}

    @app.post("/api/debug/presence")
    async def debug_presence(request: Request) -> dict:
        if not config.server.debug:
            raise HTTPException(404)
        body = await request.json()
        present = bool(body.get("present"))
        # Fill the smoothing window so the change takes effect immediately.
        for _ in range(3):
            await hub.on_detection(Detection(present, int(present), 0.2 if present else 0.0))
        return {"state": hub.snapshot()}

    @app.api_route("/api/agent/{name}", methods=["GET", "POST"])
    async def agent_proxy(name: str, request: Request) -> Response:
        if request.method not in PROXY_ROUTES.get(name, set()):
            raise HTTPException(404)
        if not config.stc_link.kiosk_token:
            return JSONResponse({"error": "Robot has no STC Link kiosk token configured"}, 503)
        headers = {"X-Kiosk-Token": config.stc_link.kiosk_token}
        if ct := request.headers.get("content-type"):
            headers["Content-Type"] = ct
        try:
            upstream = await http.request(
                request.method,
                f"/api/agent/{name}",
                params=request.query_params,
                content=await request.body(),
                headers=headers,
            )
        except httpx.HTTPError as err:
            log.warning("STC Link request failed: %s", err)
            return JSONResponse({"error": "Cannot reach STC Link"}, 502)
        return Response(
            upstream.content,
            status_code=upstream.status_code,
            media_type=upstream.headers.get("content-type", "application/json"),
            headers={"Cache-Control": "no-store"},
        )

    @app.websocket("/ws")
    async def ws_endpoint(ws: WebSocket) -> None:
        await ws.accept()
        hub.clients.add(ws)
        await ws.send_text(json.dumps({"type": "playlist", "items": hub.playlist}, ensure_ascii=False))
        await ws.send_text(json.dumps({"type": "state", "state": hub.snapshot()}))
        try:
            while True:
                try:
                    message = json.loads(await ws.receive_text())
                except json.JSONDecodeError:
                    continue
                if isinstance(message, dict):
                    await hub.on_client_message(message)
        except WebSocketDisconnect:
            pass
        finally:
            hub.clients.discard(ws)

    app.mount("/media", StaticFiles(directory=config.media.dir, check_dir=False), name="media")

    ui_dir = config.ui_dir
    if (ui_dir / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=ui_dir / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    async def ui(path: str) -> Response:
        candidate = (ui_dir / path).resolve()
        if path and candidate.is_file() and ui_dir.resolve() in candidate.parents:
            return FileResponse(candidate)
        index = ui_dir / "index.html"
        if not index.exists():
            return JSONResponse({"error": f"UI not built: {index} missing"}, 503)
        return FileResponse(index, headers={"Cache-Control": "no-cache"})

    return app
