"""Pairing with STC Link by a 6-digit code, so nobody has to type a robot token.

    robot  POST /api/v1/robot/pairing            -> {id, code, secret, expiresAt}
    screen shows the code; a staff member types it in STC Link (หุ่นยนต์ > จับคู่ด้วยรหัส)
    robot  GET  /api/v1/robot/pairing/{id}  (X-Pairing-Secret: secret), every few seconds
           -> {status: "pending"} | {status: "paired", token, robotName} | 410 expired

The token is created by STC Link only when the robot collects it (proving it holds the
secret), and is handed out exactly once.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from typing import Awaitable, Callable

import httpx

log = logging.getLogger(__name__)

POLL_SECONDS = 3.0


@dataclass
class PairingStatus:
    state: str = "idle"          # idle | waiting | paired | error
    code: str | None = None
    expires_at: float = 0.0      # time.time()
    robot_name: str | None = None
    error: str | None = None

    def snapshot(self) -> dict:
        return {
            "state": self.state,
            "code": self.code,
            "expiresIn": max(0, int(self.expires_at - time.time())) if self.code else 0,
            "robotName": self.robot_name,
            "error": self.error,
        }


class Pairing:
    def __init__(self, client: httpx.AsyncClient, on_token: Callable[[str, str], Awaitable[None]]):
        self.client = client  # base_url = STC Link, no token
        self.on_token = on_token
        self.status = PairingStatus()
        self._task: asyncio.Task | None = None

    def start(self) -> None:
        if self._task and not self._task.done():
            return
        self._task = asyncio.create_task(self._run())

    def stop(self) -> None:
        if self._task:
            self._task.cancel()
        self.status = PairingStatus()

    async def _run(self) -> None:
        while True:
            try:
                r = await self.client.post("/api/v1/robot/pairing")
                if r.status_code >= 400:
                    raise RuntimeError(f"HTTP {r.status_code}")
                data = r.json()
                pid, secret = data["id"], data["secret"]
                self.status = PairingStatus("waiting", data["code"], time.time() + float(data["expiresIn"]))
                log.info("pairing code %s (valid %ss)", data["code"], data["expiresIn"])
                while time.time() < self.status.expires_at:
                    await asyncio.sleep(POLL_SECONDS)
                    p = await self.client.get(f"/api/v1/robot/pairing/{pid}", headers={"X-Pairing-Secret": secret})
                    if p.status_code == 410:
                        break  # expired: get a new code
                    if p.status_code >= 400:
                        continue
                    body = p.json()
                    if body.get("status") == "paired" and str(body.get("token", "")).startswith("rbt_"):
                        self.status = PairingStatus("paired", None, 0, body.get("robotName"))
                        log.info("paired with STC Link as %r", body.get("robotName"))
                        await self.on_token(body["token"], body.get("robotName") or "")
                        return
            except asyncio.CancelledError:
                raise
            except Exception as err:  # noqa: BLE001 - offline, STC Link down: retry
                self.status = PairingStatus("error", error="ติดต่อ STC Link ไม่ได้ ตรวจสอบอินเทอร์เน็ต")
                log.warning("pairing: %s", err)
                await asyncio.sleep(5)
