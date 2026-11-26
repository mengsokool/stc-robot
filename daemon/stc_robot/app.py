"""FastAPI app: serves the kiosk UI, the media files, a state WebSocket, and a
narrow proxy to STC Link's live agent API (so the robot/kiosk token stays on the daemon).

With stc_link.robot_token set, posters and some settings come from STC Link (see sync.py
and remote_config.py) and a heartbeat reports the robot's status back."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import logging
import time
from collections import deque
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from . import __version__
from .base import BaseLink
from .config import Config
from .heartbeat import build_payload, send_heartbeat
from .realtime import RealtimeListener
from .media import scan_playlist
from .presence import Detection, PresenceWorker
from .remote_config import RemoteConfig
from .state import Command, RobotState, Timing
from .sync import MediaSync

log = logging.getLogger(__name__)

# Only the endpoints the live agent UI needs, with the methods it uses.
PROXY_ROUTES: dict[str, set[str]] = {
    "live-token": {"POST"},
    "live-instructions": {"POST"},
    "live-tools": {"GET", "POST"},
    "live-config": {"GET"},
}


def _pick(remote, local):
    return local if remote is None else remote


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
        # The detector reads this copy, so remote config can change it without touching
        # config.presence, which stays the config.toml baseline to fall back to.
        self.presence_config = dataclasses.replace(p)
        self.remote = RemoteConfig()
        self.clients: set[WebSocket] = set()
        self.playlist: list[dict] = []
        self.last_detection: Detection | None = None
        self.presence_error: str | None = None
        self.media_sync_error: str | None = None
        self._recent: deque[bool] = deque(maxlen=3)

    # --- remote config overlay (manifest values win over config.toml) ---------------

    def apply_remote_config(self, remote: RemoteConfig) -> None:
        if remote != self.remote:
            changed = {k: v for k, v in dataclasses.asdict(remote).items() if v is not None}
            log.info("remote config: %s", changed)
        self.remote = remote
        p = self.config.presence
        t = self.state.timing  # read by RobotState.tick, so changes apply on the next tick
        t.dwell_seconds = _pick(remote.dwell_seconds, p.dwell_seconds)
        t.absent_seconds = _pick(remote.absent_seconds, p.absent_seconds)
        t.cooldown_seconds = _pick(remote.cooldown_seconds, p.cooldown_seconds)
        # Read per frame by the detector thread; a float assignment is atomic.
        self.presence_config.min_face_width_ratio = _pick(remote.min_face_width_ratio, p.min_face_width_ratio)

    @property
    def image_seconds(self) -> float:
        return _pick(self.remote.image_seconds, self.config.media.image_seconds)

    @property
    def barge_in(self) -> str:
        return _pick(self.remote.barge_in, self.config.agent.barge_in)

    @property
    def barge_in_min_rms(self) -> float:
        return _pick(self.remote.barge_in_min_rms, self.config.agent.barge_in_min_rms)

    async def set_playlist(self, playlist: list[dict], source: str) -> None:
        if playlist != self.playlist:
            self.playlist = playlist
            log.info("playlist: %d item(s) from %s", len(playlist), source)
            await self.broadcast({"type": "playlist", "items": playlist})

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
    started_at = time.monotonic()
    robot_token = config.stc_link.robot_token
    # Robot-token clients exist only in STC Link mode. Downloads use a separate client with
    # no token: media URLs point at public storage, which must never receive it.
    robot_api = (
        httpx.AsyncClient(
            base_url=config.stc_link.base_url,
            headers={"X-Robot-Token": robot_token},
            timeout=httpx.Timeout(20, connect=10),
        )
        if robot_token
        else None
    )
    downloads = (
        httpx.AsyncClient(timeout=httpx.Timeout(60, connect=10), follow_redirects=True) if robot_token else None
    )
    sync = MediaSync(config.media.dir, robot_api, downloads) if robot_api and downloads else None
    # Set by a realtime signal from STC Link: re-fetch the manifest now instead of at the next poll.
    sync_now = asyncio.Event()
    realtime = RealtimeListener(robot_api, sync_now.set) if robot_api else None

    async def tick_loop() -> None:
        while True:
            await asyncio.sleep(0.5)
            await hub.tick()
            if worker and worker.error and hub.presence_error != worker.error:
                hub.presence_error = worker.error
                await hub.broadcast({"type": "state", "state": hub.snapshot()})

    async def media_loop() -> None:
        # Local-folder mode (no robot token): unchanged from phase 1.
        while True:
            playlist = scan_playlist(config.media.dir, config.media.image_seconds)
            await hub.set_playlist(playlist, str(config.media.dir))
            await asyncio.sleep(config.media.rescan_seconds)

    async def publish_sync() -> None:
        assert sync is not None
        hub.apply_remote_config(sync.remote)
        hub.media_sync_error = sync.error
        await hub.set_playlist(sync.playlist(hub.image_seconds), "STC Link")

    async def sync_loop() -> None:
        assert sync is not None
        # Play the cached posters right away, even if STC Link is unreachable after a reboot.
        if sync.load_saved():
            await publish_sync()
        while True:
            sync_now.clear()
            await sync.sync_once()
            await publish_sync()
            # Wait for the next poll, or wake early on a realtime signal.
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(sync_now.wait(), timeout=config.media.sync_seconds)

    async def heartbeat_loop() -> None:
        assert robot_api is not None
        # Regular heartbeat, plus an immediate one (at most every 2s) when something the
        # dashboard shows changes: a visitor appears/leaves, a conversation starts/ends, an error.
        def visible(snapshot: dict) -> tuple:
            return (snapshot.get("mode"), snapshot.get("personPresent"), snapshot.get("sessionActive"),
                    snapshot.get("presenceError"), len(hub.playlist), hub.media_sync_error)

        last_sent_at = 0.0
        last_visible: tuple | None = None
        while True:
            snapshot = hub.snapshot()
            now = time.monotonic()
            changed = visible(snapshot) != last_visible
            due = now - last_sent_at >= config.stc_link.heartbeat_seconds
            if due or (changed and now - last_sent_at >= 2):
                payload = build_payload(
                    __version__, snapshot, len(hub.playlist), hub.media_sync_error, now - started_at,
                )
                await send_heartbeat(robot_api, payload)
                last_sent_at, last_visible = now, visible(snapshot)
            await asyncio.sleep(0.5)

    # ESP32 base controller (motors + distance sensors), if this robot has one.
    base = BaseLink(config.base.port, config.base.baud) if config.base.port.strip().lower() != "none" else None

    async def base_loop() -> None:
        assert base is not None
        while True:
            base.tick()  # resends the drive command while moving (firmware watchdog: 300 ms)
            await asyncio.sleep(0.1)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        nonlocal worker
        loop = asyncio.get_running_loop()
        config.media.dir.mkdir(parents=True, exist_ok=True)
        if config.presence.camera.strip().lower() != "none":
            worker = PresenceWorker(
                hub.presence_config,
                lambda det: asyncio.run_coroutine_threadsafe(hub.on_detection(det), loop),
            )
            worker.start()
        tasks = [asyncio.create_task(tick_loop())]
        if base:
            base.start()
            tasks.append(asyncio.create_task(base_loop()))
        if sync:
            log.info("posters and remote config come from STC Link (robot token set)")
            tasks += [asyncio.create_task(sync_loop()), asyncio.create_task(heartbeat_loop())]
            if realtime:
                tasks.append(asyncio.create_task(realtime.run()))
        else:
            tasks.append(asyncio.create_task(media_loop()))
            if config.stc_link.kiosk_token:
                log.info("no robot token: playing the local media folder; live agent uses the kiosk token")
            else:
                log.warning("stc_link.robot_token and kiosk_token are empty: the live agent cannot connect")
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
            if base:
                await asyncio.to_thread(base.stop)
            await http.aclose()
            for client in (robot_api, downloads):
                if client:
                    await client.aclose()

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
            "bargeIn": hub.barge_in,
            "bargeInMinRms": hub.barge_in_min_rms,
            # The poster screen counts down to the greeting with this.
            "dwellSeconds": hub.state.timing.dwell_seconds,
            # Name kept for the UI; it only drives the "no token" warning.
            "hasKioskToken": bool(config.stc_link.robot_token or config.stc_link.kiosk_token),
        }

    @app.get("/api/robot/state")
    async def robot_state() -> dict:
        return {
            "version": __version__,
            "state": hub.snapshot(),
            "playlist": hub.playlist,
            "mediaSource": "stc_link" if sync else "local",
            "mediaSyncError": hub.media_sync_error,
            "base": base.state.snapshot() if base else None,
        }

    @app.post("/api/robot/estop")
    async def robot_estop(request: Request) -> dict:
        """Latch or release the motor E-stop on the ESP32 (local only: the server binds 127.0.0.1)."""
        if not base:
            raise HTTPException(404, "no base controller configured")
        body = await request.json()
        base.set_estop(bool(body.get("on", True)))
        return {"base": base.state.snapshot()}

    @app.post("/api/debug/drive")
    async def debug_drive(request: Request) -> dict:
        """Manual driving for bring-up: {"v": m/s, "w": rad/s}. Moves for 0.5 s per call,
        so a client must keep calling (release the key = robot stops)."""
        if not config.server.debug or not base:
            raise HTTPException(404)
        body = await request.json()
        v, w = float(body.get("v", 0)), float(body.get("w", 0))
        if v == 0 and w == 0:
            base.halt()
        else:
            base.set_velocity(v, w, hold_seconds=0.5)
        return {"base": base.state.snapshot()}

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
        # STC Link accepts the robot token in place of the kiosk token; kiosk is the old fallback.
        if config.stc_link.robot_token:
            headers = {"X-Robot-Token": config.stc_link.robot_token}
        elif config.stc_link.kiosk_token:
            headers = {"X-Kiosk-Token": config.stc_link.kiosk_token}
        else:
            return JSONResponse({"error": "Robot has no STC Link token configured"}, 503)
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
