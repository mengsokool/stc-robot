"""Which YDLIDAR is plugged in? Listens at X2 settings (115200, streams by itself), then
X4 settings (128000, DTR = motor on, start command A5 60), and reports which one gives
valid scan packets. Run with the daemon's lidar turned off (model = "none"):

    daemon/.venv/bin/python daemon/scripts/probe_lidar.py [/dev/ttyUSB0]
"""

import sys
import time

import serial

from stc_robot.lidar import ScanAssembler, find_port


def listen(port: str, baud: int, start_cmd: bool, seconds: float = 3.0) -> tuple[int, list]:
    with serial.Serial(port, baud, timeout=0.2) as s:
        s.dtr = True  # X4: motor power; harmless on X2
        if start_cmd:
            time.sleep(0.3)
            s.write(b"\xa5\x65")  # stop first, in case it was left scanning
            time.sleep(0.1)
            s.reset_input_buffer()
            s.write(b"\xa5\x60")  # start scanning
        asm = ScanAssembler()
        raw, scans = 0, []
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            data = s.read(4096)
            raw += len(data)
            scans += asm.feed(data, time.monotonic())
        if start_cmd:
            s.write(b"\xa5\x65")
        s.dtr = False
        return raw, scans


def main() -> None:
    port = sys.argv[1] if len(sys.argv) > 1 else find_port("auto")
    print(f"port: {port}")
    for name, baud, cmd in (("x2", 115200, False), ("x4", 128000, True)):
        raw, scans = listen(port, baud, cmd)
        full = [sc for sc in scans if len(sc.points()) > 50]
        print(f"{name}: {baud} baud, {raw} bytes, {len(scans)} scans, {len(full)} with >50 points")
        if full:
            sc = full[-1]
            pts = sc.points()
            hz = len(scans) / 3.0
            print(f"  -> looks like {name.upper()}: ~{hz:.1f} scans/s, {len(pts)} points in the last scan")
            near = sorted(pts, key=lambda p: (p[0] ** 2 + p[1] ** 2))[:3]
            print("  nearest points (x, y m):", [(round(x, 2), round(y, 2)) for x, y in near])
            return
    print("no valid scans at either setting: check the cable, the motor spinning, power (5V 1A+)")


if __name__ == "__main__":
    main()
