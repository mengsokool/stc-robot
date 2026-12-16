import math
import random

from stc_robot.lidar import Scan
from stc_robot.remote_config import parse_remote_config
from stc_robot.roam import Navigator, RoamSettings, RoamStatus, free_distance
from stc_robot.sim import CLIFF_SIDE, Circle, SimWorld, default_room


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
    assert d.v > 0.08 and abs(d.w) < 0.2


def test_curves_away_from_a_wall_instead_of_braking():
    d = nav().step(scan_from_points(wall_ahead(1.0) + [(0.0, 3.0)]), now=0)
    assert d.status is RoamStatus.ROAMING and d.v > 0 and abs(d.w) > 0.2


def test_boxed_in_turns_in_place_then_gives_up():
    n = nav()
    box = [(0.36 * math.cos(a / 20), 0.36 * math.sin(a / 20)) for a in range(-63, 63)]  # 40 cm box: ~16 cm room
    d = n.step(scan_from_points(box), now=0)
    assert d.status is RoamStatus.TURNING and d.v == 0 and d.w != 0
    d = n.step(scan_from_points(box), now=n.settings.stuck_seconds + 1)
    assert d.status is RoamStatus.STUCK and d.v == 0 and d.w == 0


def test_something_touching_the_front_makes_it_back_away():
    d = nav().step(scan_from_points([(0.23, 0.05), (5, 0)]), now=0)  # 3 cm off the front face
    assert d.status is RoamStatus.TOO_CLOSE and d.v < 0 and d.w == 0
    d = nav().step(scan_from_points([(0.23, 0.05), (-0.4, 0)]), now=0)  # wall behind: hold still
    assert d.status is RoamStatus.TOO_CLOSE and (d.v, d.w) == (0.0, 0.0)


def test_someone_standing_beside_is_passed_not_stopped_for():
    for side in (1, -1):
        person = [(x / 50, side * 0.40) for x in range(-5, 6)]
        d = nav().step(scan_from_points(person + [(6, 6), (6, -6)]), now=0)
        assert d.status is RoamStatus.ROAMING and d.v > 0.06
        assert d.w * side <= 0.1  # not towards them


def test_touching_at_the_side_still_drives_off():
    d = nav().step(scan_from_points([(0.0, 0.31), (6, 6), (6, -6)]), now=0)
    assert d.status is RoamStatus.ROAMING and 0 < d.v <= 0.201 and d.w <= 0


def test_missing_scan_stops():
    d = nav().step(None, now=0)
    assert d.status is RoamStatus.NO_LIDAR and (d.v, d.w) == (0.0, 0.0)


def test_front_ultrasonic_is_steered_around():
    d = nav().step(scan_from_points([(6, 6), (6, -6)]), now=0, base_near_m=0.6)
    assert abs(d.w) / max(d.v, 1e-3) > 1.0 or d.v == 0  # curves round it (radius < 1 m)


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
            d = n.step(scan, t, None, cliff=tuple(bool(c) for c in world.cliff()),
                       measured=(world.v, world.w), cliff_side=CLIFF_SIDE)
            world.command(d.v, d.w, d.urgent)
        world.step(dt)
        t += dt
    return world


def test_simulated_hall_roams_without_bumping_anything():
    for seed in (0, 1):
        world = simulate(seed, 120, moving_people=True)
        assert world.collisions == 0, f"seed {seed}"
        assert world.falls == 0, f"seed {seed}: went over the stairs"
        assert world.distance > 6, f"seed {seed}: only {world.distance:.1f} m"  # top speed 0.10 m/s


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
    # Done escaping: on its way again (driving, or still turning off the remembered edge),
    # never backing up again right after.
    assert d.status in (RoamStatus.ROAMING, RoamStatus.TURNING) and d.v >= 0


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
    n = nav()
    d = n.step(covered(-45, 0), now=0)
    # One scan may be a stray return: it doesn't drive into the hidden side meanwhile...
    assert d.status is not RoamStatus.COVERED and (abs(math.degrees(d.heading)) > 0 or d.v < 0)
    assert d.heading >= 0 or d.v == 0
    # ... and once it lasts, it holds still.
    d = n.step(covered(-45, 0), now=0.5)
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
    assert d.status is RoamStatus.ROAMING and d.v > 0.08


def test_covered_arc_across_the_back_wraps_around():
    from stc_robot.roam import blind_bins, is_blind
    blind = blind_bins([math.radians(a) for a in (*range(160, 181, 2), *range(-180, -159, 2))], 20)
    assert is_blind(blind, math.pi) and not is_blind(blind, 0.0)


OPEN_SCAN = scan_from_points([(6, 6), (6, -6)])


def test_rear_cliff_drives_forward_away_from_it_then_turns():
    n = nav()
    # sensor 0 looks behind the wheels, sensor 1 ahead (the new frame)
    d = n.step(OPEN_SCAN, 0.0, cliff=(True, False), cliff_side=(-1, 1))
    assert d.status is RoamStatus.CLIFF and d.v > 0 and d.w == 0
    d = n.step(OPEN_SCAN, 5.0, cliff=(False, False), cliff_side=(-1, 1))
    assert d.status is RoamStatus.CLIFF and d.v == 0 and d.w != 0  # turning away


def test_front_cliff_with_rear_sensor_backs_off():
    d = nav().step(OPEN_SCAN, 0.0, cliff=(False, True), cliff_side=(-1, 1))
    assert d.status is RoamStatus.CLIFF and d.v < 0


def test_edges_both_ways_stand_still():
    d = nav().step(OPEN_SCAN, 0.0, cliff=(True, True), cliff_side=(-1, 1))
    assert d.status is RoamStatus.CLIFF and d.v == 0 and d.w == 0


def test_rear_cliff_with_wall_ahead_waits():
    d = nav().step(scan_from_points([(0.4, 0.0), (0.4, 0.1), (0.4, -0.1)]), 0.0,
                   cliff=(True, False), cliff_side=(-1, 1))
    assert d.status is RoamStatus.CLIFF and d.v == 0


# ---------------------------------------------------------------- 40 x 40 cm box body
def doorway(width: float, at: float = 1.0) -> list[tuple[float, float]]:
    """In a corridor 1.6 m wide, closed behind: a wall across with a doorway in it."""
    wall = [(at, y / 50) for y in range(-40, 41) if abs(y / 50) > width / 2]
    sides = [(x / 50, side) for x in range(-50, int(at * 50)) for side in (-0.8, 0.8)]
    return wall + sides + [(-1.0, y / 50) for y in range(-40, 41)]


def dead_end_corridor(dist: float) -> list[tuple[float, float]]:
    """A corridor 1.2 m wide, closed `dist` ahead."""
    sides = [(x / 20, side) for x in range(-20, int(dist * 20)) for side in (-0.6, 0.6)]
    return sides + [(dist, y / 20) for y in range(-12, 13)]


def test_fits_through_a_gap_a_little_wider_than_the_box():
    d = nav().step(scan_from_points(doorway(0.56)), now=0)
    assert d.status is RoamStatus.ROAMING and d.v > 0 and abs(d.w) < 0.3
    assert d.v <= nav().settings.narrow_speed + 0.05  # creeps through


def test_does_not_try_a_gap_narrower_than_the_box():
    d = nav().step(scan_from_points(doorway(0.38, at=0.6)), now=0)
    assert not (d.status is RoamStatus.ROAMING and abs(d.w) < 0.05 and d.heading == 0)


def test_something_stepping_out_close_in_front_brakes_hard():
    s = RoamSettings(max_speed=1.0)
    n = Navigator(s, rng=random.Random(1))
    n._wander_until = 1e9
    d = n.step(scan_from_points(dead_end_corridor(0.75)), now=0, measured=(0.9, 0.0))
    assert d.urgent and d.v < 0.9


def test_eases_off_gently_when_coming_up_on_something():
    s = RoamSettings(max_speed=1.0)
    speeds = []
    for dist in (4.5, 3.0, 2.0, 1.2):
        n = Navigator(s, rng=random.Random(1))
        n._wander_until = 1e9
        d = n.step(scan_from_points(dead_end_corridor(dist)), now=0, measured=(0.0, 0.0))
        speeds.append(d.v)
    assert speeds == sorted(speeds, reverse=True) and speeds[0] > speeds[-1]


def test_an_edge_seen_once_is_kept_away_from():
    n = nav()
    n.step(scan_from_points(OPEN), now=0, cliff=(False, True), cliff_side=(-1, 1))
    ahead = [p for p in n._edges_here() if p[0] > 0]
    assert ahead and min(p[0] for p in ahead) < 0.4  # a "wall" where the front sensor looked


def test_a_way_that_closes_up_is_remembered():
    n = nav()
    n._progress = 1.0  # drove in
    pocket = [(0.36 * math.cos(a / 20), 0.36 * math.sin(a / 20)) for a in range(-63, 63)]
    d = n.step(scan_from_points(pocket), now=0)
    assert d.status is RoamStatus.TURNING and n._dead_ends


def _corner():
    # Walled in all round the front at ~45 cm, open behind: no way forward, it turns on the spot.
    return scan_from_points([(0.40 * math.cos(a / 20), 0.40 * math.sin(a / 20)) for a in range(-48, 49)]
                            + [(-3.0, 0.0)])


def test_a_turn_that_doesnt_turn_backs_out_and_tries_the_other_way():
    # A wheel caught on something low the LiDAR can't see: the other wheel spins (the
    # encoders show a turn) but the room doesn't move (the LiDAR shows none). It must notice,
    # back out and turn the other way, not grind there forever.
    n = nav()
    n._backed_at = 100.0  # it has just backed out: now it turns on the spot
    first_w, backed, t = None, False, 0.0
    while t < 6.0:
        d = n.step(_corner(), now=t, measured=(0.0, 0.6 * (first_w or 1.0) / abs(first_w or 1.0)), turned=0.0)
        if d.status is RoamStatus.TURNING and d.w and first_w is None:
            first_w = d.w
        if d.v < -0.05:
            backed = True
            break
        t += 0.1
    assert first_w is not None and backed, (first_w, d)
    assert n._escape_dir == -math.copysign(1.0, first_w)


def test_a_jammed_wheel_from_the_firmware_backs_out_once():
    n = nav()
    n.step(_corner(), now=0.0, turned=0.0)
    d = n.step(_corner(), now=0.1, wheel_fault=True, turned=0.0)
    assert d.status is RoamStatus.BLOCKED
    statuses = [n.step(_corner(), now=0.2 + i / 10, wheel_fault=True, turned=0.0).status for i in range(8)]
    assert len(n._stalls) == 1  # the same fault doesn't count again every step


def test_a_dead_end_backs_straight_out_first():
    # No way forward and room behind: reverse out the way it came, don't spin in there.
    n = nav()
    d = n.step(_corner(), now=0.0)
    assert d.v < -0.05 and d.w == 0, d
    backed = 0.0
    t = 0.1
    while t < 6.0:  # backs out gently (0.10 m/s)
        d = n.step(_corner(), now=t)
        if d.v < 0:
            backed += -d.v * 0.1
        t += 0.1
    assert backed >= 0.35  # about 45 cm


def test_driving_but_the_lidar_says_it_stays_put_backs_off():
    # The wheels slip and keep counting (encoders: full speed), the room doesn't move.
    n = nav()
    open_room = scan_from_points([(6, 6), (6, -6), (-6, 6), (-6, -6)])
    d = n.step(open_room, now=0.0)
    assert d.v > 0.08
    t, backed = 0.1, False
    while t < 4.0:
        d = n.step(open_room, now=t, measured=(d.v, 0.0), held=True)
        if d.v < -0.05:
            backed = True
            break
        t += 0.1
    assert backed, d


def test_a_nearly_blocked_way_ahead_turns_to_the_open_side_instead_of_squeezing():
    # Wall ahead at 0.8 m and on the right; the left opens 3 m. A slow path forward still fits,
    # but the LiDAR sees the open side: turn towards it, don't creep into the corner.
    pts = ([(0.8, y / 20) for y in range(-30, 8)] + [(x / 20, -0.6) for x in range(-10, 17)]
           + [(-1.0, y / 20) for y in range(-12, 12)] + [(x / 10, 3.0) for x in range(-10, 30)])
    d = nav().step(scan_from_points(pts), now=0.0)
    # Turning on the spot or a tight arc: either way it heads for the open side.
    assert d.w > 0 and (d.v == 0 or d.heading > 1.0), d


def test_a_dead_end_with_the_way_out_behind_backs_out():
    # Narrow alcove: walls ahead and both sides; open behind.
    pts = ([(0.60, y / 20) for y in range(-10, 11)] + [(x / 20, 0.45) for x in range(-6, 16)]
           + [(x / 20, -0.45) for x in range(-6, 16)] + [(-4.0, y / 10) for y in range(-20, 21)])
    d = nav().step(scan_from_points(pts), now=0.0)
    assert d.v < -0.05, d


def test_open_room_still_drives_on():
    d = nav().step(scan_from_points([(6, 6), (6, -6), (-6, 6), (-6, -6)]), now=0)
    assert d.status is RoamStatus.ROAMING and d.v > 0.08
