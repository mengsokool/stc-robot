"""Reactive roaming: wander around an open area without a map, keeping clear of
people and things using the LiDAR scan.

Pure logic (no I/O, injectable clock and RNG) so it can be tested and simulated.

The body is a square box (40 x 40 cm) with the wheels at its centre, so it can turn on the
spot. Every step:
  1. Try a fan of ~40 paths (straight, gentle and tight curves) a couple of metres ahead and
     check the real box outline along each one against every LiDAR point: how far it gets
     before it would come closer than a few cm, and how much room it has on the way. So it
     fits through any opening a little wider than itself, not one as wide as its circle.
  2. Each path gets the speed it can stop in, gently, before the end of its free run, and
     less where it is tight: fast in the open, creeping through a narrow gap, easing off
     as it comes up to something. If something appears so close that a gentle stop won't
     do (someone steps out in front), the step says `brake` and the firmware stops hard.
  3. Score the paths: fast, roomy, towards open space and a slowly changing random
     "wander" direction, without swerving back and forth, and away from dead ends.
  4. Dead ends: when a way it took closes up (it has to turn on the spot, or the wheels are
     held), it remembers that place for a couple of minutes (dead reckoning on the
     encoders) and prefers other ways. So with two ways round something it tries one and,
     if that is too narrow, comes back and takes the other.
  5. If no path goes forward, turn on the spot towards the more open side, but only while
     the box's corners have room to swing; otherwise back out first. Give up and report
     "stuck" after a while.
  6. If a cliff sensor (ESP32; front and rear ToF) sees an edge, the LiDAR can't help:
     move straight away from it, then turn away, then carry on.
  7. If the wheels are told to move but the encoders say they don't, something the LiDAR
     can't see (below or above its plane) is in the way: back off and turn away as well.

The ESP32 firmware still enforces its own edge stop and watchdog underneath; this layer
just keeps the robot from getting there in the first place.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from enum import Enum

import numpy as np

from .lidar import Scan


class RoamStatus(str, Enum):
    ROAMING = "roaming"
    TURNING = "turning"        # nothing open ahead: rotating in place
    STUCK = "stuck"            # rotated for too long without finding a way: waiting
    TOO_CLOSE = "too_close"    # something is touching distance: hold still
    BLOCKED = "blocked"        # the wheels are held by something unseen: backing off
    CLIFF = "cliff"            # edge / step down under the front: backing off and turning away
    COVERED = "covered"        # something right at the LiDAR hides the way ahead: hold still
    NO_LIDAR = "no_lidar"      # scan missing or stale: hold still
    FOLLOWING = "following"    # driving towards a goal (a person it follows), same safety


@dataclass
class RoamSettings:
    max_speed: float = 0.10          # m/s cruising in the open
    max_turn: float = 0.7            # rad/s while driving
    turn_in_place: float = 0.45      # rad/s when blocked
    robot_width: float = 0.40        # m, widest part of the body
    side_margin: float = 0.03        # m extra each side when judging how open a direction is
    body_radius: float = 0.29        # m, lidar centre to the furthest point of the body
    # The body as a box around the LiDAR centre (m): it fits through gaps its circle doesn't.
    body_front: float = 0.20
    body_back: float = 0.20
    body_half_width: float = 0.20
    stop_distance: float = 0.50      # m from the lidar: no forward motion closer than this (firmware side)
    slow_distance: float = 1.20      # m: counts as "crowded" closer than this
    lookahead: float = 5.00          # m: corridors longer than this count as fully open
    min_clear: float = 0.05          # m: plan never closer than this to anything
    comfy_clear: float = 0.40        # m of room each side for full speed
    narrow_speed: float = 0.07       # m/s through the tightest gaps
    soft_decel: float = 0.30         # m/s^2: slows for things ahead this gently (firmware soft: 0.35)
    reaction: float = 0.30           # s from a scan to the wheels
    stop_margin: float = 0.08        # m left over after stopping
    near_speed: float = 0.08         # m/s at most with something within touching distance
    side_clear: float = 0.05         # (kept for settings files)
    horizon: float = 1.8             # (kept for settings files)
    plan_decel: float = 0.80         # (kept for settings files)
    candidate_step_deg: float = 2.5
    wander_min_seconds: float = 6.0
    wander_max_seconds: float = 15.0
    wander_max_deg: float = 60.0
    stuck_seconds: float = 12.0      # turning in place this long -> stuck
    stuck_retry_seconds: float = 10.0
    dead_end_seconds: float = 120.0  # remember a way that closed up this long
    dead_end_radius: float = 0.70    # m around it
    # Where the cliff sensors look at the floor (m ahead of the LiDAR centre; behind = rear).
    cliff_front_m: float = 0.26
    cliff_rear_m: float = 0.19
    edge_memory: int = 400           # remembered edge points (an edge seen once is a wall from then on)
    visit_cell: float = 0.75         # m: grid for "been here lately" (prefers places it hasn't seen)
    visit_seconds: float = 180.0     # a visit counts for this long
    cliff_back_m: float = 0.30       # how far to move away from an edge
    cliff_back_speed: float = 0.22
    cliff_turn_deg: float = 100.0    # then turn this far away from it
    rear_stop_m: float = 0.30        # rear ultrasonic (from the body back): don't reverse closer
    blind_min_deg: float = 20.0      # hidden arcs narrower than this are the robot's own posts
    blind_front_deg: float = 15.0    # an arc reaching this close to straight ahead: don't drive
    stall_seconds: float = 1.5       # told to move, hardly moving for this long -> blocked (soft starts take ~1 s)
    stall_fraction: float = 0.3      # "hardly": less than this part of the commanded speed
    stall_turn_deg: float = 90.0     # how far to turn away after backing off
    stall_limit: int = 3             # blocked this often within stall_window -> stuck, wait
    stall_window_seconds: float = 30.0
    covered_seconds: float = 0.4     # the front must stay hidden this long to count as covered
    poor_open_m: float = 0.7         # the chosen way is open less than this ...
    better_open_m: float = 1.6       # ... and another is open this far (and 2x): go that way instead
    backout_speed: float = 0.10      # m/s backing out of a dead end (gently: nothing is wrong)
    backout_m: float = 0.45          # no way forward: back out this far before turning on the spot
    backout_again_seconds: float = 8.0
    turn_stall_fraction: float = 0.12  # turning on the spot, the body (LiDAR) turns less than this part: held

    @property
    def spin_radius(self) -> float:
        """The circle the box's corners sweep when it turns on the spot."""
        return math.hypot(max(self.body_front, self.body_back), self.body_half_width)


@dataclass
class Decision:
    v: float
    w: float
    status: RoamStatus
    heading: float = 0.0        # chosen heading, rad (robot frame)
    free_ahead: float = 0.0     # m straight ahead
    free_best: float = 0.0      # m along the chosen heading
    wander: float = 0.0         # current wander target, rad
    brake: bool = False         # slow down hard: a gentle stop won't do

    @property
    def urgent(self) -> bool:
        """Stop quickly, not gently."""
        return self.brake or self.status in (RoamStatus.TOO_CLOSE, RoamStatus.COVERED, RoamStatus.NO_LIDAR,
                                             RoamStatus.CLIFF, RoamStatus.BLOCKED)

    def snapshot(self) -> dict:
        return {
            "status": self.status.value,
            "v": round(self.v, 3),
            "w": round(self.w, 3),
            "headingDeg": round(math.degrees(self.heading), 1),
            "freeAheadM": round(self.free_ahead, 2),
            "freeBestM": round(self.free_best, 2),
            "wanderDeg": round(math.degrees(self.wander), 1),
            "brake": self.brake,
        }


class Smoother:
    """Smooth what goes to the wheels: the turn rate ramps up and down instead of jumping
    (a jump from 0 to 1 rad/s is the jerk that makes a robot look clumsy), and reverses
    through zero. Urgent stops pass straight through."""

    def __init__(self, alpha: float = 2.5, alpha_down: float = 4.0, accel: float = 0.6, decel: float = 1.0):
        self.alpha, self.alpha_down, self.accel, self.decel = alpha, alpha_down, accel, decel
        self.v = self.w = 0.0
        self._t: float | None = None

    def reset(self) -> None:
        self.v = self.w = 0.0
        self._t = None

    @staticmethod
    def _ramp(cur: float, target: float, up: float, down: float) -> float:
        if cur * target < 0:                      # changing direction: down to zero first
            return math.copysign(max(abs(cur) - down, 0.0), cur)
        if abs(target) > abs(cur):
            return cur + max(-up, min(up, target - cur))
        return cur + max(-down, min(down, target - cur))

    def __call__(self, v: float, w: float, now: float, urgent: bool = False) -> tuple[float, float]:
        dt = 0.1 if self._t is None else max(0.0, min(0.3, now - self._t))
        self._t = now
        if urgent:
            self.v, self.w = v, w
            return v, w
        self.v = self._ramp(self.v, v, self.accel * dt, self.decel * dt)
        self.w = self._ramp(self.w, w, self.alpha * dt, self.alpha_down * dt)
        return self.v, self.w


def free_distance(points: list[tuple[float, float]], heading: float, half_width: float,
                  max_dist: float) -> float:
    """How far the robot can go straight along `heading` before a point enters its corridor."""
    c, s = math.cos(heading), math.sin(heading)
    best = max_dist
    for x, y in points:
        along = x * c + y * s
        if along <= 0 or along >= best:
            continue
        if abs(y * c - x * s) <= half_width:
            best = along
    return best


def free_distances(pts: np.ndarray, headings: np.ndarray, half_width: float, max_dist: float) -> np.ndarray:
    """free_distance() for many headings at once (pts: N x 2)."""
    if not len(pts):
        return np.full(len(headings), max_dist, dtype=np.float32)
    c, s = np.cos(headings)[:, None], np.sin(headings)[:, None]
    along = pts[:, 0] * c + pts[:, 1] * s
    across = np.abs(pts[:, 1] * c - pts[:, 0] * s)
    inside = (along > 0) & (across <= half_width)
    return np.where(inside, along, max_dist).min(axis=1).clip(max=max_dist)


def box_gap(pts: np.ndarray, x: np.ndarray, y: np.ndarray, th: np.ndarray,
            front: float, back: float, half_width: float) -> np.ndarray:
    """Distance from the body box at each pose (x, y, th: same shape) to the nearest point
    (pts: N x 2); 0 when a point is inside the box."""
    if not len(pts):
        return np.full(np.shape(x), 9.0, dtype=np.float32)
    dx = pts[:, 0] - x[..., None]
    dy = pts[:, 1] - y[..., None]
    c, s = np.cos(th)[..., None], np.sin(th)[..., None]
    lx = dx * c + dy * s
    ly = dy * c - dx * s
    ex = np.maximum(np.maximum(lx - front, -back - lx), 0.0)
    ey = np.maximum(np.abs(ly) - half_width, 0.0)
    return np.sqrt(ex * ex + ey * ey).min(axis=-1)


BIN_DEG = 5


def blind_bins(near: list[float], min_deg: float) -> set[int]:
    """The directions (5 deg bins, 0 = straight ahead, counter-clockwise) hidden by something
    right at the LiDAR. Arcs narrower than `min_deg` are left out: the robot's own posts."""
    n = 360 // BIN_DEG
    hit = {round(math.degrees(a) / BIN_DEG) % n for a in near}
    hit |= {i for i in range(n) if (i - 1) % n in hit and (i + 1) % n in hit}  # one-bin gaps
    if len(hit) == n:
        return hit
    blind: set[int] = set()
    for start in (i for i in hit if (i - 1) % n not in hit):
        arc = [start]
        while (arc[-1] + 1) % n in hit:
            arc.append((arc[-1] + 1) % n)
        if len(arc) * BIN_DEG >= min_deg:
            blind.update(arc)
    return blind


def is_blind(blind: set[int], heading: float, margin_deg: float = 0.0) -> bool:
    n, k = 360 // BIN_DEG, math.ceil(margin_deg / BIN_DEG)
    b = round(math.degrees(heading) / BIN_DEG)
    return any((b + d) % n in blind for d in range(-k, k + 1))


@dataclass
class Navigator:
    settings: RoamSettings = field(default_factory=RoamSettings)
    rng: random.Random = field(default_factory=random.Random)
    _wander: float = 0.0
    _wander_until: float = 0.0
    _last_heading: float = 0.0
    _turn_dir: float = 0.0
    _turn_since: float | None = None
    _stuck_until: float = 0.0
    _turned: list = field(default_factory=list)  # (t, real heading from the LiDAR)
    _fault_prev: bool = False
    _backed_at: float = -1e9
    _escape_speed: float = 0.0
    _prefer_turn_deg: float = 0.0
    _prefer_dir: float = 0.0
    _last_t: float | None = None
    _escape: str | None = None       # None | "back" | "turn"
    _escape_until: float = 0.0
    _escape_dir: float = 0.0
    _escape_status: RoamStatus = RoamStatus.CLIFF
    _escape_turn_deg: float = 100.0
    _cmd: tuple[float, float] = (0.0, 0.0)   # what the last step asked for
    _stall_since: float | None = None
    _stalls: list[float] = field(default_factory=list)
    # Dead reckoning (encoders, or what was asked when they don't report): x, y, heading.
    _pose: tuple[float, float, float] = (0.0, 0.0, 0.0)
    _odo_t: float | None = None
    _progress: float = 0.0               # m driven forward since the last turn on the spot
    _dead_ends: list[tuple[float, float, float]] = field(default_factory=list)  # x, y, until
    _last_k: float = 0.0                 # curvature of the last path taken
    _edges: list[tuple[float, float]] = field(default_factory=list)  # world points of edges seen
    _visits: dict[tuple[int, int], float] = field(default_factory=dict)  # grid cell -> last time there
    _covered_since: float | None = None

    def reset(self) -> None:
        self._turned = []
        self._turn_dir = 0.0
        self._turn_since = None
        self._stuck_until = 0.0
        self._last_t = None
        self._last_heading = 0.0
        self._escape = None
        self._cmd = (0.0, 0.0)
        self._stall_since = None
        self._stalls.clear()
        self._odo_t = None
        self._progress = 0.0
        self._last_k = 0.0

    # ------------------------------------------------------------ memory of dead ends
    def _odometry(self, now: float, measured: tuple[float | None, float | None]) -> None:
        mv, mw = measured
        v, w = (mv, mw) if isinstance(mv, (int, float)) and isinstance(mw, (int, float)) else self._cmd
        if self._odo_t is not None:
            dt = max(0.0, min(0.5, now - self._odo_t))
            x, y, th = self._pose
            mid = th + w * dt / 2
            self._pose = (x + v * dt * math.cos(mid), y + v * dt * math.sin(mid), th + w * dt)
            if v > 0:
                self._progress += v * dt
        self._odo_t = now

    def _mark_dead_end(self, now: float, ahead: float = 0.45) -> None:
        """The way straight ahead closed up: avoid it for a while."""
        x, y, th = self._pose
        self._dead_ends = [d for d in self._dead_ends if d[2] > now][-15:]
        self._dead_ends.append((x + ahead * math.cos(th), y + ahead * math.sin(th),
                                now + self.settings.dead_end_seconds))
        self._progress = 0.0

    def _remember_edge(self, front: bool) -> None:
        """A cliff sensor sees an edge: mark a line across where it looks as a wall, so the
        LiDAR planner keeps away from it from now on (it can't see a drop by itself)."""
        s = self.settings
        x, y, th = self._pose
        c, sn = math.cos(th), math.sin(th)
        at = s.cliff_front_m + 0.03 if front else -(s.cliff_rear_m + 0.03)
        for k in range(-8, 9):  # 80 cm across, a point every 5 cm
            lx, ly = at, k * 0.05
            p = (x + lx * c - ly * sn, y + lx * sn + ly * c)
            if all(abs(p[0] - q[0]) > 0.03 or abs(p[1] - q[1]) > 0.03 for q in self._edges[-60:]):
                self._edges.append(p)
        del self._edges[:-s.edge_memory]

    def _edges_here(self) -> list[tuple[float, float]]:
        """Remembered edge points in the robot frame (within a few metres)."""
        if not self._edges:
            return []
        x, y, th = self._pose
        c, sn = math.cos(th), math.sin(th)
        out = []
        for ex, ey in self._edges:
            dx, dy = ex - x, ey - y
            if abs(dx) < 4 and abs(dy) < 4:
                out.append((dx * c + dy * sn, dy * c - dx * sn))
        return out

    def _visit(self, now: float) -> None:
        x, y, _ = self._pose
        c = self.settings.visit_cell
        self._visits[(int(math.floor(x / c)), int(math.floor(y / c)))] = now
        if len(self._visits) > 4000:
            old = now - self.settings.visit_seconds
            self._visits = {k: t for k, t in self._visits.items() if t > old}

    def _novelty(self, now: float, rx: np.ndarray, ry: np.ndarray) -> np.ndarray:
        """0 where it was a moment ago .. 1 where it hasn't been lately (robot-frame points)."""
        x, y, th = self._pose
        c, sn, cell, keep = math.cos(th), math.sin(th), self.settings.visit_cell, self.settings.visit_seconds
        out = np.ones(np.shape(rx), dtype=np.float32)
        for i, (px, py) in enumerate(zip(np.ravel(rx), np.ravel(ry))):
            wx, wy = x + px * c - py * sn, y + px * sn + py * c
            t = self._visits.get((int(math.floor(wx / cell)), int(math.floor(wy / cell))))
            if t is not None:
                out.flat[i] = min(1.0, max(0.0, (now - t) / keep))
        return out

    def _dead_end_near(self, now: float, rx: np.ndarray, ry: np.ndarray) -> np.ndarray:
        """1 where a point in the robot frame lies in a remembered dead end, else 0 (fading)."""
        out = np.zeros(np.shape(rx), dtype=np.float32)
        live = [d for d in self._dead_ends if d[2] > now]
        if not live:
            return out
        x, y, th = self._pose
        c, s = math.cos(th), math.sin(th)
        wx, wy = x + rx * c - ry * s, y + rx * s + ry * c
        r = self.settings.dead_end_radius
        for dx, dy, _ in live:
            d = np.hypot(wx - dx, wy - dy)
            out = np.maximum(out, np.clip(1.5 - d / r, 0.0, 1.0))
        return out

    def _update_wander(self, now: float, turned: float) -> None:
        s = self.settings
        # The target lives in the robot frame: when the robot turns, it slides the other way.
        self._wander -= turned
        if abs(self._wander) < math.radians(8):
            self._wander = 0.0
        if now >= self._wander_until:
            limit = math.radians(s.wander_max_deg)
            self._wander = self.rng.uniform(-limit, limit)
            self._wander_until = now + self.rng.uniform(s.wander_min_seconds, s.wander_max_seconds)
        self._wander = max(-math.pi / 2, min(math.pi / 2, self._wander))

    def _cliff_step(self, now: float, cliff: tuple[bool, ...], rear_m: float | None,
                    scan: Scan | None = None, cliff_side: tuple[int, ...] = ()) -> Decision | None:
        """Edge handling; returns a decision while escaping, None when free to roam.
        `cliff_side[i]`: 1 = sensor i looks ahead of the wheels (default), -1 = behind them."""
        s = self.settings
        side = [cliff_side[i] if i < len(cliff_side) else 1 for i in range(len(cliff))]
        front_edge = any(c and d > 0 for c, d in zip(cliff, side))
        rear_edge = any(c and d < 0 for c, d in zip(cliff, side))
        if front_edge:
            self._remember_edge(True)
        if rear_edge:
            self._remember_edge(False)
        if front_edge and rear_edge:
            self._escape = None
            return Decision(0.0, 0.0, RoamStatus.CLIFF)  # edges both ways: don't move at all
        if rear_edge or (self._escape == "forward" and not front_edge):
            # An edge behind: drive straight away from it (forward), if the way ahead is open.
            if self._escape != "forward":
                self._escape = "forward"
                self._escape_status = RoamStatus.CLIFF
                self._backed_at = now  # it just backed away from an edge: no dead-end back-out on top
                self._escape_turn_deg = s.cliff_turn_deg
                self._escape_until = now + s.cliff_back_m / s.cliff_back_speed
                self._escape_dir = self.rng.choice((-1.0, 1.0))
                self._turn_since = None
            if now < self._escape_until or rear_edge:
                ahead = free_distance(scan.points(), 0.0, s.robot_width / 2, 2.0) if scan is not None else 0.0
                if ahead <= s.body_radius + 0.15:
                    return Decision(0.0, 0.0, RoamStatus.CLIFF)  # edge behind, wall ahead: wait
                return Decision(s.cliff_back_speed, 0.0, RoamStatus.CLIFF)
            self._escape = "turn"
            self._escape_speed = 0.0
            self._escape_until = now + math.radians(self._escape_turn_deg) / s.turn_in_place
        cliff = tuple(c and d > 0 for c, d in zip(cliff, side))  # from here on: edges ahead only
        rear_clear = rear_m is None or rear_m > s.rear_stop_m
        if scan is not None and (rear_m is None or (self._escape_status is RoamStatus.BLOCKED and not any(cliff))):
            # The rear ultrasonic reads nothing in the open, when it is dead or not fitted: ask the LiDAR too.
            rear_clear &= free_distance(scan.points(), math.pi, s.robot_width / 2, 2.0) > s.body_radius + 0.15
            rear_clear &= not is_blind(blind_bins(scan.near, s.blind_min_deg), math.pi, 10)
        if any(cliff):
            if self._escape != "back" or self._escape_status is not RoamStatus.CLIFF:
                self._escape = "back"
                self._escape_speed = 0.0
                self._escape_status = RoamStatus.CLIFF
                self._backed_at = now
                self._escape_turn_deg = s.cliff_turn_deg
                self._escape_until = now + s.cliff_back_m / s.cliff_back_speed
                # Two sensors ahead (index 0 = left wheel, 1 = right wheel): turn away from the
                # side that saw it. One sensor ahead: either way.
                two_ahead = len(side) >= 2 and side[0] > 0 and side[1] > 0
                left = two_ahead and cliff[0]
                right = two_ahead and cliff[1]
                self._escape_dir = -1.0 if left and not right else 1.0 if right and not left else (
                    self.rng.choice((-1.0, 1.0)))
                self._turn_since = None
        if self._escape == "back":
            if now < self._escape_until or any(cliff):
                if not rear_clear:
                    if self._escape_status is RoamStatus.CLIFF:
                        return Decision(0.0, 0.0, RoamStatus.CLIFF)  # edge ahead, wall behind: wait
                else:
                    return Decision(-(self._escape_speed or s.cliff_back_speed), 0.0, self._escape_status)
            self._escape = "turn"
            self._escape_speed = 0.0
            self._escape_until = now + math.radians(self._escape_turn_deg) / s.turn_in_place
        if self._escape == "turn":
            if now < self._escape_until:
                return Decision(0.0, self._escape_dir * s.turn_in_place, self._escape_status)
            self._escape = None
            if self._escape_status is RoamStatus.CLIFF:
                self._backed_at = now  # just backed off an edge: no dead-end back-out right after
            self._wander = 0.0
            self._wander_until = now + self.rng.uniform(s.wander_min_seconds, s.wander_max_seconds)
        return None

    def _stalled(self, now: float, measured: tuple[float | None, float | None], cap: float,
                 lidar_held: bool | None = None) -> bool:
        """Were we told to move for a while without the wheels following?"""
        s = self.settings
        (v, w), (mv, mw) = self._cmd, measured
        want_v = v * cap if v > 0 else v  # the firmware slows us down near an obstacle: not a stall
        if not isinstance(mv, (int, float)) or not isinstance(mw, (int, float)):
            held = False
        elif abs(want_v) > 0.06:
            held = abs(mv) < s.stall_fraction * abs(want_v) or lidar_held is True
        elif abs(v) < 0.02 and abs(w) > 0.3:
            real = self._real_turn_rate(now)
            if real is not None:
                # The LiDAR says how fast the body really turns. On the spot the tyres slip (a
                # real turn is ~1/3 of what the wheels count), and a wheel held against
                # something spins the other one: the encoders still show a turn.
                held = real < s.turn_stall_fraction * abs(w)
            else:
                held = abs(mw) < s.stall_fraction * abs(w)
        else:
            held = False
        if not held:
            self._stall_since = None
            return False
        if self._stall_since is None:
            self._stall_since = now
        return now - self._stall_since >= s.stall_seconds

    def _real_turn_rate(self, now: float) -> float | None:
        """rad/s the body really turned over the last second (LiDAR), or None."""
        if len(self._turned) < 2 or now - self._turned[0][0] < 1.0:
            return None
        recent = [(t, h) for t, h in self._turned if now - t <= 1.0] or self._turned[-2:]
        (t0, h0), (t1, h1) = recent[0], self._turned[-1]
        return abs(h1 - h0) / max(t1 - t0, 0.2)

    def _on_stall(self, scan: Scan | None, now: float) -> Decision:
        s = self.settings
        was_turn = abs(self._cmd[0]) < 0.02 and abs(self._cmd[1]) > 0.3
        self._stall_since = None
        self._turn_since = None
        self._stalls = [t for t in self._stalls if now - t < s.stall_window_seconds] + [now]
        if len(self._stalls) >= s.stall_limit:  # held whatever we try: don't keep grinding
            self._stalls.clear()
            self._escape = None
            self._stuck_until = now + s.stuck_retry_seconds
            return Decision(0.0, 0.0, RoamStatus.STUCK, wander=self._wander)
        points = scan.points() if scan else []
        left = sum(1 for x, y in points if y > 0 and math.hypot(x, y) < s.slow_distance)
        right = sum(1 for x, y in points if y < 0 and math.hypot(x, y) < s.slow_distance)
        self._escape_dir = 1.0 if left < right else -1.0 if right < left else self.rng.choice((-1.0, 1.0))
        self._escape_status = RoamStatus.BLOCKED
        self._escape_turn_deg = s.stall_turn_deg
        forward = self._cmd[0] >= 0
        # Going backwards and held: don't push that way again, turn instead. Turning and held
        # (a corner or a wheel caught on something low): back out first, then the other way.
        if was_turn:
            self._escape_dir = -math.copysign(1.0, self._cmd[1])
            self._turn_dir = self._escape_dir
        self._escape_speed = 0.0
        self._escape = "back" if (forward and abs(self._cmd[0]) > 0.02) or was_turn else "turn"
        self._escape_until = now + (s.cliff_back_m / s.cliff_back_speed if self._escape == "back"
                                    else math.radians(s.stall_turn_deg) / s.turn_in_place)
        return Decision(0.0, 0.0, RoamStatus.BLOCKED, wander=self._wander)

    def step(self, scan: Scan | None, now: float, base_near_m: float | None = None,
             cliff: tuple[bool, ...] = (), rear_m: float | None = None,
             measured: tuple[float | None, float | None] = (None, None),
             forward_cap: float = 1.0, cliff_side: tuple[int, ...] = (),
             goal: tuple[float, float] | None = None, goal_stop: float = 0.9,
             goal_speed: float | None = None, turned: float | None = None,
             wheel_fault: bool = False, held: bool | None = None) -> Decision:
        """`measured` = (v, w) from the encoders; `forward_cap` = the firmware's speed cap.
        `turned`: how far the body has really turned (rad, LiDAR: ScanTurn), if known; the
        encoders can't tell a wheel spinning in place from a turn. `wheel_fault`: the firmware
        cut the motors because a wheel got power and didn't move (jammed against something).
        `held`: the LiDAR says it hardly moved while told to drive (ScanMove): the wheels
        slip and keep turning when the base is caught, so the encoders can't tell.
        `goal` (robot frame, m): drive towards it instead of wandering, and stop `goal_stop`
        short of it (a person being followed); `goal_speed` caps the speed for it."""
        self._odometry(now, measured)
        self._visit(now)
        mv = measured[0] if isinstance(measured[0], (int, float)) else None
        if turned is not None:
            self._turned.append((now, turned))
            while self._turned and now - self._turned[0][0] > 2.0:
                self._turned.pop(0)
        fault_now = wheel_fault and not self._fault_prev  # once per fault, not every step of it
        self._fault_prev = wheel_fault
        if not any(cliff) and (fault_now or self._stalled(now, measured, forward_cap, held)):
            if self._cmd[0] > 0.02 and goal is None:
                self._mark_dead_end(now, 0.35)
            decision = self._on_stall(scan, now)
        else:
            decision = self._step(scan, now, base_near_m, cliff, rear_m, cliff_side, mv,
                                  goal, goal_stop, goal_speed)
        self._cmd = (decision.v, decision.w)
        return decision

    def _step(self, scan: Scan | None, now: float, base_near_m: float | None,
              cliff: tuple[bool, ...], rear_m: float | None, cliff_side: tuple[int, ...] = (),
              mv: float | None = None, goal: tuple[float, float] | None = None,
              goal_stop: float = 0.9, goal_speed: float | None = None) -> Decision:
        s = self.settings
        dt = 0.0 if self._last_t is None else max(0.0, min(0.5, now - self._last_t))
        self._last_t = now

        escaping = self._cliff_step(now, cliff, rear_m, scan, cliff_side)
        if (escaping is not None and escaping.status is RoamStatus.BLOCKED and scan is not None
                and is_blind(blind_bins(scan.near, s.blind_min_deg), 0.0, s.blind_front_deg)
                and self._covered_since is not None and now - self._covered_since >= s.covered_seconds):
            self._escape = None  # covered (a hand, a lid) while backing off an obstacle: hold still
            return Decision(0.0, 0.0, RoamStatus.COVERED, wander=self._wander)
        if escaping is not None:
            if (escaping.status is RoamStatus.BLOCKED and escaping.w and scan is not None
                    and min(scan.ranges, default=math.inf) < s.body_radius + 0.05):
                return Decision(0.0, 0.0, RoamStatus.TOO_CLOSE, wander=self._wander)
            return escaping

        if scan is None:
            self._turn_since = None
            return Decision(0.0, 0.0, RoamStatus.NO_LIDAR, wander=self._wander)

        # What hides the LiDAR's view looks like open space: never drive into it.
        blind = blind_bins(scan.near, s.blind_min_deg)
        # A single scan with a hidden front is often a stray return (the body flexing as it
        # brakes): only hold still once it lasts. Meanwhile the hidden arc counts as an obstacle
        # close in front (below), so it slows and doesn't drive into it.
        if is_blind(blind, 0.0, s.blind_front_deg):
            if self._covered_since is None:
                self._covered_since = now
            if now - self._covered_since >= s.covered_seconds:
                return Decision(0.0, 0.0, RoamStatus.COVERED, wander=self._wander)
        else:
            self._covered_since = None

        if now < self._stuck_until:
            return Decision(0.0, 0.0, RoamStatus.STUCK, wander=self._wander)

        # ---- what's around, as points ------------------------------------------------
        obstacles = scan.points() + self._edges_here()
        if base_near_m is not None and base_near_m > 0:
            obstacles.append((base_near_m, 0.0))  # front ultrasonic: what the LiDAR's plane misses
        for b in blind:  # a covered side may hold anything: keep off it
            a = math.radians(b * BIN_DEG)
            obstacles.append((0.45 * math.cos(a), 0.45 * math.sin(a)))
        length = max(1.5, s.max_speed * 2.5 + 0.5)       # how far ahead the paths go
        all_pts = np.array(obstacles, dtype=np.float32).reshape(-1, 2)
        dist = np.hypot(all_pts[:, 0], all_pts[:, 1]) if len(all_pts) else np.zeros(0)
        pts = all_pts[dist < length + s.body_radius + 0.3]
        box = (s.body_front, s.body_back, s.body_half_width)
        zero = np.zeros(1, dtype=np.float32)
        here = float(box_gap(pts, zero, zero, zero, *box)[0])  # room around the body now

        # How open each direction is (a corridor a little wider than the body).
        step = math.radians(s.candidate_step_deg)
        n = int(round(math.radians(90) / step))
        candidates = np.arange(-n, n + 1, dtype=np.float32) * step
        free = free_distances(all_pts[dist < s.lookahead + 0.5], candidates,
                              s.body_half_width + s.side_margin, s.lookahead)
        for i, h in enumerate(candidates):
            if is_blind(blind, float(h), 5):
                free[i] = 0.0
        free_ahead = float(free[n])

        # ---- try the paths: arcs of fixed curvature, checked with the real box outline ---
        u = np.linspace(-1.0, 1.0, 41, dtype=np.float32)
        k_max = 3.0                                          # 1/m: tightest arc, radius 33 cm
        ks = np.sign(u) * u * u * k_max                      # many gentle, some tight
        ss = np.linspace(length / 32, length, 32, dtype=np.float32)
        ksn = np.where(np.abs(ks) < 1e-4, 1e-4, ks)[:, None]
        th = ks[:, None] * ss
        x = np.where(np.abs(ks)[:, None] < 1e-4, ss, np.sin(th) / ksn)
        y = np.where(np.abs(ks)[:, None] < 1e-4, 0.0, (1 - np.cos(th)) / ksn)
        gap = box_gap(pts, x, y, th, *box)                   # K x S
        # Keep min_clear from things; already closer than that: just don't get any closer.
        # More room the faster it goes: the wheels follow the plan with a lag.
        clear = s.min_clear + 0.03 * min(max(mv or 0.0, 0.0), 0.5)
        limit = min(clear, here - 0.01)
        hit = gap < limit
        first = np.where(hit.any(axis=1), hit.argmax(axis=1), len(ss))
        run = np.where(first > 0, ss[np.maximum(first - 1, 0)], 0.0)
        run = np.where(first == len(ss), length + 1.0, run)  # never hits within the paths' length
        # Room along the first metre (or the free part of it).
        near_part = ss[None, :] <= np.minimum(run, 1.0)[:, None] + 1e-3
        room = np.where(near_part, gap, 9.0).min(axis=1)
        room = np.where(near_part.any(axis=1), room, gap[:, 0])

        # Speed per path: stop gently within its free run, slow where it is tight, turn rate.
        a, r0 = s.soft_decel, s.reaction
        avail = np.maximum(run - s.stop_margin, 0.0)
        v_stop = a * (-r0 + np.sqrt(r0 * r0 + 2 * avail / a))
        tight = np.clip((room - s.min_clear) / (s.comfy_clear - s.min_clear), 0.0, 1.0)
        top = min(s.max_speed, s.near_speed) if here < s.min_clear + 0.03 else s.max_speed
        if goal is not None:
            gx, gy = goal
            g_dist = math.hypot(gx, gy)
            if goal_speed is not None:
                top = min(top, goal_speed)
            # Come up to the goal gently: the speed it can stop in before goal_stop.
            top = min(top, max(0.08, math.sqrt(2 * s.soft_decel * max(g_dist - goal_stop, 0.0))))
        v_room = s.narrow_speed + (top - s.narrow_speed) * tight
        v_turn = s.max_turn / np.maximum(np.abs(ks), 1e-3)
        v = np.minimum.reduce([np.full_like(ks, top), v_stop, v_room, v_turn])
        ok = (v >= min(0.06, 0.5 * s.narrow_speed)) & (run >= 0.12)  # scaled: a slow top speed still finds ways
        # Where each path is heading after a metre, and how open it is that way.
        course = np.clip(ks * np.minimum(run, 1.0), -math.pi / 2, math.pi / 2)
        idx = np.clip(np.round(course / step).astype(int) + n, 0, 2 * n)
        openness = free[idx] / s.lookahead
        ok &= free[idx] > s.body_front + 0.10
        # Remembered dead ends: the point a metre along each path.
        sm = np.minimum(run, 1.0)
        km = np.where(np.abs(ks) < 1e-4, 1e-4, ks)
        ex = np.where(np.abs(ks) < 1e-4, sm, np.sin(ks * sm) / km)
        ey = np.where(np.abs(ks) < 1e-4, 0.0, (1 - np.cos(ks * sm)) / km)
        # (Not when it has a goal: where to go is decided by the goal and the route to it.)
        dead = self._dead_end_near(now, ex, ey) if goal is None else np.zeros_like(ex)
        # Curiosity: where the path leads after ~1.5 m (or its free part), been there lately?
        sf = np.minimum(run, 1.5)
        fx = np.where(np.abs(ks) < 1e-4, sf, np.sin(ks * sf) / km)
        fy = np.where(np.abs(ks) < 1e-4, 0.0, (1 - np.cos(ks * sf)) / km)
        novel = self._novelty(now, fx, fy)
        # ... and where that way leads further on: through a doorway into a room it hasn't seen.
        reach = np.minimum(free[idx], 4.0)
        far = self._novelty(now, fx + reach * np.cos(course), fy + reach * np.sin(course))
        if goal is not None:
            # Towards the goal: how much nearer the point a metre along gets, and where it then faces.
            now_d = math.hypot(gx, gy)
            end_d = np.hypot(gx - ex, gy - ey)
            progress = (now_d - end_d) / np.maximum(sm, 0.2)
            to_goal = np.arctan2(gy - ey, gx - ex)
            off = np.abs(np.arctan2(np.sin(to_goal - ks * sm), np.cos(to_goal - ks * sm)))
            score = (0.6 * v / s.max_speed
                     + 0.5 * np.clip(room, 0, s.comfy_clear) / s.comfy_clear
                     + 2.0 * progress
                     - 0.6 * off / math.pi
                     - 0.30 * np.abs(ks - self._last_k) / k_max
                     - 1.5 * dead)
            ok &= progress > -0.2
        else:
            score = (1.0 * v / s.max_speed
                     + 0.6 * np.clip(room, 0, s.comfy_clear) / s.comfy_clear
                     + 1.0 * openness
                     + 0.3 * np.minimum(run, length) / length
                     - 0.30 * np.abs(course - self._wander) / math.pi
                     - 0.30 * np.abs(ks - self._last_k) / k_max
                     + 0.4 * novel
                     + 0.8 * far * np.minimum(free[idx], 4.0) / 4.0
                     - 1.5 * dead)
        usable = np.where(ok, score, -np.inf)
        best = int(usable.argmax())
        # Something touching the front: never squeeze past it, back away instead.
        too_close = here < s.min_clear
        front_touch = too_close and bool(len(pts)) and bool(np.any(
            (pts[:, 0] > s.body_front - 0.02) & (np.abs(pts[:, 1]) < s.body_half_width + 0.03)
            & (pts[:, 0] < s.body_front + s.min_clear + 0.02)))
        go = bool(ok[best]) and not front_touch
        if go and self._turn_since is not None:  # leave turning on the spot only for a real way out
            go = v[best] >= min(0.10, 0.6 * s.max_speed) and abs(float(course[best])) < math.radians(60) and dead[best] < 0.5

        # ---- the way ahead is poor, and the LiDAR shows a much better one elsewhere ---------
        # Don't squeeze on into a dead end or a narrow gap just because a slow path still fits:
        # it sees all round, so turn (or back out) towards the open side first.
        self._prefer_dir = 0.0
        self._prefer_turn_deg = 0.0
        if goal is None and not front_touch:
            ahead_open = float(free[idx[best]]) if ok[best] else 0.0
            if ahead_open < s.poor_open_m:
                around = np.arange(-math.pi + step, math.pi + 1e-6, step, dtype=np.float32)
                open_all = free_distances(all_pts[dist < s.lookahead + 0.5], around,
                                          s.body_half_width + s.side_margin, s.lookahead)
                for i, h in enumerate(around):
                    if is_blind(blind, float(h), 5):
                        open_all[i] = 0.0
                j = int(open_all.argmax())
                way, way_open = float(around[j]), float(open_all[j])
                if way_open >= max(s.better_open_m, 2.0 * ahead_open) and abs(way) > math.radians(35):
                    go = False
                    self._prefer_dir = 1.0 if way > 0 else -1.0
                    if abs(way) > math.radians(120):  # behind: back out first (below), then turn
                        self._prefer_dir = 1.0 if float(open_all[around > 0].sum()) >= float(open_all[around < 0].sum()) else -1.0
                        self._prefer_turn_deg = math.degrees(abs(way))  # after backing out, face it
                    elif self._turn_since is None:
                        self._turn_since = now          # beside: turn on the spot towards it
                        self._turn_dir = self._prefer_dir
                        self._progress = 0.0

        # Coming up on something too fast for a gentle stop (it stepped out in front): brake.
        def must_brake(run_m: float) -> bool:
            if mv is None or mv < 0.12:
                return False
            room_m = run_m - s.stop_margin - mv * s.reaction
            return room_m <= 0.02 or mv * mv / (2 * room_m) > s.soft_decel * 1.4

        if go:
            if self._turn_since is not None:
                self._turn_since = None
                self._wander = 0.0
            bv = float(v[best])
            bw = float(ks[best]) * bv
            h = float(course[best])
            self._last_heading = h
            self._last_k = float(ks[best])
            self._update_wander(now, bw * dt)
            return Decision(bv, bw, RoamStatus.FOLLOWING if goal is not None else RoamStatus.ROAMING, heading=h, free_ahead=free_ahead,
                            free_best=float(openness[best]) * s.lookahead, wander=self._wander,
                            brake=must_brake(float(run[best])))

        brake = must_brake(float(run[ks.size // 2]))
        # ---- touching something in front: give it room -----------------------------------
        if front_touch:
            back = -0.15 if self._can_reverse(pts, blind, rear_m, 0.15) else 0.0
            return Decision(back, 0.0, RoamStatus.TOO_CLOSE, free_ahead=free_ahead, wander=self._wander,
                            brake=brake)
        # Touching at a side or a corner: turn out of it (where the corners have room), below.

        # ---- no path goes forward ----------------------------------------------------------
        # Back out the way it came first (a dead end, a corner): turning on the spot in there
        # swings the corners into things and catches the wheels. Only where it can't back out
        # (or already did, just now) does it turn on the spot.
        if (self._turn_since is None and goal is None and now - self._backed_at > s.backout_again_seconds
                and self._can_reverse(pts, blind, rear_m, s.backout_m)):
            self._backed_at = now
            if self._progress > 0.3:
                self._mark_dead_end(now)
            self._progress = 0.0
            self._escape = "back"
            self._escape_speed = 0.0
            self._escape_status = RoamStatus.BLOCKED
            self._escape_turn_deg = self._prefer_turn_deg
            self._escape_dir = self._prefer_dir or 1.0
            self._escape_speed = s.backout_speed
            self._escape_until = now + s.backout_m / s.backout_speed
            return Decision(-s.backout_speed, 0.0, RoamStatus.BLOCKED, free_ahead=free_ahead,
                            wander=self._wander)
        # ---- and can't back out: turn on the spot until a way opens ----------------------
        if self._turn_since is None:
            self._turn_since = now
            if self._progress > 0.3 and goal is None:  # we drove into this: a dead end, remember it
                self._mark_dead_end(now)
            self._progress = 0.0
            left = float(free[candidates > 0].sum())
            right = float(free[candidates < 0].sum())
            self._turn_dir = 1.0 if left >= right else -1.0
            if self._prefer_dir:
                self._turn_dir = self._prefer_dir
            if goal is not None:  # turn towards the one it follows
                self._turn_dir = 1.0 if goal[1] >= 0 else -1.0
        if goal is not None:  # always towards the goal (it moves)
            self._turn_dir = 1.0 if goal[1] >= 0 else -1.0
        if now - self._turn_since > s.stuck_seconds:
            self._turn_since = None
            self._stuck_until = now + s.stuck_retry_seconds
            return Decision(0.0, 0.0, RoamStatus.STUCK, free_ahead=free_ahead, wander=self._wander)
        # The corners swing out when it turns: only where they have room.
        if not self._can_spin(pts, here, self._turn_dir):
            if self._can_spin(pts, here, -self._turn_dir):
                self._turn_dir = -self._turn_dir
            elif self._can_reverse(pts, blind, rear_m, 0.20):
                return Decision(-0.12, 0.0, RoamStatus.TURNING, free_ahead=free_ahead, wander=self._wander,
                                brake=brake)
            else:
                return Decision(0.0, 0.0, RoamStatus.TOO_CLOSE, free_ahead=free_ahead, wander=self._wander,
                                brake=brake)
        turn = self._turn_dir * s.turn_in_place
        self._update_wander(now, turn * dt)
        return Decision(0.0, turn, RoamStatus.TURNING, free_ahead=free_ahead, wander=self._wander, brake=brake)

    def can_spin(self, scan: Scan | None, direction: float) -> bool:
        """Is there room to turn on the spot this way (the box's corners swing out)?"""
        if scan is None:
            return False
        pts = np.array(scan.points(), dtype=np.float32).reshape(-1, 2)
        if len(pts):
            pts = pts[np.hypot(pts[:, 0], pts[:, 1]) < self.settings.spin_radius + 0.3]
        s = self.settings
        zero = np.zeros(1, dtype=np.float32)
        here = float(box_gap(pts, zero, zero, zero, s.body_front, s.body_back, s.body_half_width)[0]) if len(pts) else 9.0
        return self._can_spin(pts, here, direction)

    def can_reverse(self, scan: Scan | None, dist: float, rear_m: float | None = None) -> bool:
        if scan is None:
            return False
        pts = np.array(scan.points(), dtype=np.float32).reshape(-1, 2)
        return self._can_reverse(pts, blind_bins(scan.near, self.settings.blind_min_deg), rear_m, dist)

    def _can_spin(self, pts: np.ndarray, here: float, direction: float) -> bool:
        """Do the box's corners have room to turn this way (up to 45 deg)?"""
        s = self.settings
        if not len(pts):
            return True
        angles = direction * np.radians(np.arange(5, 50, 5, dtype=np.float32))
        zero = np.zeros_like(angles)
        gap = box_gap(pts, zero, zero, angles, s.body_front, s.body_back, s.body_half_width)
        return bool(gap.min() >= min(0.02, here - 0.005))

    def _can_reverse(self, pts: np.ndarray, blind: set[int], rear_m: float | None, dist: float) -> bool:
        s = self.settings
        if rear_m is not None and rear_m <= s.rear_stop_m:
            return False
        if is_blind(blind, math.pi, 10):
            return False
        back = -np.linspace(0.03, dist + s.min_clear, 6, dtype=np.float32)
        zero = np.zeros_like(back)
        gap = box_gap(pts, back, zero, zero, s.body_front, s.body_back, s.body_half_width)
        return bool(gap.min() > 0.02)
