"""Link to the ESP32-S3 base controller (firmware/) over USB serial.

The ESP32 owns motor safety (watchdog, obstacle stop, E-stop, motor relay); this side
only asks for a velocity and reads telemetry. Protocol: one JSON object per line.

    daemon -> ESP32  {"cmd":"drive","v":0.2,"w":0.0}  resent at 10 Hz while moving
                     {"cmd":"stop"} / {"cmd":"estop","on":true|false} / {"cmd":"ping"}
                     {"cmd":"poweroff"}  the Pi is shutting down; the ESP32 cuts the main
                                         relay once the Pi reports it has halted
    ESP32 -> daemon  {"t":"hello","fw":...,"tof":[1,1,1],"haltPin":true,"button":true}
                     {"t":"tel","v":..,"w":..,"tof":[..],"us":[..],"near":..,"estop":..,...}
                     {"t":"button","action":"press"}
                     {"t":"power","state":"shutting_down","reason":"button"|"pi_halted"|"host"}

The serial port is read in a background thread; everything else runs on the asyncio
loop. If the ESP32 is unplugged, the link keeps retrying and the firmware's own
watchdog has already stopped the motors.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Callable

log = logging.getLogger(__name__)

ESPRESSIF_USB_VID = 0x303A  # ESP32-S3 native USB
DRIVE_RESEND_SECONDS = 0.05  # firmware stops after 300 ms without a drive command
SLOW_SEND_SECONDS = 0.2      # log a gap between drive commands this long (the firmware brakes at 0.3)
TELEMETRY_STALE_SECONDS = 1.0
PING_RETRY_SECONDS = 2.0
SILENT_RESET_SECONDS = 6.0    # port open but nothing arrives: reset the board
RESET_RETRY_SECONDS = 20.0
EASE_SECONDS = 3.0  # keep asking for 0 this long, so the firmware's watchdog doesn't cut a soft stop short


def find_port(spec: str) -> str | None:
    """`spec` is "auto" (first Espressif USB device) or an explicit port name."""
    if spec != "auto":
        return spec
    from serial.tools import list_ports  # imported lazily: optional dependency

    for port in list_ports.comports():
        if port.vid == ESPRESSIF_USB_VID:
            return port.device
    return None


def parse_line(line: str) -> dict | None:
    line = line.strip()
    if not line.startswith("{"):
        return None  # boot log noise from the ESP32
    try:
        msg = json.loads(line)
    except json.JSONDecodeError:
        return None
    return msg if isinstance(msg, dict) and isinstance(msg.get("t"), str) else None


@dataclass
class BaseState:
    connected: bool = False
    port: str | None = None
    firmware: str | None = None
    tof_ok: list[int] = field(default_factory=list)
    cliff_use: list[int] = field(default_factory=list)  # 0 = reported only (firmware CLIFF_USE_*)
    cliff_side: list[int] = field(default_factory=list)  # 1 ahead of the wheels, -1 behind (fw 0.3.11+)
    halt_pin: bool | None = None   # Pi "halted" signal wired to the ESP32
    power_button: bool | None = None
    telemetry: dict = field(default_factory=dict)
    telemetry_at: float = 0.0
    last_error: str | None = None

    def cliff_in_use(self, i: int) -> bool:
        """Does cliff sensor `i` stop the robot? (Firmware before 0.3.7 uses them all.)"""
        return i >= len(self.cliff_use) or bool(self.cliff_use[i])

    def cliff_missing(self) -> list[int]:
        """Cliff sensors the robot relies on that did not answer."""
        return [i for i, ok in enumerate(self.tof_ok) if not ok and self.cliff_in_use(i)]

    def snapshot(self) -> dict:
        fresh = self.connected and time.monotonic() - self.telemetry_at < TELEMETRY_STALE_SECONDS
        t = self.telemetry if fresh else {}
        return {
            "connected": fresh,
            "port": self.port,
            "firmware": self.firmware,
            "tofOk": self.tof_ok,
            "estop": t.get("estop"),
            "nearestMm": t.get("near"),     # front ultrasonic (upper body)
            "rearMm": t.get("rear"),        # rear ultrasonic
            "cliff": t.get("cliff"),        # per cliff sensor: 1 = edge / step down (or broken)
            "tofMm": t.get("tof"),          # cliff sensors: distance to the floor
            "tofHeightMm": t.get("tofH"),   # floor under each cliff sensor vs flat floor (+ higher)
            "ultrasonicMm": t.get("us"),
            "forwardCap": t.get("cap"),     # 0..1: how much the front ultrasonic slows us down
            "speed": {"v": t.get("v"), "w": t.get("w")},
            "battery": t.get("bat"),
            "motorPower": t.get("relay"),
            "power": t.get("pwr"),
            "haltPin": self.halt_pin,
            "powerButton": self.power_button,
            "error": self.last_error,
        }


class BaseLink:
    """Owns the serial port. `target` is the velocity the daemon wants right now."""

    def __init__(self, port_spec: str = "auto", baud: int = 115200):
        self.port_spec = port_spec
        self.baud = baud
        self.state = BaseState()
        self._serial = None
        self._write_lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._sender: threading.Thread | None = None
        self._tick_lock = threading.Lock()
        self._sent_at = 0.0           # last drive command written
        self.slow_sends = 0           # gaps > SLOW_SEND_SECONDS while moving, since start
        self._target = (0.0, 0.0)
        self._target_until = 0.0
        self._brake = False
        self._ease_until = 0.0
        self._last_sent_moving = False
        self._pinged_at = 0.0
        self._heard_at = 0.0          # last message of any kind from the board
        self._reset_at = float("-inf")
        self._powering_off = False
        # Called from the reader thread with "button" and "power" messages.
        self.on_event: Callable[[dict], None] | None = None

    # ------------------------------------------------------------ lifecycle
    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="base-link", daemon=True)
        self._thread.start()
        # Drive commands go out from their own thread: on the event loop, any busy moment
        # (camera, LiDAR, web) delayed them past the firmware's 300 ms watchdog, which then
        # braked hard: a stop-go every few seconds while driving (2026-12-15).
        self._sender = threading.Thread(target=self._send_loop, name="base-drive", daemon=True)
        self._sender.start()

    def _send_loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception as err:  # noqa: BLE001 - never let the sender die
                log.warning("drive sender: %s", err)
            self._stop.wait(DRIVE_RESEND_SECONDS)

    def stop(self) -> None:
        self._stop.set()
        self.send({"cmd": "stop"})
        if self._thread:
            self._thread.join(timeout=2)
        self._close()

    # ------------------------------------------------------------ commands
    def set_velocity(self, v: float, w: float, hold_seconds: float = 0.5, brake: bool = False) -> None:
        """Ask for (v, w) for `hold_seconds`; call again to keep moving (dead-man style).
        `brake`: slow down hard instead of gently."""
        self._target = (float(v), float(w))
        self._brake = brake
        self._ease_until = 0.0
        self._target_until = time.monotonic() + max(0.0, hold_seconds)

    def ease(self, brake: bool = False) -> None:
        """Come to a stop: gently, or firmly with `brake` (still without a jolt)."""
        self._target = (0.0, 0.0)
        self._target_until = 0.0
        self._brake = brake
        self._ease_until = time.monotonic() + EASE_SECONDS

    def halt(self) -> None:
        self._target = (0.0, 0.0)
        self._target_until = 0.0
        self._ease_until = 0.0
        self.send({"cmd": "stop"})

    def set_estop(self, on: bool) -> None:
        if on:
            self._target_until = self._ease_until = 0.0
        self.send({"cmd": "estop", "on": bool(on)})

    def poweroff(self) -> bool:
        """Tell the ESP32 the Pi is about to shut down: it stops the motors and opens the
        main relay once the Pi reports it has halted (or after its timeout)."""
        self._target_until = self._ease_until = 0.0
        self._powering_off = True  # going quiet is expected from here on
        return self.send({"cmd": "poweroff"})

    def tick(self) -> None:
        """Resends the drive command while moving (the sender thread calls it at 20 Hz)."""
        with self._tick_lock:
            self._tick()

    def _tick(self) -> None:
        now = time.monotonic()
        held = now < self._target_until
        moving = held and self._target != (0.0, 0.0)
        if moving or (held and self._last_sent_moving) or now < self._ease_until:
            v, w = self._target
            msg = {"cmd": "drive", "v": round(v, 3), "w": round(w, 3)}
            if self._brake:
                msg["brake"] = True
            if self._last_sent_moving and now - self._sent_at > SLOW_SEND_SECONDS:
                self.slow_sends += 1
                log.warning("drive command %.0f ms after the last one", (now - self._sent_at) * 1000)
            t0 = time.monotonic()
            self.send(msg)
            took = time.monotonic() - t0
            if took > 0.05:
                log.warning("writing a drive command took %.0f ms", took * 1000)
            self._sent_at = now
            moving = moving or held  # still in charge: a held zero keeps the soft stop going
        elif self._last_sent_moving:
            self.send({"cmd": "drive", "v": 0, "w": 0})
        self._last_sent_moving = moving
        # Opening the port can reset the ESP32, which then misses the first ping; without its
        # hello we don't know which sensors it has, so keep asking until it answers.
        if self.state.connected and self.state.firmware is None and now - self._pinged_at >= PING_RETRY_SECONDS:
            self._pinged_at = now
            self.send({"cmd": "ping"})

    def _reset_if_silent(self, now: float) -> bool:
        """The board is on USB but says nothing (hung, or left in its bootloader at power-on):
        reset it through the USB control lines. The main relay stays on during a reset."""
        ser = self._serial
        if (ser is None or self._powering_off or now - self._heard_at < SILENT_RESET_SECONDS
                or now - self._reset_at < RESET_RETRY_SECONDS):
            return False
        self._reset_at = now
        self.state.firmware = None  # ask for its hello again
        log.warning("base controller is silent: resetting it")
        with self._write_lock:
            ser.dtr = False  # not into the bootloader
            ser.rts = True
            time.sleep(0.1)
            ser.rts = False
        return True

    def send(self, msg: dict) -> bool:
        if msg.get("cancel"):
            self._powering_off = False
        ser = self._serial
        if ser is None:
            return False
        data = (json.dumps(msg, separators=(",", ":")) + "\n").encode()
        try:
            with self._write_lock:
                ser.write(data)
            return True
        except Exception as err:  # noqa: BLE001 - port vanished: the reader thread reconnects
            self.state.last_error = f"write failed: {err}"
            return False

    # ------------------------------------------------------------ reader thread
    def _run(self) -> None:
        backoff = 1.0
        while not self._stop.is_set():
            try:
                port = find_port(self.port_spec)
                if not port:
                    self.state.last_error = "ESP32 not found on USB"
                    self._stop.wait(backoff)
                    backoff = min(backoff * 2, 10)
                    continue
                self._open(port)
                backoff = 1.0
                self.send({"cmd": "ping"})
                self._read_loop()
            except Exception as err:  # noqa: BLE001 - unplugged, permission, etc.
                self.state.last_error = str(err)
                log.warning("base link error: %s", err)
            finally:
                self._close()
            self._stop.wait(backoff)

    def _open(self, port: str) -> None:
        import serial  # optional dependency (pyserial)

        self._serial = serial.Serial(port, self.baud, timeout=0.5)
        self.state.firmware = None  # until it says hello again
        self._heard_at = time.monotonic()
        self.state.connected = True
        self.state.port = port
        self.state.last_error = None
        log.info("base controller connected on %s", port)

    def _close(self) -> None:
        ser, self._serial = self._serial, None
        self.state.connected = False
        if ser is not None:
            try:
                ser.close()
            except Exception:  # noqa: BLE001
                pass

    def _read_loop(self) -> None:
        ser = self._serial
        while ser is not None and not self._stop.is_set():
            raw = ser.readline()
            self._reset_if_silent(time.monotonic())
            if not raw:
                continue
            msg = parse_line(raw.decode("utf-8", errors="replace"))
            if msg:
                self._heard_at = time.monotonic()
                self.handle(msg)

    def handle(self, msg: dict) -> None:
        kind = msg.get("t")
        if kind == "tel":
            self.state.telemetry = msg
            self.state.telemetry_at = time.monotonic()
        elif kind == "hello":
            self.state.firmware = msg.get("fw")
            self.state.tof_ok = list(msg.get("tof") or [])
            self.state.cliff_use = list(msg.get("cliffUse") or [])
            self.state.cliff_side = [int(x) for x in (msg.get("cliffSide") or []) if isinstance(x, (int, float))]
            self.state.halt_pin = msg.get("haltPin")
            self.state.power_button = msg.get("button")
            missing = [i + 1 for i, ok in enumerate(self.state.tof_ok) if not ok]
            if missing:
                log.warning("VL53L0X not detected: #%s", ", #".join(map(str, missing)))
            log.info("base firmware %s", self.state.firmware)
        elif kind in ("button", "power"):
            log.info("base controller: %s", msg)
            if self.on_event:
                self.on_event(msg)
        elif kind == "err":
            self.state.last_error = str(msg.get("msg"))
            log.warning("base controller: %s", self.state.last_error)
