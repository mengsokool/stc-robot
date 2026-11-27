"""Checks the ESP32 base controller over USB, without moving the robot (unless --motors).

Stop the daemon's hold on the port first (it must not send drive commands meanwhile):
    kill -STOP <daemon pid> ; daemon/.venv/bin/python daemon/scripts/test_base.py ; kill -CONT <pid>

Phases: hello, telemetry rate and values, bad input handling, host watchdog, E-stop.
--motors (wheels OFF the ground!) also spins each direction gently and reads the encoders.
"""

import json
import statistics
import sys
import time

import serial

PORT = "/dev/ttyACM0"


class Base:
    def __init__(self, port: str):
        self.s = serial.Serial(port, 115200, timeout=0.05)
        self.buf = b""

    def send(self, **msg) -> None:
        self.s.write((json.dumps(msg) + "\n").encode())

    def raw(self, line: bytes) -> None:
        self.s.write(line)

    def read(self, seconds: float, keep_alive: bool = False, drive=None) -> list[dict]:
        """Collect messages for `seconds`; optionally keep the host alive / keep driving."""
        out, end, tick = [], time.monotonic() + seconds, 0.0
        while time.monotonic() < end:
            now = time.monotonic()
            if (keep_alive or drive) and now - tick > 0.1:
                tick = now
                if drive:
                    self.send(cmd="drive", v=drive[0], w=drive[1])
                else:
                    self.send(cmd="stop")
            self.buf += self.s.read(4096)
            *lines, self.buf = self.buf.split(b"\n")
            for ln in lines:
                try:
                    out.append(json.loads(ln))
                except ValueError:
                    out.append({"t": "garbage", "raw": ln[:60].decode(errors="replace")})
        return out


def tel(msgs):
    return [m for m in msgs if m.get("t") == "tel"]


def show(name: str, ok: bool | None, detail: str) -> None:
    mark = {True: "PASS", False: "FAIL", None: "INFO"}[ok]
    print(f"[{mark}] {name}: {detail}")


def main() -> None:
    motors = "--motors" in sys.argv
    b = Base(PORT)
    b.read(0.3)

    # 1. hello
    b.send(cmd="ping")
    hello = [m for m in b.read(0.6, keep_alive=True) if m.get("t") == "hello"]
    if hello:
        h = hello[-1]
        show("hello", True, f"fw {h.get('fw')}, ToF ok {h.get('tof')}, halt pin wired {h.get('haltPin')}, button wired {h.get('button')}")
        show("ToF sensors answer on I2C", all(h.get("tof", [0])), str(h.get("tof")))
    else:
        show("hello", False, "no reply to ping")

    # 2. telemetry while the host is alive
    msgs = b.read(3.0, keep_alive=True)
    t = tel(msgs)
    hz = len(t) / 3.0
    show("telemetry rate", 15 <= hz <= 25, f"{hz:.1f} Hz (expect 20)")
    others = [m for m in msgs if m.get("t") not in ("tel",)]
    if others:
        show("other messages", None, str(others[:5]))
    if t:
        last = t[-1]
        tofs = list(zip(*[m["tof"] for m in t])) if t[0].get("tof") else []
        for i, side in enumerate(("left", "right")[: len(tofs)]):
            vals = [v for v in tofs[i] if v is not None and v >= 0]
            cl = [m["cliff"][i] for m in t]
            detail = (f"floor {statistics.median(vals)} mm (min {min(vals)}, max {max(vals)})" if vals
                      else "no valid reading") + f", cliff flagged {sum(cl)}/{len(cl)} frames"
            show(f"cliff ToF {side}", bool(vals) and sum(cl) == 0, detail)
        us = list(zip(*[m["us"] for m in t]))
        for i, side in enumerate(("front", "rear")[: len(us)]):
            vals = [v for v in us[i] if v is not None and v >= 0]
            show(f"ultrasonic {side}", bool(vals),
                 f"{statistics.median(vals)} mm (min {min(vals)}, max {max(vals)}), valid {len(vals)}/{len(us[i])}"
                 if vals else f"no echo in {len(us[i])} frames (-1 = nothing within range or not wired)")
        if "usEdges" in t[0]:  # firmware 0.2.1+: did anything arrive on the ECHO pins?
            e0, e1 = t[0]["usEdges"], t[-1]["usEdges"]
            for i, side in enumerate(("front", "rear")):
                n = e1[i] - e0[i]
                show(f"ultrasonic {side} ECHO signal", n > 0,
                     f"{n} level changes in 3 s" + ("" if n else ": nothing reaches the ESP32 (wiring, 5V, divider)"))
        show("host seen / motor drivers on", last.get("host") and last.get("relay"),
             f"host={last.get('host')} drivers={last.get('relay')} estop={last.get('estop')} pwr={last.get('pwr')}")
        show("standing still", None, f"v={last['v']} w={last['w']} duty={last['duty']} enc={last['enc']}")
        show("power button", None, f"pressed now: {last.get('btn')}; battery: {last.get('bat')}")
        if "halt" in last:  # firmware 0.3.3+
            show("Pi halted line", not last["halt"], f"halt={last['halt']} (must be False while the Pi runs)")

    # 3. bad input
    b.raw(b"{not json}\n")
    b.send(cmd="dance")
    errs = [m.get("msg") for m in b.read(0.5, keep_alive=True) if m.get("t") == "err"]
    show("rejects bad input", "bad json" in errs and "unknown cmd" in errs, str(errs))

    # 4. watchdog: host goes silent -> drivers off after ~3 s
    t = tel(b.read(3.6))
    off_at = next((i for i, m in enumerate(t) if not m.get("host")), None)
    show("host watchdog", off_at is not None and not t[-1].get("relay"),
         f"drivers off after {off_at / 20:.1f} s of silence" if off_at is not None else "never switched off")
    t = tel(b.read(0.6, keep_alive=True))
    show("host back -> drivers on", bool(t) and t[-1].get("relay"), f"drivers={t[-1].get('relay') if t else None}")

    # 5. E-stop latch
    b.send(cmd="estop", on=True)
    t = tel(b.read(0.8, keep_alive=True))
    show("E-stop on", bool(t) and t[-1]["estop"] and not t[-1]["relay"],
         f"estop={t[-1]['estop']} drivers={t[-1]['relay']}" if t else "no telemetry")
    t = tel(b.read(0.5, drive=(0.1, 0.0)))
    show("E-stop ignores drive", bool(t) and t[-1]["duty"] in ([0, 0], ["0.00", "0.00"], [0.0, 0.0]),
         f"duty={t[-1]['duty']}" if t else "no telemetry")
    b.send(cmd="estop", on=False)
    t = tel(b.read(0.6, keep_alive=True))
    show("E-stop off", bool(t) and not t[-1]["estop"] and t[-1]["relay"],
         f"estop={t[-1]['estop']} drivers={t[-1]['relay']}" if t else "no telemetry")

    if motors:
        # 6. wheels off the ground: forward, back, turn; watch encoders and duty
        for label, v, w in (("forward", 0.12, 0.0), ("reverse", -0.12, 0.0), ("turn left", 0.0, 0.6)):
            t0 = tel(b.read(0.3, keep_alive=True))[-1]["enc"]
            t = tel(b.read(1.5, drive=(v, w)))
            t1 = t[-1]["enc"]
            show(f"motors {label}", None,
                 f"enc L {t1[0] - t0[0]:+d} R {t1[1] - t0[1]:+d}, duty {t[-1]['duty']}, cap {t[-1]['cap']}, "
                 f"measured v {t[-1]['v']} w {t[-1]['w']}")
            b.send(cmd="stop")
            b.read(0.8, keep_alive=True)
        t = tel(b.read(0.8))  # stop sending: wheels must stop within 0.3 s
        show("drive watchdog", None, f"after silence: target v={t[-1]['tv']} duty={t[-1]['duty']}")

    b.send(cmd="stop")
    b.s.close()


if __name__ == "__main__":
    main()
