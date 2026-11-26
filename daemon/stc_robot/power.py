"""Shutting the robot down (and rebooting) safely.

The robot has one power button and a self-holding main relay on the ESP32 (firmware/
src/power.h). Shutdown, from the screen's settings menu or a long press on the button:

    1. tell the UI (it shows the goodbye screen) and stop moving
    2. tell the ESP32 "poweroff": it disables the motors and starts its safety timeout
    3. systemctl poweroff on the Pi
    4. the Pi halts; dtoverlay=gpio-poweroff raises GPIO26; the ESP32 sees it and opens
       the main relay a few seconds later: the whole robot is off

If step 3 is refused, the ESP32's shutdown is cancelled so it never cuts a running Pi.
"""

from __future__ import annotations

import asyncio
import logging
import sys
from typing import Awaitable, Callable

from .base import BaseLink

log = logging.getLogger(__name__)

Broadcast = Callable[[dict], Awaitable[None]]


async def run_system(action: str) -> tuple[bool, str]:
    """`sudo -n systemctl poweroff|reboot` (install.sh allows exactly these without a password)."""
    try:
        proc = await asyncio.create_subprocess_exec(
            "sudo", "-n", "systemctl", action,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        )
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=20)
    except (OSError, asyncio.TimeoutError) as err:
        return False, str(err)
    return proc.returncode == 0, out.decode(errors="replace").strip()


class PowerManager:
    def __init__(self, base: BaseLink | None, broadcast: Broadcast, *, real_system: bool,
                 system: Callable[[str], Awaitable[tuple[bool, str]]] = run_system,
                 ui_grace_seconds: float = 2.0):
        self.base = base
        self.broadcast = broadcast
        # False on a PC / in the simulator: never power the development machine off.
        self.real_system = real_system and sys.platform.startswith("linux")
        self.system = system
        self.ui_grace_seconds = ui_grace_seconds
        self.state = "on"       # on | shutting_down | rebooting
        self.reason: str | None = None
        self.error: str | None = None

    def snapshot(self) -> dict:
        return {"state": self.state, "reason": self.reason, "error": self.error}

    async def shutdown(self, reason: str) -> bool:
        return await self._go("poweroff", "shutting_down", reason)

    async def reboot(self, reason: str) -> bool:
        return await self._go("reboot", "rebooting", reason)

    async def _go(self, action: str, state: str, reason: str) -> bool:
        if self.state != "on":
            return False
        self.state, self.reason, self.error = state, reason, None
        log.warning("%s requested (%s)", action, reason)
        await self.broadcast({"type": "power", **self.snapshot()})
        if self.base:
            self.base.halt()
            if action == "poweroff":
                self.base.poweroff()
        await asyncio.sleep(self.ui_grace_seconds)  # let the UI end the session and say goodbye

        if not self.real_system:
            log.warning("not on the robot's Pi (or simulator): skipping 'systemctl %s'", action)
            ok, detail = True, "simulated"
        else:
            ok, detail = await self.system(action)
        if ok:
            return True

        log.error("systemctl %s failed: %s", action, detail)
        if self.base and action == "poweroff":
            self.base.send({"cmd": "poweroff", "cancel": True})  # never cut a running Pi
        self.state, self.error = "on", f"ปิดเครื่องไม่สำเร็จ: {detail or 'permission denied'}"
        await self.broadcast({"type": "power", **self.snapshot()})
        return False
