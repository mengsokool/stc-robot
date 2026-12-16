"""Bluetooth speakers through BlueZ's bluetoothctl (Raspberry Pi OS).

The daemon runs as the robot user, who may drive BlueZ over D-Bus without sudo. PipeWire
(WirePlumber) makes a newly connected speaker the default output by itself, so the screen's
sound simply moves to it; when the speaker goes away, sound falls back to the built-in output.

The speaker chosen on the screen is remembered (robot-local.json) and `keep_connected`
reconnects it whenever it is switched on again, e.g. after the robot or the speaker restarts.
"""

from __future__ import annotations

import asyncio
import logging
import math
import os
import re
import shutil
import struct
from dataclasses import dataclass
from typing import Callable

log = logging.getLogger(__name__)

MAC_RE = re.compile(r"^[0-9A-F]{2}(:[0-9A-F]{2}){5}$")
ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
AUDIO_SINK_UUID = "0000110b"  # A2DP Audio Sink: the device plays sound
CHECK_SECONDS = 10.0  # reconnect / keep-awake check


@dataclass
class Device:
    mac: str
    name: str
    paired: bool = False
    connected: bool = False
    speaker: bool = False

    def as_dict(self) -> dict:
        return {"mac": self.mac, "name": self.name, "paired": self.paired, "connected": self.connected}


def available() -> bool:
    return shutil.which("bluetoothctl") is not None


def valid_mac(mac: object) -> bool:
    return isinstance(mac, str) and bool(MAC_RE.match(mac))


def parse_devices(output: str) -> list[tuple[str, str]]:
    """`bluetoothctl devices` -> [(mac, name)]. Devices without a name show their address."""
    found = []
    for line in ANSI_RE.sub("", output).splitlines():
        parts = line.strip().split(" ", 2)
        if len(parts) >= 2 and parts[0] == "Device" and valid_mac(parts[1]):
            found.append((parts[1], parts[2].strip() if len(parts) > 2 else ""))
    return found


def parse_info(mac: str, output: str) -> Device:
    """`bluetoothctl info <mac>` -> Device."""
    name, fields, speaker = "", {}, False
    for line in ANSI_RE.sub("", output).splitlines():
        key, sep, value = line.strip().partition(":")
        if not sep:
            continue
        key, value = key.strip(), value.strip()
        if key in ("Name", "Alias") and not name:
            name = value
        elif key == "Icon" and value.startswith("audio"):
            speaker = True
        elif key == "UUID" and AUDIO_SINK_UUID in value.lower():
            speaker = True
        fields[key] = value
    # Some speakers pair without bonding: "Paired" drops back to "no" whenever they disconnect,
    # yet they reconnect fine. "Trusted" stays, so count that as known to us too.
    known_to_us = fields.get("Paired") == "yes" or fields.get("Trusted") == "yes"
    return Device(mac, name, known_to_us, fields.get("Connected") == "yes", speaker)


def _unnamed(mac: str, name: str) -> bool:
    return not name or name.replace("-", ":").upper() == mac


async def _run(*args: str, timeout: float = 15) -> tuple[int, str]:
    proc = await asyncio.create_subprocess_exec(
        "bluetoothctl", *args,
        stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return 1, "timeout"
    return proc.returncode or 0, ANSI_RE.sub("", out.decode(errors="replace")).strip()


def _rfkill_unblock() -> None:
    """Lift a soft block on Bluetooth (the Pi image ships with it blocked). /dev/rfkill is
    writable by the user logged in on the screen; struct rfkill_event: idx, type, op, soft, hard."""
    try:
        fd = os.open("/dev/rfkill", os.O_WRONLY)
    except OSError:
        return
    try:
        os.write(fd, struct.pack("IBBBB", 0, 2, 3, 0, 0))  # type BLUETOOTH, op CHANGE_ALL, soft 0
    except OSError as err:
        log.debug("rfkill unblock: %s", err)
    finally:
        os.close(fd)


async def power_on() -> bool:
    code, out = await _run("power", "on")
    if code == 0 and "succeeded" in out:
        return True
    await asyncio.to_thread(_rfkill_unblock)
    await asyncio.sleep(1.0)
    code, out = await _run("power", "on")
    return code == 0 and "succeeded" in out


async def info(mac: str) -> Device:
    _, out = await _run("info", mac)
    return parse_info(mac, out)


async def known() -> list[Device]:
    """Speakers BlueZ already knows (paired, or seen in a recent scan)."""
    _, out = await _run("devices")
    devices = []
    for mac, name in parse_devices(out):
        if _unnamed(mac, name):
            continue
        dev = await info(mac)
        dev.name = dev.name or name
        if dev.speaker or dev.paired:
            devices.append(dev)
    return sorted(devices, key=lambda d: (not d.connected, not d.paired, d.name.lower()))


async def scan(seconds: int = 8) -> list[Device]:
    if not await power_on():
        raise RuntimeError("เปิดบลูทูธไม่สำเร็จ")
    await _run("--timeout", str(seconds), "scan", "on", timeout=seconds + 5)
    return await known()


async def connect(mac: str) -> tuple[bool, str]:
    if not valid_mac(mac):
        return False, "อุปกรณ์ไม่ถูกต้อง"
    if not await power_on():
        return False, "เปิดบลูทูธไม่สำเร็จ"
    dev = await info(mac)
    if not dev.paired:
        await _run("--timeout", "20", "pair", mac, timeout=25)
    await _run("trust", mac)
    await _run("--timeout", "15", "connect", mac, timeout=20)
    for _ in range(10):  # the audio profile comes up a moment after the link
        dev = await info(mac)
        if dev.connected:
            return True, "เชื่อมต่อแล้ว"
        await asyncio.sleep(0.5)
    return False, "เชื่อมต่อไม่สำเร็จ ให้เปิดลำโพงเข้าโหมดจับคู่แล้วลองใหม่"


async def disconnect(mac: str) -> None:
    if valid_mac(mac):
        await _run("disconnect", mac)


async def forget(mac: str) -> None:
    if valid_mac(mac):
        await _run("remove", mac)


def _audio_env() -> dict:
    """The daemon runs as a system service: point PipeWire tools at the robot user's session."""
    env = dict(os.environ)
    if "XDG_RUNTIME_DIR" not in env and hasattr(os, "getuid"):
        env["XDG_RUNTIME_DIR"] = f"/run/user/{os.getuid()}"
    return env


BLUEZ_SINK_RE = re.compile(r"(\d+)\.\s+bluez_output\.")


def bluez_sink_ids(status: str) -> list[str]:
    """Node ids of Bluetooth speakers in `wpctl status -n` output."""
    return BLUEZ_SINK_RE.findall(status)


async def full_volume() -> None:
    """Put connected speakers' system volume at 100%. PipeWire starts a new Bluetooth speaker
    at 40%, which is about -24 dB: too quiet even with the screen's volume at maximum. The
    screen's volume setting (applied by the UI) stays the one control."""
    if not shutil.which("wpctl"):
        return
    env = _audio_env()

    async def wpctl(*args: str) -> str:
        proc = await asyncio.create_subprocess_exec(
            "wpctl", *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, env=env)
        out, _ = await asyncio.wait_for(proc.communicate(), 5)
        return out.decode(errors="replace")

    for node in bluez_sink_ids(await wpctl("status", "-n")):
        await wpctl("set-volume", node, "1.0")
        log.info("bluetooth speaker: volume set to 100%")


def keep_awake_signal(seconds: float = 1.0, rate: int = 48000, amplitude: int = 400) -> bytes:
    """Mono s16 20 Hz sine at about -38 dBFS. Inaudible (below hearing at this level, and below
    what a small speaker can reproduce), yet loud enough that the speaker's silence detector
    keeps its amplifier on. Measured on the robot's speaker: with near-silence (+-2 LSB noise)
    each reply faded in over ~0.5-1 s; with this signal it is at full level within 60 ms.
    One second holds exactly 20 cycles, so the buffer loops without a click."""
    n = int(seconds * rate)
    return b"".join(struct.pack("<h", round(amplitude * math.sin(2 * math.pi * 20 * i / rate)))
                    for i in range(n))


class KeepAwake:
    """While a Bluetooth speaker is connected, play an inaudible signal to it all the time.

    PipeWire only streams to a Bluetooth speaker while something plays; when the robot goes
    quiet the stream stops, the speaker mutes or sleeps, and waking it takes about a second,
    so the first words of every reply were lost. A never-ending inaudible stream keeps it awake."""

    def __init__(self) -> None:
        self._task: asyncio.Task | None = None

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    def set(self, on: bool) -> None:
        if on and not self.running and shutil.which("pw-cat"):
            self._task = asyncio.create_task(self._play())
        elif not on and self.running:
            self._task.cancel()

    async def _play(self) -> None:
        chunk = keep_awake_signal()
        proc = await asyncio.create_subprocess_exec(
            "pw-cat", "--playback", "--raw", "--rate", "48000", "--channels", "1", "--format", "s16",
            "--media-category", "Playback", "-P", '{ "media.name": "keep speaker awake" }', "-",
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL, env=_audio_env(),
        )
        log.info("bluetooth speaker: keep-awake stream on")
        try:
            while proc.returncode is None:
                proc.stdin.write(chunk)
                await proc.stdin.drain()  # pw-cat reads in real time, so this paces the loop
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            if proc.returncode is None:
                proc.kill()
            await proc.wait()
            log.info("bluetooth speaker: keep-awake stream off")


async def keep_connected(speaker: Callable[[], str]) -> None:
    """Reconnect the remembered speaker whenever it is in range and not connected, and keep
    any connected speaker awake (KeepAwake)."""
    await power_on()
    awake = KeepAwake()
    try:
        while True:
            try:
                mac = speaker()
                if valid_mac(mac):
                    dev = await info(mac)
                    if not dev.connected:  # the chosen speaker: try even if BlueZ forgot the pairing
                        await _run("--timeout", "10", "connect", mac, timeout=15)
                        if (await info(mac)).connected:
                            log.info("bluetooth speaker %s reconnected", dev.name or mac)
                connected = any(d.connected for d in await known())
                if connected and not awake.running:  # newly connected
                    await asyncio.sleep(2)  # let PipeWire create the speaker's output first
                    await full_volume()
                awake.set(connected)
            except Exception as err:  # noqa: BLE001 - never let this loop die
                log.debug("bluetooth: %s", err)
            await asyncio.sleep(CHECK_SECONDS)
    finally:
        awake.set(False)
