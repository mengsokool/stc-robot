from stc_robot import bluetooth
from stc_robot.local_state import LocalState

INFO_SPEAKER = """Device 52:CE:02:DE:13:81 (public)
\tName: Wuzhi Audio
\tAlias: Wuzhi Audio
\tIcon: audio-card
\tPaired: yes
\tTrusted: yes
\tConnected: \x1b[0;92myes\x1b[0m
\tUUID: Audio Sink                (0000110b-0000-1000-8000-00805f9b34fb)
"""

INFO_PHONE = """Device 70:F0:E1:1D:3D:0D (random)
\tName: Somebody's phone
\tIcon: phone
\tPaired: no
\tConnected: no
"""


def test_parse_info_speaker():
    d = bluetooth.parse_info("52:CE:02:DE:13:81", INFO_SPEAKER)
    assert (d.name, d.paired, d.connected, d.speaker) == ("Wuzhi Audio", True, True, True)


def test_parse_info_not_a_speaker():
    d = bluetooth.parse_info("70:F0:E1:1D:3D:0D", INFO_PHONE)
    assert not d.speaker and not d.paired


def test_parse_devices_skips_noise():
    out = "\x1b[0;91mDEL\x1b[0m junk\nDevice 52:CE:02:DE:13:81 Wuzhi Audio\nDevice 5E:B9:A7:06:FB:BD 5E-B9-A7-06-FB-BD\n"
    assert bluetooth.parse_devices(out) == [("52:CE:02:DE:13:81", "Wuzhi Audio"),
                                            ("5E:B9:A7:06:FB:BD", "5E-B9-A7-06-FB-BD")]
    assert bluetooth._unnamed("5E:B9:A7:06:FB:BD", "5E-B9-A7-06-FB-BD")


def test_valid_mac_rejects_injection():
    assert bluetooth.valid_mac("52:CE:02:DE:13:81")
    assert not bluetooth.valid_mac("52:CE:02:DE:13:81; reboot")
    assert not bluetooth.valid_mac(None)


def test_chosen_speaker_is_remembered(tmp_path):
    s = LocalState(path=tmp_path / "x.json")
    s.bt_speaker = "52:CE:02:DE:13:81"
    s.save()
    assert LocalState.load(tmp_path / "x.json").bt_speaker == "52:CE:02:DE:13:81"


def test_keep_awake_signal_is_a_quiet_seamless_20hz_loop():
    import struct
    data = bluetooth.keep_awake_signal()
    samples = struct.unpack(f"<{len(data) // 2}h", data)
    assert len(samples) == 48000
    assert 300 <= max(samples) <= 500          # about -38 dBFS
    assert abs(samples[0]) < 5 and abs(samples[-1]) < 60  # whole cycles: loops without a click


def test_trusted_speaker_without_bond_still_counts_as_ours():
    out = "Device 52:CE:02:DE:13:81\n\tName: Wuzhi Audio\n\tIcon: audio-card\n\tPaired: no\n\tBonded: no\n\tTrusted: yes\n\tConnected: no\n"
    assert bluetooth.parse_info("52:CE:02:DE:13:81", out).paired


def test_bluez_sink_ids_from_wpctl_status():
    status = """Audio
 ├─ Sinks:
 │      58. alsa_output.platform-107c706400.hdmi.hdmi-stereo [vol: 0.40]
 │  *   86. bluez_output.52_CE_02_DE_13_81.1    [vol: 0.40]
 │
 ├─ Sources:
 │  *   57. alsa_input.usb-EGA_GW1_PRO.analog-stereo [vol: 0.28]
"""
    assert bluetooth.bluez_sink_ids(status) == ["86"]
