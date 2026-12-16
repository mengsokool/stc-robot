"""Is the robot really moving? Asked of the LiDAR, not the wheels.

A wheel that slips (on a wet floor, or with the base pushing against something low the LiDAR
plane misses) keeps turning: the encoders say it drives while it stays put. The room tells the
truth: compare the scan now with one from about 1.5 s ago. If the best fit says it moved hardly
at all while it was told to cover 15+ cm, it is held.

Not every place can tell: in a long featureless corridor every shift along it fits as well, so
then it answers "don't know" rather than guess.
"""

from __future__ import annotations

import math
from collections import deque

import numpy as np

from .lidar import Scan

MIN_RANGE = 0.35        # closer: the robot's own frame
MAX_RANGE = 3.9
MAX_POINTS = 240
CLIP = 0.15             # a point further than this from any other counts as this (people walk)
WINDOW = (1.2, 2.5)     # compare with a scan this many seconds old
MIN_EXPECTED = 0.15     # it must have been told to cover this much to judge
MIN_DISTINCT = 0.05     # the scan must look this different from itself shifted (not a corridor)
ROTATIONS_DEG = (-4.0, -2.0, 0.0, 2.0, 4.0)


def _points(scan: Scan) -> np.ndarray:
    a = np.asarray(scan.angles, dtype=np.float32)
    r = np.asarray(scan.ranges, dtype=np.float32)
    ok = (r >= MIN_RANGE) & (r <= MAX_RANGE)
    a, r = a[ok], r[ok]
    if len(r) > MAX_POINTS:
        keep = np.linspace(0, len(r) - 1, MAX_POINTS).astype(int)
        a, r = a[keep], r[keep]
    return np.stack([r * np.cos(a), r * np.sin(a)], axis=1)


CELL = 0.03             # distance-field grid (m)
HALF = 4.0              # it covers +-this around the robot


def distance_field(cur: np.ndarray) -> np.ndarray:
    """Distance (m, up to CLIP) from each grid cell to the nearest point of `cur`."""
    n = int(2 * HALF / CELL)
    big = CLIP
    field = np.full((n, n), big, dtype=np.float32)
    ij = np.floor((cur + HALF) / CELL).astype(int)
    ok = (ij >= 0).all(axis=1) & (ij < n).all(axis=1)
    field[ij[ok, 0], ij[ok, 1]] = 0.0
    steps = int(math.ceil(CLIP / CELL))
    for _ in range(steps):  # grow outwards a cell at a time (8-neighbour, about right)
        f = field
        for di, dj, cost in ((1, 0, CELL), (-1, 0, CELL), (0, 1, CELL), (0, -1, CELL),
                             (1, 1, CELL * 1.414), (1, -1, CELL * 1.414), (-1, 1, CELL * 1.414), (-1, -1, CELL * 1.414)):
            shifted = np.full_like(f, big)
            si = slice(max(di, 0), n + min(di, 0))
            so = slice(max(-di, 0), n + min(-di, 0))
            sj = slice(max(dj, 0), n + min(dj, 0))
            sp = slice(max(-dj, 0), n + min(-dj, 0))
            shifted[si, sj] = f[so, sp] + cost
            field = np.minimum(field, shifted)
    return np.minimum(field, CLIP)


def costs(ref: np.ndarray, field: np.ndarray, dxs: np.ndarray, dys: np.ndarray, rots: np.ndarray) -> np.ndarray:
    """Fit cost for every (dx, dy, rot): mean distance of the moved old points to the new scan."""
    n = field.shape[0]
    DX, DY, R = np.meshgrid(dxs, dys, rots, indexing="ij")
    DX, DY, R = DX.ravel()[:, None], DY.ravel()[:, None], R.ravel()[:, None]
    px, py = ref[None, :, 0] - DX, ref[None, :, 1] - DY
    c, s = np.cos(R), np.sin(R)
    qx, qy = c * px + s * py, -s * px + c * py
    i = np.floor((qx + HALF) / CELL).astype(int)
    j = np.floor((qy + HALF) / CELL).astype(int)
    inside = (i >= 0) & (i < n) & (j >= 0) & (j < n)
    d = np.where(inside, field[np.clip(i, 0, n - 1), np.clip(j, 0, n - 1)], CLIP)
    return d.mean(axis=1).reshape(len(dxs), len(dys), len(rots))


def fit_cost(ref: np.ndarray, cur: np.ndarray, dx: float, rot: float) -> float:
    return float(costs(ref, distance_field(cur), np.array([dx]), np.array([0.0]), np.array([rot]))[0, 0, 0])


def moved(ref: np.ndarray, cur: np.ndarray, expected: float, field: np.ndarray | None = None
          ) -> tuple[float, float, float] | None:
    """(best dx, its cost, best cost with dx at the expected distance) or None."""
    if len(ref) < 40 or len(cur) < 40:
        return None
    field = distance_field(cur) if field is None else field
    lo, hi = sorted((-0.05 * math.copysign(1, expected), expected * 1.3))
    dxs = np.linspace(lo, hi, 14)
    dys = np.linspace(-0.12, 0.12, 5)       # a curving path drifts sideways a little
    rots = np.radians(np.arange(-16, 17, 4.0))  # and turns
    c = costs(ref, field, dxs, dys, rots)
    per_dx = c.min(axis=(1, 2))
    i = int(np.argmin(per_dx))
    k = int(np.argmin(np.abs(dxs - expected)))
    return float(dxs[i]), float(per_dx[i]), float(per_dx[k])


class ScanMove:
    """Feed it every scan with the speed it was told to drive (m/s, + = forward).
    `update` answers True (held: hardly moved), False (it moves) or None (can't tell yet)."""

    def __init__(self, held_fraction: float = 0.3, min_gain: float = 0.015):
        self.held_fraction = held_fraction
        self.min_gain = min_gain     # the expected shift must fit this much worse than the best
        self.reset()

    def reset(self) -> None:
        self._hist: deque = deque()  # (t, points, commanded distance so far)
        self._dist = 0.0
        self._t: float | None = None
        self._v = 0.0
        self._last: bool | None = None
        self._checked = -1e9
        self.last_fit: tuple[float, float, float] | None = None

    def update(self, scan: Scan | None, now: float, v_cmd: float) -> bool | None:
        if self._t is not None:
            self._dist += self._v * max(0.0, min(0.5, now - self._t))
        self._t, self._v = now, v_cmd
        if scan is None:
            return self._last
        if self._hist and scan.t == self._hist[-1][3]:
            return self._last           # the same scan again
        self._hist.append((now, _points(scan), self._dist, scan.t))
        while self._hist and now - self._hist[0][0] > WINDOW[1]:
            self._hist.popleft()
        if now - self._checked < 0.4:   # about twice a second is plenty
            return self._last
        ref = next((h for h in self._hist if WINDOW[0] <= now - h[0] <= WINDOW[1]), None)
        if ref is None:
            self._last = None
            return None
        self._checked = now
        expected = self._dist - ref[2]
        if abs(expected) < MIN_EXPECTED:
            self._last = None
            return None
        self._field = distance_field(self._hist[-1][1])
        fit = moved(ref[1], self._hist[-1][1], expected, self._field)
        self.last_fit = fit
        if fit is None:
            self._last = None
            return None
        best, cost, at_expected = fit
        cur = self._hist[-1][1]
        # Would this place show the move at all? Down a bare corridor a scan shifted along it
        # looks just like itself: nothing to go on.
        distinct = float(costs(cur, self._field, np.array([expected]), np.array([0.0]), np.array([0.0]))[0, 0, 0])
        if abs(best) >= 0.5 * abs(expected):
            self._last = False
        elif (abs(best) < self.held_fraction * abs(expected) and at_expected - cost > self.min_gain
              and distinct >= MIN_DISTINCT):
            self._last = True
        else:
            self._last = None           # a corridor (any shift fits) or unsure
        return self._last
