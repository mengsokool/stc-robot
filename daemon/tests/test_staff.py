from fastapi.testclient import TestClient

from stc_robot.app import create_app
from stc_robot.config import Config
from stc_robot.local_state import LocalState, PinGate
from stc_robot.state import Command, RobotState


def make_client(tmp_path, **local):
    config = Config()
    config.presence.camera = "none"
    config.base.port = "none"
    config.media.dir = tmp_path / "media"
    config.ui_dir = tmp_path / "ui"
    state = LocalState(path=tmp_path / "robot-local.json", **local)
    return TestClient(create_app(config, state)), state


def test_pin_gate_locks_after_five_wrong_pins():
    now = [0.0]
    s = LocalState()
    s.set_pin("1234")
    gate = PinGate(s, clock=lambda: now[0])
    for _ in range(5):
        assert gate.unlock("0000") is None
    assert gate.locked_seconds() == 60
    assert gate.unlock("1234") is None  # even the right PIN waits out the lock
    now[0] = 61
    session = gate.unlock("1234")
    assert session and gate.valid(session)
    now[0] = 61 + 301
    assert not gate.valid(session)  # idle too long


def test_pin_is_stored_hashed(tmp_path):
    s = LocalState(path=tmp_path / "x.json")
    s.set_pin("2468")
    raw = (tmp_path / "x.json").read_text()
    assert "2468" not in raw
    assert LocalState.load(tmp_path / "x.json").check_pin("2468")


def test_first_setup_then_mode_choice_without_pin(tmp_path):
    client, state = make_client(tmp_path)
    with client:
        ui = client.get("/api/robot/ui").json()
        assert ui["setupDone"] is False and ui["hasPin"] is False
        assert client.post("/api/robot/setup-done").status_code == 409  # needs a PIN first
        assert client.post("/api/robot/pin", json={"pin": "12"}).status_code == 400
        assert client.post("/api/robot/pin", json={"pin": "1234"}).status_code == 200
        assert client.post("/api/robot/setup-done").json()["awaitingChoice"] is True
        # Right after setup / boot the chooser works without a PIN...
        r = client.post("/api/robot/mode", json={"mode": "pause"})
        assert r.status_code == 200 and r.json()["mode"] == "pause"
        # ...but changing it later needs the staff PIN.
        assert client.post("/api/robot/mode", json={"mode": "stationary"}).status_code == 401
        # Roaming is refused on a robot without base and LiDAR.
        session = client.post("/api/robot/unlock", json={"pin": "1234"}).json()["session"]
        r = client.post("/api/robot/mode", json={"mode": "roam"}, headers={"X-Robot-Session": session})
        assert r.status_code == 409
    assert LocalState.load(tmp_path / "robot-local.json").mode == "pause"


def test_power_and_pin_change_need_a_session(tmp_path):
    client, state = make_client(tmp_path, setup_done=True)
    state.set_pin("1111")
    with client:
        assert client.post("/api/robot/power", json={"action": "shutdown"}).status_code == 401
        assert client.post("/api/robot/pin", json={"pin": "2222"}).status_code == 401
        assert client.post("/api/robot/unlock", json={"pin": "9999"}).status_code == 403
        session = client.post("/api/robot/unlock", json={"pin": "1111"}).json()["session"]
        h = {"X-Robot-Session": session}
        assert client.get("/api/robot/ui").json()["menuOpen"] is True
        assert client.post("/api/robot/pin", json={"pin": "2222"}, headers=h).status_code == 200
        client.post("/api/robot/lock", headers=h)
        assert client.post("/api/robot/power", json={"action": "reboot"}, headers=h).status_code == 401


def test_paused_robot_never_greets():
    s = RobotState()
    s.paused = True
    s.on_presence(True, 0.0)
    assert s.tick(10.0) == []
    assert s.on_manual_start(10.0) == []
    s.paused = False
    assert s.tick(11.0) == [Command.START_CONVERSATION]
