import logging

from fastapi.testclient import TestClient

from stc_robot.app import create_app
from stc_robot.config import Config
from stc_robot.remote_config import RemoteConfig, parse_remote_config


def test_valid_values_are_parsed():
    remote = parse_remote_config({
        "mode": "stationary", "bargeIn": "strict", "bargeInMinRms": 0.08,
        "dwellSeconds": 2, "absentSeconds": 10.5, "cooldownSeconds": 0,
        "minFaceWidthRatio": 0.1, "imageSeconds": 12,
    })
    assert remote == RemoteConfig(
        mode="stationary", barge_in="strict", barge_in_min_rms=0.08, dwell_seconds=2.0,
        absent_seconds=10.5, cooldown_seconds=0.0, min_face_width_ratio=0.1, image_seconds=12.0,
    )


def test_missing_config_means_no_overrides():
    assert parse_remote_config(None) == RemoteConfig()
    assert parse_remote_config({}) == RemoteConfig()
    assert parse_remote_config(["not", "an", "object"]) == RemoteConfig()


def test_bad_values_are_ignored_with_a_warning(caplog):
    caplog.set_level(logging.WARNING)
    remote = parse_remote_config({
        "mode": "patrol", "bargeIn": "loud", "bargeInMinRms": 5,
        "dwellSeconds": -1, "absentSeconds": "8", "cooldownSeconds": True,
        "minFaceWidthRatio": float("nan"), "imageSeconds": 0, "someFutureKey": 1,
    })
    assert remote == RemoteConfig()
    assert len([r for r in caplog.records if r.levelno == logging.WARNING]) == 8


def test_partial_config_keeps_the_rest():
    remote = parse_remote_config({"bargeIn": "normal", "dwellSeconds": "fast"})
    assert remote.barge_in == "normal" and remote.dwell_seconds is None


def test_hub_overlay_applies_and_reverts_to_local_values():
    config = Config()
    config.stc_link.robot_token = "rbt_" + "0" * 64
    app = create_app(config)
    hub = app.state.hub
    hub.apply_remote_config(parse_remote_config({
        "dwellSeconds": 4, "absentSeconds": 30, "cooldownSeconds": 5,
        "minFaceWidthRatio": 0.2, "imageSeconds": 15, "bargeIn": "strict", "bargeInMinRms": 0.1,
    }))
    t = hub.state.timing
    assert (t.dwell_seconds, t.absent_seconds, t.cooldown_seconds) == (4, 30, 5)
    assert hub.presence_config.min_face_width_ratio == 0.2
    assert config.presence.min_face_width_ratio == 0.07  # config.toml baseline untouched
    assert hub.image_seconds == 15

    # Not used as a context manager, so the lifespan (camera, sync loops) never starts.
    body = TestClient(app).get("/api/robot/config").json()
    assert body["bargeIn"] == "strict" and body["bargeInMinRms"] == 0.1 and body["hasKioskToken"] is True

    hub.apply_remote_config(RemoteConfig())
    assert hub.state.timing.dwell_seconds == config.presence.dwell_seconds
    assert hub.presence_config.min_face_width_ratio == 0.07
    assert hub.barge_in == "off" and hub.image_seconds == config.media.image_seconds
