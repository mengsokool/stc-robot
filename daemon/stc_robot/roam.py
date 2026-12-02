"""Reactive roaming: wander around an open area without a map, keeping clear of
people and things using the LiDAR scan.

Pure logic (no I/O, injectable clock and RNG) so it can be tested and simulated.

Every step:
  1. Try a fan of arcs (forward speed x turn rate) and see, for the next couple of seconds,
     how close each one would bring the robot's body to anything the LiDAR sees.
  2. Drop the arcs it couldn't stop on in time. Score the rest: fast, clear of things on
     either side, towards open space and towards a slowly changing random "wander"
     direction. So something beside the robot makes it curve away, not brake.
  3. Something within touching distance: only arcs that don't bring it any closer; if it is
     right in front, back away from it.
  4. If no arc goes forward, turn in place (sticking to one side so it doesn't dither)
     until one does; give up and report "stuck" after a while.
  5. If a cliff sensor (ESP32, in front of each wheel) sees an edge, the LiDAR can't help:
     reverse straight back (if the rear ultrasonic says it's clear), then turn away from
     the side that saw the edge, then carry on.
  6. If the wheels are told to move but the encoders say they don't, something the LiDAR
     can't see (below or above its plane) is in the way: back off and turn away as well.

The ESP32 firmware still enforces its own stop distance and watchdog underneath; this
layer just keeps the robot from getting there in the first place.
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


@dataclass
class RoamSettings:
    max_speed: float = 0.25          # m/s cruising
    max_turn: float = 1.6            # rad/s while driving
    turn_in_place: float = 1.0       # rad/s when blocked
    robot_width: float = 0.45        # m, widest part of the body
    side_margin: float = 0.10        # m extra each side of the corridor
    body_radius: float = 0.28        # m, lidar centre to the furthest point of the body
    stop_distance: float = 0.50      # m from the lidar: no forward motion closer than this
    slow_distance: float = 1.20      # m: full speed only beyond this
    lookahead: float = 3.00          # m: corridors longer than this count as fully open
    horizon: float = 1.8             # s: how far ahead arcs are tried
    side_clear: float = 0.10         # m: keep this far from the body, where there is room
    reaction: float = 0.30           # s from a scan to the wheels
    plan_decel: float = 0.80         # m/s^2 the plan counts on for stopping
    near_speed: float = 0.20         # m/s at most with something within touching distance
    wander_min_seconds: float = 6.0
    wander_max_seconds: float = 15.0
    wander_max_deg: float = 60.0
    stuck_seconds: float = 12.0      # turning in place this long -> stuck
    stuck_retry_seconds: float = 10.0
    candidate_step_deg: float = 7.5
    cliff_back_m: float = 0.30       # how far to reverse away from an edge
    cliff_back_speed: float = 0.22
    cliff_turn_deg: float = 100.0    # then turn this far away from it
    rear_stop_m: float = 0.30        # rear ultrasonic (from the body back): don't reverse closer
    blind_min_deg: float = 20.0      # hidden arcs narrower than this are the robot's own posts
    blind_front_deg: float = 15.0    # an arc reaching this close to straight ahead: don't drive
    stall_seconds: float = 1.0       # told to move, hardly moving for this long -> blocked
    stall_fraction: float = 0.3      # "hardly": less than this part of the commanded speed
    stall_turn_deg: float = 90.0     # how far to turn away after backing off
    stall_limit: int = 3             # blocked this often within stall_window -> stuck, wait
    stall_window_seconds: float = 30.0


@dataclass
class Decision:
    v: float
    w: float
    status: RoamStatus
    heading: float = 0.0        # chosen heading, rad (robot frame)
    free_ahead: float = 0.0     # m straight ahead
    free_best: float = 0.0      # m along the chosen heading
    wander: float = 0.0         # current wander target, rad

    @property
    def urgent(self) -> bool:
        """Stop quickly, not gently."""
        return self.status in (RoamStatus.TOO_CLOSE, RoamStatus.COVERED, RoamStatus.NO_LIDAR,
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
        }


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
    _last_t: float | None = None
    _escape: str | None = None       # None | "back" | "turn"
    _escape_until: float = 0.0
    _escape_dir: float = 0.0
    _escape_status: RoamStatus = RoamStatus.CLIFF
    _escape_turn_deg: float = 100.0
    _cmd: tuple[float, float] = (0.0, 0.0)   # what the last step asked for
    _stall_since: float | None = None
    _stalls: list[float] = field(default_factory=list)

    def reset(self) -> None:
        self._turn_dir = 0.0
        self._turn_since = None
        self._stuck_until = 0.0
        self._last_t = None
        self._last_heading = 0.0
        self._escape = None
        self._cmd = (0.0, 0.0)
        self._stall_since = None
        self._stalls.clear()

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
                    scan: Scan | None = None) -> Decision | None:
        """Edge handling; returns a decision while escaping, None when free to roam."""
        s = self.settings
        rear_clear = rear_m is None or rear_m > s.rear_stop_m
        if scan is not None and self._escape_status is RoamStatus.BLOCKED and not any(cliff):
            # The rear ultrasonic reads nothing in the open and when it is dead: ask the LiDAR too.
            rear_clear &= free_distance(scan.points(), math.pi, s.robot_width / 2, 2.0) > s.body_radius + 0.15
            rear_clear &= not is_blind(blind_bins(scan.near, s.blind_min_deg), math.pi, 10)
        if any(cliff):
            if self._escape != "back" or self._escape_status is not RoamStatus.CLIFF:
                self._escape = "back"
                self._escape_status = RoamStatus.CLIFF
                self._escape_turn_deg = s.cliff_turn_deg
                self._escape_until = now + s.cliff_back_m / s.cliff_back_speed
                # Turn away from the side that saw it: index 0 = left wheel, 1 = right wheel.
                left = cliff[0] if len(cliff) > 0 else False
                right = cliff[1] if len(cliff) > 1 else False
                self._escape_dir = -1.0 if left and not right else 1.0 if right and not left else (
                    self.rng.choice((-1.0, 1.0)))
                self._turn_since = None
        if self._escape == "back":
            if now < self._escape_until or any(cliff):
                if not rear_clear:
                    if self._escape_status is RoamStatus.CLIFF:
                        return Decision(0.0, 0.0, RoamStatus.CLIFF)  # edge ahead, wall behind: wait
                else:
                    return Decision(-s.cliff_back_speed, 0.0, self._escape_status)
            self._escape = "turn"
            self._escape_until = now + math.radians(self._escape_turn_deg) / s.turn_in_place
        if self._escape == "turn":
            if now < self._escape_until:
                return Decision(0.0, self._escape_dir * s.turn_in_place, self._escape_status)
            self._escape = None
            self._wander = 0.0
            self._wander_until = now + self.rng.uniform(s.wander_min_seconds, s.wander_max_seconds)
        return None

    def _stalled(self, now: float, measured: tuple[float | None, float | None], cap: float) -> bool:
        """Were we told to move for a while without the wheels following?"""
        s = self.settings
        (v, w), (mv, mw) = self._cmd, measured
        want_v = v * cap if v > 0 else v  # the firmware slows us down near an obstacle: not a stall
        if not isinstance(mv, (int, float)) or not isinstance(mw, (int, float)):
            held = False
        elif abs(want_v) > 0.06:
            held = abs(mv) < s.stall_fraction * abs(want_v)
        elif abs(v) < 0.02 and abs(w) > 0.3:
            held = abs(mw) < s.stall_fraction * abs(w)
        else:
            held = False
        if not held:
            self._stall_since = None
            return False
        if self._stall_since is None:
            self._stall_since = now
        return now - self._stall_since >= s.stall_seconds

    def _on_stall(self, scan: Scan | None, now: float) -> Decision:
        s = self.settings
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
        # Going backwards (or turning) and held: don't push that way again, turn instead.
        self._escape = "back" if forward and abs(self._cmd[0]) > 0.02 else "turn"
        self._escape_until = now + (s.cliff_back_m / s.cliff_back_speed if self._escape == "back"
                                    else math.radians(s.stall_turn_deg) / s.turn_in_place)
        return Decision(0.0, 0.0, RoamStatus.BLOCKED, wander=self._wander)

    def step(self, scan: Scan | None, now: float, base_near_m: float | None = None,
             cliff: tuple[bool, ...] = (), rear_m: float | None = None,
             measured: tuple[float | None, float | None] = (None, None),
             forward_cap: float = 1.0) -> Decision:
        """`measured` = (v, w) from the encoders; `forward_cap` = the firmware's speed cap."""
        if not any(cliff) and self._stalled(now, measured, forward_cap):
            decision = self._on_stall(scan, now)
        else:
            decision = self._step(scan, now, base_near_m, cliff, rear_m)
        self._cmd = (decision.v, decision.w)
        return decision

    def _step(self, scan: Scan | None, now: float, base_near_m: float | None,
              cliff: tuple[bool, ...], rear_m: float | None) -> Decision:
        s = self.settings
        dt = 0.0 if self._last_t is None else max(0.0, min(0.5, now - self._last_t))
        self._last_t = now

        escaping = self._cliff_step(now, cliff, rear_m, scan)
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
        if is_blind(blind, 0.0, s.blind_front_deg):
            return Decision(0.0, 0.0, RoamStatus.COVERED, wander=self._wander)

        if now < self._stuck_until:
            return Decision(0.0, 0.0, RoamStatus.STUCK, wander=self._wander)

        # ---- what's around, as points ------------------------------------------------
        obstacles = scan.points()
        nearest = min(scan.ranges, default=math.inf)
        if base_near_m is not None and base_near_m > 0:
            obstacles.append((base_near_m, 0.0))  # front ultrasonic: what the LiDAR's plane misses
        for b in blind:  # a covered side may hold anything: keep off it
            a = math.radians(b * BIN_DEG)
            obstacles.append((0.60 * math.cos(a), 0.60 * math.sin(a)))
        reach = s.body_radius + max(1.0, s.max_speed * s.horizon) + 0.6
        pts = np.array([q for q in obstacles if math.hypot(*q) < reach], dtype=np.float32).reshape(-1, 2)

        half = s.robot_width / 2 + s.side_margin
        step = math.radians(s.candidate_step_deg)
        n = int(round(math.radians(90) / step))
        candidates = [i * step for i in range(-n, n + 1)]
        free = {h: 0.0 if is_blind(blind, h, 5) else free_distance(obstacles, h, half, s.lookahead)
                for h in candidates}
        free_ahead = free[0.0]

        # ---- try the arcs ------------------------------------------------------------
        too_close = nearest < s.body_radius + 0.05
        top = min(s.max_speed, s.near_speed) if too_close else s.max_speed
        vs = np.array([0.15, 0.3, 0.5, 0.75, 1.0], dtype=np.float32) * top
        ws = np.linspace(-s.max_turn, s.max_turn, 21, dtype=np.float32)
        v, w = (g.ravel() for g in np.meshgrid(vs, ws, indexing="ij"))
        t = np.linspace(s.horizon / 9, s.horizon, 9, dtype=np.float32)
        th = np.outer(w, t)
        straight = np.abs(w) < 1e-3
        wd = np.where(straight, 1.0, w)
        x = np.where(straight[:, None], np.outer(v, t), (v / wd)[:, None] * np.sin(th))
        y = np.where(straight[:, None], 0.0, (v / wd)[:, None] * (1 - np.cos(th)))
        if len(pts):
            gap = np.sqrt(((x[..., None] - pts[:, 0]) ** 2 + (y[..., None] - pts[:, 1]) ** 2).min(axis=2)) - s.body_radius
        else:
            gap = np.full(x.shape, 9.0, dtype=np.float32)
        # Keep side_clear from things; already closer than that: just don't get any closer.
        here = float(np.hypot(pts[:, 0], pts[:, 1]).min()) - s.body_radius if len(pts) else 9.0
        hit = gap < min(s.side_clear, here - 0.01)
        first = np.where(hit.any(axis=1), hit.argmax(axis=1), len(t))
        run = np.where(first < len(t), v * t[np.minimum(first, len(t) - 1)] - v * t[0], 99.0)
        ok = run >= v * s.reaction + v * v / (2 * s.plan_decel)
        # Where each arc is heading, and how open it is that way.
        course = np.clip(w * s.horizon * 0.6, -math.pi / 2, math.pi / 2)
        openness = np.array([free[candidates[int(round(h / step)) + n]] for h in course]) / s.lookahead
        ok &= openness * s.lookahead > s.body_radius + 0.10
        score = (1.0 * v / s.max_speed
                 + 0.7 * np.clip(gap.min(axis=1), 0, 0.6) / 0.6
                 + 1.0 * openness
                 - 0.45 * np.abs(course - self._wander) / math.pi
                 - 0.20 * np.abs(w - self._cmd[1]) / s.max_turn)
        usable = np.where(ok, score, -np.inf)
        best = int(usable.argmax())
        # Something touching the front: never squeeze past it, back away instead.
        front_touch = too_close and any(math.hypot(px, py) < s.body_radius + 0.05 and px > 0.5 * math.hypot(px, py)
                                        for px, py in scan.points())
        go = bool(ok[best]) and not front_touch
        if go and self._turn_since is not None:  # leave turning on the spot only for a real way out
            go = v[best] >= 0.3 * top and abs(float(course[best])) < math.radians(60)

        if go:
            if self._turn_since is not None:
                self._turn_since = None
                self._wander = 0.0
            bv, bw, h = float(v[best]), float(w[best]), float(course[best])
            self._last_heading = h
            self._update_wander(now, bw * dt)
            return Decision(bv, bw, RoamStatus.ROAMING, heading=h, free_ahead=free_ahead,
                            free_best=float(openness[best]) * s.lookahead, wander=self._wander)

        # ---- touching something in front: give it room -----------------------------------
        if too_close:
            ahead = any(math.hypot(px, py) < s.body_radius + 0.15 and px > 0 for px, py in scan.points())
            room = (free_distance(scan.points(), math.pi, s.robot_width / 2, 2.0) > s.body_radius + 0.25
                    and not is_blind(blind, math.pi, 10) and (rear_m is None or rear_m > s.rear_stop_m))
            back = -0.15 if ahead and room else 0.0
            return Decision(back, 0.0, RoamStatus.TOO_CLOSE, free_ahead=free_ahead, wander=self._wander)

        # ---- no arc goes forward: turn in place until one does ---------------------------
        if self._turn_since is None:
            self._turn_since = now
            left = sum(free[h] for h in candidates if h > 0)
            right = sum(free[h] for h in candidates if h < 0)
            self._turn_dir = 1.0 if left >= right else -1.0
        if now - self._turn_since > s.stuck_seconds:
            self._turn_since = None
            self._stuck_until = now + s.stuck_retry_seconds
            return Decision(0.0, 0.0, RoamStatus.STUCK, free_ahead=free_ahead, wander=self._wander)
        turn = self._turn_dir * s.turn_in_place
        self._update_wander(now, turn * dt)
        return Decision(0.0, turn, RoamStatus.TURNING, free_ahead=free_ahead, wander=self._wander)
