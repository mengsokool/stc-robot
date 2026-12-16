"""Motor / encoder / geometry calibration for the base (firmware 0.3.4+).

One step per run, so a person can do the physical part in between:

  Bench (robot on a stand, wheels in the air, ESP32 on this USB port):
    dir        each wheel forward for 2 s: does it turn the right way, does its encoder count up?
    ticks      motors off: turn each wheel 10 times by hand -> encoder counts per wheel turn
    deadband   ramp the duty up/down per wheel and direction -> PWM_MIN_DUTY
    ff         speed at fixed duties -> top speed and PID_FF (duty per m/s)
    pid        closed-loop drive at a few speeds -> does the measured speed follow?

  Floor (robot free, through the Pi):
    straight   drive straight --dist m at --speed, stop by encoders -> measure the real distance
    spin       turn in place --turns times -> see how far it really turned

Geometry used for the numbers: --tpr ticks per wheel turn, --wheel diameter m, --track m.
Pass the new values once they're known. The daemon must not hold the port:
    kill -STOP <daemon pid>  ...  kill -CONT <daemon pid>
"""

import argparse
import json
import math
import statistics
import sys
import time

import serial


class Base:
    def __init__(self, port: str):
        self.s = serial.Serial(port, 115200, timeout=0.02)
        self.buf = b""
        self.last: dict | None = None  # latest telemetry
        self.errors: list[str] = []

    def send(self, **msg) -> None:
        self.s.write((json.dumps(msg) + "\n").encode())

    def pump(self) -> list[dict]:
        out = []
        self.buf += self.s.read(4096)
        *lines, self.buf = self.buf.split(b"\n")
        for ln in lines:
            try:
                m = json.loads(ln)
            except ValueError:
                continue
            if m.get("t") == "tel":
                self.last = m
            elif m.get("t") == "err":
                self.errors.append(m.get("msg", ""))
            out.append(m)
        return out

    def run(self, seconds: float, every=None) -> list[dict]:
        """Read telemetry for `seconds`, calling every() at 10 Hz to keep a command alive."""
        tel, end, tick = [], time.monotonic() + seconds, 0.0
        while time.monotonic() < end:
            now = time.monotonic()
            if every and now - tick >= 0.1:
                tick = now
                every()
            tel += [m for m in self.pump() if m.get("t") == "tel"]
        return tel

    def enc(self) -> tuple[int, int]:
        while self.last is None:
            self.run(0.1)
        return tuple(self.last["enc"])

    def raw(self, l: float, r: float, seconds: float) -> list[dict]:
        return self.run(seconds, lambda: self.send(cmd="raw", l=l, r=r))

    def stop(self) -> None:
        for _ in range(3):
            self.send(cmd="stop")
            time.sleep(0.02)

    def close(self) -> None:
        try:
            self.send(cmd="bench", on=False)
            self.stop()
        finally:
            self.s.close()


def rate(tel: list[dict], side: int, skip: float = 0.5) -> float:
    """Encoder ticks per second over the telemetry, ignoring the first `skip` seconds."""
    tel = [m for m in tel if m["ms"] - tel[0]["ms"] >= skip * 1000] if tel else []
    if len(tel) < 2:
        return 0.0
    dt = (tel[-1]["ms"] - tel[0]["ms"]) / 1000
    return (tel[-1]["enc"][side] - tel[0]["enc"][side]) / dt if dt > 0 else 0.0


def check_ready(b: Base, bench: bool) -> None:
    b.send(cmd="ping")
    msgs = b.run(0.6, lambda: b.send(cmd="stop"))
    hello = [m for m in msgs if m.get("t") == "hello"]
    if hello:
        print(f"firmware {hello[-1].get('fw')}")
    if b.last is None:
        sys.exit("no telemetry: wrong port, or the daemon still holds it")
    if b.last.get("estop"):
        sys.exit("E-stop is on: release it first")
    if bench:
        b.send(cmd="bench", on=True)
        b.run(0.3, lambda: b.send(cmd="stop"))
        if not b.last.get("bench"):
            sys.exit("bench mode not accepted: flash firmware 0.3.4+")


# ------------------------------------------------------------------ bench steps
def step_dir(b: Base, a) -> None:
    for side, name, l, r in ((0, "LEFT", a.duty, 0.0), (1, "RIGHT", 0.0, a.duty)):
        print(f"\n{name} wheel, duty +{a.duty} for 2 s: it should turn the robot FORWARD")
        e0 = b.enc()
        b.raw(l, r, 2.0)
        b.raw(0, 0, 0.6)
        e1 = b.enc()
        d = (e1[0] - e0[0], e1[1] - e0[1])
        print(f"  encoder change: left {d[0]:+d}, right {d[1]:+d}")
        own, other = d[side], d[1 - side]
        if abs(own) < 20 and abs(other) >= 20:
            print(f"  !! the OTHER encoder moved: {name.lower()} encoder wires are on the other wheel's pins")
        elif abs(own) < 20:
            print("  !! encoder did not count: no motor power (battery/IBT-2), or encoder not wired")
        else:
            print(f"  encoder counts {'UP (good)' if own > 0 else 'DOWN -> flip ' + name + '_ENCODER_INVERT'}"
                  " -- if the wheel itself turned backwards, flip " + f"{name}_MOTOR_INVERT AND {name}_ENCODER_INVERT")


def step_ticks(b: Base, a) -> None:
    # Send nothing: the host watchdog switches the drivers off after 3 s, so the wheels
    # turn freely by hand (with the driver enabled at duty 0 the H-bridge brakes them).
    print("Waiting 3.5 s for the motor drivers to switch off...")
    b.run(3.5)
    e0 = b.enc()
    print(f"Now turn each wheel {a.turns} times FORWARD by hand (one at a time).")
    print("Stops by itself 6 s after both wheels have moved and stopped (or after 3 min).")
    end, moved, still_since, last = time.monotonic() + 180, [False, False], None, e0
    shown = 0.0
    while time.monotonic() < end:
        b.run(0.2)
        e = b.enc()
        d = (e[0] - e0[0], e[1] - e0[1])
        for i in (0, 1):
            moved[i] |= abs(d[i]) > 200
        if e != last:
            still_since, last = None, e
        elif still_since is None:
            still_since = time.monotonic()
        if time.monotonic() - shown > 2:
            shown = time.monotonic()
            print(f"  left {d[0]:+7d}  right {d[1]:+7d}", flush=True)
        if all(moved) and still_since and time.monotonic() - still_since > 6:
            break
    d = (last[0] - e0[0], last[1] - e0[1])
    print(f"\ncounts for {a.turns} turns: left {d[0]:+d}, right {d[1]:+d}")
    for i, name in enumerate(("left", "right")):
        print(f"  {name}: {abs(d[i]) / a.turns:.1f} ticks per wheel turn"
              + ("" if d[i] > 0 else "  (counted DOWN while turned forward: flip its ENCODER_INVERT)"))
    if d[0] and d[1]:
        print(f"-> ENCODER_TICKS_PER_REV {round((abs(d[0]) + abs(d[1])) / 2 / a.turns)}")


def step_deadband(b: Base, a) -> None:
    results = {}
    for side, name in ((0, "left"), (1, "right")):
        for sign in (1, -1):
            start = stop = None
            e_prev = b.enc()[side]
            duty = 0.0
            while duty < a.max_duty:  # up until it turns
                duty = round(duty + 0.01, 2)
                l, r = (sign * duty, 0) if side == 0 else (0, sign * duty)
                b.raw(l, r, 0.35)
                e = b.enc()[side]
                if abs(e - e_prev) > a.move_ticks:
                    start = duty
                    break
                e_prev = e
            if start is not None:
                b.raw(*((sign * (start + 0.05), 0) if side == 0 else (0, sign * (start + 0.05))), 0.8)
                d = start + 0.05
                e_prev = b.enc()[side]
                while d > 0:  # down until it stops
                    d = round(d - 0.01, 2)
                    b.raw(*((sign * d, 0) if side == 0 else (0, sign * d)), 0.35)
                    e = b.enc()[side]
                    if abs(e - e_prev) <= a.move_ticks:
                        stop = round(d + 0.01, 2)
                        break
                    e_prev = e
            b.raw(0, 0, 0.5)
            key = f"{name} {'fwd' if sign > 0 else 'rev'}"
            results[key] = (start, stop)
            print(f"  {key:9s}: starts at duty {start}, keeps turning down to {stop}", flush=True)
    starts = [s for s, _ in results.values() if s is not None]
    if starts:
        print(f"-> PWM_MIN_DUTY {max(starts):.2f}  (highest start duty: every wheel moves from a standstill)")
    if len(starts) < 4:
        print(f"!! some wheel/direction never moved up to duty {a.max_duty}")


def step_ff(b: Base, a) -> None:
    m_per_tick = math.pi * a.wheel / a.tpr
    rows = []
    for duty in (0.2, 0.3, 0.4, 0.5, 0.6, 0.8, 1.0):
        tel = b.raw(duty, duty, 1.8)
        vl, vr = rate(tel, 0, 0.8) * m_per_tick, rate(tel, 1, 0.8) * m_per_tick
        rows.append((duty, vl, vr))
        print(f"  duty {duty:.1f}: left {vl:.3f} m/s  right {vr:.3f} m/s", flush=True)
    b.raw(0, 0, 0.8)
    # duty = ff * v + offset, fitted on the rows where both wheels clearly turn
    pts = [(d, (vl + vr) / 2) for d, vl, vr in rows if min(vl, vr) > 0.02]
    if len(pts) >= 3:
        mv, md = statistics.mean(v for _, v in pts), statistics.mean(d for d, _ in pts)
        ff = sum((v - mv) * (d - md) for d, v in pts) / sum((v - mv) ** 2 for _, v in pts)
        print(f"top speed (duty 1.0, no load): {(rows[-1][1] + rows[-1][2]) / 2:.3f} m/s")
        print(f"-> PID_FF {ff:.2f}  (duty per m/s; offset {md - ff * mv:+.2f})")
        bal = statistics.mean(vl / vr for _, vl, vr in rows if vr > 0.02 and vl > 0.02)
        print(f"left/right speed at equal duty: {bal:.3f}  (the speed loop evens this out)")
    else:
        print("!! not enough movement to fit: check motor power")


def step_pid(b: Base, a) -> None:
    m_per_tick = math.pi * a.wheel / a.tpr
    for v, w in ((0.1, 0.0), (0.3, 0.0), (0.6, 0.0), (1.0, 0.0), (-0.3, 0.0), (0.0, 1.5)):
        tel = b.run(5.0, lambda: b.send(cmd="drive", v=v, w=w))
        vl, vr = rate(tel, 0, 3.8) * m_per_tick, rate(tel, 1, 3.8) * m_per_tick  # after the soft ramp
        want_l, want_r = v - w * a.track / 2, v + w * a.track / 2
        duty = tel[-1]["duty"] if tel else "?"
        print(f"  v {v:+.2f} w {w:+.1f}: left {vl:+.3f}/{want_l:+.3f}  right {vr:+.3f}/{want_r:+.3f} m/s"
              f"  duty {duty}", flush=True)
        b.stop()
        b.run(0.8, lambda: b.send(cmd="stop"))
    print("(measured/wanted per wheel: within ~10% after the ramp is fine)")


# ------------------------------------------------------------------ floor steps
def drive_until(b: Base, a, v: float, w: float, done) -> tuple[int, int]:
    e0 = b.enc()
    deadline = time.monotonic() + a.timeout
    while time.monotonic() < deadline:
        b.send(cmd="drive", v=v, w=w)
        b.run(0.05)
        e = b.enc()
        if done(e[0] - e0[0], e[1] - e0[1]):
            break
        if b.last.get("cap") in ("0.00", 0) and v > 0:
            print("!! front sensor says stop (obstacle or cliff)")
            break
    else:
        print("!! timed out")
    b.stop()
    b.run(1.0, lambda: b.send(cmd="stop"))
    e = b.enc()
    return e[0] - e0[0], e[1] - e0[1]


def step_straight(b: Base, a) -> None:
    m_per_tick = math.pi * a.wheel / a.tpr
    target = a.dist / m_per_tick
    print(f"Driving {a.dist} m straight at {a.speed} m/s...")
    dl, dr = drive_until(b, a, a.speed, 0.0, lambda l, r: (l + r) / 2 >= target)
    print(f"encoders: left {dl:+d} right {dr:+d}  -> {(dl + dr) / 2 * m_per_tick:.3f} m by the encoders")
    print(f"left/right travel ratio {dl / dr:.4f}" if dr else "")
    print("Measure the real distance and tell me. WHEEL_DIAMETER_M = "
          f"{a.wheel} x real / {(dl + dr) / 2 * m_per_tick:.3f}")


def step_spin(b: Base, a) -> None:
    m_per_tick = math.pi * a.wheel / a.tpr
    target = a.turns * 2 * math.pi
    print(f"Turning {a.turns} full turns left at {a.w} rad/s...")
    dl, dr = drive_until(b, a, 0.0, a.w, lambda l, r: (r - l) * m_per_tick / a.track >= target)
    deg = (dr - dl) * m_per_tick / a.track * 180 / math.pi
    print(f"encoders: left {dl:+d} right {dr:+d}  -> {deg:.0f} deg by the encoders")
    print(f"Tell me how far it REALLY turned. TRACK_WIDTH_M = {a.track} x {deg:.0f} / real degrees")


STEPS = {"dir": (step_dir, True), "ticks": (step_ticks, False), "deadband": (step_deadband, True),
         "ff": (step_ff, True), "pid": (step_pid, True), "straight": (step_straight, False),
         "spin": (step_spin, False)}


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("step", choices=STEPS)
    p.add_argument("--port", default="/dev/ttyACM0")
    p.add_argument("--tpr", type=float, default=1320, help="encoder ticks per wheel turn")
    p.add_argument("--wheel", type=float, default=0.100, help="wheel diameter, m")
    p.add_argument("--track", type=float, default=0.360, help="wheel centre distance, m")
    p.add_argument("--duty", type=float, default=0.3, help="dir: duty to spin with")
    p.add_argument("--turns", type=float, default=None, help="ticks: hand turns (10); spin: turns (2)")
    p.add_argument("--max-duty", type=float, default=0.5, help="deadband: give up above this")
    p.add_argument("--move-ticks", type=int, default=8, help="deadband: ticks per 0.35 s that count as moving")
    p.add_argument("--dist", type=float, default=2.0, help="straight: metres")
    p.add_argument("--speed", type=float, default=0.15, help="straight: m/s")
    p.add_argument("--w", type=float, default=0.6, help="spin: rad/s")
    p.add_argument("--timeout", type=float, default=40, help="floor steps: give up after s")
    a = p.parse_args()
    if a.turns is None:
        a.turns = 2 if a.step == "spin" else 10

    fn, bench = STEPS[a.step]
    b = Base(a.port)
    try:
        b.run(0.3)
        check_ready(b, bench)
        fn(b, a)
        if b.errors:
            print("firmware errors:", sorted(set(b.errors)))
    except KeyboardInterrupt:
        print("\nstopped")
    finally:
        b.close()


if __name__ == "__main__":
    main()
