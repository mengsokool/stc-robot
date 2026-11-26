import json
import time

from stc_robot.base import BaseLink, parse_line


class FakeSerial:
    def __init__(self):
        self.written = []

    def write(self, data: bytes):
        self.written.append(json.loads(data.decode()))

    def close(self):
        pass


def make_link():
    link = BaseLink("none")
    link._serial = FakeSerial()
    link.state.connected = True
    return link, link._serial


def test_parse_line_ignores_noise():
    assert parse_line("ESP-ROM:esp32s3-20210327") is None
    assert parse_line("{not json") is None
    assert parse_line('{"no":"type"}') is None
    assert parse_line('{"t":"tel","v":0.1}\r\n') == {"t": "tel", "v": 0.1}


def test_drive_is_resent_while_held_then_zeroed_once():
    link, ser = make_link()
    link.set_velocity(0.2, 0.1, hold_seconds=0.2)
    link.tick()
    link.tick()
    assert ser.written[-1] == {"cmd": "drive", "v": 0.2, "w": 0.1}
    assert len(ser.written) == 2
    time.sleep(0.25)
    link.tick()  # hold expired -> one explicit zero
    link.tick()  # then silence (firmware watchdog keeps it stopped)
    assert ser.written[-1] == {"cmd": "drive", "v": 0, "w": 0}
    assert len(ser.written) == 3


def test_estop_and_halt():
    link, ser = make_link()
    link.set_velocity(0.3, 0, hold_seconds=5)
    link.set_estop(True)
    assert ser.written[-1] == {"cmd": "estop", "on": True}
    link.tick()  # estop cancels the hold: nothing moving is sent
    assert all(m.get("cmd") != "drive" or m["v"] == 0 for m in ser.written)
    link.halt()
    assert ser.written[-1] == {"cmd": "stop"}


def test_telemetry_snapshot_and_staleness():
    link, _ = make_link()
    link.handle({"t": "hello", "fw": "0.1.0", "tof": [1, 0, 1]})
    link.handle({"t": "tel", "v": 0.1, "w": 0, "tof": [500, -1, 800], "us": [900, -1], "near": 500,
                 "estop": False, "relay": True, "bat": None})
    snap = link.state.snapshot()
    assert snap["connected"] and snap["firmware"] == "0.1.0" and snap["tofOk"] == [1, 0, 1]
    assert snap["nearestMm"] == 500 and snap["motorPower"] is True
    link.state.telemetry_at -= 5  # no telemetry for a while
    assert link.state.snapshot()["connected"] is False
