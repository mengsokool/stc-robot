import numpy as np
from fastapi.testclient import TestClient

from stc_robot.app import create_app
from stc_robot.config import Config, PresenceConfig
from stc_robot.presence import PresenceWorker


def test_no_frame_yet_means_none():
    worker = PresenceWorker(PresenceConfig(), on_result=lambda _d: None)
    assert worker.snapshot_jpeg() is None


def test_last_frame_is_encoded_as_jpeg():
    worker = PresenceWorker(PresenceConfig(), on_result=lambda _d: None)
    worker._latest = np.zeros((48, 64, 3), dtype=np.uint8)
    worker._latest_at = 1.0
    data, at = worker.snapshot_jpeg()
    assert data[:3] == b"\xff\xd8\xff" and at == 1.0


def test_route_says_why_when_there_is_no_camera():
    # Not used as a context manager, so the lifespan (and the camera) never starts.
    response = TestClient(create_app(Config())).get("/api/robot/camera.jpg")
    assert response.status_code == 503
    assert "error" in response.json()
