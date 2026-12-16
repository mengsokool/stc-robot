"""How far the robot has really turned, measured with the LiDAR.

The wheel encoders can't tell: turning on the spot, a skid-steered base slides its tyres
sideways, so the wheels count a lot more turning than the body does (on concrete: 90 deg counted
for about 30 deg turned). The room doesn't slide: when the robot turns left by a, everything in
the scan shows up a further to the right. So matching the scan's range profile against an
earlier one gives the real turn.
"""

from __future__ import annotations

import math

import numpy as np

from .lidar import Scan

BINS = 360                  # 1 deg each
MIN_RANGE = 0.35            # closer is the robot's own frame (it turns with it)
REKEY_DEG = 20.0            # compare against a fresh scan after this much turn
SEARCH_DEG = 14             # how far from the expected turn to look, per scan


def profile(scan: Scan) -> np.ndarray:
    """Nearest range in each 1-degree bin (0 = nothing there)."""
    out = np.zeros(BINS, dtype=np.float32)
    if not scan.ranges:
        return out
    a = np.asarray(scan.angles, dtype=np.float64)
    r = np.asarray(scan.ranges, dtype=np.float32)
    ok = r >= MIN_RANGE
    a, r = a[ok], r[ok]
    idx = np.round(np.degrees(a)).astype(int) % BINS
    order = np.argsort(-r)              # nearest written last, so it wins
    out[idx[order]] = r[order]
    return out


def match(ref: np.ndarray, cur: np.ndarray, centre: float, window: int = SEARCH_DEG) -> tuple[float, float] | None:
    """The turn k (deg, + = left) with cur[i] ~ ref[i + k], searched near `centre`.
    Returns (k, cost) or None when the scans don't overlap enough to tell."""
    lref = np.where(ref > 0, np.log(np.maximum(ref, 1e-3)), np.nan)
    lcur = np.where(cur > 0, np.log(np.maximum(cur, 1e-3)), np.nan)
    c0 = int(round(centre))
    ks = list(range(c0 - window, c0 + window + 1))
    costs = []
    for k in ks:
        sh = np.roll(lref, -k)          # sh[i] = ref[i + k]
        both = ~np.isnan(sh) & ~np.isnan(lcur)
        n = int(both.sum())
        if n < 40:
            costs.append(math.inf)
            continue
        costs.append(float(np.minimum(np.abs(sh[both] - lcur[both]), 0.3).mean()))
    i = int(np.argmin(costs))
    best = costs[i]
    if not math.isfinite(best):
        return None
    k = float(ks[i])
    if 0 < i < len(ks) - 1 and math.isfinite(costs[i - 1]) and math.isfinite(costs[i + 1]):
        a, b, c = costs[i - 1], best, costs[i + 1]
        den = a - 2 * b + c
        if den > 1e-9:
            k += max(-0.5, min(0.5, 0.5 * (a - c) / den))
    return k, best


class ScanTurn:
    """Feed it every new scan; `heading` is the real turn (rad, + = left) since reset()."""

    def __init__(self, max_cost: float = 0.12):
        self.max_cost = max_cost
        self.reset()

    def reset(self) -> None:
        self._key: np.ndarray | None = None
        self._base = 0.0            # deg turned up to the current key scan
        self._rel = 0.0             # deg turned since the key scan
        self._step = 0.0            # deg turned over the last scan (what to expect next)
        self._t: float | None = None
        self.t: float | None = None  # time of the scan the heading is from
        self._fails = 0
        self.ok = True              # False: lost the match (too few points / room changed)

    @property
    def heading(self) -> float:
        return math.radians(self._base + self._rel)

    def update(self, scan: Scan | None) -> float | None:
        """Heading after this scan, or None if it couldn't be measured."""
        if scan is None or scan.t == self._t:
            return self.heading if self.ok else None
        self._t = scan.t
        cur = profile(scan)
        if self._key is None:
            self._key, self.t = cur, scan.t
            return self.heading
        m = match(self._key, cur, self._rel + self._step)
        if m is None or m[1] > self.max_cost:
            self.ok = False
            self._fails += 1
            if self._fails >= 3:  # lost it for good: start again from this scan (that bit of turn is lost)
                self._base += self._rel
                self._rel = self._step = 0.0
                self._key = cur
            return None
        self.ok = True
        self._fails = 0
        k, _ = m
        self._step = max(-SEARCH_DEG / 2, min(SEARCH_DEG / 2, k - self._rel))
        self._rel = k
        self.t = scan.t
        if abs(self._rel) >= REKEY_DEG:
            self._base += self._rel
            self._rel = 0.0
            self._key = cur
        return self.heading
