"""Reactive roaming: wander around an open area without a map, keeping clear of
people and things using the LiDAR scan.

Pure logic (no I/O, injectable clock and RNG) so it can be tested and simulated.

Every step:
  1. For each candidate heading (-90..+90 deg), measure how far the robot could drive
     straight along it: the nearest scan point inside a corridor as wide as the robot.
  2. Score headings: long free corridors win, with a pull towards a slowly changing
     random "wander" direction and a small penalty for changing direction.
  3. Drive towards the best heading; speed falls as the free distance shrinks.
  4. If nothing is open ahead, turn in place (sticking to one side so it doesn't dither)
     until the way forward clears; give up and report "stuck" after a while.
  5. If a cliff sensor (ESP32, in front of each wheel) sees an edge, the LiDAR can't help:
     reverse straight back (if the rear ultrasonic says it's clear), then turn away from
     the side that saw the edge, then carry on.

The ESP32 firmware still enforces its own stop distance and watchdog underneath; this
layer just keeps the robot from getting there in the first place.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from enum import Enum

from .lidar import Scan


class RoamStatus(str, Enum):
    ROAMING = "roaming"
    TURNING = "turning"        # nothing open ahead: rotating in place
    STUCK = "stuck"            # rotated for too long without finding a way: waiting
    TOO_CLOSE = "too_close"    # something is touching distance: hold still
    CLIFF = "cliff"            # edge / step down under the front: backing off and turning away
    NO_LIDAR = "no_lidar"      # scan missing or stale: hold still


@dataclass
class RoamSettings:
    max_speed: float = 0.25          # m/s cruising
    max_turn: float = 0.9            # rad/s while driving
    turn_in_place: float = 0.6       # rad/s when blocked
    robot_width: float = 0.45        # m, widest part of the body
    side_margin: float = 0.10        # m extra each side of the corridor
    body_radius: float = 0.28        # m, lidar centre to the furthest point of the body
    stop_distance: float = 0.50      # m from the lidar: no forward motion closer than this
    slow_distance: float = 1.20      # m: full speed only beyond this
    lookahead: float = 2.50          # m: corridors longer than this count as fully open
    heading_gain: float = 1.6        # rad/s per rad of heading error
    wander_min_seconds: float = 6.0
    wander_max_seconds: float = 15.0
    wander_max_deg: float = 60.0
    stuck_seconds: float = 12.0      # turning in place this long -> stuck
    stuck_retry_seconds: float = 10.0
    candidate_step_deg: float = 7.5
    cliff_back_m: float = 0.25       # how far to reverse away from an edge
    cliff_back_speed: float = 0.12
    cliff_turn_deg: float = 100.0    # then turn this far away from it
    rear_stop_m: float = 0.30        # rear ultrasonic (from the body back): don't reverse closer


@dataclass
class Decision:
    v: float
    w: float
    status: RoamStatus
    heading: float = 0.0        # chosen heading, rad (robot frame)
    free_ahead: float = 0.0     # m straight ahead
    free_best: float = 0.0      # m along the chosen heading
    wander: float = 0.0         # current wander target, rad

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

    def reset(self) -> None:
        self._turn_dir = 0.0
        self._turn_since = None
        self._stuck_until = 0.0
        self._last_t = None
        self._last_heading = 0.0
        self._escape = None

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

    def _cliff_step(self, now: float, cliff: tuple[bool, ...], rear_m: float | None) -> Decision | None:
        """Edge handling; returns a decision while escaping, None when free to roam."""
        s = self.settings
        rear_clear = rear_m is None or rear_m > s.rear_stop_m
        if any(cliff):
            if self._escape != "back":
                self._escape = "back"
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
                    return Decision(0.0, 0.0, RoamStatus.CLIFF)  # edge ahead, wall behind: wait
                return Decision(-s.cliff_back_speed, 0.0, RoamStatus.CLIFF)
            self._escape = "turn"
            self._escape_until = now + math.radians(s.cliff_turn_deg) / s.turn_in_place
        if self._escape == "turn":
            if now < self._escape_until:
                return Decision(0.0, self._escape_dir * s.turn_in_place, RoamStatus.CLIFF)
            self._escape = None
            self._wander = 0.0
            self._wander_until = now + self.rng.uniform(s.wander_min_seconds, s.wander_max_seconds)
        return None

    def step(self, scan: Scan | None, now: float, base_near_m: float | None = None,
             cliff: tuple[bool, ...] = (), rear_m: float | None = None) -> Decision:
        s = self.settings
        dt = 0.0 if self._last_t is None else max(0.0, min(0.5, now - self._last_t))
        self._last_t = now

        escaping = self._cliff_step(now, cliff, rear_m)
        if escaping is not None:
            return escaping

        if scan is None:
            self._turn_since = None
            return Decision(0.0, 0.0, RoamStatus.NO_LIDAR, wander=self._wander)

        points = scan.points()
        # Touching distance anywhere: never move into someone standing right next to it.
        nearest = min(scan.ranges, default=math.inf)
        if nearest < s.body_radius + 0.05:
            return Decision(0.0, 0.0, RoamStatus.TOO_CLOSE, wander=self._wander)

        half = s.robot_width / 2 + s.side_margin
        step = math.radians(s.candidate_step_deg)
        n = int(round(math.radians(90) / step))
        candidates = [i * step for i in range(-n, n + 1)]
        free = {h: free_distance(points, h, half, s.lookahead) for h in candidates}
        free_ahead = free[0.0] if 0.0 in free else free_distance(points, 0.0, half, s.lookahead)
        if base_near_m is not None and base_near_m > 0:
            free_ahead = min(free_ahead, base_near_m)

        if now < self._stuck_until:
            return Decision(0.0, 0.0, RoamStatus.STUCK, free_ahead=free_ahead, wander=self._wander)

        open_threshold = s.stop_distance + 0.15
        open_headings = [h for h in candidates if free[h] > open_threshold]

        # ---- blocked: turn in place until the front opens up ----------------------------
        blocked_ahead = free_ahead <= s.stop_distance
        if not open_headings or (blocked_ahead and self._turn_since is not None):
            if self._turn_since is None:
                self._turn_since = now
                left = sum(free[h] for h in candidates if h > 0)
                right = sum(free[h] for h in candidates if h < 0)
                self._turn_dir = 1.0 if left >= right else -1.0
            if now - self._turn_since > s.stuck_seconds:
                self._turn_since = None
                self._stuck_until = now + s.stuck_retry_seconds
                return Decision(0.0, 0.0, RoamStatus.STUCK, free_ahead=free_ahead, wander=self._wander)
            w = self._turn_dir * s.turn_in_place
            self._update_wander(now, w * dt)
            return Decision(0.0, w, RoamStatus.TURNING, free_ahead=free_ahead, wander=self._wander)

        # Front reopened (or never blocked): leave turn-in-place once it is clearly open.
        if self._turn_since is not None:
            if free_ahead < s.slow_distance * 0.8 and open_headings and min(abs(h) for h in open_headings) > 0.3:
                w = self._turn_dir * s.turn_in_place
                self._update_wander(now, w * dt)
                return Decision(0.0, w, RoamStatus.TURNING, free_ahead=free_ahead, wander=self._wander)
            self._turn_since = None
            self._wander = 0.0

        # ---- choose a heading ----------------------------------------------------------
        def score(h: float) -> float:
            openness = min(free[h], s.lookahead) / s.lookahead
            return (openness
                    - 0.35 * abs(h - self._wander) / math.pi
                    - 0.15 * abs(h - self._last_heading) / math.pi
                    - 0.10 * abs(h) / math.pi)

        best = max(open_headings, key=score)
        self._last_heading = best

        def ramp(d: float) -> float:
            return max(0.0, min(1.0, (d - s.stop_distance) / (s.slow_distance - s.stop_distance)))

        # Slow down for whatever is ahead now and along the way we're turning to;
        # big heading changes are done mostly on the spot.
        v = s.max_speed * min(ramp(free_ahead), ramp(free[best])) * max(0.0, math.cos(best)) ** 2
        w = max(-s.max_turn, min(s.max_turn, s.heading_gain * best))
        self._update_wander(now, w * dt)
        return Decision(v, w, RoamStatus.ROAMING, heading=best, free_ahead=free_ahead,
                        free_best=free[best], wander=self._wander)
