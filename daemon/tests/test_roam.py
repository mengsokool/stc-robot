import math
import random

from stc_robot.lidar import Scan
from stc_robot.remote_config import parse_remote_config
from stc_robot.roam import Navigator, RoamStatus, free_distance
from stc_robot.sim import Circle, SimWorld, default_room


def scan_from_points(points: list[tuple[float, float]], t: float = 0.0) -> Scan:
    return Scan(t, [math.atan2(y, x) for x, y in points], [math.hypot(x, y) for x, y in points])


def wall_ahead(dist: float) -> list[tuple[float, float]]:
    return [(dist, y / 10) for y in range(-30, 31)]


def nav() -> Navigator:
    n = Navigator(rng=random.Random(1))
    n._wander_until = 1e9  # no random wander in unit tests
    return n


def test_free_distance_respects_corridor_width():
    pts = [(2.0, 0.5)]  # off to the left
    assert free_distance(pts, 0.0, 0.3, 5.0) == 5.0
    assert free_distance(pts, 0.0, 0.6, 5.0) == 2.0


def test_open_space_drives_forward_at_full_speed():
    d = nav().step(scan_from_points([(6, 6), (6, -6)]), now=0)
    assert d.status is RoamStatus.ROAMING
    assert d.v > 0.2 and abs(d.w) < 0.2


def test_slows_then_steers_away_from_a_wall():
    n = nav()
    far = n.step(scan_from_points(wall_ahead(3.0)), now=0)
    near = n.step(scan_from_points(wall_ahead(0.9) + [(0.0, 3.0)]), now=0.1)
    assert near.v < far.v
    assert abs(near.heading) > 0.3  # picks a heading away from the wall


def test_boxed_in_turns_in_place_then_gives_up():
    n = nav()
    box = [(0.45 * math.cos(a / 20), 0.45 * math.sin(a / 20)) for a in range(-63, 63)]
    d = n.step(scan_from_points(box), now=0)
    assert d.status is RoamStatus.TURNING and d.v == 0 and d.w != 0
    d = n.step(scan_from_points(box), now=n.settings.stuck_seconds + 1)
    assert d.status is RoamStatus.STUCK and d.v == 0 and d.w == 0


def test_something_touching_the_robot_freezes_it():
    d = nav().step(scan_from_points([(0.2, 0.1), (5, 0)]), now=0)
    assert d.status is RoamStatus.TOO_CLOSE and d.v == 0 and d.w == 0


def test_missing_scan_stops():
    d = nav().step(None, now=0)
    assert d.status is RoamStatus.NO_LIDAR and (d.v, d.w) == (0.0, 0.0)


def test_base_sensor_caps_forward_speed():
    d = nav().step(scan_from_points([(6, 6), (6, -6)]), now=0, base_near_m=0.45)
    assert d.v == 0


def simulate(seed: int, seconds: float, moving_people: bool) -> SimWorld:
    world = SimWorld.default(rng=random.Random(seed))
    if not moving_people:
        for c in world.circles:
            c.vx = c.vy = 0.0
    n = Navigator(rng=random.Random(seed))
    t, scan, dt = 0.0, None, 0.02
    for i in range(int(seconds / dt)):
        if i % 7 == 0:
            scan = world.scan()
        if i % 5 == 0:
            front, rear = world.front_mm(), world.rear_mm()
            d = n.step(scan, t, front / 1000 + world.body_radius if front >= 0 else None,
                       cliff=tuple(bool(c) for c in world.cliff()),
                       rear_m=rear / 1000 if rear >= 0 else None)
            world.command(d.v, d.w)
        world.step(dt)
        t += dt
    return world


def test_simulated_hall_roams_without_bumping_anything():
    for seed in (0, 1):
        world = simulate(seed, 120, moving_people=True)
        assert world.collisions == 0, f"seed {seed}"
        assert world.falls == 0, f"seed {seed}: went over the stairs"
        assert world.distance > 15, f"seed {seed}: only {world.distance:.1f} m"


def test_remote_config_accepts_roam_mode():
    assert parse_remote_config({"mode": "roam"}).mode == "roam"
    assert parse_remote_config({"mode": "fly"}).mode is None


def test_cliff_reverses_straight_then_turns_away():
    n = nav()
    open_scan = scan_from_points([(6, 6), (6, -6)])
    d = n.step(open_scan, 0.0, cliff=(True, False), rear_m=1.0)
    assert d.status is RoamStatus.CLIFF and d.v < 0 and d.w == 0
    # Edge gone, still finishing the reverse distance.
    d = n.step(open_scan, 1.0, cliff=(False, False), rear_m=1.0)
    assert d.v < 0
    # Then turns away from the left edge (clockwise = negative w).
    d = n.step(open_scan, 3.0, cliff=(False, False), rear_m=1.0)
    assert d.status is RoamStatus.CLIFF and d.v == 0 and d.w < 0
    d = n.step(open_scan, 10.0, cliff=(False, False), rear_m=1.0)
    assert d.status is RoamStatus.ROAMING


def test_cliff_with_wall_behind_waits_instead_of_reversing():
    d = nav().step(scan_from_points([(6, 6), (6, -6)]), 0.0, cliff=(True, True), rear_m=0.1)
    assert d.status is RoamStatus.CLIFF and (d.v, d.w) == (0.0, 0.0)
