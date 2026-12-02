import math
import struct

from stc_robot.lidar import ScanAssembler, checksum, decode_packet


def packet(fsa_deg: float, lsa_deg: float, dists_mm: list[float], zero: bool = False, corrupt: bool = False) -> bytes:
    ct = 0x01 if zero else 0x00
    fsa = (int(round(fsa_deg * 64)) << 1) | 1
    lsa = (int(round(lsa_deg * 64)) << 1) | 1
    samples = b"".join(struct.pack("<H", int(d * 4)) for d in dists_mm)
    body = bytearray(b"\xaa\x55" + bytes([ct, len(dists_mm)]) + struct.pack("<HH", fsa, lsa) + b"\x00\x00" + samples)
    cs = checksum(bytes(body))
    body[8:10] = struct.pack("<H", cs ^ (1 if corrupt else 0))
    return bytes(body)


def zero_packet() -> bytes:
    return packet(0.0, 0.0, [0.0], zero=True)


def test_checksum_matches_manual_definition():
    p = packet(10.0, 20.0, [1000, 2000, 3000])
    words = [0x55AA, p[2] | p[3] << 8, p[4] | p[5] << 8, p[6] | p[7] << 8] + \
        [p[i] | p[i + 1] << 8 for i in range(10, len(p), 2)]
    cs = 0
    for wd in words:
        cs ^= wd
    assert checksum(p) == cs == (p[8] | p[9] << 8)


def test_decode_interpolates_angles_and_applies_correction():
    zero, samples = decode_packet(packet(10.0, 20.0, [155.3, 155.3, 155.3]))
    assert not zero
    # At 155.3 mm the triangulation correction is exactly zero.
    assert [round(a, 2) for a, _ in samples] == [10.0, 15.0, 20.0]
    assert all(abs(d - 155.25) < 0.3 for _, d in samples)


def test_decode_wraps_through_360():
    _, samples = decode_packet(packet(350.0, 10.0, [155.3] * 3))
    assert [round(a, 1) for a, _ in samples] == [350.0, 0.0, 10.0]


def test_assembler_emits_one_scan_per_rotation_and_survives_noise():
    asm = ScanAssembler(min_points=3)
    stream = (b"\xa5\x5a\x05\x00\x00\x40\x81" + zero_packet() + packet(0, 30, [1000] * 10)
              + b"\x13\x37" + packet(40, 70, [2000] * 10) + zero_packet())
    # Feed in awkward chunks, splitting headers and packets.
    scans = []
    for i in range(0, len(stream), 7):
        scans += asm.feed(stream[i:i + 7], now=1.0)
    assert len(scans) == 1
    assert len(scans[0].ranges) == 20
    assert asm.bad_packets == 0


def test_bad_checksum_is_dropped():
    asm = ScanAssembler(min_points=1)
    scans = asm.feed(zero_packet() + packet(0, 30, [1000] * 5, corrupt=True) + packet(40, 70, [1000] * 5)
                     + zero_packet(), now=0)
    assert asm.bad_packets == 1
    assert len(scans[0].ranges) == 5


def test_clockwise_sensor_maps_to_robot_frame():
    # An object at sensor angle 90 deg (clockwise) is on the robot's right: y < 0.
    # 155.3 mm is the distance where the triangulation correction is zero.
    asm = ScanAssembler(min_points=1)
    (scan,) = asm.feed(zero_packet() + packet(90, 90.5, [155.3, 155.3]) + zero_packet(), now=0)
    x, y = scan.points()[0]
    assert abs(x) < 0.005 and abs(y + 0.155) < 0.002


def test_range_filter_and_offset():
    asm = ScanAssembler(min_points=1, angle_offset_deg=180, min_range_m=0.15)
    (scan,) = asm.feed(zero_packet() + packet(0, 1, [100, 155.3]) + zero_packet(), now=0)
    assert len(scan.ranges) == 1  # 100 mm is below min_range
    assert abs(abs(scan.angles[0]) - math.pi) < 0.05  # mounted backwards: sensor 0 deg = robot rear


def test_returns_inside_min_range_are_kept_apart():
    from stc_robot.lidar import Scan
    assert Scan(0.0, [], []).near == []
