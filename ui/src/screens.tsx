import { type FaceMode, RobotFace } from "./RobotFace";

/**
 * Bottom dock on the poster screen: tiny robot eyes plus an invitation.
 * When the camera sees someone it wakes up ("เห็นคุณแล้ว!") and a ring counts
 * down to the greeting, so visitors know the robot noticed them.
 */
export function Dock({
  noticed,
  cooldown,
  dwellSeconds,
}: {
  noticed: boolean;
  cooldown: boolean;
  dwellSeconds: number;
}) {
  const title = noticed ? "เห็นคุณแล้ว!" : cooldown ? "ขอบคุณที่แวะมานะ" : "สวัสดี! มีอะไรให้ช่วยไหม";
  const subtitle = noticed
    ? "รอแป๊บนึงนะ กำลังจะทักทาย…"
    : "แตะหน้าจอ หรือยืนหน้ากล้อง เพื่อคุยกับเรา";

  return (
    <div className="dock" data-noticed={noticed}>
      <div className="dock__eyes">
        <RobotFace
          className="dock__face"
          eyesOnly
          mode={noticed ? "curious" : "idle"}
          speakLevel={0}
          listenLevel={0}
        />
        {noticed && (
          <svg className="dock__ring" viewBox="0 0 100 100" aria-hidden>
            <circle cx="50" cy="50" r="46" pathLength={100}
              style={{ animationDuration: `${dwellSeconds}s` }} />
          </svg>
        )}
      </div>
      <div className="dock__text">
        <strong>{title}</strong>
        <span>{subtitle}</span>
      </div>
    </div>
  );
}

/** No posters yet: the robot itself is the screen, idling and inviting a chat. */
export function IdleHero({
  noticed,
  dwellSeconds,
  paused = false,
}: {
  noticed: boolean;
  dwellSeconds: number;
  paused?: boolean;
}) {
  return (
    <div className="hero" data-noticed={noticed}>
      <div className="stage-bg" aria-hidden />
      <RobotFace className="face hero__face" mode={noticed ? "curious" : "idle"} speakLevel={0} listenLevel={0} />
      <div className="hero__caption">
        <strong>{paused ? "พักงานชั่วคราว" : noticed ? "เห็นคุณแล้ว!" : "สวัสดี มีอะไรให้ช่วยไหม"}</strong>
        <span>
          {paused
            ? "เดี๋ยวกลับมาให้บริการนะ"
            : noticed
              ? "รอแป๊บนึงนะ กำลังจะทักทาย…"
              : "แตะหน้าจอ หรือยืนหน้ากล้อง เพื่อคุยกับเรา"}
        </span>
        {noticed && (
          <span className="hero__countdown" style={{ animationDuration: `${dwellSeconds}s` }} aria-hidden />
        )}
      </div>
    </div>
  );
}

const PILL_TEXT: Record<FaceMode, string> = {
  idle: "",
  curious: "",
  preparing: "กำลังเตรียมพร้อม",
  listening: "พูดได้เลย",
  thinking: "กำลังคิด",
  speaking: "แตะจอเพื่อหยุดพูด",
};

/**
 * Conversation status capsule. Each state has its own motion so it reads at a glance:
 * listening = sound bars that follow the visitor's voice, thinking = bouncing dots,
 * speaking = waves, preparing = a sweeping shimmer.
 */
export function StatusPill({ mode, inputLevel }: { mode: FaceMode; inputLevel: number }) {
  const level = Math.min(1, inputLevel * 2.2);
  return (
    <div className="pill" data-state={mode}>
      <span className="pill__icon" aria-hidden>
        {mode === "listening" &&
          [0.55, 0.85, 1, 0.8, 0.5].map((weight, i) => (
            <i
              key={i}
              className="pill__bar"
              style={{ transform: `scaleY(${0.18 + level * weight * 0.82})` }}
            />
          ))}
        {mode === "thinking" && [0, 1, 2].map((i) => <i key={i} className="pill__dot" />)}
        {mode === "speaking" && [0, 1, 2].map((i) => <i key={i} className="pill__wave" />)}
        {mode === "preparing" && <i className="pill__spinner" />}
      </span>
      <span className="pill__text">{PILL_TEXT[mode]}</span>
    </div>
  );
}
