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


def test_curves_away_from_a_wall_instead_of_braking():
    d = nav().step(scan_from_points(wall_ahead(1.0) + [(0.0, 3.0)]), now=0)
    assert d.status is RoamStatus.ROAMING and d.v > 0 and abs(d.w) > 0.4


def test_boxed_in_turns_in_place_then_gives_up():
    n = nav()
    box = [(0.45 * math.cos(a / 20), 0.45 * math.sin(a / 20)) for a in range(-63, 63)]
    d = n.step(scan_from_points(box), now=0)
    assert d.status is RoamStatus.TURNING and d.v == 0 and d.w != 0
    d = n.step(scan_from_points(box), now=n.settings.stuck_seconds + 1)
    assert d.status is RoamStatus.STUCK and d.v == 0 and d.w == 0


def test_something_touching_the_front_makes_it_back_away():
    d = nav().step(scan_from_points([(0.28, 0.05), (5, 0)]), now=0)
    assert d.status is RoamStatus.TOO_CLOSE and d.v < 0 and d.w == 0
    d = nav().step(scan_from_points([(0.28, 0.05), (-0.4, 0)]), now=0)  # wall behind: hold still
    assert d.status is RoamStatus.TOO_CLOSE and (d.v, d.w) == (0.0, 0.0)


def test_someone_standing_beside_is_passed_not_stopped_for():
    for side in (1, -1):
        person = [(x / 50, side * 0.40) for x in range(-5, 6)]
        d = nav().step(scan_from_points(person + [(6, 6), (6, -6)]), now=0)
        assert d.status is RoamStatus.ROAMING and d.v > 0.1
        assert d.w * side <= 0.1  # not towards them


def test_touching_at_the_side_still_drives_off():
    d = nav().step(scan_from_points([(0.0, 0.31), (6, 6), (6, -6)]), now=0)
    assert d.status is RoamStatus.ROAMING and 0 < d.v <= 0.201 and d.w <= 0


def test_missing_scan_stops():
    d = nav().step(None, now=0)
    assert d.status is RoamStatus.NO_LIDAR and (d.v, d.w) == (0.0, 0.0)


def test_front_ultrasonic_is_steered_around():
    d = nav().step(scan_from_points([(6, 6), (6, -6)]), now=0, base_near_m=0.6)
    assert abs(d.w) > 0.3 or d.v == 0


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


# ---------------------------------------------------------------- wheels held (encoders)
OPEN = [(6, 6), (6, -6), (-6, 6), (-6, -6)]


def drive(n: Navigator, start: float, seconds: float, speed=0.0, **kw):
    """Steps at 10 Hz with the wheels moving at `speed` x the commanded speed."""
    out, cmd = [], (0.0, 0.0)
    for i in range(int(seconds * 10)):
        d = n.step(scan_from_points(OPEN), now=start + i / 10, measured=(cmd[0] * speed, cmd[1] * speed), **kw)
        cmd = (d.v, d.w)
        out.append(d)
    return out


def test_wheels_that_follow_are_not_a_stall():
    assert all(d.status is RoamStatus.ROAMING for d in drive(nav(), 0, 5, speed=1.0))


def test_held_wheels_back_off_then_turn():
    ds = drive(nav(), 0, 2.0)
    blocked = [d for d in ds if d.status is RoamStatus.BLOCKED]
    assert blocked and any(d.v < 0 for d in blocked)


def test_held_wheels_with_a_wall_behind_turn_instead_of_reversing():
    ds = drive(nav(), 0, 2.5, rear_m=0.1)
    assert any(d.status is RoamStatus.BLOCKED for d in ds)
    assert all(d.v >= 0 for d in ds)


def test_lidar_stops_a_reverse_the_ultrasonic_misses():
    n = nav()
    pts = OPEN + [(-0.35, 0.0)]
    cmd, out = (0.0, 0.0), []
    for i in range(20):
        d = n.step(scan_from_points(pts), now=i / 10, measured=(0.0, 0.0))
        out.append(d)
    assert any(d.status is RoamStatus.BLOCKED for d in out) and all(d.v >= 0 for d in out)


def test_repeated_stalls_give_up_for_a_while():
    n = nav()
    ds = drive(n, 0, 20)
    assert any(d.status is RoamStatus.STUCK and (d.v, d.w) == (0, 0) for d in ds)


def test_slow_because_of_the_firmware_cap_is_not_a_stall():
    ds = drive(nav(), 0, 4, forward_cap=0.0)
    assert not any(d.status is RoamStatus.BLOCKED for d in ds if d.v > 0)
    assert all(d.status is RoamStatus.ROAMING for d in ds)


def test_unknown_speed_is_not_a_stall():
    n = nav()
    for i in range(40):
        d = n.step(scan_from_points(OPEN), now=i / 10)
    assert d.status is RoamStatus.ROAMING


def test_an_edge_beats_a_stall():
    n = nav()
    ds = [n.step(scan_from_points(OPEN), now=i / 10, measured=(0.0, 0.0), cliff=(True, False)) for i in range(30)]
    assert all(d.status is RoamStatus.CLIFF for d in ds)


# ---------------------------------------------------------------- LiDAR covered
def covered(start_deg: int, end_deg: int, pts=OPEN) -> Scan:
    s = scan_from_points(pts)
    s.near = [math.radians(a) for a in range(start_deg, end_deg + 1, 2)]
    return s


def test_lid_over_the_front_holds_the_robot():
    d = nav().step(covered(-45, 0), now=0)
    assert d.status is RoamStatus.COVERED and (d.v, d.w) == (0, 0)


def test_never_heads_into_a_covered_side():
    n = nav()
    # The only long way would be to the right, but that side is covered.
    n._wander = math.radians(-60)
    for i in range(30):
        d = n.step(covered(-115, -50), now=i / 10)
        assert math.degrees(d.heading) > -45


def test_thin_posts_do_not_count_as_covered():
    d = nav().step(covered(-6, 4), now=0)
    assert d.status is RoamStatus.ROAMING and d.v > 0.2


def test_covered_arc_across_the_back_wraps_around():
    from stc_robot.roam import blind_bins, is_blind
    blind = blind_bins([math.radians(a) for a in (*range(160, 181, 2), *range(-180, -159, 2))], 20)
    assert is_blind(blind, math.pi) and not is_blind(blind, 0.0)
