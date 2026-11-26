"""Wi-Fi through NetworkManager's nmcli (Raspberry Pi OS Bookworm and later).

The daemon runs as the robot user; install.sh adds a polkit rule that lets exactly this
user manage NetworkManager, so no sudo is involved. The password goes to nmcli on stdin
(--ask), never on the command line where other processes could read it.
"""

from __future__ import annotations

import asyncio
import shutil
from dataclasses import dataclass


@dataclass
class Network:
    ssid: str
    signal: int        # 0..100
    secure: bool
    active: bool

    def as_dict(self) -> dict:
        return {"ssid": self.ssid, "signal": self.signal, "secure": self.secure, "active": self.active}


def available() -> bool:
    return shutil.which("nmcli") is not None


def _split_terse(line: str) -> list[str]:
    """nmcli -t separates fields with ':' and escapes literal colons as '\\:'."""
    fields, cur, esc = [], [], False
    for ch in line:
        if esc:
            cur.append(ch)
            esc = False
        elif ch == "\\":
            esc = True
        elif ch == ":":
            fields.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    fields.append("".join(cur))
    return fields


def parse_networks(output: str) -> list[Network]:
    best: dict[str, Network] = {}
    for line in output.splitlines():
        parts = _split_terse(line)
        if len(parts) < 4 or not parts[1]:
            continue  # hidden networks have no SSID
        active, ssid, signal, security = parts[0], parts[1], parts[2], parts[3]
        net = Network(ssid, int(signal) if signal.isdigit() else 0,
                      bool(security and security != "--"), active == "yes")
        old = best.get(ssid)
        if old is None or net.active or (not old.active and net.signal > old.signal):
            best[ssid] = net
    return sorted(best.values(), key=lambda n: (not n.active, -n.signal))


async def _run(*args: str, stdin: str | None = None, timeout: float = 30) -> tuple[int, str]:
    proc = await asyncio.create_subprocess_exec(
        "nmcli", *args,
        stdin=asyncio.subprocess.PIPE if stdin is not None else None,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(stdin.encode() if stdin is not None else None), timeout)
    except asyncio.TimeoutError:
        proc.kill()
        return 1, "หมดเวลา"
    return proc.returncode or 0, out.decode(errors="replace").strip()


async def scan() -> list[Network]:
    code, out = await _run("-t", "-f", "ACTIVE,SSID,SIGNAL,SECURITY", "dev", "wifi", "list", "--rescan", "auto")
    if code != 0:
        raise RuntimeError(out or "nmcli failed")
    return parse_networks(out)


async def connect(ssid: str, password: str) -> tuple[bool, str]:
    if not ssid or len(ssid) > 64:
        return False, "ชื่อเครือข่ายไม่ถูกต้อง"
    if password:
        code, out = await _run("--ask", "dev", "wifi", "connect", ssid, stdin=password + "\n", timeout=45)
    else:
        code, out = await _run("dev", "wifi", "connect", ssid, timeout=45)
    if code == 0:
        return True, "เชื่อมต่อแล้ว"
    low = out.lower()
    if "secrets were required" in low or "password" in low:
        return False, "รหัสผ่านไม่ถูกต้อง"
    if "no network with ssid" in low:
        return False, "ไม่พบเครือข่ายนี้"
    return False, "เชื่อมต่อไม่สำเร็จ"
