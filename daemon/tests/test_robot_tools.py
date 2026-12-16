import asyncio
import json
import math

from stc_robot.app import add_robot_tools
from stc_robot.engagement import Face
from stc_robot.lidar import Scan
from stc_robot.presence import Detection
from stc_robot.robot_tools import RobotContext, RobotTools, declarations


def scan_from_points(points):
    return Scan(0.0, [math.atan2(y, x) for x, y in points], [math.hypot(x, y) for x, y in points])


OPEN = scan_from_points([(5, 5), (5, -5), (-5, 5), (-5, -5)])


class FakeState:
    def __init__(self, base):
        self.base = base

    def snapshot(self):
        b = self.base
        return {"connected": True, "estop": b.estop, "cliff": b.cliff,
                "speed": {"v": b.cmd[0], "w": b.cmd[1]}}


class FakeBase:
    def __init__(self):
        self.estop, self.cliff, self.cmd, self.sent = False, [0, 0], (0.0, 0.0), []
        self.state = FakeState(self)

    def set_velocity(self, v, w, hold_seconds=0.5, brake=False):
        self.cmd = (v, w)
        self.sent.append((v, w))

    def ease(self, brake=False):
        self.cmd = (0.0, 0.0)

    def halt(self):
        self.cmd = (0.0, 0.0)


class FakeLidar:
    def __init__(self, scan):
        self.scan = scan

    def latest(self):
        return self.scan


def tools(base=None, scan=OPEN, level=2, detection=None):
    return RobotTools(RobotContext(status=lambda: {"robotMode": "stationary"}, base=base,
                                   lidar=FakeLidar(scan), level=lambda: level,
                                   last_detection=lambda: detection))


def run(coro):
    return asyncio.run(coro)


def test_levels_add_tools_step_by_step():
    names = lambda lvl: {d["name"] for d in declarations(lvl)}  # noqa: E731
    assert names(-1) == set()
    assert names(0) == {"robot_status", "robot_look"}
    assert "robot_volume" in names(1) and "robot_turn" not in names(1)
    assert {"robot_turn", "robot_step_back", "robot_stop", "robot_turn_to_person"} <= names(2)


def test_a_tool_above_the_level_is_refused():
    r = run(tools(FakeBase(), level=0).run("robot_turn", {"degrees": 90}))
    assert r["ok"] is False


def test_turn_goes_round_and_stops():
    base = FakeBase()
    r = run(tools(base).run("robot_turn", {"degrees": 45}))
    assert r["ok"] and 40 <= r["turnedDegrees"] <= 46
    assert all(v == 0 for v, _ in base.sent) and all(w > 0 for _, w in base.sent)
    assert base.cmd == (0.0, 0.0)


def test_turn_refused_when_the_corners_would_hit():
    base = FakeBase()
    tight = scan_from_points([(0.27, y / 100) for y in range(-15, 16)])  # wall 7 cm off the front
    r = run(tools(base, scan=tight).run("robot_turn", {"degrees": 90}))
    assert r["ok"] is False and not base.sent


def test_step_back_is_capped_and_needs_room_behind():
    base = FakeBase()
    r = run(tools(base).run("robot_step_back", {"cm": 80}))
    assert r["ok"] and r["movedCm"] <= 30 and all(v < 0 for v, _ in base.sent)
    wall = scan_from_points([(-0.32, y / 100) for y in range(-30, 31)])
    r = run(tools(FakeBase(), scan=wall).run("robot_step_back", {"cm": 20}))
    assert r["ok"] is False


def test_no_move_with_estop_or_an_edge():
    base = FakeBase()
    base.estop = True
    assert run(tools(base).run("robot_turn", {"degrees": 30}))["ok"] is False
    base = FakeBase()
    base.cliff = [0, 1]
    assert run(tools(base).run("robot_step_back", {}))["ok"] is False
    assert not base.sent


def test_turn_to_person_needs_someone_in_view():
    r = run(tools(FakeBase(), detection=Detection(False, 0, 0.0)).run("robot_turn_to_person", {}))
    assert r["ok"] is False


def test_turn_to_person_turns_towards_a_face_on_the_right():
    base = FakeBase()
    det = Detection(True, 1, 0.2, boxes=[Face(500, 200, 80, 80)], frame_width=640)
    run(tools(base, detection=det).run("robot_turn_to_person", {}))
    assert base.sent and base.sent[0][1] < 0  # face right of centre: turn right first


def test_robot_tools_are_added_to_the_tool_list():
    body = json.dumps({"tools": [{"name": "searchKnowledge"}], "mcpToolNames": []}).encode()
    out = json.loads(add_robot_tools(body, declarations(2)))
    names = [t["name"] for t in out["tools"]]
    assert names[0] == "searchKnowledge" and "robot_turn" in names
    assert add_robot_tools(b"not json", declarations(2)) == b"not json"


def test_the_agent_is_told_it_has_a_body():
    from stc_robot.app import add_robot_note
    out = json.loads(add_robot_note(json.dumps({"systemInstruction": "x"}).encode()))
    assert out["systemInstruction"].startswith("x") and "robot_look" in out["systemInstruction"]
