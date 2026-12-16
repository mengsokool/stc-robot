"""Robot interaction state machine.

Pure logic with no I/O, so it can be unit-tested with fake clocks.

    SIGNAGE --(one visitor engaged for dwell_seconds | manual start)--> CONVERSATION
    CONVERSATION --(UI reports session ended)--> COOLDOWN
    CONVERSATION --(nobody in the talk zone for absent_seconds)--> emits end_conversation
    CONVERSATION --(longer than max_session_seconds)--> emits end_conversation
    CONVERSATION --(UI never confirms start)--> COOLDOWN
    COOLDOWN --(cooldown elapsed)--> SIGNAGE

Two different camera signals (see engagement.py):
  - engaged: one tracked person close, in front, facing the robot and standing still.
    Only this starts a conversation on its own. Each person (track) is greeted once;
    after a conversation the same person isn't greeted again until they leave and come back.
  - present: someone is close enough to keep a conversation going. A busy background
    never keeps a conversation alive by itself.

Token budget: at most max_greetings_per_hour conversations start on their own (taps on
the screen always work), and no conversation runs longer than max_session_seconds.

`paused` (pause mode, staff menu open, mode not chosen yet): SIGNAGE never greets and
taps don't start a conversation; posters keep playing.
"""

from __future__ import annotations

from collections import deque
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
    max_session_seconds: float = 300.0
    max_greetings_per_hour: int = 30
    end_ack_seconds: float = 15.0  # the screen must confirm an ended conversation within this


@dataclass
class RobotState:
    timing: Timing = field(default_factory=Timing)
    mode: Mode = Mode.SIGNAGE
    person_present: bool = False          # someone in the talk zone
    present_since: float | None = None
    absent_since: float | None = None
    engaged: bool = False                 # one visitor clearly interested
    engaged_track: int | None = None
    engaged_since: float | None = None
    crowd: bool = False
    mode_since: float = 0.0
    session_active: bool = False
    end_requested: bool = False
    end_requested_at: float = 0.0
    # After a conversation, the same visitor must step away before we greet again.
    require_absence: bool = False
    last_talked_track: int | None = None
    paused: bool = False
    greetings: deque = field(default_factory=deque)  # times of automatic greetings

    def snapshot(self, now: float) -> dict:
        return {
            "mode": self.mode.value,
            # The screen's "I see you" countdown: only for someone who is actually engaged.
            "personPresent": self.engaged and not self._greet_blocked(),
            "visitorNearby": self.person_present,
            "crowd": self.crowd,
            "sessionActive": self.session_active,
            "paused": self.paused,
            "modeSeconds": round(max(0.0, now - self.mode_since), 1),
        }

    def _enter(self, mode: Mode, now: float) -> None:
        self.mode = mode
        self.mode_since = now
        if mode is not Mode.CONVERSATION:
            self.session_active = False
            self.end_requested = False

    def _greet_blocked(self) -> bool:
        if self.engaged_track is not None:
            return self.engaged_track == self.last_talked_track
        return self.require_absence

    def _budget_left(self, now: float) -> bool:
        while self.greetings and now - self.greetings[0] > 3600:
            self.greetings.popleft()
        return len(self.greetings) < self.timing.max_greetings_per_hour

    # --- inputs ---------------------------------------------------------------

    def on_presence(self, present: bool, now: float, engaged: bool | None = None,
                    track_id: int | None = None, crowd: bool = False) -> list[Command]:
        """`present`: someone in the talk zone. `engaged`/`track_id` from the engagement
        tracker; when omitted, presence counts as engagement (tests, debug endpoint)."""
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

        engaged = present if engaged is None else engaged
        if engaged and (not self.engaged or track_id != self.engaged_track):
            self.engaged_since = now  # a new person (or newly engaged): dwell starts now
        if not engaged:
            self.engaged_since = None
        self.engaged, self.engaged_track, self.crowd = engaged, track_id, crowd
        return self.tick(now)

    def on_manual_start(self, now: float) -> list[Command]:
        if self.mode is Mode.CONVERSATION or self.paused:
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
            self.last_talked_track = self.engaged_track
        return []

    def on_screen_gone(self, now: float) -> list[Command]:
        """The screen disconnected (page reloaded, browser restarted): whatever conversation it
        held is over, and the page that comes back starts with none."""
        if self.mode is Mode.CONVERSATION:
            return self.on_session_ended(now)
        return []

    # --- time -----------------------------------------------------------------

    def tick(self, now: float) -> list[Command]:
        t = self.timing
        if self.mode is Mode.SIGNAGE:
            if (
                not self.paused
                and self.engaged
                and not self._greet_blocked()
                and self.engaged_since is not None
                and now - self.engaged_since >= t.dwell_seconds
                and self._budget_left(now)
            ):
                self.greetings.append(now)
                self._enter(Mode.CONVERSATION, now)
                return [Command.START_CONVERSATION]
            return []

        if self.mode is Mode.CONVERSATION:
            if not self.session_active and now - self.mode_since >= t.session_start_timeout_seconds:
                self._enter(Mode.COOLDOWN, now)
                self.require_absence = self.person_present
                self.last_talked_track = self.engaged_track
                return [Command.END_CONVERSATION]
            # Asked the screen to end, but it never said it did (the page was reloaded or
            # crashed mid-conversation): don't wait forever, or a tap can never start a new one.
            if self.end_requested and now - self.end_requested_at >= t.end_ack_seconds:
                self._enter(Mode.COOLDOWN, now)
                return []
            if self.session_active and not self.end_requested:
                gone = (
                    not self.person_present
                    and self.absent_since is not None
                    # Count from the start of the conversation at the earliest: someone who
                    # taps the screen may have been out of the camera's sight for long.
                    and now - max(self.absent_since, self.mode_since) >= t.absent_seconds
                )
                too_long = now - self.mode_since >= t.max_session_seconds
                if gone or too_long:
                    self.end_requested = True
                    self.end_requested_at = now
                    return [Command.END_CONVERSATION]
            return []

        if self.mode is Mode.COOLDOWN and now - self.mode_since >= t.cooldown_seconds:
            self._enter(Mode.SIGNAGE, now)
            # Restart the dwell timer so a lingering visitor is not greeted instantly.
            if self.engaged:
                self.engaged_since = now
        return []
