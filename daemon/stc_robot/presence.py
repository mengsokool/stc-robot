"""Camera presence detection with OpenCV's YuNet face detector.

Runs in a background thread at a low frame rate and reports every face it sees
(box + eye/nose landmarks). Whether anyone is actually interested is decided by
engagement.py, which can follow the same person from frame to frame.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Callable

from .config import PresenceConfig
from .engagement import Face

log = logging.getLogger(__name__)


@dataclass
class Detection:
    present: bool          # a face at least min_face_width_ratio (kept for logs / old callers)
    faces: int
    largest_ratio: float
    boxes: list[Face] = field(default_factory=list)
    frame_width: int = 640


class Camera:
    def read(self):  # -> numpy BGR frame or None
        raise NotImplementedError

    def close(self) -> None:
        pass


class PiCamera(Camera):
    def __init__(self, width: int, height: int):
        from picamera2 import Picamera2  # type: ignore[import-not-found]

        self._cam = Picamera2()
        self._cam.configure(
            self._cam.create_video_configuration(main={"size": (width, height), "format": "RGB888"})
        )
        self._cam.start()

    def read(self):
        # On this Pi, Picamera2 "RGB888" arrives in RGB order (faces came out blue in
        # camera.jpg), so flip to the BGR order OpenCV and the face detector expect.
        import numpy as np

        return np.ascontiguousarray(self._cam.capture_array()[:, :, ::-1])

    def close(self) -> None:
        self._cam.stop()
        self._cam.close()


class OpenCvCamera(Camera):
    def __init__(self, index: int, width: int, height: int):
        import cv2

        self._cap = cv2.VideoCapture(index)
        self._cap.set(cv2.CAP_PROP_FRAME_WIDTH, width)
        self._cap.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
        if not self._cap.isOpened():
            raise RuntimeError(f"Cannot open camera {index}")

    def read(self):
        ok, frame = self._cap.read()
        return frame if ok else None

    def close(self) -> None:
        self._cap.release()


def open_camera(cfg: PresenceConfig) -> Camera | None:
    spec = cfg.camera.strip().lower()
    if spec == "none":
        return None
    if spec in ("auto", "picamera2"):
        try:
            return PiCamera(cfg.frame_width, cfg.frame_height)
        except Exception as err:  # noqa: BLE001 - fall back to USB camera on any failure
            if spec == "picamera2":
                raise
            log.info("picamera2 unavailable (%s); trying OpenCV camera 0", err)
            spec = "opencv:0"
    if spec.startswith("opencv:"):
        return OpenCvCamera(int(spec.split(":", 1)[1]), cfg.frame_width, cfg.frame_height)
    raise ValueError(f"Unknown camera setting: {cfg.camera}")


class FaceDetector:
    def __init__(self, cfg: PresenceConfig):
        import cv2

        if not cfg.model_path.exists():
            raise FileNotFoundError(
                f"YuNet model not found at {cfg.model_path}. Run scripts/download-models.sh"
            )
        self._cfg = cfg
        self._cv2 = cv2
        self._net = cv2.FaceDetectorYN.create(
            str(cfg.model_path), "", (cfg.frame_width, cfg.frame_height), cfg.score_threshold
        )
        self._size: tuple[int, int] | None = None

    def detect(self, frame) -> Detection:
        h, w = frame.shape[:2]
        if self._size != (w, h):
            self._net.setInputSize((w, h))
            self._size = (w, h)
        _, faces = self._net.detect(frame)
        if faces is None or len(faces) == 0:
            return Detection(False, 0, 0.0, [], w)
        boxes = [Face.from_yunet(f) for f in faces]
        largest = max(b.w for b in boxes) / w
        return Detection(largest >= self._cfg.min_face_width_ratio, len(boxes), round(largest, 3), boxes, w)


class PresenceWorker:
    """Background thread: camera -> detector -> on_result callback (called from the thread)."""

    def __init__(self, cfg: PresenceConfig, on_result: Callable[[Detection], None]):
        self._cfg = cfg
        self._on_result = on_result
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.error: str | None = None
        # Last frame the detector saw, for GET /api/robot/camera.jpg (only kept in memory).
        self._latest = None
        self._latest_at = 0.0
        self._latest_lock = threading.Lock()

    def latest_frame(self) -> tuple[object, float] | None:
        """The last camera frame (BGR array, not to be modified) and its time.monotonic()."""
        with self._latest_lock:
            frame, at = self._latest, self._latest_at
        return None if frame is None else (frame, at)

    def snapshot_jpeg(self, quality: int = 85) -> tuple[bytes, float] | None:
        """JPEG of the last camera frame and its time.monotonic(), or None before the first frame."""
        with self._latest_lock:
            frame, at = self._latest, self._latest_at
        if frame is None:
            return None
        import cv2

        ok, data = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
        return (data.tobytes(), at) if ok else None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="presence", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=3)

    def _run(self) -> None:
        camera: Camera | None = None
        try:
            detector = FaceDetector(self._cfg)
            camera = open_camera(self._cfg)
            if camera is None:
                log.info("Presence camera disabled (camera = none)")
                return
            interval = 1.0 / max(self._cfg.fps, 0.5)
            misses = 0
            while not self._stop.is_set():
                started = time.monotonic()
                frame = camera.read()
                if frame is None:
                    misses += 1
                    if misses >= 20:
                        raise RuntimeError("Camera stopped returning frames")
                else:
                    misses = 0
                    with self._latest_lock:
                        self._latest, self._latest_at = frame, time.monotonic()
                    self._on_result(detector.detect(frame))
                self._stop.wait(max(0.0, interval - (time.monotonic() - started)))
        except Exception as err:  # noqa: BLE001 - report and keep the daemon alive
            self.error = str(err)
            log.error("Presence detection stopped: %s", err)
        finally:
            if camera:
                camera.close()
