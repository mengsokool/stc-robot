import math
import random

from stc_robot.scanturn import ScanTurn
from stc_robot.sim import Circle, SimWorld


def room():
    segs = [(0, 0, 5, 0), (5, 0, 5, 3), (5, 3, 0, 3), (0, 3, 0, 0), (3.5, 0.0, 3.5, 1.0)]
    return SimWorld(segments=segs, circles=[Circle(1.0, 2.2, 0.15), Circle(4.2, 2.0, 0.2)], holes=[],
                    width=5, height=3, x=2.0, y=1.5, th=0.3, rng=random.Random(2))


def turn(world, rate, seconds):
    st = ScanTurn()
    th0, t = world.th, 0.0
    st.update(world.scan())
    while t < seconds:
        world.th += rate * 0.09
        world.x += random.Random(int(t * 100)).uniform(-0.002, 0.002)  # a little wobble
        world.sim_time += 0.09
        t += 0.09
        st.update(world.scan())
    true = world.th - th0
    return st, true


def test_measures_a_quarter_turn_left_and_right():
    for rate in (0.8, -0.8, 0.3):
        st, true = turn(room(), rate, abs(math.pi / 2 / rate))
        assert st.ok
        assert abs(math.degrees(st.heading - true)) < 4, (rate, math.degrees(st.heading), math.degrees(true))


def test_measures_a_full_turn():
    st, true = turn(room(), 0.9, 2 * math.pi / 0.9)
    assert abs(math.degrees(st.heading - true)) < 8


def test_standing_still_reads_zero():
    st, true = turn(room(), 0.0, 3.0)
    assert abs(math.degrees(st.heading)) < 1.5
