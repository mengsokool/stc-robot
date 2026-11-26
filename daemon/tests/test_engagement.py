"""Crowd scenarios: the robot must only wake the (paid) live agent for someone who is
actually interested, never just because faces are in the picture."""

import random

from stc_robot.engagement import EngagementSettings, EngagementTracker, Face
from stc_robot.state import Command, Mode, RobotState, Timing

W = 640  # frame width
FPS = 4


def face(cx: float, width_ratio: float, yaw: float = 0.0, cy: float = 240) -> Face:
    """A face centred at cx with the given width; yaw shifts the nose sideways."""
    w = width_ratio * W
    eye = w * 0.4
    return Face(cx - w / 2, cy - w / 2, w, w * 1.1,
                eye_r=(cx - eye / 2, cy - w * 0.1), eye_l=(cx + eye / 2, cy - w * 0.1),
                nose=(cx + yaw * eye, cy + w * 0.1))


class Robot:
    """State machine + tracker fed by synthetic frames at 4 fps; counts greetings."""

    def __init__(self, **timing):
        self.tracker = EngagementTracker(EngagementSettings())
        self.state = RobotState(timing=Timing(**timing))
        self.t = 0.0
        self.greetings = 0
        self.ended = 0

    def frame(self, faces: list[Face]) -> None:
        v = self.tracker.update(faces, W, self.t, self.state.mode is Mode.CONVERSATION)
        cmds = self.state.on_presence(v.present, self.t, engaged=v.engaged, track_id=v.track_id, crowd=v.crowd)
        for c in cmds:
            if c is Command.START_CONVERSATION:
                self.greetings += 1
                self.state.on_session_started(self.t)  # the UI connects at once
            elif c is Command.END_CONVERSATION:
                self.ended += 1
                self.state.on_session_ended(self.t)
        self.t += 1 / FPS

    def run(self, seconds: float, faces_at) -> None:
        for _ in range(int(seconds * FPS)):
            self.frame(faces_at(self.t))


def test_visitor_who_stops_and_looks_is_greeted_once():
    r = Robot()
    r.run(10, lambda t: [face(320, 0.2)])
    assert r.greetings == 1


def test_far_away_people_are_ignored():
    r = Robot()
    r.run(30, lambda t: [face(200, 0.07), face(320, 0.06), face(450, 0.09)])
    assert r.greetings == 0


def test_people_walking_past_close_are_ignored():
    # A steady stream: someone always crosses the frame at ~1.2 m, walking (1.2 m/s).
    r = Robot()
    def stream(t):
        x = (t * 420) % (W + 200) - 100  # px/s: about 3 face widths per second
        return [face(x, 0.16)]
    r.run(60, stream)
    assert r.greetings == 0


def test_someone_looking_sideways_is_not_greeted():
    r = Robot()
    r.run(15, lambda t: [face(320, 0.2, yaw=0.6)])
    assert r.greetings == 0


def test_someone_off_to_the_side_is_not_greeted():
    r = Robot()
    r.run(15, lambda t: [face(40, 0.2)])
    assert r.greetings == 0


def test_crowd_never_wakes_the_agent_on_its_own():
    rng = random.Random(3)
    r = Robot()
    # 8 people milling around in front, some close and facing the robot.
    people = [(rng.uniform(100, 540), rng.uniform(0.08, 0.2)) for _ in range(8)]
    r.run(120, lambda t: [face(x + 20 * ((t + i) % 3), w) for i, (x, w) in enumerate(people)])
    assert r.greetings == 0


def test_flickering_detections_dont_greet_different_people_back_to_back():
    # Faces pop up at random places for a frame or two (noise, people turning heads).
    rng = random.Random(1)
    r = Robot()
    r.run(120, lambda t: [face(rng.uniform(150, 490), 0.15)] if rng.random() < 0.5 else [])
    assert r.greetings == 0


def test_same_visitor_is_not_greeted_again_after_talking():
    r = Robot(cooldown_seconds=5, max_session_seconds=20)
    r.run(120, lambda t: [face(320, 0.2)])  # stays in front the whole time
    assert r.greetings == 1


def test_background_crowd_does_not_keep_a_conversation_alive():
    r = Robot(absent_seconds=8)
    r.run(5, lambda t: [face(320, 0.2)])            # visitor greeted
    assert r.greetings == 1 and r.state.session_active
    # Visitor leaves; people further back keep standing around.
    r.run(15, lambda t: [face(150, 0.06), face(400, 0.07), face(520, 0.05)])
    assert r.ended == 1


def test_long_conversation_is_capped():
    r = Robot(max_session_seconds=60)
    r.run(5, lambda t: [face(320, 0.2)])
    r.run(70, lambda t: [face(320, 0.2)])
    assert r.ended == 1


def test_hourly_greeting_budget():
    r = Robot(cooldown_seconds=0, max_greetings_per_hour=3, max_session_seconds=5)
    # A new visitor every 15 s for 10 minutes: each steps up, stays 10 s, leaves.
    def visitors(t):
        return [face(320, 0.2)] if (t % 15) < 10 else []
    r.run(600, visitors)
    assert r.greetings == 3


def test_new_person_stepping_up_takes_over_from_one_walking_away():
    tr = EngagementTracker()
    first = tr.update([face(320, 0.2)], W, 0.0, False)
    # First person walks off to the edge over 2 s...
    t = 0.0
    for x in range(320, 621, 40):
        t += 0.25
        tr.update([face(x, 0.2)], W, t, False)
    # ...then a second one steps into the middle while the first is still in the picture.
    second = tr.update([face(620, 0.2), face(320, 0.18)], W, t + 0.25, False)
    assert first.track_id != second.track_id
