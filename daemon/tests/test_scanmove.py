import math
import random

from stc_robot.lidar import Scan
from stc_robot.scanmove import ScanMove


def room_scan(x: float, t: float, walls=None, seed: int = 0) -> Scan:
    """A scan from (x, 0), heading +x, in a room with some furniture (ray-cast)."""
    rng = random.Random(seed + int(t * 100))
    walls = walls or [((-2, -1.5), (4, -1.5)), ((4, -1.5), (4, 1.5)), ((4, 1.5), (-2, 1.5)),
                      ((-2, 1.5), (-2, -1.5)), ((1.5, -1.5), (1.5, -0.8)), ((2.5, 1.5), (2.5, 0.9)),
                      ((0.5, 0.9), (1.0, 0.9))]
    angles, ranges = [], []
    for i in range(360):
        a = math.radians(i)
        dx, dy = math.cos(a), math.sin(a)
        best = math.inf
        for (x1, y1), (x2, y2) in walls:
            ex, ey = x2 - x1, y2 - y1
            den = dx * ey - dy * ex
            if abs(den) < 1e-9:
                continue
            tt = ((x1 - x) * ey - (y1 - 0) * ex) / den
            u = ((x1 - x) * dy - (y1 - 0) * dx) / den
            if tt > 0 and 0 <= u <= 1:
                best = min(best, tt)
        if math.isfinite(best):
            angles.append(a if a <= math.pi else a - 2 * math.pi)
            ranges.append(best + rng.gauss(0, 0.01))
    return Scan(t, angles, ranges)


def run(speed_real: float, v_cmd: float = 0.25, walls=None) -> list:
    m = ScanMove()
    out = []
    for i in range(40):
        t = i * 0.1
        out.append(m.update(room_scan(speed_real * t, t, walls), t, v_cmd))
    return out


def test_wheels_turn_but_it_stays_put_is_held():
    out = run(0.0)
    assert True in out[20:] and False not in out


def test_really_driving_is_not_held():
    out = run(0.25)
    assert False in out[20:] and True not in out


def test_crawling_at_a_tenth_is_held():
    out = run(0.025)
    assert True in out[25:]


def test_not_told_to_move_doesnt_judge():
    assert all(o is None for o in run(0.0, v_cmd=0.0))


def test_a_featureless_corridor_doesnt_claim_held_when_driving():
    corridor = [((-20, -0.8), (20, -0.8)), ((-20, 0.8), (20, 0.8))]
    out = run(0.25, walls=corridor)
    assert True not in out
