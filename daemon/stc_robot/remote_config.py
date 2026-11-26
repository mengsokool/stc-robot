"""Settings pushed from STC Link's dashboard in the robot manifest's "config" object.

Every field is optional: a missing or invalid value means "use config.toml". Values are
validated here so a typo in the dashboard can never put the robot into a broken state
(e.g. a negative dwell time greeting everyone instantly).
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass

log = logging.getLogger(__name__)

BARGE_IN_MODES = ("off", "strict", "normal")
MODES = ("stationary", "roam")


@dataclass(frozen=True)
class RemoteConfig:
    mode: str | None = None
    barge_in: str | None = None
    barge_in_min_rms: float | None = None
    dwell_seconds: float | None = None
    absent_seconds: float | None = None
    cooldown_seconds: float | None = None
    min_face_width_ratio: float | None = None
    image_seconds: float | None = None


# manifest key -> (RemoteConfig field, inclusive min, inclusive max)
_NUMBERS: dict[str, tuple[str, float, float]] = {
    "bargeInMinRms": ("barge_in_min_rms", 0.001, 1.0),
    "dwellSeconds": ("dwell_seconds", 0.0, 60.0),
    "absentSeconds": ("absent_seconds", 1.0, 600.0),
    "cooldownSeconds": ("cooldown_seconds", 0.0, 3600.0),
    "minFaceWidthRatio": ("min_face_width_ratio", 0.01, 1.0),
    "imageSeconds": ("image_seconds", 1.0, 3600.0),
}


def _number(value: object) -> float | None:
    # bool is an int subclass; "true" is never a valid duration.
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if math.isfinite(value) else None


def parse_remote_config(raw: object) -> RemoteConfig:
    if raw is None:
        return RemoteConfig()
    if not isinstance(raw, dict):
        log.warning("remote config ignored: expected an object, got %s", type(raw).__name__)
        return RemoteConfig()

    values: dict[str, object] = {}
    for key, value in raw.items():
        if value is None:
            continue
        if key == "bargeIn":
            if value in BARGE_IN_MODES:
                values["barge_in"] = value
            else:
                log.warning("remote config: bargeIn must be one of %s (got %r)", "|".join(BARGE_IN_MODES), value)
        elif key == "mode":
            if value in MODES:
                values["mode"] = value
            else:
                log.warning("remote config: unsupported mode %r (this robot only does %s)", value, MODES)
        elif key in _NUMBERS:
            name, low, high = _NUMBERS[key]
            number = _number(value)
            if number is not None and low <= number <= high:
                values[name] = number
            else:
                log.warning("remote config: %s must be a number in %g..%g (got %r)", key, low, high, value)
        else:
            # Newer STC Link versions may send settings this daemon doesn't know yet.
            log.debug("remote config: ignoring unknown key %r", key)
    return RemoteConfig(**values)  # type: ignore[arg-type]
