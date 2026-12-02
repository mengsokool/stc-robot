"""A small 2-D simulator so roaming can be developed and tested without the robot.

    [lidar] model = "sim"   and   [base] port = "sim"

SimWorld holds a room with furniture and a couple of wandering "visitors", integrates the
robot's motion like the ESP32 firmware does (acceleration limit, 300 ms command watchdog,
forward stop distance), and ray-casts LiDAR scans. SimLidar / SimBase wrap it with the
same interfaces as LidarLink / BaseLink, so the rest of the daemon can't tell the difference.
"""

from __future__ import annotations

import math
import random
import threading
import time
from dataclasses import dataclass, field

from .base import BaseLink
from .lidar import LidarState, Scan

Segment = tuple[float, float, float, float]
Rect = tuple[float, float, float, float]  # x0, y0, x1, y1: floor drops away (LiDAR can't see it)

# Cliff sensor spots (robot frame): ahead of each wheel; wheel contact points behind them.
CLIFF_SPOTS = ((0.30, 0.18), (0.30, -0.18))   # left, right
WHEELS = ((0.0, 0.18), (0.0, -0.18))


@dataclass
class Circle:
    x: float
    y: float
    r: float
    vx: float = 0.0
    vy: float = 0.0


def default_room() -> tuple[list[Segment], list[Circle], list[Rect]]:
    """An 8 x 6 m hall with a table, a pillar, a poster stand, two walking visitors and a
    step down (stairs) along the left wall that the LiDAR can't see."""
    w, h = 8.0, 6.0
    segs: list[Segment] = [(0, 0, w, 0), (w, 0, w, h), (w, h, 0, h), (0, h, 0, 0)]

    def box(x0: float, y0: float, x1: float, y1: float) -> None:
        segs.extend([(x0, y0, x1, y0), (x1, y0, x1, y1), (x1, y1, x0, y1), (x0, y1, x0, y0)])

    box(5.0, 3.5, 6.6, 4.3)   # registration table
    box(1.2, 4.6, 1.5, 5.4)   # poster stand
    circles = [
        Circle(3.0, 2.0, 0.25),                     # pillar
        Circle(6.0, 1.5, 0.22, vx=-0.35, vy=0.1),   # visitor
        Circle(2.0, 3.5, 0.22, vx=0.25, vy=-0.2),   # visitor
    ]
    holes = [(0.0, 2.2, 1.0, 3.8)]                 # stairs going down
    return segs, circles, holes


def _ray_segment(ox: float, oy: float, dx: float, dy: float, s: Segment) -> float | None:
    x1, y1, x2, y2 = s
    ex, ey = x2 - x1, y2 - y1
    den = dx * ey - dy * ex
    if abs(den) < 1e-12:
        return None
    t = ((x1 - ox) * ey - (y1 - oy) * ex) / den
    u = ((x1 - ox) * dy - (y1 - oy) * dx) / den
    return t if t > 0 and 0 <= u <= 1 else None


def _ray_circle(ox: float, oy: float, dx: float, dy: float, c: Circle) -> float | None:
    fx, fy = ox - c.x, oy - c.y
    b = fx * dx + fy * dy
    disc = b * b - (fx * fx + fy * fy - c.r * c.r)
    if disc < 0:
        return None
    t = -b - math.sqrt(disc)
    return t if t > 0 else None


@dataclass
class SimWorld:
    segments: list[Segment] = field(default_factory=list)
    circles: list[Circle] = field(default_factory=list)
    holes: list[Rect] = field(default_factory=list)
    width: float = 8.0
    height: float = 6.0
    x: float = 1.0
    y: float = 1.0
    th: float = 0.4
    body_radius: float = 0.28
    max_accel: float = 0.4          # m/s^2, like MAX_ACCEL_MPS2 in the firmware
    soft_decel: float = 0.5         # the firmware's S-curve limits (config.h)
    hard_decel: float = 1.2
    max_alpha: float = 4.0          # rad/s^2
    acc_v: float = 0.0
    acc_w: float = 0.0
    brake: bool = False
    stop_distance: float = 0.20     # firmware STOP_DISTANCE_MM, measured from the body front
    watchdog: float = 0.3
    noise: float = 0.01
    rng: random.Random = field(default_factory=lambda: random.Random(7))
    v: float = 0.0
    w: float = 0.0
    cmd_v: float = 0.0
    cmd_w: float = 0.0
    cmd_at: float = -1e9
    estop: bool = False
    collisions: int = 0
    falls: int = 0                  # a wheel went over an edge (must stay 0)
    fallen: bool = False
    distance: float = 0.0
    sim_time: float = 0.0

    @classmethod
    def default(cls, **kw) -> "SimWorld":
        segs, circles, holes = default_room()
        return cls(segments=segs, circles=circles, holes=holes, **kw)

    # ------------------------------------------------------------ sensing
    def ray(self, angle_world: float, max_range: float = 8.0, skip_robot: bool = True) -> float:
        dx, dy = math.cos(angle_world), math.sin(angle_world)
        best = max_range
        for s in self.segments:
            t = _ray_segment(self.x, self.y, dx, dy, s)
            if t is not None and t < best:
                best = t
        for c in self.circles:
            t = _ray_circle(self.x, self.y, dx, dy, c)
            if t is not None and t < best:
                best = t
        return best

    def scan(self, n: int = 400, max_range: float = 8.0) -> Scan:
        angles, ranges = [], []
        for i in range(n):
            a = -math.pi + 2 * math.pi * i / n
            r = self.ray(self.th + a, max_range)
            if r >= max_range:
                continue  # no return, like the real sensor
            angles.append(a)
            ranges.append(max(0.0, r + self.rng.gauss(0, self.noise)))
        return Scan(self.sim_time, angles, ranges)

    def _to_world(self, x: float, y: float) -> tuple[float, float]:
        c, s = math.cos(self.th), math.sin(self.th)
        return self.x + x * c - y * s, self.y + x * s + y * c

    def _in_hole(self, x: float, y: float) -> bool:
        return any(x0 <= x <= x1 and y0 <= y <= y1 for x0, y0, x1, y1 in self.holes)

    def cliff(self) -> list[int]:
        """Cliff sensors (left, right): 1 = the floor in front of that wheel drops away."""
        return [int(self._in_hole(*self._to_world(x, y))) for x, y in CLIFF_SPOTS]

    def rear_mm(self) -> int:
        best = min(self.ray(self.th + math.pi + math.radians(a), 4.0) for a in (-12, 0, 12))
        return int((best - self.body_radius) * 1000) if best < 4.0 else -1

    def front_mm(self) -> int:
        """What the ESP32's forward ToF/ultrasonic would read (from the body front), -1 = nothing."""
        best = min(self.ray(self.th + math.radians(a), 4.0) for a in (-12, -6, 0, 6, 12))
        gap = best - self.body_radius
        return int(gap * 1000) if best < 4.0 else -1

    def clearance(self) -> float:
        """Distance from the robot's centre to the nearest obstacle surface."""
        best = math.inf
        for x1, y1, x2, y2 in self.segments:
            ex, ey = x2 - x1, y2 - y1
            L = ex * ex + ey * ey
            u = 0.0 if L == 0 else max(0.0, min(1.0, ((self.x - x1) * ex + (self.y - y1) * ey) / L))
            best = min(best, math.hypot(self.x - (x1 + u * ex), self.y - (y1 + u * ey)))
        for c in self.circles:
            best = min(best, math.hypot(self.x - c.x, self.y - c.y) - c.r)
        return best

    # ------------------------------------------------------------ motion
    def command(self, v: float, w: float, brake: bool = False) -> None:
        self.cmd_v, self.cmd_w, self.cmd_at = v, w, self.sim_time
        self.brake = brake

    @staticmethod
    def _s_curve(cmd: float, acc: float, target: float, dt: float, up: float, down: float,
                 jerk: float) -> tuple[float, float]:
        """Same as sCurve() in firmware/src/drive.cpp."""
        d = target - cmd
        if abs(d) < 1e-4:
            return target, 0.0
        if acc * d < 0:
            acc = 0.0
        slowing = abs(target) < abs(cmd) or target * cmd < 0
        want = math.copysign(min(down if slowing else up, math.sqrt(2 * jerk * abs(d))), d)
        acc += max(-jerk * dt, min(jerk * dt, want - acc))
        return (target, 0.0) if abs(acc * dt) >= abs(d) else (cmd + acc * dt, acc)

    def step(self, dt: float) -> None:
        self.sim_time += dt
        for c in self.circles:  # visitors walk and bounce off the walls
            if c.vx or c.vy:
                c.x += c.vx * dt
                c.y += c.vy * dt
                if not c.r < c.x < self.width - c.r:
                    c.vx = -c.vx
                if not c.r < c.y < self.height - c.r:
                    c.vy = -c.vy

        if self.fallen:
            return
        alive = self.sim_time - self.cmd_at < self.watchdog and not self.estop
        tv, tw = (self.cmd_v, self.cmd_w) if alive else (0.0, 0.0)
        tv = max(-0.60, min(0.60, tv))
        asked, brake = tv, self.brake or not alive
        if tv > 0:  # firmware forward cap from the front sensors
            front = self.front_mm()
            if front >= 0:  # firmware: full speed from SLOW_DISTANCE_MM, none at STOP_DISTANCE_MM
                tv *= max(0.0, min(1.0, (front / 1000 - self.stop_distance) / (0.7 - self.stop_distance)))
        elif tv < 0:  # and the rear one
            rear = self.rear_mm()
            if 0 <= rear <= 250:
                tv = 0.0
        if any(self.cliff()):  # firmware: edge -> stop now, only straight reversing allowed
            tw = 0.0
            self.w = 0.0
            if tv > 0:
                tv = 0.0
            if self.v > 0:
                self.v = 0.0
        hard = (brake or abs(tv) < 0.35 * abs(asked)) and abs(tv) < abs(self.v)
        self.v, self.acc_v = self._s_curve(self.v, self.acc_v, tv, dt, self.max_accel,
                                           self.hard_decel if hard else self.soft_decel, 8.0 if hard else 1.0)
        self.w, self.acc_w = self._s_curve(self.w, self.acc_w, tw, dt, self.max_alpha,
                                           self.max_alpha * (2 if brake else 1), 60.0 if brake else 20.0)

        nx = self.x + self.v * math.cos(self.th) * dt
        ny = self.y + self.v * math.sin(self.th) * dt
        ox, oy = self.x, self.y
        was_clear = self.clearance() >= self.body_radius
        self.x, self.y = nx, ny
        if self.clearance() < self.body_radius:
            self.x, self.y = ox, oy  # bumped: don't move into it
            # Count only bumps the robot drove into, not visitors walking into a robot
            # that is already standing still (simulated visitors don't look where they go).
            if was_clear and abs(self.v) > 0.02:
                self.collisions += 1
            self.v = 0.0
        else:
            self.distance += math.hypot(nx - ox, ny - oy)
        self.th = math.atan2(math.sin(self.th + self.w * dt), math.cos(self.th + self.w * dt))
        if any(self._in_hole(*self._to_world(x, y)) for x, y in WHEELS):
            self.falls += 1
            self.fallen = True  # stays down: a real robot would be on its side
            self.v = self.w = 0.0

    def snapshot(self) -> dict:
        return {
            "pose": {"x": round(self.x, 3), "y": round(self.y, 3), "th": round(self.th, 3)},
            "size": {"w": self.width, "h": self.height},
            "bodyRadius": self.body_radius,
            "segments": [[round(v, 2) for v in s] for s in self.segments],
            "circles": [{"x": round(c.x, 2), "y": round(c.y, 2), "r": c.r} for c in self.circles],
            "holes": [list(h) for h in self.holes],
            "collisions": self.collisions,
            "falls": self.falls,
            "distanceM": round(self.distance, 1),
        }


class SimRunner:
    """Steps a SimWorld in real time in one background thread (shared by SimLidar/SimBase)."""

    def __init__(self, world: SimWorld, hz: float = 50.0):
        self.world = world
        self.lock = threading.Lock()
        self._hz = hz
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._users = 0

    def acquire(self) -> None:
        self._users += 1
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="sim", daemon=True)
            self._thread.start()

    def release(self) -> None:
        self._users -= 1
        if self._users <= 0:
            self._stop.set()

    def _run(self) -> None:
        dt = 1.0 / self._hz
        while not self._stop.wait(dt):
            with self.lock:
                self.world.step(dt)


class SimLidar:
    def __init__(self, runner: SimRunner, hz: float = 7.0):
        self.runner = runner
        self.state = LidarState(model="sim", port="sim")
        self._hz = hz
        self._scan: Scan | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self.runner.acquire()
        self.state.connected = True
        self._thread = threading.Thread(target=self._run, name="sim-lidar", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self.runner.release()

    def latest(self) -> Scan | None:
        return self._scan

    def _run(self) -> None:
        while not self._stop.wait(1.0 / self._hz):
            with self.runner.lock:
                scan = self.runner.world.scan()
            # Stamp with the daemon's clock, like the real driver.
            self._scan = Scan(time.monotonic(), scan.angles, scan.ranges)
            self.state.scan_at = self._scan.t
            self.state.scan_hz = self._hz
            self.state.points = len(scan.ranges)


class SimBase(BaseLink):
    """BaseLink whose 'serial port' is the simulator: same commands, same telemetry."""

    def __init__(self, runner: SimRunner):
        super().__init__("sim")
        self.runner = runner
        self._serial = object()  # makes send() go through

    def start(self) -> None:
        self.runner.acquire()
        self.state.connected = True
        self.state.port = "sim"
        self.state.firmware = "sim"
        self.state.tof_ok = [1, 1]
        self._tel_stop = threading.Event()
        threading.Thread(target=self._telemetry, name="sim-base", daemon=True).start()

    def stop(self) -> None:
        self._tel_stop.set()
        with self.runner.lock:
            self.runner.world.command(0, 0)
        self.runner.release()

    def send(self, msg: dict) -> bool:
        world = self.runner.world
        with self.runner.lock:
            cmd = msg.get("cmd")
            if cmd == "drive":
                world.command(float(msg.get("v", 0)), float(msg.get("w", 0)), bool(msg.get("brake")))
            elif cmd == "stop":
                world.command(0, 0)
            elif cmd == "estop":
                world.estop = bool(msg.get("on", True))
        return True

    def _telemetry(self) -> None:
        while not self._tel_stop.wait(0.05):
            with self.runner.lock:
                w = self.runner.world
                front, rear, cliff = w.front_mm(), w.rear_mm(), w.cliff()
                floor = [400 if c else 80 for c in cliff]
                tel = {"t": "tel", "v": round(w.v, 3), "w": round(w.w, 3), "tof": floor,
                       "cliff": cliff, "us": [front, rear], "near": front, "rear": rear,
                       "estop": w.estop, "relay": not w.estop, "host": True, "bat": None,
                       "pwr": "on"}
            self.handle(tel)
