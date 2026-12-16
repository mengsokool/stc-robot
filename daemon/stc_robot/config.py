"""Loads config.toml into typed settings."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class StcLinkConfig:
    base_url: str = "https://stc-link.patcharaphon.com"
    # Per-robot token from STC Link's robot registration (rbt_...). When set, posters and
    # remote settings come from STC Link and the live agent proxy authenticates with it.
    robot_token: str = ""
    # Old fallback: the token part of the kiosk share URL (/kiosk/<token>), used only for the
    # live agent proxy when robot_token is empty.
    kiosk_token: str = ""
    heartbeat_seconds: float = 30.0


@dataclass
class ServerConfig:
    host: str = "127.0.0.1"
    port: int = 8000
    # Enables POST /api/debug/presence for testing without a camera.
    debug: bool = False


@dataclass
class MediaConfig:
    dir: Path = Path("~/stc-robot/media")
    image_seconds: float = 8.0
    rescan_seconds: float = 30.0
    # How often to poll STC Link's media manifest (only with stc_link.robot_token).
    sync_seconds: float = 60.0


@dataclass
class PresenceConfig:
    # "auto" (picamera2, then OpenCV device 0), "picamera2", "opencv:<index>", or "none".
    camera: str = "auto"
    fps: float = 4.0
    frame_width: int = 640
    frame_height: int = 480
    model_path: Path = Path("models/face_detection_yunet_2023mar.onnx")
    score_threshold: float = 0.75
    # During a conversation: the visitor still counts as "here" down to this face size
    # (fraction of the frame width). Smaller faces (people further back) never keep a
    # conversation going on their own.
    min_face_width_ratio: float = 0.08
    # To be greeted, ONE person must be close (this face size, ~1.5 m), in the middle of the
    # picture, facing the robot and standing still, for dwell_seconds. See engagement.py.
    engage_face_width_ratio: float = 0.12
    center_zone: float = 0.6       # middle fraction of the frame that counts as "in front"
    max_head_turn: float = 0.35    # 0 = looking straight at the camera
    crowd_faces: int = 6           # this many faces at once: don't greet on its own (taps still work)
    # Token budget for the live agent.
    max_session_seconds: float = 300.0
    max_greetings_per_hour: int = 30
    dwell_seconds: float = 1.5
    absent_seconds: float = 8.0
    cooldown_seconds: float = 20.0
    # If the UI does not confirm a live session within this time, give up.
    session_start_timeout_seconds: float = 20.0


@dataclass
class AgentConfig:
    visitor_type: str = "general_visitor"
    voice_name: str = "Kore"
    model: str = "models/gemini-3.1-flash-live-preview"
    agent_name: str = "เจ้าหน้าที่ประชาสัมพันธ์"
    # How easily speech interrupts the agent: "strict" | "normal" | "off".
    barge_in: str = "off"
    # Mic level (0..1) needed to interrupt in "strict" mode. Raise if nearby voices still cut in.
    barge_in_min_rms: float = 0.06
    # What the agent may do with the robot itself (robot_* tools, answered by the daemon):
    # -1 nothing | 0 read status, look through the camera | 1 + volume | 2 + small moves on the spot
    robot_tools_level: int = 2


@dataclass
class BaseConfig:
    # ESP32-S3 base controller (firmware/): "auto" finds it on USB, or a port name
    # like "/dev/ttyACM0" / "COM5"; "none" for a robot without a moving base.
    port: str = "auto"
    baud: int = 115200


@dataclass
class LidarConfig:
    # "x4" (128000 baud, start command) | "x2" (115200, streams by itself) |
    # "sim" (built-in simulator, needs base.port = "sim") | "none"
    model: str = "none"
    # "auto" = first CP210x USB-UART (the YDLIDAR adapter board), or "/dev/ttyUSB0" / "COM7"
    port: str = "auto"
    baud: int = 0  # 0 = the model's default
    # Rotate the scan so 0 deg points to the robot's front (check it in the debug view).
    angle_offset_deg: float = 0.0
    clockwise: bool = True
    min_range_m: float = 0.12  # raise this if the robot's own body shows up in the scan
    max_range_m: float = 8.0


@dataclass
class RoamConfig:
    # "stationary" = stay put | "roam" = wander the area while showing posters.
    # The robot's settings in STC Link's dashboard can override this.
    mode: str = "stationary"
    max_speed: float = 0.25        # m/s in the open (1.20 at most: the firmware's ceiling)
    robot_width: float = 0.40      # m, widest part of the body
    body_radius: float = 0.29      # m, LiDAR centre to the furthest corner of the body
    # The body as a box around the LiDAR centre (m): front, back, half the width.
    body_front: float = 0.20
    body_back: float = 0.20
    body_half_width: float = 0.20
    stop_distance: float = 0.50    # m from the LiDAR centre: never drive closer than this
    slow_distance: float = 1.20    # m: full speed only when this much space is ahead
    # After a visitor leaves or a conversation ends, wait this long before moving again.
    resume_seconds: float = 4.0


@dataclass
class Config:
    stc_link: StcLinkConfig = field(default_factory=StcLinkConfig)
    server: ServerConfig = field(default_factory=ServerConfig)
    media: MediaConfig = field(default_factory=MediaConfig)
    presence: PresenceConfig = field(default_factory=PresenceConfig)
    agent: AgentConfig = field(default_factory=AgentConfig)
    base: BaseConfig = field(default_factory=BaseConfig)
    lidar: LidarConfig = field(default_factory=LidarConfig)
    roam: RoamConfig = field(default_factory=RoamConfig)
    ui_dir: Path = Path("../ui/dist")
    base_dir: Path = Path(".")


def _apply(section: object, values: dict, base_dir: Path) -> None:
    for key, value in values.items():
        if not hasattr(section, key):
            raise ValueError(f"Unknown config key: {type(section).__name__}.{key}")
        current = getattr(section, key)
        if isinstance(current, Path):
            value = _resolve_path(value, base_dir)
        elif isinstance(current, bool):
            value = bool(value)
        elif isinstance(current, float):
            value = float(value)
        elif isinstance(current, int):
            value = int(value)
        setattr(section, key, value)


def _resolve_path(value: str | Path, base_dir: Path) -> Path:
    path = Path(os.path.expanduser(str(value)))
    return path if path.is_absolute() else (base_dir / path).resolve()


def load_config(path: Path | None) -> Config:
    config = Config()
    base_dir = (path.parent if path else Path.cwd()).resolve()
    config.base_dir = base_dir
    config.media.dir = _resolve_path(config.media.dir, base_dir)
    config.presence.model_path = _resolve_path(config.presence.model_path, base_dir)
    config.ui_dir = _resolve_path(config.ui_dir, base_dir)

    if path and path.exists():
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        for name in ("stc_link", "server", "media", "presence", "agent", "base", "lidar", "roam"):
            if name in data:
                _apply(getattr(config, name), data.pop(name), base_dir)
        if "ui_dir" in data:
            config.ui_dir = _resolve_path(data.pop("ui_dir"), base_dir)
        if data:
            raise ValueError(f"Unknown config sections: {', '.join(data)}")

    if config.agent.barge_in not in ("strict", "normal", "off"):
        raise ValueError(f"agent.barge_in must be strict, normal or off (got {config.agent.barge_in!r})")

    config.lidar.model = config.lidar.model.strip().lower()
    if config.lidar.model not in ("x4", "x2", "sim", "none"):
        raise ValueError(f"lidar.model must be x4, x2, sim or none (got {config.lidar.model!r})")
    if (config.lidar.model == "sim") != (config.base.port.strip().lower() == "sim"):
        raise ValueError('the simulator needs both lidar.model = "sim" and base.port = "sim"')
    if config.roam.mode not in ("stationary", "roam"):
        raise ValueError(f"roam.mode must be stationary or roam (got {config.roam.mode!r})")
    if config.roam.stop_distance >= config.roam.slow_distance:
        raise ValueError("roam.stop_distance must be smaller than roam.slow_distance")
    config.roam.max_speed = max(0.0, min(1.20, config.roam.max_speed))  # the firmware's cap

    # Secrets can come from the environment instead of the file.
    config.stc_link.kiosk_token = os.environ.get("STC_KIOSK_TOKEN", config.stc_link.kiosk_token).strip()
    config.stc_link.robot_token = os.environ.get("STC_ROBOT_TOKEN", config.stc_link.robot_token).strip()
    # Keep the loops from hammering STC Link if someone sets 0.
    config.media.sync_seconds = max(10.0, config.media.sync_seconds)
    config.stc_link.heartbeat_seconds = max(10.0, config.stc_link.heartbeat_seconds)
    config.stc_link.base_url = config.stc_link.base_url.rstrip("/")
    return config
