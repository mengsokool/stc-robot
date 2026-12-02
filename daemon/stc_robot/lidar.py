"""YDLIDAR X2 / X4 driver (USB adapter board, CP210x serial).

Both models stream the same packet format (YDLIDAR X4 development manual):

    AA 55 | CT | LSN | FSA (2) | LSA (2) | CS (2) | LSN x Si (2)      all little-endian

    CT bit 0     1 = first packet of a new rotation ("zero packet")
    LSN          number of samples in this packet
    FSA / LSA    start / end angle: (value >> 1) / 64 degrees
    Si           distance: Si / 4 mm (0 = no return)
    CS           XOR of every 16-bit word in the packet except CS itself

Angles in between are interpolated, then corrected for the offset between the laser
and the camera of the triangulation sensor:
    AngCorrect = atan(21.8 * (155.3 - d) / (155.3 * d))   (degrees, d in mm)

    X4: 128000 baud, needs the start command (A5 60); the motor runs from DTR.
    X2: 115200 baud, streams on its own as soon as it has power.

The sensor turns clockwise; scans are delivered in the robot frame used everywhere else
in the daemon: x forward, y left, angles counter-clockwise from the front, radians.
"""

from __future__ import annotations

import logging
import math
import threading
import time
from dataclasses import dataclass, field

log = logging.getLogger(__name__)

CP210X_VID, CP210X_PID = 0x10C4, 0xEA60  # the USB-UART chip on YDLIDAR adapter boards
BAUD = {"x4": 128000, "x2": 115200}
CMD_START_SCAN = b"\xa5\x60"
CMD_STOP_SCAN = b"\xa5\x65"
HEADER = b"\xaa\x55"
HEADER_WORD = 0x55AA
PACKET_HEAD = 10  # bytes before the samples
SCAN_STALE_SECONDS = 0.6


@dataclass
class Scan:
    """One full rotation in the robot frame. `angles` in radians (CCW, 0 = forward),
    `ranges` in metres, already filtered to valid returns."""

    t: float
    angles: list[float]
    ranges: list[float]
    # Angles of returns closer than min_range: the robot's own body, or something covering the
    # sensor. They are not obstacles, but the LiDAR sees nothing behind them.
    near: list[float] = field(default_factory=list)

    def points(self) -> list[tuple[float, float]]:
        return [(r * math.cos(a), r * math.sin(a)) for a, r in zip(self.angles, self.ranges)]


def checksum(packet: bytes) -> int:
    """XOR of the 16-bit words of a packet, skipping the CS field (bytes 8-9)."""
    cs = 0
    for i in range(0, len(packet) - 1, 2):
        if i == 8:
            continue
        cs ^= packet[i] | (packet[i + 1] << 8)
    return cs


def _correction_deg(dist_mm: float) -> float:
    if dist_mm <= 0:
        return 0.0
    return math.degrees(math.atan(21.8 * (155.3 - dist_mm) / (155.3 * dist_mm)))


def decode_packet(packet: bytes) -> tuple[bool, list[tuple[float, float]]]:
    """Returns (is_zero_packet, [(sensor_angle_deg, dist_mm), ...]) for a packet whose
    checksum is already verified. Sensor angles are clockwise, 0..360."""
    ct, lsn = packet[2], packet[3]
    fsa = ((packet[4] | packet[5] << 8) >> 1) / 64.0
    lsa = ((packet[6] | packet[7] << 8) >> 1) / 64.0
    diff = lsa - fsa
    if diff < 0:
        diff += 360.0
    samples = []
    for i in range(lsn):
        raw = packet[PACKET_HEAD + 2 * i] | packet[PACKET_HEAD + 2 * i + 1] << 8
        dist = raw / 4.0
        angle = fsa + (diff / (lsn - 1) * i if lsn > 1 else 0.0)
        angle = (angle + _correction_deg(dist)) % 360.0
        samples.append((angle, dist))
    return bool(ct & 0x01), samples


class ScanAssembler:
    """Feed raw serial bytes; returns finished rotations. Pure: no I/O, no clock of its own."""

    def __init__(self, *, angle_offset_deg: float = 0.0, clockwise: bool = True,
                 min_range_m: float = 0.12, max_range_m: float = 8.0, min_points: int = 30):
        self.angle_offset = math.radians(angle_offset_deg)
        self.sign = -1.0 if clockwise else 1.0
        self.min_range = min_range_m
        self.max_range = max_range_m
        self.min_points = min_points
        self._buf = bytearray()
        self._angles: list[float] = []
        self._ranges: list[float] = []
        self._near: list[float] = []
        self.bad_packets = 0
        self.packets = 0

    def feed(self, data: bytes, now: float) -> list[Scan]:
        self._buf += data
        scans: list[Scan] = []
        while True:
            start = self._buf.find(HEADER)
            if start < 0:
                # Keep a trailing 0xAA: it may be the first half of the next header.
                del self._buf[: max(0, len(self._buf) - 1)]
                return scans
            if start:
                del self._buf[:start]  # command responses, line noise
            if len(self._buf) < PACKET_HEAD:
                return scans
            lsn = self._buf[3]
            size = PACKET_HEAD + 2 * lsn
            if lsn == 0:
                del self._buf[:2]
                continue
            if len(self._buf) < size:
                return scans
            packet = bytes(self._buf[:size])
            cs = packet[8] | packet[9] << 8
            if checksum(packet) != cs:
                self.bad_packets += 1
                del self._buf[:2]  # resync on the next header
                continue
            del self._buf[:size]
            self.packets += 1
            zero, samples = decode_packet(packet)
            if zero:
                if len(self._ranges) >= self.min_points:
                    scans.append(Scan(now, self._angles, self._ranges, self._near))
                self._angles, self._ranges, self._near = [], [], []
            for angle_deg, dist_mm in samples:
                r = dist_mm / 1000.0
                if not 0 < r <= self.max_range:
                    continue
                a = self.sign * math.radians(angle_deg) + self.angle_offset
                a = math.atan2(math.sin(a), math.cos(a))  # wrap to -pi..pi
                if r < self.min_range:
                    self._near.append(a)
                    continue
                self._angles.append(a)
                self._ranges.append(r)


@dataclass
class LidarState:
    connected: bool = False
    port: str | None = None
    model: str = "x4"
    scan_hz: float = 0.0
    points: int = 0
    bad_packets: int = 0
    last_error: str | None = None
    scan_at: float = 0.0

    def snapshot(self) -> dict:
        fresh = self.connected and time.monotonic() - self.scan_at < SCAN_STALE_SECONDS
        return {
            "connected": self.connected,
            "scanning": fresh,
            "model": self.model,
            "port": self.port,
            "scanHz": round(self.scan_hz, 1) if fresh else 0.0,
            "points": self.points if fresh else 0,
            "badPackets": self.bad_packets,
            "error": self.last_error,
        }


def find_port(spec: str) -> str | None:
    """"auto" = first CP210x USB-UART (the YDLIDAR adapter board), else a port name."""
    if spec != "auto":
        return spec
    from serial.tools import list_ports

    for port in list_ports.comports():
        if port.vid == CP210X_VID and port.pid == CP210X_PID:
            return port.device
    return None


@dataclass
class LidarConfigView:
    model: str = "x4"
    port: str = "auto"
    baud: int = 0
    angle_offset_deg: float = 0.0
    clockwise: bool = True
    min_range_m: float = 0.12
    max_range_m: float = 8.0


class LidarLink:
    """Reads the LiDAR in a background thread; `latest()` returns the newest full scan."""

    def __init__(self, cfg: LidarConfigView):
        self.cfg = cfg
        self.state = LidarState(model=cfg.model)
        self._serial = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._scan: Scan | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="lidar", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)
        self._close()

    def latest(self) -> Scan | None:
        with self._lock:
            scan = self._scan
        if scan is None or time.monotonic() - scan.t > SCAN_STALE_SECONDS:
            return None
        return scan

    # ------------------------------------------------------------ thread
    def _run(self) -> None:
        backoff = 1.0
        while not self._stop.is_set():
            try:
                port = find_port(self.cfg.port)
                if not port:
                    self.state.last_error = "LiDAR not found on USB (CP210x adapter)"
                    self._stop.wait(backoff)
                    backoff = min(backoff * 2, 10)
                    continue
                self._open(port)
                backoff = 1.0
                self._read_loop()
            except Exception as err:  # noqa: BLE001 - unplugged, permission, etc.
                self.state.last_error = str(err)
                log.warning("lidar error: %s", err)
            finally:
                self._close()
            self._stop.wait(backoff)

    def _open(self, port: str) -> None:
        import serial

        baud = self.cfg.baud or BAUD.get(self.cfg.model, 128000)
        ser = serial.Serial(port, baud, timeout=0.2)
        ser.dtr = True  # X4 adapter: DTR switches the scan motor on
        self._serial = ser
        if self.cfg.model == "x4":
            ser.write(CMD_STOP_SCAN)
            time.sleep(0.05)
            ser.reset_input_buffer()
            ser.write(CMD_START_SCAN)
        self.state.connected = True
        self.state.port = port
        self.state.last_error = None
        log.info("lidar %s connected on %s @ %d", self.cfg.model, port, baud)

    def _close(self) -> None:
        ser, self._serial = self._serial, None
        self.state.connected = False
        if ser is None:
            return
        try:
            if self.cfg.model == "x4":
                ser.write(CMD_STOP_SCAN)
            ser.dtr = False
            ser.close()
        except Exception:  # noqa: BLE001
            pass

    def _read_loop(self) -> None:
        c = self.cfg
        asm = ScanAssembler(angle_offset_deg=c.angle_offset_deg, clockwise=c.clockwise,
                            min_range_m=c.min_range_m, max_range_m=c.max_range_m)
        ser = self._serial
        last_data = time.monotonic()
        while ser is not None and not self._stop.is_set():
            data = ser.read(ser.in_waiting or 256)
            now = time.monotonic()
            if not data:
                if now - last_data > 3:
                    raise TimeoutError("no data from LiDAR (check model/baud, motor power)")
                continue
            last_data = now
            for scan in asm.feed(data, now):
                self.publish(scan)
            self.state.bad_packets = asm.bad_packets

    def publish(self, scan: Scan) -> None:
        with self._lock:
            prev = self._scan
            self._scan = scan
        if prev is not None and scan.t > prev.t:
            hz = 1.0 / (scan.t - prev.t)
            self.state.scan_hz = hz if not self.state.scan_hz else 0.8 * self.state.scan_hz + 0.2 * hz
        self.state.points = len(scan.ranges)
        self.state.scan_at = scan.t
