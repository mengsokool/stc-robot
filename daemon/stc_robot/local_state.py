"""Settings made on the robot's own screen, kept in robot-local.json next to config.toml.

config.toml is the installer's / technician's file; this one belongs to the staff using
the touch screen: the chosen mode, the staff PIN (hashed), whether first-time setup is
done, the volume, and the robot token received by pairing with STC Link.
The file holds a secret (the token), so it is written with mode 600.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import secrets
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

log = logging.getLogger(__name__)

MODES = ("stationary", "roam", "pause")
PIN_ITERATIONS = 200_000


def hash_pin(pin: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac("sha256", pin.encode(), bytes.fromhex(salt), PIN_ITERATIONS).hex()


def valid_pin(pin: object) -> bool:
    return isinstance(pin, str) and pin.isdigit() and 4 <= len(pin) <= 6


@dataclass
class LocalState:
    path: Path | None = None
    setup_done: bool = False
    mode: str = "stationary"          # last mode chosen on the screen
    pin_hash: str = ""
    pin_salt: str = ""
    volume: float = 1.0               # 0..1, applied by the UI to everything it plays
    robot_token: str = ""             # from pairing; config.toml's robot_token wins if set
    remote_mode_seen: str = ""        # last mode STC Link's dashboard asked for (edge-triggered)
    bt_speaker: str = ""              # Bluetooth speaker chosen on the screen (MAC), reconnected by itself
    extra: dict = field(default_factory=dict)

    @classmethod
    def load(cls, path: Path) -> "LocalState":
        state = cls(path=path)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return state
        except (OSError, ValueError) as err:
            log.error("cannot read %s (%s): starting with defaults", path, err)
            return state
        for key in ("setup_done", "mode", "pin_hash", "pin_salt", "volume", "robot_token", "remote_mode_seen", "bt_speaker"):
            if key in data:
                setattr(state, key, data[key])
        if state.mode not in MODES:
            state.mode = "stationary"
        state.volume = min(1.0, max(0.0, float(state.volume)))
        return state

    def save(self) -> None:
        if not self.path:
            return
        data = {k: v for k, v in asdict(self).items() if k not in ("path", "extra")}
        tmp = self.path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, self.path)  # atomic: a power cut never leaves half a file

    # ------------------------------------------------------------ PIN
    @property
    def has_pin(self) -> bool:
        return bool(self.pin_hash and self.pin_salt)

    def set_pin(self, pin: str) -> None:
        self.pin_salt = secrets.token_hex(16)
        self.pin_hash = hash_pin(pin, self.pin_salt)
        self.save()

    def check_pin(self, pin: str) -> bool:
        if not self.has_pin or not valid_pin(pin):
            return False
        return hmac.compare_digest(hash_pin(pin, self.pin_salt), self.pin_hash)


class PinGate:
    """Unlocks the staff menu: 5 wrong PINs lock it for a minute; a correct PIN gives a
    session that expires after a few idle minutes."""

    MAX_FAILURES = 5
    LOCK_SECONDS = 60.0
    SESSION_SECONDS = 300.0

    def __init__(self, state: LocalState, clock=time.monotonic):
        self.state = state
        self.clock = clock
        self.failures = 0
        self.locked_until = 0.0
        self._sessions: dict[str, float] = {}

    def locked_seconds(self) -> int:
        return max(0, int(round(self.locked_until - self.clock())))

    def unlock(self, pin: str) -> str | None:
        """Returns a session token, or None (wrong PIN or locked)."""
        if self.locked_seconds():
            return None
        if not self.state.check_pin(pin):
            self.failures += 1
            if self.failures >= self.MAX_FAILURES:
                self.failures = 0
                self.locked_until = self.clock() + self.LOCK_SECONDS
            return None
        self.failures = 0
        token = secrets.token_urlsafe(24)
        self._sessions[token] = self.clock() + self.SESSION_SECONDS
        return token

    def valid(self, token: str | None) -> bool:
        now = self.clock()
        self._sessions = {t: exp for t, exp in self._sessions.items() if exp > now}
        if not token or token not in self._sessions:
            return False
        self._sessions[token] = now + self.SESSION_SECONDS  # sliding expiry while in use
        return True

    def lock(self, token: str | None) -> None:
        self._sessions.pop(token or "", None)
