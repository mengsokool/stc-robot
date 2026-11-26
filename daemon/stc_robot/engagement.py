"""Decides whether someone is actually interested in the robot, from the faces the camera
sees. Pure logic (no camera, no clock of its own) so crowd scenarios can be tested.

"Somebody's face is in the picture" is not interest: in a busy hall there is always a
face. A visitor counts as *engaged* only when ONE person
  - is close        (face at least `engage_width` of the frame width, about 1.5 m),
  - is in front     (face centre inside the middle `center_zone` of the frame),
  - looks at it     (nose roughly between the eyes: facing the camera, not walking by sideways),
  - stands still    (the face barely moves between frames),
and that same person (tracked frame to frame) keeps all of this up for the dwell time.

Too many faces at once (`crowd_faces`) means a crowd: the robot doesn't greet on its own
then; tapping the screen still starts a conversation.

During a conversation the bar is lower (`talk_width`, any direction): the visitor may look
at the posters or turn to a friend. The conversation ends when nobody is in that zone,
not when the whole picture is empty.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Face:
    """One YuNet detection, in pixels."""

    x: float
    y: float
    w: float
    h: float
    score: float = 1.0
    # Landmarks: right eye, left eye, nose tip (YuNet order). None = unknown (count as frontal).
    eye_r: tuple[float, float] | None = None
    eye_l: tuple[float, float] | None = None
    nose: tuple[float, float] | None = None

    @property
    def cx(self) -> float:
        return self.x + self.w / 2

    @property
    def cy(self) -> float:
        return self.y + self.h / 2

    def yaw(self) -> float:
        """Rough head turn: 0 = facing the camera, ~0.5+ = clearly sideways."""
        if not (self.eye_r and self.eye_l and self.nose):
            return 0.0
        mid = (self.eye_r[0] + self.eye_l[0]) / 2
        eye_dist = abs(self.eye_l[0] - self.eye_r[0])
        if eye_dist < 1:
            return 1.0
        return abs(self.nose[0] - mid) / eye_dist

    @classmethod
    def from_yunet(cls, row) -> "Face":
        r = [float(v) for v in row]
        return cls(r[0], r[1], r[2], r[3], score=r[14], eye_r=(r[4], r[5]), eye_l=(r[6], r[7]), nose=(r[8], r[9]))


@dataclass
class EngagementSettings:
    engage_width: float = 0.12      # face width / frame width to count as "close" (~1.5 m)
    talk_width: float = 0.08        # during a conversation: still "here" down to this size
    center_zone: float = 0.6        # middle fraction of the frame width that counts as "in front"
    max_yaw: float = 0.35           # head turn allowed while being greeted
    max_speed: float = 0.8          # face widths per second; faster = walking past
    crowd_faces: int = 6            # this many faces at once = crowd: no greeting on its own
    track_gap: float = 0.8          # seconds a tracked face may vanish (blink, occlusion)


@dataclass
class Verdict:
    engaged: bool                   # someone is interested right now (feeds the dwell timer)
    present: bool                   # someone is close enough to keep a conversation going
    crowd: bool
    faces: int
    track_id: int | None            # changes when a different person becomes the candidate
    largest_ratio: float


@dataclass
class _Track:
    id: int
    face: Face
    seen_at: float
    speed: float = 0.0              # smoothed, face widths per second


@dataclass
class EngagementTracker:
    settings: EngagementSettings = field(default_factory=EngagementSettings)
    _track: _Track | None = None
    _next_id: int = 1

    def _match(self, faces: list[Face], now: float) -> Face | None:
        """The face that continues the current track (close to where it was, similar size)."""
        t = self._track
        if t is None or now - t.seen_at > self.settings.track_gap:
            return None
        best, best_d = None, math.inf
        for f in faces:
            d = math.hypot(f.cx - t.face.cx, f.cy - t.face.cy) / max(t.face.w, 1)
            size = f.w / max(t.face.w, 1)
            if d < 1.0 and 0.6 < size < 1.6 and d < best_d:
                best, best_d = f, d
        return best

    def update(self, faces: list[Face], frame_width: float, now: float, in_conversation: bool) -> Verdict:
        s = self.settings
        fw = max(frame_width, 1.0)
        largest = max((f.w for f in faces), default=0.0) / fw
        crowd = len(faces) >= s.crowd_faces
        lo, hi = fw * (1 - s.center_zone) / 2, fw * (1 + s.center_zone) / 2

        def in_front(f: Face) -> bool:
            return lo <= f.cx <= hi

        present = any(f.w / fw >= s.talk_width and in_front(f) for f in faces)

        # Follow the same person: continue the track if they're still there, otherwise
        # start a new one on the biggest close face in front.
        cont = self._match(faces, now)
        candidates = [f for f in faces if f.w / fw >= s.engage_width and in_front(f)]
        # The tracked person stepped aside or back while someone else came up front:
        # hand over to the newcomer.
        if cont is not None and cont not in candidates and any(c is not cont for c in candidates):
            cont = None
            self._track = None
        if cont is not None and self._track is not None:
            t = self._track
            dt = max(now - t.seen_at, 1e-3)
            moved = math.hypot(cont.cx - t.face.cx, cont.cy - t.face.cy) / max(t.face.w, 1)
            t.speed = 0.5 * t.speed + 0.5 * (moved / dt)
            t.face, t.seen_at = cont, now
        else:
            if candidates:
                if self._track is None or now - self._track.seen_at > s.track_gap:
                    self._track = _Track(self._next_id, max(candidates, key=lambda f: f.w), now)
                    self._next_id += 1
            elif self._track is not None and now - self._track.seen_at > s.track_gap:
                self._track = None

        t = self._track
        engaged = False
        if t is not None and t.seen_at == now:
            f = t.face
            engaged = (
                f.w / fw >= s.engage_width
                and in_front(f)
                and f.yaw() <= s.max_yaw
                and t.speed <= s.max_speed
                and not crowd
            )
        return Verdict(
            engaged=engaged,
            present=present or engaged,
            crowd=crowd,
            faces=len(faces),
            track_id=t.id if t else None,
            largest_ratio=round(largest, 3),
        )
