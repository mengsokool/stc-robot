import asyncio
import json

from stc_robot.base import BaseLink
from stc_robot.power import PowerManager


class FakeSerial:
    def __init__(self):
        self.written = []

    def write(self, data: bytes):
        self.written.append(json.loads(data.decode()))


def make(system_ok: bool):
    base = BaseLink("none")
    base._serial = FakeSerial()
    sent: list[dict] = []
    calls: list[str] = []

    async def broadcast(msg):
        sent.append(msg)

    async def system(action):
        calls.append(action)
        return (system_ok, "" if system_ok else "sudo: a password is required")

    pm = PowerManager(base, broadcast, real_system=True, system=system, ui_grace_seconds=0)
    pm.real_system = True  # tests run on Windows too
    return pm, base._serial.written, sent, calls


def test_shutdown_tells_ui_then_esp32_then_powers_off():
    pm, serial, sent, calls = make(True)
    assert asyncio.run(pm.shutdown("screen"))
    assert sent[0] == {"type": "power", "state": "shutting_down", "reason": "screen", "error": None}
    assert {"cmd": "poweroff"} in serial
    assert calls == ["poweroff"]
    # A second request while already shutting down does nothing.
    assert not asyncio.run(pm.shutdown("button"))


def test_failed_poweroff_cancels_the_esp32_cut():
    pm, serial, sent, calls = make(False)
    assert not asyncio.run(pm.shutdown("screen"))
    assert serial[-1] == {"cmd": "poweroff", "cancel": True}
    assert pm.state == "on" and "password" in pm.error
    assert sent[-1]["state"] == "on"


def test_reboot_never_asks_the_esp32_to_cut_power():
    pm, serial, _, calls = make(True)
    assert asyncio.run(pm.reboot("screen"))
    assert {"cmd": "poweroff"} not in serial
    assert calls == ["reboot"]


def test_dev_machine_is_never_powered_off():
    calls = []

    async def system(action):
        calls.append(action)
        return True, ""

    async def broadcast(_):
        pass

    pm = PowerManager(None, broadcast, real_system=False, system=system, ui_grace_seconds=0)
    assert asyncio.run(pm.shutdown("screen"))
    assert calls == []


def test_base_forwards_button_and_power_messages():
    base = BaseLink("none")
    events = []
    base.on_event = events.append
    base.handle({"t": "button", "action": "press"})
    base.handle({"t": "power", "state": "shutting_down", "reason": "button"})
    base.handle({"t": "hello", "fw": "0.2.0", "tof": [1, 1], "haltPin": True, "button": True})
    assert [e["t"] for e in events] == ["button", "power"]
    assert base.state.halt_pin is True and base.state.power_button is True
