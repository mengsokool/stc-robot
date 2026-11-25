"""Robot interaction state machine.

Pure logic with no I/O, so it can be unit-tested with fake clocks.

    SIGNAGE --(person present for dwell_seconds | manual start)--> CONVERSATION
    CONVERSATION --(UI reports session ended)--> COOLDOWN
    CONVERSATION --(person gone for absent_seconds)--> emits end_conversation, waits for UI
    CONVERSATION --(UI never confirms start)--> COOLDOWN
    COOLDOWN --(cooldown elapsed)--> SIGNAGE (needs the person to leave once before re-greeting)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class Mode(str, Enum):
    SIGNAGE = "signage"
    CONVERSATION = "conversation"
    COOLDOWN = "cooldown"


class Command(str, Enum):
    START_CONVERSATION = "start_conversation"
    END_CONVERSATION = "end_conversation"


@dataclass
class Timing:
    dwell_seconds: float = 1.5
    absent_seconds: float = 8.0
    cooldown_seconds: float = 20.0
    session_start_timeout_seconds: float = 20.0


@dataclass
class RobotState:
    timing: Timing = field(default_factory=Timing)
    mode: Mode = Mode.SIGNAGE
    person_present: bool = False
    present_since: float | None = None
    absent_since: float | None = None
    mode_since: float = 0.0
    session_active: bool = False
    end_requested: bool = False
    # After a conversation, the same visitor must step away before we greet again.
    require_absence: bool = False

    def snapshot(self, now: float) -> dict:
        return {
            "mode": self.mode.value,
            "personPresent": self.person_present,
            "sessionActive": self.session_active,
            "modeSeconds": round(max(0.0, now - self.mode_since), 1),
        }

    def _enter(self, mode: Mode, now: float) -> None:
        self.mode = mode
        self.mode_since = now
        if mode is not Mode.CONVERSATION:
            self.session_active = False
            self.end_requested = False

    # --- inputs ---------------------------------------------------------------

    def on_presence(self, present: bool, now: float) -> list[Command]:
        if present and not self.person_present:
            self.present_since = now
            self.absent_since = None
        elif not present and self.person_present:
            self.absent_since = now
            self.present_since = None
        elif present and self.present_since is None:
            self.present_since = now
        elif not present and self.absent_since is None:
            self.absent_since = now
        self.person_present = present
        if not present:
            self.require_absence = False
        return self.tick(now)

    def on_manual_start(self, now: float) -> list[Command]:
        if self.mode is Mode.CONVERSATION:
            return []
        self.require_absence = False
        self._enter(Mode.CONVERSATION, now)
        return [Command.START_CONVERSATION]

    def on_session_started(self, now: float) -> list[Command]:
        if self.mode is not Mode.CONVERSATION:
            # A session started outside our control (e.g. tap on screen); follow it.
            self._enter(Mode.CONVERSATION, now)
        self.session_active = True
        return []

    def on_session_ended(self, now: float) -> list[Command]:
        if self.mode is Mode.CONVERSATION:
            self._enter(Mode.COOLDOWN, now)
            self.require_absence = self.person_present
        return []

    # --- time -----------------------------------------------------------------

    def tick(self, now: float) -> list[Command]:
        t = self.timing
        if self.mode is Mode.SIGNAGE:
            if (
                self.person_present
                and not self.require_absence
                and self.present_since is not None
                and now - self.present_since >= t.dwell_seconds
            ):
                self._enter(Mode.CONVERSATION, now)
                return [Command.START_CONVERSATION]
            return []

        if self.mode is Mode.CONVERSATION:
            if not self.session_active and now - self.mode_since >= t.session_start_timeout_seconds:
                self._enter(Mode.COOLDOWN, now)
                self.require_absence = self.person_present
                return [Command.END_CONVERSATION]
            if (
                self.session_active
                and not self.end_requested
                and not self.person_present
                and self.absent_since is not None
                and now - self.absent_since >= t.absent_seconds
            ):
                self.end_requested = True
                return [Command.END_CONVERSATION]
            return []

        if self.mode is Mode.COOLDOWN and now - self.mode_since >= t.cooldown_seconds:
            self._enter(Mode.SIGNAGE, now)
            # Restart the dwell timer so a lingering visitor is not greeted instantly.
            if self.person_present:
                self.present_since = now
        return []
