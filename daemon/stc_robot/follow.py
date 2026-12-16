"""Follow one person: keep track of them all round, drive after them, find them again.

Pure logic (no I/O, the clock comes from outside) so it can be simulated and tested.

Tracking runs on the LiDAR, not the camera: it sees all round, in any light, and does
not care which way the person faces.
  1. Each scan is cut into clusters; person-sized ones (a body, or a leg, or two legs close
     together) become candidates.
  2. Every candidate is tracked in a fixed frame (the wheels' dead reckoning takes the
     robot's own motion out) with a constant-velocity Kalman filter, so the tracker knows
     where each one is heading. Things that never move (chair legs, posts) keep their own
     tracks and so don't get mixed up with the person walking past them.
  3. The person followed is one of those tracks. A track carries on through a short
     occlusion on its prediction; someone crossing in between is told apart by the gating
     on position and velocity.
The camera does one job: remember what the person looks like (colours of their clothes,
which work from the front and from the back) and check that whoever the robot finds
again is the same person. It only looks straight ahead, at the distance the LiDAR gives,
so it needs no calibration against the LiDAR.

Losing them: keep going to where they were last seen (round the corner they took), take
the nearest person-sized track that turns up near where they should be by now, check them
with the camera, and if that fails turn to each moving person nearby in turn and check
them. Give up after search_seconds.
"""

from __future__ import annotations

import heapq
import math
from collections import deque
from dataclasses import dataclass, field
from enum import Enum
from typing import Callable

import numpy as np

from .lidar import Scan
from .roam import Decision, Navigator, RoamStatus


class FollowState(str, Enum):
    LOCKING = "locking"          # turning to the person in front, learning what they look like
    FOLLOWING = "following"
    WAITING = "waiting"          # close enough: stand and face them
    SEARCHING = "searching"      # lost them: going to where they were, looking
    CHECKING = "checking"        # turned to someone: is it them?
    DONE = "done"                # stopped (asked to, gave up, or never found anyone)


@dataclass
class FollowSettings:
    distance: float = 0.9          # m from the LiDAR centre to the person to keep
    max_speed: float | None = None  # None: the navigator's max_speed
    lock_cone_deg: float = 40.0    # at the start, the person is in front within this
    lock_range: float = 2.5        # m
    max_range: float = 6.0         # m: candidates further than this are ignored
    min_range: float = 0.32        # m: closer is the robot's own body
    leg_pair: float = 0.50         # m: two leg clusters this close are one person
    max_width: float = 0.75        # m: wider clusters are walls or furniture
    accel_noise: float = 2.0       # m/s^2: how sharply people change pace or direction
    meas_noise: float = 0.07       # m
    gate: float = 13.8             # chi^2 (2 dof, 99.9 %)
    gate_m: float = 0.9            # m: and never further than this
    coast_seconds: float = 2.0     # keep a lost target on its prediction this long
    track_timeout: float = 1.5     # other tracks unseen this long are dropped
    moved_m: float = 0.6           # a track that went this far from where it began walks
    sweep_turn: float = 0.4        # rad/s: looking round for them, always the same way
    search_seconds: float = 45.0   # then give up
    max_seconds: float = 600.0     # follow at most this long
    # Camera check (Bhattacharyya distance of clothing colours: 0 same .. 1 different).
    same_below: float = 0.35
    other_above: float = 0.55
    sample_bearing_deg: float = 7.0  # this near the middle: no need to know which way the picture is
    sample_side_deg: float = 24.0    # further out (inside the picture) once that is known
    camera_hfov_deg: float = 62.0
    max_samples: int = 8
    face_turn: float = 0.5         # rad/s at most when turning to face someone
    behind_deg: float = 70.0       # further round than this: turn on the spot first
    # Route round things (a small grid of what the LiDAR saw in the last seconds).
    grid_res: float = 0.12         # m per cell
    grid_size: float = 10.0        # m across, centred on the robot
    keep_clear: float = 0.21       # m: cells this close to anything are blocked for the body (half its width + a little)
    prefer_clear: float = 0.45     # m: ... and this close cost extra (keeps off walls)
    memory_seconds: float = 3.0    # scans kept for the grid
    reject_seconds: float = 10.0   # someone found not to be them isn't checked again for this long


# ------------------------------------------------------------------ LiDAR clusters
def person_candidates(scan: Scan, s: FollowSettings) -> list[tuple[float, float]]:
    """Person-sized clusters in the robot frame: (x, y) of each."""
    a = np.asarray(scan.angles, dtype=np.float64)
    r = np.asarray(scan.ranges, dtype=np.float64)
    keep = (r > s.min_range) & (r < s.max_range)
    a, r = a[keep], r[keep]
    if len(a) < 2:
        return []
    order = np.argsort(a)
    a, r = a[order], r[order]
    x, y = r * np.cos(a), r * np.sin(a)
    gaps = np.hypot(np.diff(x), np.diff(y))
    thr = 0.10 + 0.03 * np.minimum(r[:-1], r[1:])
    breaks = list(np.where(gaps > thr)[0] + 1)
    bounds = list(zip([0] + breaks, breaks + [len(a)]))
    # The first and last clusters meet across +-180 deg if their ends are close.
    if len(bounds) > 1:
        g = math.hypot(x[0] - x[-1], y[0] - y[-1])
        if g < 0.10 + 0.03 * min(r[0], r[-1]):
            first, last = bounds[0], bounds[-1]
            bounds = bounds[1:-1] + [(last[0], first[1] + len(a))]
    xs, ys = np.concatenate([x, x]), np.concatenate([y, y])
    blobs: list[tuple[float, float, float]] = []
    for b0, b1 in bounds:
        if b1 - b0 < 2:
            continue
        cx, cy = xs[b0:b1], ys[b0:b1]
        width = math.hypot(cx[-1] - cx[0], cy[-1] - cy[0])
        if 0.03 <= width <= s.max_width:
            blobs.append((float(cx.mean()), float(cy.mean()), width))
    # Legs: pair up small clusters that are close together.
    legs = [i for i, b in enumerate(blobs) if b[2] < 0.28]
    used: set[int] = set()
    out: list[tuple[float, float]] = []
    pairs = sorted(((math.hypot(blobs[i][0] - blobs[j][0], blobs[i][1] - blobs[j][1]), i, j)
                    for k, i in enumerate(legs) for j in legs[k + 1:]))
    for d, i, j in pairs:
        if d > s.leg_pair or i in used or j in used:
            continue
        used.update((i, j))
        out.append(((blobs[i][0] + blobs[j][0]) / 2, (blobs[i][1] + blobs[j][1]) / 2))
    out.extend((b[0], b[1]) for i, b in enumerate(blobs) if i not in used)
    return out


# ------------------------------------------------------------------ routes round things
def _disk(r_cells: int) -> list[tuple[int, int]]:
    return [(i, j) for i in range(-r_cells, r_cells + 1) for j in range(-r_cells, r_cells + 1)
            if i * i + j * j <= r_cells * r_cells]


def _dilate(occ: np.ndarray, r_cells: int) -> np.ndarray:
    out = occ.copy()
    n, m = occ.shape
    for i, j in _disk(r_cells):
        if i == 0 and j == 0:
            continue
        out[max(i, 0):n + min(i, 0), max(j, 0):m + min(j, 0)] |= occ[max(-i, 0):n + min(-i, 0),
                                                                      max(-j, 0):m + min(-j, 0)]
    return out


@dataclass
class Grid:
    """Blocked / costly cells around (cx, cy) in the world frame."""
    cx: float
    cy: float
    res: float
    blocked: np.ndarray
    costly: np.ndarray

    @property
    def n(self) -> int:
        return self.blocked.shape[0]

    def cell(self, x: float, y: float) -> tuple[int, int]:
        h = self.n // 2
        return int(round((x - self.cx) / self.res)) + h, int(round((y - self.cy) / self.res)) + h

    def point(self, i: int, j: int) -> tuple[float, float]:
        h = self.n // 2
        return self.cx + (i - h) * self.res, self.cy + (j - h) * self.res

    def inside(self, i: int, j: int) -> bool:
        return 0 <= i < self.n and 0 <= j < self.n

    def clear_line(self, a: tuple[float, float], b: tuple[float, float], skip: float = 0.3) -> bool:
        """Nothing blocked on the way from a to b (after the first `skip` m: the robot itself
        may stand closer to things than keep_clear)."""
        d = math.dist(a, b)
        for k in range(int(d / (self.res * 0.5)) + 1):
            if k * self.res * 0.5 < skip:
                continue
            f = k * self.res * 0.5 / max(d, 1e-9)
            i, j = self.cell(a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f)
            if self.inside(i, j) and self.blocked[i, j]:
                return False
        return True


def build_grid(points: np.ndarray, cx: float, cy: float, s: "FollowSettings") -> Grid:
    n = int(s.grid_size / s.grid_res) | 1
    occ = np.zeros((n, n), dtype=bool)
    if len(points):
        h = n // 2
        ij = np.round((points - np.array([cx, cy])) / s.grid_res).astype(int) + h
        ok = (ij[:, 0] >= 0) & (ij[:, 0] < n) & (ij[:, 1] >= 0) & (ij[:, 1] < n)
        occ[ij[ok, 0], ij[ok, 1]] = True
    # Round, not up: at 12 cm cells rounding up blocked a 1 m corridor down to a 30 cm lane.
    blocked = _dilate(occ, max(1, int(round(s.keep_clear / s.grid_res))))
    costly = _dilate(occ, max(1, int(round(s.prefer_clear / s.grid_res))))
    return Grid(cx, cy, s.grid_res, blocked, costly)


def plan_route(grid: Grid, start: tuple[float, float], goal: tuple[float, float],
               max_nodes: int = 20000) -> list[tuple[float, float]] | None:
    """A* over the grid, 8-connected: world points from start to goal, or None."""
    si, sj = grid.cell(*start)
    gi, gj = grid.cell(*goal)
    gi, gj = min(max(gi, 0), grid.n - 1), min(max(gj, 0), grid.n - 1)
    blocked = grid.blocked.copy()
    # The robot may be closer to things than keep_clear, and the goal is a person: free both.
    for ci, cj, r in ((si, sj, 3), (gi, gj, 3)):
        blocked[max(ci - r, 0):ci + r + 1, max(cj - r, 0):cj + r + 1] = False
    if not grid.inside(si, sj):
        return None
    moves = [(1, 0, 1.0), (-1, 0, 1.0), (0, 1, 1.0), (0, -1, 1.0),
             (1, 1, 1.414), (1, -1, 1.414), (-1, 1, 1.414), (-1, -1, 1.414)]
    best = {(si, sj): 0.0}
    came: dict[tuple[int, int], tuple[int, int]] = {}
    heap = [(math.hypot(gi - si, gj - sj), 0.0, si, sj)]
    seen = 0
    while heap and seen < max_nodes:
        _, g, i, j = heapq.heappop(heap)
        if (i, j) == (gi, gj):
            path = [(i, j)]
            while path[-1] in came:
                path.append(came[path[-1]])
            return [grid.point(a, b) for a, b in reversed(path)]
        if g > best.get((i, j), math.inf):
            continue
        seen += 1
        for di, dj, c in moves:
            a, b = i + di, j + dj
            if not grid.inside(a, b) or blocked[a, b]:
                continue
            ng = g + c * (3.0 if grid.costly[a, b] else 1.0)
            if ng < best.get((a, b), math.inf):
                best[(a, b)] = ng
                came[(a, b)] = (i, j)
                heapq.heappush(heap, (ng + math.hypot(gi - a, gj - b), ng, a, b))
    return None


# ------------------------------------------------------------------ tracking
@dataclass
class Track:
    id: int
    x: np.ndarray                 # world x, y, vx, vy
    P: np.ndarray
    born: float
    last: float
    origin: tuple[float, float]
    hits: int = 1
    moved: bool = False

    @property
    def pos(self) -> tuple[float, float]:
        return float(self.x[0]), float(self.x[1])

    @property
    def speed(self) -> float:
        return float(math.hypot(self.x[2], self.x[3]))


class Tracker:
    def __init__(self, s: FollowSettings):
        self.s = s
        self.tracks: dict[int, Track] = {}
        self._next = 1
        # Things that stood still for a while (posts, chair legs): (x, y, remember until).
        self.fixtures: list[tuple[float, float, float]] = []

    def predict(self, dt: float) -> None:
        if dt <= 0:
            return
        F = np.eye(4)
        F[0, 2] = F[1, 3] = dt
        q = self.s.accel_noise ** 2
        G = np.array([[dt * dt / 2, 0], [0, dt * dt / 2], [dt, 0], [0, dt]])
        Q = G @ G.T * q
        for t in self.tracks.values():
            t.x = F @ t.x
            t.P = F @ t.P @ F.T + Q

    def update(self, now: float, points: list[tuple[float, float]], keep: int | None = None) -> None:
        """Associate this scan's candidates (world frame) with the tracks, start new ones."""
        R = np.eye(2) * self.s.meas_noise ** 2
        pairs = []
        for tid, t in self.tracks.items():
            S = t.P[:2, :2] + R
            Si = np.linalg.inv(S)
            for j, (px, py) in enumerate(points):
                d = np.array([px - t.x[0], py - t.x[1]])
                m = float(d @ Si @ d)
                if m < self.s.gate and math.hypot(*d) < self.s.gate_m:
                    pairs.append((m, tid, j))
        pairs.sort()
        taken_t: set[int] = set()
        taken_p: set[int] = set()
        for m, tid, j in pairs:
            if tid in taken_t or j in taken_p:
                continue
            taken_t.add(tid)
            taken_p.add(j)
            t = self.tracks[tid]
            S = t.P[:2, :2] + R
            K = t.P[:, :2] @ np.linalg.inv(S)
            z = np.array(points[j]) - t.x[:2]
            t.x = t.x + K @ z
            t.P = (np.eye(4) - K @ np.eye(2, 4)) @ t.P
            t.last = now
            t.hits += 1
            if math.hypot(t.x[0] - t.origin[0], t.x[1] - t.origin[1]) > self.s.moved_m:
                t.moved = True
        for j, p in enumerate(points):
            if j not in taken_p and len(self.tracks) < 40:
                P = np.diag([0.05, 0.05, 1.0, 1.0])
                self.tracks[self._next] = Track(self._next, np.array([p[0], p[1], 0.0, 0.0]), P,
                                                now, now, (p[0], p[1]))
                self._next += 1
        for tid in [tid for tid, t in self.tracks.items()
                    if tid != keep and now - t.last > self.s.track_timeout]:
            t = self.tracks.pop(tid)
            if self._is_fixture(t, now):
                self.fixtures.append((t.pos[0], t.pos[1], now + 120.0))
        self.fixtures = [f for f in self.fixtures if f[2] > now][-60:]

    @staticmethod
    def _is_fixture(t: Track, now: float) -> bool:
        return not t.moved and t.last - t.born > 4.0 and t.hits > 15

    def fixture_near(self, x: float, y: float, now: float, radius: float = 0.4, skip: int | None = None) -> bool:
        """Is there something that never moves here (a post the person walked past)?"""
        if any(math.hypot(fx - x, fy - y) < radius for fx, fy, _ in self.fixtures):
            return True
        return any(t.id != skip and self._is_fixture(t, now) and math.dist(t.pos, (x, y)) < radius
                   for t in self.tracks.values())


# ------------------------------------------------------------------ appearance
def colour_distance(a: np.ndarray, b: np.ndarray) -> float:
    """Bhattacharyya distance of two histograms: 0 = same, 1 = nothing in common."""
    pa, pb = a / max(float(a.sum()), 1e-9), b / max(float(b.sum()), 1e-9)
    return float(math.sqrt(max(0.0, 1.0 - float(np.sqrt(pa * pb).sum()))))


@dataclass
class Look:
    """What the camera sees straight ahead at a distance: a colour histogram, and when."""
    hist: np.ndarray
    t: float


# Camera: (distance m, where in the picture: part of its width from the middle, + = right)
# -> what is there, as wide as a person at that distance; None: no camera or no frame.
LookFn = Callable[[float, float], "Look | None"]


# ------------------------------------------------------------------ the follower
@dataclass
class FollowStatus:
    state: FollowState
    reason: str = ""
    target: tuple[float, float] | None = None   # robot frame
    lost_seconds: float = 0.0
    samples: int = 0

    def snapshot(self) -> dict:
        return {
            "state": self.state.value,
            "reason": self.reason,
            "targetDistanceM": round(math.hypot(*self.target), 2) if self.target else None,
            "targetBearingDeg": round(math.degrees(math.atan2(self.target[1], self.target[0])), 1)
            if self.target else None,
            "lostSeconds": round(self.lost_seconds, 1),
            "appearanceSamples": self.samples,
        }


@dataclass
class Follower:
    navigator: Navigator
    settings: FollowSettings = field(default_factory=FollowSettings)
    look: LookFn | None = None

    def __post_init__(self) -> None:
        self.tracker = Tracker(self.settings)
        self.state = FollowState.DONE
        self.reason = "not started"
        self.target: int | None = None
        self.samples: list[np.ndarray] = []
        self._pose = (0.0, 0.0, 0.0)
        self._t: float | None = None
        self._scan_t: float | None = None
        self._scan_wall: float | None = None
        self._started = 0.0
        self._lost_at: float | None = None
        self._last_seen: tuple[float, float] | None = None   # world
        self._last_vel = (0.0, 0.0)
        self._rejected: dict[int, float] = {}   # track id -> not again before
        self._checking: int | None = None
        self._check_since = 0.0
        self._memory: deque = deque()             # (t, world points) of recent scans
        self._poses: deque = deque(maxlen=40)     # (t, pose): where it was when a scan was taken
        self._route: tuple[float, tuple[float, float], list] | None = None
        self._bearings: list[tuple[float, float, float]] = []  # (t, bearing of target, w)
        self._cmd = (0.0, 0.0)
        self._mirror_votes = 0        # + : the picture is not mirrored (kept across follows)
        self._mismatch = 0            # pictures in a row of the track that don't look like them
        self._still_at_fixture: float | None = None
        self._sweep_dir = 1.0          # looking round for them: this way (+ = left)
        self._swept = 0.0              # rad turned while looking round
        self._arrived = False          # got to where they were last seen
        self._check_turn: float | None = None
        self._trail: deque = deque()   # (t, where the person was): not an obstacle
        self._heading: float | None = None  # last LiDAR heading (ScanTurn)
        self._sweep_th = 0.0
        self._facing = False          # turning on the spot to face where it goes (hysteresis)

    # -------------------------------------------------------------- control
    @property
    def active(self) -> bool:
        return self.state is not FollowState.DONE

    def start(self, now: float) -> None:
        self.tracker = Tracker(self.settings)
        self.state = FollowState.LOCKING
        self.reason = ""
        self.target = None
        self.samples = []
        self._started = now
        self._lock_views: list[Look] = []
        self._mismatch = 0
        self._lost_at = None
        self._last_seen = None
        self._rejected = {}
        self._checking = None
        self._bearings = []
        self._memory.clear()
        self._poses.clear()
        self._route = None
        self._t = self._scan_t = self._scan_wall = None
        self._heading = None
        self.navigator.reset()

    def stop(self, reason: str) -> None:
        if self.state is not FollowState.DONE:
            self.state = FollowState.DONE
            self.reason = reason

    def status(self) -> FollowStatus:
        tgt = None
        if self.target is not None and self.target in self.tracker.tracks:
            tgt = self._to_robot(*self.tracker.tracks[self.target].pos)
        lost = 0.0 if self._lost_at is None or self._t is None else self._t - self._lost_at
        return FollowStatus(self.state, self.reason, tgt, lost, len(self.samples))

    # -------------------------------------------------------------- frames
    def _odometry(self, now: float, measured: tuple[float | None, float | None],
                  heading: float | None = None) -> None:
        mv, mw = measured
        v, w = (mv, mw) if isinstance(mv, (int, float)) and isinstance(mw, (int, float)) else self._cmd
        if self._t is not None:
            dt = max(0.0, min(0.5, now - self._t))
            x, y, th = self._pose
            if heading is not None and self._heading is not None:
                th2 = th + (heading - self._heading)
            else:
                th2 = th + w * dt
            x += v * dt * math.cos((th + th2) / 2)
            y += v * dt * math.sin((th + th2) / 2)
            self._pose = (x, y, math.atan2(math.sin(th2), math.cos(th2)))
        self._t = now
        self._heading = heading
        self._poses.append((now, self._pose))

    def _pose_at(self, t: float) -> tuple[float, float, float]:
        """Where the robot was at time t (a scan is a little older than now: turning, that
        matters, 0.1 s at 1 rad/s puts someone 3 m away 30 cm off)."""
        if not self._poses or t >= self._poses[-1][0]:
            return self._pose
        prev = self._poses[0]
        for cur in self._poses:
            if cur[0] >= t:
                t0, p0 = prev
                t1, p1 = cur
                f = 0.0 if t1 <= t0 else max(0.0, min(1.0, (t - t0) / (t1 - t0)))
                dth = math.atan2(math.sin(p1[2] - p0[2]), math.cos(p1[2] - p0[2]))
                return (p0[0] + (p1[0] - p0[0]) * f, p0[1] + (p1[1] - p0[1]) * f, p0[2] + dth * f)
            prev = cur
        return self._poses[0][1]

    def _to_world_at(self, pose: tuple[float, float, float], x: float, y: float) -> tuple[float, float]:
        px, py, th = pose
        c, s = math.cos(th), math.sin(th)
        return px + x * c - y * s, py + x * s + y * c

    def _to_world(self, x: float, y: float) -> tuple[float, float]:
        px, py, th = self._pose
        c, s = math.cos(th), math.sin(th)
        return px + x * c - y * s, py + x * s + y * c

    def _to_robot(self, x: float, y: float) -> tuple[float, float]:
        px, py, th = self._pose
        dx, dy = x - px, y - py
        c, s = math.cos(th), math.sin(th)
        return dx * c + dy * s, -dx * s + dy * c

    # -------------------------------------------------------------- appearance
    def _sample(self, now: float, dist: float, w: float) -> Look | None:
        """What the person looks like in the latest picture: where the LiDAR says they were
        when it was taken, if the robot wasn't turning fast and they were in the picture.
        Off the middle that needs to know whether the picture is mirrored: until it does, it
        looks at both sides and sees which one is them (a vote, a few times over)."""
        if self.look is None:
            return None
        s = self.settings
        probe = self.look(dist, 0.0)
        if probe is None:
            return None
        near = [b for b in self._bearings if abs(b[0] - probe.t) < 0.15]
        if not near or now - probe.t > 0.6 or any(abs(b[2]) > 0.35 for b in near):
            return None
        bs = [b[1] for b in near]
        if max(bs) - min(bs) > math.radians(5):
            return None
        b = sum(bs) / len(bs)
        # Near the middle, and the strip falls on them (it is about as wide as a body).
        if abs(b) <= math.radians(s.sample_bearing_deg) and dist * abs(math.sin(b)) < 0.10:
            return probe
        if abs(b) > math.radians(s.sample_side_deg):
            return None
        pos = math.tan(b) / math.tan(math.radians(s.camera_hfov_deg / 2)) / 2   # + = left of the middle
        if abs(self._mirror_votes) >= 4:
            return self.look(dist, -pos if self._mirror_votes > 0 else pos)
        if self.samples and abs(b) > math.radians(10):
            plain, mirrored = self.look(dist, -pos), self.look(dist, pos)
            if plain is not None and mirrored is not None:
                mp, mm = self._match(plain.hist), self._match(mirrored.hist)
                if mp < s.same_below and mm > s.other_above:
                    self._mirror_votes += 1
                elif mm < s.same_below and mp > s.other_above:
                    self._mirror_votes -= 1
        return None

    def _first_view(self, got: Look) -> bool:
        """No picture of them yet: take one only when two pictures in a row agree (that is
        them, not the wall behind them). True once it has one."""
        if self._lock_views and got.t == self._lock_views[-1].t:
            return False
        if self._lock_views and colour_distance(self._lock_views[-1].hist, got.hist) < 0.25:
            self.samples = [(self._lock_views[-1].hist + got.hist) / 2]
            self._lock_views = []
            return True
        self._lock_views = (self._lock_views + [got])[-3:]
        return False

    def _match(self, hist: np.ndarray) -> float:
        return min((colour_distance(hist, s) for s in self.samples), default=1.0)

    def _learn(self, hist: np.ndarray) -> None:
        s = self.settings
        if not self.samples:
            self.samples.append(hist)
            return
        if self._match(hist) > 0.18:  # a view not seen yet (their back, a jacket opened)
            if len(self.samples) >= s.max_samples:
                del self.samples[1]          # keep the first (when they asked), drop the oldest other
            self.samples.append(hist)

    def _alone(self, tid: int, radius: float = 1.0) -> bool:
        """No other track near this one: what the camera sees there is surely them."""
        t = self.tracker.tracks[tid]
        return not any(o.id != tid and math.dist(o.pos, t.pos) < radius
                       and self._t is not None and self._t - o.last < 0.5
                       for o in self.tracker.tracks.values())

    # -------------------------------------------------------------- the step
    def step(self, scan: Scan | None, now: float, measured: tuple[float | None, float | None] = (None, None),
             heading: float | None = None, **nav: object) -> Decision:
        """One control step (10 Hz). `nav`: the navigator's sensor arguments (cliff, rear_m, ...).
        `heading`: how far it has really turned (rad, from the LiDAR: ScanTurn), if known; the
        wheels slip turning and count far more than the body turns."""
        s = self.settings
        self._odometry(now, measured, heading)
        if self.state is FollowState.DONE:
            return self._out(Decision(0.0, 0.0, RoamStatus.STUCK))
        if now - self._started > s.max_seconds:
            self.stop("time limit")
            return self._out(Decision(0.0, 0.0, RoamStatus.STUCK))

        # Tracking: once per new scan.
        if scan is not None and scan.t != self._scan_t:
            dt = 0.0 if self._scan_wall is None else max(0.0, min(0.5, now - self._scan_wall))
            self._scan_t = scan.t
            self._scan_wall = now
            self.tracker.predict(dt)
            at = self._pose_at(scan.t)
            pts = [self._to_world_at(at, x, y) for x, y in person_candidates(scan, s)]
            self.tracker.update(now, pts, keep=self.target)
            raw = np.array(scan.points(), dtype=np.float64).reshape(-1, 2)[::2]
            if len(raw):
                px, py, th = at
                c, sn = math.cos(th), math.sin(th)
                world = np.column_stack([px + raw[:, 0] * c - raw[:, 1] * sn, py + raw[:, 0] * sn + raw[:, 1] * c])
                self._memory.append((now, world))
            while self._memory and now - self._memory[0][0] > s.memory_seconds:
                self._memory.popleft()

        tracks = self.tracker.tracks
        tgt = tracks.get(self.target) if self.target is not None else None
        if tgt is not None and now - tgt.last > s.coast_seconds:
            self._lose(now)
            tgt = None
        if tgt is not None and now - tgt.last < 0.3:
            self._last_seen = tgt.pos
            self._last_vel = (float(tgt.x[2]), float(tgt.x[3]))
            self._lost_at = None

        mv = measured[1] if isinstance(measured[1], (int, float)) else self._cmd[1]
        if tgt is not None:
            rx, ry = self._to_robot(*tgt.pos)
            self._bearings.append((now, math.atan2(ry, rx), float(mv)))
        self._bearings = [b for b in self._bearings if now - b[0] < 2.0]

        if self.state in (FollowState.SEARCHING, FollowState.CHECKING) and self._arrived:
            d = self._pose[2] - self._sweep_th     # how far it has looked round
            self._swept += abs(math.atan2(math.sin(d), math.cos(d)))
        self._sweep_th = self._pose[2]
        if self.state is FollowState.LOCKING:
            return self._out(self._lock(scan, now, float(mv), nav))
        if self.state is FollowState.CHECKING:
            return self._out(self._check(scan, now, float(mv), nav))
        if tgt is None:
            return self._out(self._search(scan, now, float(mv), nav))
        return self._out(self._follow(scan, now, tgt, float(mv), nav))

    def _out(self, d: Decision) -> Decision:
        self._cmd = (d.v, d.w)
        return d

    def _lose(self, now: float) -> None:
        # Which way to look round: towards the side they were last seen on (or going to).
        if self._last_seen is not None:
            lx, ly = self._to_robot(*self._last_seen)
            vx, vy = self._last_vel
            lx2, ly2 = self._to_robot(self._last_seen[0] + vx, self._last_seen[1] + vy)
            side = ly2 if math.hypot(vx, vy) > 0.2 else ly
            self._sweep_dir = 1.0 if side >= 0 else -1.0
        self._swept = 0.0
        self._sweep_th = self._pose[2]
        self._arrived = False
        self.target = None
        self._lost_at = now
        self.state = FollowState.SEARCHING
        self.navigator.reset()

    # -------------------------------------------------------------- behaviours
    def _face(self, scan: Scan | None, bearing: float, status: RoamStatus = RoamStatus.FOLLOWING,
              dist: float = 1.0) -> Decision:
        """Turn on the spot towards a bearing (if the corners have room): until they are
        within a few cm of the middle at their distance, so the camera looks right at them."""
        if abs(bearing) < max(math.radians(1.0), math.atan(0.05 / max(dist, 0.5))):
            return Decision(0.0, 0.0, status)
        w = max(-self.settings.face_turn, min(self.settings.face_turn, 1.0 * bearing))
        w = math.copysign(max(abs(w), 0.12), w)
        if not self.navigator.can_spin(scan, math.copysign(1.0, w)):
            if self.navigator.can_spin(scan, -math.copysign(1.0, w)) and abs(bearing) > math.radians(150):
                return Decision(0.0, -w, status)        # nearly behind: the other way round is as good
            if self.navigator.can_reverse(scan, 0.12):
                return Decision(-0.10, 0.0, status)     # back out a little to get room to turn
            return Decision(0.0, 0.0, RoamStatus.TOO_CLOSE)
        return Decision(0.0, w, status)

    def _lock(self, scan: Scan | None, now: float, w: float, nav: dict) -> Decision:
        s = self.settings
        if now - self._started > 6.0:
            self.stop("nobody in front")
            return Decision(0.0, 0.0, RoamStatus.STUCK)
        if self.target is None or self.target not in self.tracker.tracks:
            best, best_d = None, math.inf
            for t in self.tracker.tracks.values():
                if now - t.last > 0.3:
                    continue
                rx, ry = self._to_robot(*t.pos)
                d = math.hypot(rx, ry)
                if d < s.lock_range and abs(math.atan2(ry, rx)) < math.radians(s.lock_cone_deg) and d < best_d:
                    best, best_d = t.id, d
            self.target = best
            if best is None:
                return Decision(0.0, 0.0, RoamStatus.FOLLOWING)
        tgt = self.tracker.tracks[self.target]
        rx, ry = self._to_robot(*tgt.pos)
        bearing = math.atan2(ry, rx)
        if self.look is None:
            self.state = FollowState.FOLLOWING
            return self._face(scan, bearing)
        got = self._sample(now, math.hypot(rx, ry), w) if self._alone(tgt.id, 0.8) else None
        if got is not None and self._first_view(got):
            self.state = FollowState.FOLLOWING
        # No camera picture in 4 s (camera off or broken): follow on the LiDAR alone.
        if now - self._started > 4.0:
            self.state = FollowState.FOLLOWING
        return self._face(scan, bearing)

    def _follow(self, scan: Scan | None, now: float, tgt: Track, w: float, nav: dict) -> Decision:
        s = self.settings
        # Keep learning what they look like while it is surely them.
        rx, ry = self._to_robot(*tgt.pos)
        dist = math.hypot(rx, ry)
        bearing = math.atan2(ry, rx)
        if now - tgt.last < 0.3 and self._alone(tgt.id):
            got = self._sample(now, dist, w)
            if got is not None and not self.samples:
                self._first_view(got)
            elif got is not None:
                if self._match(got.hist) < 0.45:
                    self._learn(got.hist)
                if self.samples and self._match(got.hist) > s.other_above + 0.15:
                    self._mismatch += 1
                else:
                    self._mismatch = 0
                if self._mismatch >= 3:
                    # The track the LiDAR follows doesn't look like them (three pictures in a
                    # row): it swapped onto someone else. Treat them as lost and look again.
                    self._mismatch = 0
                    self._rejected[tgt.id] = now + s.reject_seconds
                    self._lose(now)
                    return Decision(0.0, 0.0, RoamStatus.FOLLOWING, brake=False)
        # Walked past a post and the track stayed on the post: the track stands still where
        # something has always stood, while someone who moves walks off nearby. Take that one
        # (checked with the camera when it knows what they look like).
        if tgt.speed < 0.15 and self.tracker.fixture_near(*tgt.pos, now, skip=tgt.id):
            self._still_at_fixture = self._still_at_fixture or now
            if now - self._still_at_fixture > 1.0:
                walker = min((t for t in self.tracker.tracks.values()
                              if t.id != tgt.id and t.moved and now - t.last < 0.3 and t.speed > 0.2
                              and math.dist(t.pos, tgt.pos) < 2.0 and self._rejected.get(t.id, 0.0) <= now),
                             key=lambda t: math.dist(t.pos, tgt.pos), default=None)
                if walker is not None:
                    self._still_at_fixture = None
                    self._rejected[tgt.id] = now + s.reject_seconds
                    if self.samples and self.look is not None:
                        self.target = None
                        self._lost_at = now
                        self._checking = walker.id
                        self._check_since = now
                        self.state = FollowState.CHECKING
                        return Decision(0.0, 0.0, RoamStatus.TURNING)
                    self.target = walker.id
                    tgt = walker
                    rx, ry = self._to_robot(*tgt.pos)
                    dist, bearing = math.hypot(rx, ry), math.atan2(ry, rx)
        else:
            self._still_at_fixture = None
        # Aim a little ahead of where they are going.
        lead = 0.4
        ax, ay = self._to_robot(tgt.pos[0] + tgt.x[2] * lead, tgt.pos[1] + tgt.x[3] * lead)
        if dist < s.distance + 0.12 and math.hypot(ax, ay) < s.distance + 0.2:
            self.state = FollowState.WAITING
            return self._face(scan, bearing, dist=dist)
        self.state = FollowState.FOLLOWING
        return self._drive_to(scan, now, self._to_world(ax, ay), s.distance, nav, person=tgt.pos)

    def _lane_clear(self, pts: np.ndarray, a: tuple[float, float], b: tuple[float, float]) -> bool:
        """A lane as wide as the body (and a little) is free from a to b, measured on the points
        themselves: the grid's 12 cm cells can't tell a 60 cm gap from a wall."""
        if not len(pts):
            return True
        ax, ay = a
        dx, dy = b[0] - ax, b[1] - ay
        d = math.hypot(dx, dy)
        if d < 1e-6:
            return True
        ux, uy = dx / d, dy / d
        rx, ry = pts[:, 0] - ax, pts[:, 1] - ay
        along = rx * ux + ry * uy
        side = np.abs(-rx * uy + ry * ux)
        on = (along > 0.0) & (along < d)
        return not bool(np.any(on & (side < self.navigator.settings.robot_width / 2 + 0.04)))

    def _drive_to(self, scan: Scan | None, now: float, goal: tuple[float, float], stop: float,
                  nav: dict, person: tuple[float, float] | None = None) -> Decision:
        """Drive towards a world point: straight at it when the way is clear, else round what is
        in between along a route on the grid. The navigator keeps it off everything on the way."""
        s = self.settings
        px, py, _ = self._pose
        target, beyond = goal, 0.0
        pts = np.concatenate([m[1] for m in self._memory]) if self._memory else np.zeros((0, 2))
        if person is not None:
            self._trail.append((now, person))
        while self._trail and now - self._trail[0][0] > s.memory_seconds + 1.0:
            self._trail.popleft()
        if self._trail and len(pts):
            # The person is where it goes, not in the way: and neither is anywhere they stood a
            # moment ago (scans kept in memory still show them there, which walled off a
            # corridor behind them and sent it round the other way).
            trail = np.array([q for _, q in list(self._trail)[::3]] + [self._trail[-1][1]])
            far = np.ones(len(pts), dtype=bool)
            for qx, qy in trail:
                far &= np.hypot(pts[:, 0] - qx, pts[:, 1] - qy) > 0.45
            pts = pts[far]
        grid = build_grid(pts, px, py, s)
        if not self._lane_clear(pts, (px, py), goal) and not grid.clear_line((px, py), goal):
            cached = self._route
            if cached and now - cached[0] < 0.5 and math.dist(cached[1], goal) < 0.3:
                path = cached[2]
            else:
                path = plan_route(grid, (px, py), goal)
                self._route = (now, goal, path)
            straight = math.dist((px, py), goal)
            if path and sum(math.dist(path[i], path[i + 1]) for i in range(len(path) - 1)) > 3 * straight + 2.0:
                path = None  # a huge detour to reach someone close: trust the navigator instead
            if path:
                # The furthest point of the route (within 2.5 m) it can drive straight to, and
                # at least a metre along it (a goal right in front of it gives no direction).
                k = 0
                for i in range(1, len(path)):
                    if math.dist(path[i], (px, py)) > 2.5 or not grid.clear_line((px, py), path[i]):
                        break
                    k = i
                along = 0.0
                for i in range(1, len(path)):
                    along += math.dist(path[i - 1], path[i])
                    if along >= 1.0 or i == len(path) - 1:
                        k = max(k, i)
                        break
                target = path[k]
                beyond = sum(math.dist(path[i], path[i + 1]) for i in range(k, len(path) - 1))
        gx, gy = self._to_robot(*target)
        # Well round to the side or behind: turn to it on the spot first, and keep turning
        # until it is nearly ahead (not back and forth at the threshold).
        b = math.atan2(gy, gx)
        if abs(b) > math.radians(s.behind_deg):
            self._facing = True
        elif abs(b) < math.radians(25):
            self._facing = False
        if self._facing:
            self.navigator.reset()
            return self._face(scan, b, RoamStatus.TURNING)
        return self.navigator.step(scan, now, goal=(gx, gy), goal_stop=stop - beyond, goal_speed=s.max_speed,
                                   measured=nav.get("measured", (None, None)),  # type: ignore[arg-type]
                                   **{k: v for k, v in nav.items() if k != "measured"})  # type: ignore[arg-type]

    def _candidates(self, now: float) -> list[Track]:
        """Tracks that could be them, best first."""
        s = self.settings
        lost_for = now - (self._lost_at or now)
        out = []
        for t in self.tracker.tracks.values():
            if self._rejected.get(t.id, 0.0) > now or now - t.last > 0.3 or t.hits < 3:
                continue
            rx, ry = self._to_robot(*t.pos)
            if math.hypot(rx, ry) > s.max_range - 0.5:
                continue
            if self._last_seen is not None:
                # Where they would be by now, walking on as they were (for a couple of seconds).
                k = min(lost_for, 2.0)
                px = self._last_seen[0] + self._last_vel[0] * k
                py = self._last_seen[1] + self._last_vel[1] * k
                near = math.hypot(t.pos[0] - px, t.pos[1] - py)
            else:
                near = math.hypot(rx, ry)
            if now - t.born < 1.0 or t.hits < 5:
                continue  # just appeared: wait until it is a steady track
            if not t.moved and near > 0.6:
                # Standing still somewhere else: maybe them, maybe a chair. Only once it is looking
                # round, and only what is about to come into view as it turns that way (so it
                # never swings back and forth between chair legs), or anything after a full turn.
                b = math.atan2(ry, rx) * self._sweep_dir
                if not self._arrived or not (self._swept >= 2 * math.pi or -0.2 < b < 0.6):
                    continue
                if self.tracker.fixture_near(t.pos[0], t.pos[1], now, skip=t.id):
                    continue
            # Turning always the same way, the one it reaches first comes first (no back and
            # forth); right where they should be beats that.
            ahead = (math.atan2(ry, rx) * self._sweep_dir) % (2 * math.pi)
            out.append((0.0 if near < 0.6 else 1.0, ahead, t))
        out.sort(key=lambda p: (p[0], p[1]))
        return [t for _, _, t in out]

    def _search(self, scan: Scan | None, now: float, w: float, nav: dict) -> Decision:
        s = self.settings
        if self._lost_at is None:
            self._lost_at = now
        lost_for = now - self._lost_at
        self.state = FollowState.SEARCHING
        if lost_for > s.search_seconds:
            self.stop("lost")
            return Decision(0.0, 0.0, RoamStatus.STUCK)
        cands = self._candidates(now)
        if cands:
            best = cands[0]
            rx, ry = self._to_robot(*best.pos)
            reach = 0.6 + 1.2 * min(lost_for, 4.0)
            if self._last_seen is not None:
                k = min(lost_for, 2.0)
                px = self._last_seen[0] + self._last_vel[0] * k
                py = self._last_seen[1] + self._last_vel[1] * k
                close = math.hypot(best.pos[0] - px, best.pos[1] - py) < reach
            else:
                close = True
            # Not yet where they were last seen: only stop to check someone right where they
            # should be. Others (a door frame, a chair) wait until it got there, or it never goes
            # through the door after them.
            where = close and (self._last_seen is None or best.moved or math.hypot(
                best.pos[0] - px, best.pos[1] - py) < 0.6)
            if not self._arrived and self._last_seen is not None and not where:
                cands = []
        if cands:
            best = cands[0]
            if self.look is None or not self.samples:
                if close:  # no camera: the nearest one where they should be
                    self.target = best.id
                    self.state = FollowState.FOLLOWING
                    return Decision(0.0, 0.0, RoamStatus.FOLLOWING)
            else:
                self._checking = best.id
                self._check_since = now
                self._check_turn = None
                self.state = FollowState.CHECKING
                return self._check(scan, now, w, nav)
        # Nobody to check yet: go to where they were last seen and on the way they were going
        # (round the corner they took), then look round.
        if self._last_seen is not None:
            lx, ly = self._last_seen
            vx, vy = self._last_vel
            sp = math.hypot(vx, vy)
            if sp > 0.1:
                ahead = min(2.0, 0.5 + sp * lost_for)
                lx, ly = lx + vx / sp * ahead, ly + vy / sp * ahead
            gx, gy = self._to_robot(lx, ly)
            if not self._arrived and math.hypot(gx, gy) > 0.9:
                return self._drive_to(scan, now, (lx, ly), 0.35, nav)
            self._arrived = True   # been there: from now on only look round (no going back)
        # There, and nobody: look all the way round once, at an even pace and always the same way.
        if self._swept < 2 * math.pi:
            if self.navigator.can_spin(scan, self._sweep_dir):
                return Decision(0.0, self._sweep_dir * s.sweep_turn, RoamStatus.TURNING)
            return Decision(0.0, 0.0, RoamStatus.TOO_CLOSE)
        return Decision(0.0, 0.0, RoamStatus.TURNING)

    def _check(self, scan: Scan | None, now: float, w: float, nav: dict) -> Decision:
        """Turned to someone who might be them: look, and take them or move on."""
        s = self.settings
        t = self.tracker.tracks.get(self._checking) if self._checking is not None else None
        limit = 2.5 + (self._check_turn or 0.0) / 0.4   # time to turn to them, and a look
        if t is None or now - t.last > 0.6 or now - self._check_since > limit:
            if t is not None and now - self._check_since > limit:
                self._rejected[t.id] = now + 8.0  # couldn't get a clear look: try the others first
            self._checking = None
            self.state = FollowState.SEARCHING
            return Decision(0.0, 0.0, RoamStatus.TURNING)
        rx, ry = self._to_robot(*t.pos)
        bearing = math.atan2(ry, rx)
        if self._check_turn is None or now - self._check_since < 0.15:
            self._check_turn = abs(bearing)
        self._bearings.append((now, bearing, w))
        # The short way round (candidates are people who walk, not every chair leg, so this
        # no longer swings it back and forth).
        turn_to = bearing
        got = self._sample(now, math.hypot(rx, ry), w) if self._alone(t.id, 0.6) else None
        if got is not None:
            d = self._match(got.hist)
            if d < s.same_below:
                self.target = t.id
                self._checking = None
                self._lost_at = None
                self._learn(got.hist)
                self.state = FollowState.FOLLOWING
                return Decision(0.0, 0.0, RoamStatus.FOLLOWING)
            if d > s.other_above:
                self._rejected[t.id] = now + s.reject_seconds
                self._checking = None
                self.state = FollowState.SEARCHING
                return Decision(0.0, 0.0, RoamStatus.TURNING)
        return self._face(scan, turn_to, RoamStatus.TURNING, dist=math.hypot(rx, ry))


# ------------------------------------------------------------------ the real camera
def camera_look(frame_fn: Callable[[], "tuple[object, float] | None"], hfov_deg: float = 62.0) -> LookFn:
    """LookFn on the real camera: colours of a strip of the picture as wide as a torso at
    that distance, over the rows where a standing person's body is."""

    def look(dist: float, offset: float = 0.0) -> Look | None:
        got = frame_fn()
        if got is None:
            return None
        frame, t = got
        import cv2

        h, w = frame.shape[:2]  # type: ignore[attr-defined]
        half = 0.15 / max(dist, 0.4) / math.tan(math.radians(hfov_deg / 2)) * (w / 2)
        half = int(max(12, min(w * 0.25, half)))
        cx = int(w / 2 + offset * w)
        if cx - half < 0 or cx + half > w:
            return None
        crop = frame[int(h * 0.40):int(h * 0.85), cx - half:cx + half]  # type: ignore[index]
        if crop.size == 0:
            return None
        hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
        # Hue and saturation only (not brightness: the light changes as they walk); very dark
        # or washed-out pixels have no reliable hue, so they count in their own bins.
        mask = cv2.inRange(hsv, (0, 40, 40), (180, 255, 255))
        hs = cv2.calcHist([hsv], [0, 1], mask, [16, 6], [0, 180, 40, 256]).flatten()
        v = cv2.calcHist([hsv], [2], cv2.bitwise_not(mask), [6], [0, 256]).flatten()
        hist = np.concatenate([hs, v]).astype(np.float64)
        if hist.sum() <= 0:
            return None
        return Look(hist, t)

    return look
