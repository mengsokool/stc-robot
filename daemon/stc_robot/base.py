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
DRIVE_RESEND_SECONDS = 0.1  # firmware stops after 300 ms without a drive command
TELEMETRY_STALE_SECONDS = 1.0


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
    halt_pin: bool | None = None   # Pi "halted" signal wired to the ESP32
    power_button: bool | None = None
    telemetry: dict = field(default_factory=dict)
    telemetry_at: float = 0.0
    last_error: str | None = None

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
            "ultrasonicMm": t.get("us"),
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
        self._target = (0.0, 0.0)
        self._target_until = 0.0
        self._last_sent_moving = False
        # Called from the reader thread with "button" and "power" messages.
        self.on_event: Callable[[dict], None] | None = None

    # ------------------------------------------------------------ lifecycle
    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="base-link", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self.send({"cmd": "stop"})
        if self._thread:
            self._thread.join(timeout=2)
        self._close()

    # ------------------------------------------------------------ commands
    def set_velocity(self, v: float, w: float, hold_seconds: float = 0.5) -> None:
        """Ask for (v, w) for `hold_seconds`; call again to keep moving (dead-man style)."""
        self._target = (float(v), float(w))
        self._target_until = time.monotonic() + max(0.0, hold_seconds)

    def halt(self) -> None:
        self._target = (0.0, 0.0)
        self._target_until = 0.0
        self.send({"cmd": "stop"})

    def set_estop(self, on: bool) -> None:
        if on:
            self._target_until = 0.0
        self.send({"cmd": "estop", "on": bool(on)})

    def poweroff(self) -> bool:
        """Tell the ESP32 the Pi is about to shut down: it stops the motors and opens the
        main relay once the Pi reports it has halted (or after its timeout)."""
        self._target_until = 0.0
        return self.send({"cmd": "poweroff"})

    def tick(self) -> None:
        """Call at ~10 Hz from the event loop: resends the drive command while moving."""
        now = time.monotonic()
        moving = now < self._target_until and self._target != (0.0, 0.0)
        if moving:
            v, w = self._target
            self.send({"cmd": "drive", "v": round(v, 3), "w": round(w, 3)})
        elif self._last_sent_moving:
            self.send({"cmd": "drive", "v": 0, "w": 0})
        self._last_sent_moving = moving

    def send(self, msg: dict) -> bool:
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
            if not raw:
                continue
            msg = parse_line(raw.decode("utf-8", errors="replace"))
            if msg:
                self.handle(msg)

    def handle(self, msg: dict) -> None:
        kind = msg.get("t")
        if kind == "tel":
            self.state.telemetry = msg
            self.state.telemetry_at = time.monotonic()
        elif kind == "hello":
            self.state.firmware = msg.get("fw")
            self.state.tof_ok = list(msg.get("tof") or [])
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
