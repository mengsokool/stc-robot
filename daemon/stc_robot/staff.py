"""The touch screen's own API: first-time setup, the mode chooser, the PIN-locked staff
menu (power, mode, volume, Wi-Fi, Bluetooth speaker, pairing, health check).

Everything is local (the server binds 127.0.0.1). Changing anything needs a staff session
from the PIN (header X-Robot-Session), except during first-time setup and the mode
choice right after boot, which the journey allows without a PIN.

Texts returned here are shown to people as they are: plain Thai, no codes or JSON.
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys
from dataclasses import dataclass
from typing import Any, Callable

import httpx
from fastapi import FastAPI, HTTPException, Request

from . import __version__, bluetooth, wifi
from .local_state import MODES, PinGate, valid_pin
from .pairing import Pairing

log = logging.getLogger(__name__)
SESSION_HEADER = "x-robot-session"


@dataclass
class StaffContext:
    hub: Any
    config: Any
    base: Any
    lidar: Any
    power: Any
    sync: Any
    gate: PinGate
    pairing: Pairing | None
    has_camera: bool


def check(id_: str, label: str, status: str, detail: str) -> dict:
    """status: ok | warn | fail | off (not installed / not used)."""
    return {"id": id_, "label": label, "status": status, "detail": detail}


def health(ctx: StaffContext) -> dict:
    hub, base, lidar = ctx.hub, ctx.base, ctx.lidar
    checks: list[dict] = []

    token = ctx.config.stc_link.robot_token
    if not token:
        checks.append(check("stc_link", "STC Link", "fail", "ยังไม่ได้จับคู่กับ STC Link"))
    elif ctx.sync and ctx.sync.error:
        checks.append(check("stc_link", "STC Link", "warn", "ติดต่อ STC Link ไม่ได้ ใช้โปสเตอร์ที่เก็บไว้ในเครื่อง"))
    else:
        checks.append(check("stc_link", "STC Link", "ok", "เชื่อมต่อแล้ว"))

    if not ctx.has_camera:
        checks.append(check("camera", "กล้อง", "off", "ปิดไว้ในการตั้งค่า"))
    elif hub.presence_error:
        checks.append(check("camera", "กล้อง", "fail", "เปิดกล้องไม่ได้ ตรวจสอบสายกล้อง"))
    else:
        checks.append(check("camera", "กล้อง", "ok", "พร้อมมองหาผู้มาเยือน"))

    if base is None:
        checks.append(check("base", "ฐานล้อ", "off", "หุ่นตัวนี้ไม่มีฐานล้อ"))
    else:
        b = base.state.snapshot()
        if not b["connected"]:
            checks.append(check("base", "ฐานล้อ", "fail", "ไม่พบบอร์ดควบคุมล้อ ตรวจสอบสาย USB ของ ESP32"))
        else:
            checks.append(check("base", "ฐานล้อ", "warn" if b.get("estop") else "ok",
                                "หยุดฉุกเฉินอยู่" if b.get("estop") else "พร้อม"))
            tof_ok = base.state.tof_ok or []
            cliff = b.get("cliff") or []
            if not tof_ok:
                checks.append(check("cliff", "กันตกพื้นต่างระดับ", "off", "ไม่ได้ติดตั้ง"))
            elif base.state.cliff_missing():
                missing = "ซ้าย" if base.state.cliff_missing()[0] == 0 else "ขวา"
                checks.append(check("cliff", "กันตกพื้นต่างระดับ", "fail", f"เซนเซอร์ฝั่ง{missing}ไม่ตอบ"))
            elif any(cliff):
                checks.append(check("cliff", "กันตกพื้นต่างระดับ", "warn",
                                    "เห็นขอบพื้นอยู่ตอนนี้ ถ้าหุ่นอยู่บนพื้นเรียบ ให้ตั้งระยะพื้นใหม่"))
            elif unused := [n for i, n in enumerate(("ซ้าย", "ขวา")) if not base.state.cliff_in_use(i)]:
                if len(unused) == 2:
                    checks.append(check("cliff", "กันตกพื้นต่างระดับ", "off", "ปิดไว้ทั้งสองฝั่ง"))
                else:
                    checks.append(check("cliff", "กันตกพื้นต่างระดับ", "warn",
                                        f"ฝั่ง{unused[0]}ปิดไว้ กันตกฝั่งนั้นไม่ได้ อย่าเดินใกล้บันได"))
            else:
                checks.append(check("cliff", "กันตกพื้นต่างระดับ", "ok", "เห็นพื้นทั้งสองฝั่ง"))
            us = b.get("ultrasonicMm") or []
            dead = [name for name, v in zip(("หน้า", "หลัง"), us) if not isinstance(v, (int, float)) or v < 0]
            if dead and len(dead) == len(us):
                checks.append(check("ultrasonic", "เซนเซอร์ระยะหน้า/หลัง", "warn",
                                    "ยังไม่ได้ค่า (โล่งมาก หรือเซนเซอร์ไม่ทำงาน)"))
            elif dead:
                checks.append(check("ultrasonic", "เซนเซอร์ระยะหน้า/หลัง", "warn", f"ด้าน{dead[0]}ยังไม่ได้ค่า"))
            else:
                checks.append(check("ultrasonic", "เซนเซอร์ระยะหน้า/หลัง", "ok", "ทำงานทั้งสองด้าน"))
            if b.get("haltPin") is False or b.get("powerButton") is False:
                checks.append(check("power", "ระบบปิดเครื่อง", "warn",
                                    "ยังไม่ได้ต่อสายสัญญาณปิดเครื่อง จะตัดไฟตามเวลาแทน"))
            elif b.get("haltPin"):
                checks.append(check("power", "ระบบปิดเครื่อง", "ok", "พร้อม"))

    if lidar is None:
        checks.append(check("lidar", "LiDAR", "off", "ไม่ได้ติดตั้ง"))
    else:
        l = lidar.state.snapshot()
        checks.append(check("lidar", "LiDAR", "ok" if l["scanning"] else "fail",
                            "กำลังสแกน" if l["scanning"] else "ไม่ได้รับข้อมูล ตรวจสอบสาย USB ของ LiDAR"))

    by_id = {c["id"]: c["status"] for c in checks}
    roam_ready = all(by_id.get(k) == "ok" for k in ("base", "lidar")) and by_id.get("cliff") in ("ok", "warn")
    roam_reason = None
    if not roam_ready:
        roam_reason = next((c["detail"] for c in checks if c["id"] in ("base", "lidar", "cliff")
                            and c["status"] in ("fail", "off")), "อุปกรณ์สำหรับการเดินยังไม่พร้อม")
    return {"checks": checks, "roamReady": roam_ready, "roamReason": roam_reason}


def ui_snapshot(ctx: StaffContext) -> dict:
    hub, local = ctx.hub, ctx.hub.local
    h = health(ctx)
    return {
        "setupDone": local.setup_done,
        "hasPin": local.has_pin,
        "paired": bool(ctx.config.stc_link.robot_token),
        "mode": local.mode,
        "awaitingChoice": hub.awaiting_choice,
        "menuOpen": hub.menu_open,
        "volume": local.volume,
        "roamReady": h["roamReady"],
        "roamReason": h["roamReason"],
        "pinLockedSeconds": ctx.gate.locked_seconds(),
        "pairing": ctx.pairing.status.snapshot() if ctx.pairing else None,
        "wifiAvailable": wifi.available(),
        "version": __version__,
    }


def restart_daemon() -> None:
    """Re-exec ourselves so the new robot token is used everywhere (systemd keeps the PID)."""
    log.warning("restarting the daemon to use the new robot token")
    if sys.platform.startswith("linux"):
        os.execv(sys.executable, [sys.executable, "-m", "stc_robot", *sys.argv[1:]])
    log.warning("not on Linux: restart the daemon by hand")


def make_pairing(config, hub, on_change: Callable[[], None]) -> Pairing:
    client = httpx.AsyncClient(base_url=config.stc_link.base_url, timeout=httpx.Timeout(15, connect=10))

    async def on_token(token: str, name: str) -> None:
        hub.local.robot_token = token
        hub.local.save()
        on_change()
        await asyncio.sleep(2)  # let the screen show "จับคู่สำเร็จ"
        restart_daemon()

    return Pairing(client, on_token)


def register(app: FastAPI, ctx: StaffContext, push_ui: Callable[[], None]) -> None:
    hub, gate, local = ctx.hub, ctx.gate, ctx.hub.local

    def staff(request: Request) -> None:
        if ctx.config.server.debug and request.headers.get("x-debug") == "1":
            return  # the debug page's buttons
        if not gate.valid(request.headers.get(SESSION_HEADER)):
            raise HTTPException(401, "กรุณาใส่ PIN")

    def setup_or_staff(request: Request) -> None:
        if not local.setup_done:
            return
        staff(request)

    async def body(request: Request) -> dict:
        data = await request.json()
        if not isinstance(data, dict):
            raise HTTPException(400, "ข้อมูลไม่ถูกต้อง")
        return data

    @app.get("/api/robot/ui")
    async def get_ui() -> dict:
        return ui_snapshot(ctx)

    @app.get("/api/robot/health")
    async def get_health() -> dict:
        return health(ctx)

    # ---------------------------------------------------------------- mode
    @app.post("/api/robot/mode")
    async def choose_mode(request: Request) -> dict:
        if not (hub.awaiting_choice and local.setup_done):
            staff(request)
        mode = (await body(request)).get("mode")
        if mode not in MODES:
            raise HTTPException(400, "โหมดไม่ถูกต้อง")
        if mode == "roam" and not health(ctx)["roamReady"]:
            raise HTTPException(409, health(ctx)["roamReason"])
        hub.set_mode(mode)
        push_ui()
        return ui_snapshot(ctx)

    # ---------------------------------------------------------------- PIN / menu
    @app.post("/api/robot/unlock")
    async def unlock(request: Request) -> dict:
        pin = (await body(request)).get("pin")
        session = gate.unlock(pin if isinstance(pin, str) else "")
        if not session:
            locked = gate.locked_seconds()
            raise HTTPException(403, f"ใส่ PIN ผิดหลายครั้ง ลองใหม่ใน {locked} วินาที" if locked else "PIN ไม่ถูกต้อง")
        hub.menu_open = True
        hub.update_paused()
        push_ui()
        return {"session": session}

    @app.post("/api/robot/lock")
    async def lock(request: Request) -> dict:
        gate.lock(request.headers.get(SESSION_HEADER))
        hub.menu_open = False
        hub.update_paused()
        push_ui()
        return {"ok": True}

    @app.post("/api/robot/pin")
    async def set_pin(request: Request) -> dict:
        if local.has_pin:
            staff(request)
        pin = (await body(request)).get("pin")
        if not valid_pin(pin):
            raise HTTPException(400, "PIN ต้องเป็นตัวเลข 4–6 หลัก")
        local.set_pin(pin)
        push_ui()
        return {"ok": True}

    @app.post("/api/robot/setup-done")
    async def setup_done(request: Request) -> dict:
        setup_or_staff(request)
        if not local.has_pin:
            raise HTTPException(409, "ยังไม่ได้ตั้ง PIN")
        local.setup_done = True
        local.save()
        hub.awaiting_choice = True  # straight on to the mode chooser
        hub.update_paused()
        push_ui()
        return ui_snapshot(ctx)

    @app.post("/api/robot/volume")
    async def set_volume(request: Request) -> dict:
        staff(request)
        v = (await body(request)).get("volume")
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise HTTPException(400, "ค่าระดับเสียงไม่ถูกต้อง")
        local.volume = min(1.0, max(0.0, float(v)))
        local.save()
        push_ui()
        return {"volume": local.volume}

    # ---------------------------------------------------------------- power
    @app.post("/api/robot/power")
    async def robot_power(request: Request) -> dict:
        """{"action": "shutdown" | "reboot"}: answers first, then runs in the background."""
        staff(request)
        action = (await body(request)).get("action")
        if action not in ("shutdown", "reboot"):
            raise HTTPException(400, "คำสั่งไม่ถูกต้อง")
        if ctx.power.state != "on":
            raise HTTPException(409, "กำลังดำเนินการอยู่")
        run = ctx.power.shutdown if action == "shutdown" else ctx.power.reboot
        asyncio.create_task(run("screen"))
        return {"ok": True}

    @app.post("/api/robot/estop")
    async def robot_estop(request: Request) -> dict:
        """Anyone may latch the E-stop; releasing it needs staff."""
        if not ctx.base:
            raise HTTPException(404, "หุ่นตัวนี้ไม่มีฐานล้อ")
        on = bool((await body(request)).get("on", True))
        if not on:
            staff(request)
        ctx.base.set_estop(on)
        return {"base": ctx.base.state.snapshot()}

    # ---------------------------------------------------------------- Wi-Fi
    @app.get("/api/robot/wifi")
    async def wifi_list(request: Request) -> dict:
        setup_or_staff(request)
        if not wifi.available():
            return {"available": False, "networks": []}
        try:
            nets = await wifi.scan()
        except Exception as err:  # noqa: BLE001
            log.warning("wifi scan: %s", err)
            return {"available": True, "networks": [], "error": "ค้นหาเครือข่ายไม่สำเร็จ"}
        return {"available": True, "networks": [n.as_dict() for n in nets]}

    @app.post("/api/robot/wifi")
    async def wifi_connect(request: Request) -> dict:
        setup_or_staff(request)
        data = await body(request)
        ssid, password = str(data.get("ssid") or ""), str(data.get("password") or "")
        if not wifi.available():
            raise HTTPException(501, "เครื่องนี้ตั้งค่า Wi-Fi จากหน้าจอไม่ได้")
        ok, message = await wifi.connect(ssid, password)
        if not ok:
            raise HTTPException(400, message)
        return {"ok": True, "message": message}

    # ---------------------------------------------------------------- Bluetooth speaker
    @app.get("/api/robot/bluetooth")
    async def bluetooth_list(request: Request, scan: int = 0) -> dict:
        """Known speakers; ?scan=1 searches for new ones first (about 8 seconds)."""
        staff(request)
        if not bluetooth.available():
            return {"available": False, "devices": []}
        try:
            devices = await (bluetooth.scan() if scan else bluetooth.known())
        except Exception as err:  # noqa: BLE001
            log.warning("bluetooth: %s", err)
            return {"available": True, "devices": [], "error": "ค้นหาลำโพงไม่สำเร็จ"}
        connected = next((d.mac for d in devices if d.connected), "")
        if connected and not local.bt_speaker:  # paired some other way: remember it too
            local.bt_speaker = connected
            local.save()
        return {"available": True, "devices": [d.as_dict() for d in devices], "chosen": local.bt_speaker}

    @app.post("/api/robot/bluetooth")
    async def bluetooth_action(request: Request) -> dict:
        """{"mac": "AA:BB:..", "action": "connect" | "disconnect" | "forget"}"""
        staff(request)
        data = await body(request)
        mac, action = str(data.get("mac") or "").upper(), data.get("action")
        if not bluetooth.available():
            raise HTTPException(501, "เครื่องนี้ไม่มีบลูทูธ")
        if not bluetooth.valid_mac(mac) or action not in ("connect", "disconnect", "forget"):
            raise HTTPException(400, "คำสั่งไม่ถูกต้อง")
        if action == "connect":
            ok, message = await bluetooth.connect(mac)
            if not ok:
                raise HTTPException(400, message)
            local.bt_speaker = mac
        else:
            if local.bt_speaker == mac:
                local.bt_speaker = ""  # don't reconnect what staff just turned off
            await (bluetooth.disconnect(mac) if action == "disconnect" else bluetooth.forget(mac))
            message = "ตัดการเชื่อมต่อแล้ว" if action == "disconnect" else "ลบลำโพงแล้ว"
        local.save()
        return {"ok": True, "message": message}

    # ---------------------------------------------------------------- pairing
    @app.post("/api/robot/pairing")
    async def pairing_start(request: Request) -> dict:
        setup_or_staff(request)
        if not ctx.pairing:
            raise HTTPException(501, "จับคู่ไม่ได้")
        ctx.pairing.start()
        push_ui()
        return ui_snapshot(ctx)

    @app.delete("/api/robot/pairing")
    async def pairing_stop(request: Request) -> dict:
        setup_or_staff(request)
        if ctx.pairing:
            ctx.pairing.stop()
        push_ui()
        return ui_snapshot(ctx)
