"""Following a person in the simulator: corners, occlusion, people crossing, losing them."""

import math
import random

import numpy as np

from stc_robot.follow import Follower, FollowSettings, FollowState, Look, colour_distance, person_candidates
from stc_robot.lidar import Scan
from stc_robot.roam import Navigator, RoamSettings, Smoother
from stc_robot.sim import CLIFF_SIDE, Circle, SimWorld


def hall(people: list[Circle], extra_segments=()) -> SimWorld:
    w, h = 12.0, 8.0
    segs = [(0, 0, w, 0), (w, 0, w, h), (w, h, 0, h), (0, h, 0, 0), *extra_segments]
    return SimWorld(segments=segs, circles=people, holes=[], width=w, height=h,
                    x=2.0, y=2.0, th=0.0, rng=random.Random(3))


def sim_look(world: SimWorld, clock: list[float], mirrored: bool = False):
    """The simulated camera: the clothes colour of whoever is at that place in the picture."""

    def look(dist: float, offset: float = 0.0):
        # A strip of the picture about 30 cm wide at that distance, like the real camera.
        best, hit = 9.0, None
        side = math.atan(offset * 2 * math.tan(math.radians(31)))
        a = world.th + (side if mirrored else -side)
        dx, dy = math.cos(a), math.sin(a)
        for c in world.circles:
            fx, fy = c.x - world.x, c.y - world.y
            along = fx * dx + fy * dy
            across = abs(-fx * dy + fy * dx)
            if along > 0 and across < 0.15 + c.r * 0.5 and along < best:
                best, hit = along, c
        hist = np.full(8, 0.02)
        if hit is None or abs(best - dist) > 0.6:
            hist[6] = 1.0   # the background, like the real camera's strip of whatever is there
        else:
            hist[hit.colour if hit.colour >= 0 else 7] = 1.0
        return Look(hist, clock[0])

    return look


def run(world: SimWorld, seconds: float, start_after: float = 0.5, camera: bool = True, mirrored: bool = False,
        stand: float = 2.5, event=None):
    clock = [0.0]
    nav = Navigator(RoamSettings(max_speed=0.6), rng=random.Random(1))
    f = Follower(nav, FollowSettings(), look=sim_look(world, clock, mirrored) if camera else None)
    dt, scan, log = 0.02, None, []
    started = False
    smooth = Smoother()
    paths = {id(c): c.path for c in world.circles if c.path}
    for c in world.circles:  # the person stands while asking, and starts walking when told
        if id(c) in paths and stand:
            c.path = []
    for i in range(int(seconds / dt)):
        t = clock[0]
        if stand and paths and t >= start_after + stand:
            stand = 0.0
            for c in world.circles:
                if id(c) in paths:
                    c.path = paths[id(c)]
        if i % 7 == 0:
            scan = world.scan()
            scan.t = t
        if i % 5 == 0:
            if not started and t >= start_after:
                f.start(t)
                started = True
            if started:
                d = f.step(scan, t, measured=(world.v, world.w), cliff=tuple(bool(c) for c in world.cliff()),
                           cliff_side=CLIFF_SIDE)
                v, w = smooth(d.v, d.w, t, d.urgent)
                world.command(v, w, d.urgent)
                log.append((t, f.state, world.x, world.y, w))
        if event:
            event(t, world)
        world.step(dt)
        clock[0] += dt
    return f, log


def gap_to(world: SimWorld, c: Circle) -> float:
    return math.hypot(world.x - c.x, world.y - c.y)


def test_candidates_find_a_body_and_pair_legs():
    # A body 2 m ahead and two legs 3 m ahead, off to the left, a wall far right.
    pts = []
    for a in np.linspace(-0.08, 0.08, 9):
        pts.append((2.0 * math.cos(a), 2.0 * math.sin(a)))
    for ly in (1.0, 1.25):
        for a in np.linspace(-0.04, 0.04, 4):
            pts.append((3.0, ly + a))
    for y in np.linspace(-4, -1, 30):
        pts.append((4.0, y))
    scan = Scan(0.0, [math.atan2(y, x) for x, y in pts], [math.hypot(x, y) for x, y in pts])
    c = person_candidates(scan, FollowSettings())
    assert any(math.hypot(x - 2.0, y) < 0.15 for x, y in c)
    assert any(math.hypot(x - 3.0, y - 1.12) < 0.15 for x, y in c)   # the legs, as one
    assert not any(x > 3.5 for x, y in c)                              # not the wall


def test_colour_distance():
    a, b = np.array([1.0, 0, 0]), np.array([0, 1.0, 0])
    assert colour_distance(a, a) < 0.01 and colour_distance(a, b) > 0.99


def test_follows_round_a_corner_without_bumping():
    # A wall with a doorway; the person walks off, through it and on.
    wall = [(6.0, 0.0, 6.0, 4.0), (6.0, 5.2, 6.0, 8.0)]
    person = Circle(3.0, 2.0, 0.2, path=[(5.0, 2.5), (5.5, 4.6), (7.5, 4.6), (9.5, 6.0)], speed=0.45, colour=1)
    world = hall([person], wall)
    f, log = run(world, 50)
    assert world.collisions == 0
    assert f.state in (FollowState.WAITING, FollowState.FOLLOWING), f.state
    assert gap_to(world, person) < 1.6
    assert world.x > 6.0  # went through the doorway after them


def test_keeps_the_right_person_when_someone_crosses_between():
    person = Circle(3.0, 2.0, 0.2, path=[(9.0, 2.0)], speed=0.4, colour=1)
    # Someone else walks across the line between them, close to the robot.
    other = Circle(5.0, 0.5, 0.2, path=[(5.0, 0.6), (5.0, 4.5)], speed=0.6, colour=4)
    world = hall([person, other])
    f, log = run(world, 30)
    assert world.collisions == 0
    assert gap_to(world, person) < 1.6, (world.x, world.y)
    assert gap_to(world, person) < gap_to(world, other)


def test_turns_round_when_the_person_walks_past_behind_it():
    person = Circle(3.0, 2.0, 0.2, path=[(3.0, 3.0), (1.0, 3.0), (0.8, 1.0)], speed=0.4, colour=2)
    world = hall([person])
    f, log = run(world, 30)
    assert f.state in (FollowState.WAITING, FollowState.FOLLOWING), f.state
    assert gap_to(world, person) < 1.6


def test_finds_them_again_after_being_hidden():
    # They walk behind a screen standing in the room and come out the other side.
    screen = [(5.0, 1.2, 5.0, 3.6)]
    person = Circle(3.0, 2.0, 0.2, path=[(4.2, 3.9), (5.6, 3.9), (6.0, 1.5), (8.0, 1.0)], speed=0.5, colour=3)
    world = hall([person], screen)
    f, log = run(world, 45)
    assert world.collisions == 0
    assert f.state in (FollowState.WAITING, FollowState.FOLLOWING), f.state
    assert gap_to(world, person) < 1.8


def test_after_losing_them_it_takes_the_one_that_looks_like_them():
    # The person ducks out of sight behind a wall; a stranger shows up first where the robot
    # looks. The camera tells them apart.
    wall = [(5.0, 0.0, 5.0, 3.0)]
    person = Circle(3.0, 2.0, 0.2, path=[(4.5, 3.3), (5.6, 3.3), (5.8, 1.0), (7.5, 0.8)], speed=0.5, colour=1)
    stranger = Circle(7.0, 4.5, 0.2, path=[(7.0, 4.6), (6.2, 3.6), (6.2, 3.5)], speed=0.3, colour=5)
    world = hall([person, stranger], wall)
    f, log = run(world, 50)
    assert gap_to(world, person) < 1.8, (world.x, world.y, f.state)
    assert gap_to(world, person) < gap_to(world, stranger)


def test_gives_up_when_nobody_is_in_front():
    world = hall([Circle(2.0, 6.0, 0.2, colour=1)])  # someone, but well off to the side
    f, log = run(world, 10)
    assert f.state is FollowState.DONE and f.reason == "nobody in front"
    assert world.distance < 0.05


def test_lidar_only_still_follows():
    person = Circle(3.0, 2.0, 0.2, path=[(8.0, 3.0)], speed=0.4, colour=1)
    world = hall([person])
    f, log = run(world, 25, camera=False)
    assert gap_to(world, person) < 1.6


def test_learns_which_way_round_the_picture_is():
    for mirrored in (False, True):
        person = Circle(3.0, 2.0, 0.2, path=[(5.0, 4.0), (8.0, 2.0), (10.0, 5.0)], speed=0.4, colour=1)
        world = hall([person])
        f, log = run(world, 40, mirrored=mirrored)
        assert (f._mirror_votes <= -4) if mirrored else (f._mirror_votes >= 4), f._mirror_votes
        assert gap_to(world, person) < 1.6


def test_smoother_ramps_turns_and_passes_urgent_stops():
    sm = Smoother(alpha=2.5)
    v, w = sm(0.0, 1.0, 0.0)
    assert 0 < w <= 0.26
    for i in range(1, 3):
        v, w = sm(0.0, 1.0, i * 0.1)
    assert w < 1.0
    v, w = sm(0.0, -1.0, 0.5)          # reversing goes down through zero first
    assert w >= 0
    assert sm(0.0, 0.0, 0.6, urgent=True) == (0.0, 0.0)


def test_looking_round_turns_one_way_all_round_without_dithering():
    # They vanish (into a lift, say) with chair legs and posts standing around: it must look
    # round once at an even pace, always the same way, not left-right-left.
    person = Circle(3.0, 2.0, 0.2, path=[(4.5, 2.0)], speed=0.4, colour=1)
    junk = [Circle(x, y, 0.03) for x, y in ((3.2, 3.4), (3.5, 3.4), (1.2, 1.0), (1.4, 0.9), (5.5, 3.0))]
    world = hall([person, *junk])

    def vanish(t, w):
        if t > 9.0 and person in w.circles:
            w.circles.remove(person)

    f, log = run(world, 40, event=vanish)
    turning = [w for t, st, x, y, w in log if st in (FollowState.SEARCHING, FollowState.CHECKING) and abs(w) > 0.05]
    assert turning, "never looked round"
    signs = [1 if w > 0 else -1 for w in turning]
    flips = sum(1 for a, b in zip(signs, signs[1:]) if a != b)
    # At most: a glance at where they should be, back the way it goes, and that's it.
    assert flips <= 2, flips
    assert sum(abs(w) * 0.1 for w in turning) > math.radians(300)
    assert world.collisions == 0


def test_follows_down_a_narrow_corridor():
    # A 70 cm way between stacked things (the robot is 40 cm wide): it goes straight down it
    # after them, not round the other way, and doesn't stop at the mouth.
    w = 0.7
    y0, y1 = 3 - w / 2, 3 + w / 2
    segs = [(1.5, y0, 4.5, y0), (1.5, y1, 4.5, y1), (1.5, y0, 1.5, 0.0), (1.5, y1, 1.5, 6.0)]
    person = Circle(2.8, 3.0, 0.2, path=[(5.6, 3.0)], speed=0.3, colour=1)
    world = hall([person], segs)
    world.x, world.y, world.th = 1.8, 3.0, 0.0
    f, log = run(world, 30)
    assert world.collisions == 0
    assert world.x > 4.3, (world.x, f.state)
    assert gap_to(world, person) < 1.6
