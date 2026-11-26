import { useEffect, useState } from "react";
import { type FaceMode, RobotFace } from "./RobotFace";
import { StatusPill } from "./screens";

const MODES: { mode: FaceMode; label: string }[] = [
  { mode: "idle", label: "ว่าง" },
  { mode: "curious", label: "เห็นคน" },
  { mode: "preparing", label: "เตรียมตัว" },
  { mode: "listening", label: "ฟัง" },
  { mode: "thinking", label: "คิด" },
  { mode: "speaking", label: "พูด" },
];

/**
 * Open the UI with ?face to preview the expressions (on the Pi too, to check
 * smoothness). Fake voice levels stand in for real audio.
 */
export function FaceDemo() {
  const [mode, setMode] = useState<FaceMode>("listening");
  const [auto, setAuto] = useState(true);
  const [level, setLevel] = useState(0);

  // Cycle through the expressions.
  useEffect(() => {
    if (!auto) return;
    const timer = setInterval(() => {
      setMode((m) => MODES[(MODES.findIndex((x) => x.mode === m) + 1) % MODES.length].mode);
    }, 4000);
    return () => clearInterval(timer);
  }, [auto]);

  // Speech-like level: syllables (~5/s) with pauses between phrases.
  useEffect(() => {
    let frame = 0;
    const tick = (now: number) => {
      const t = now / 1000;
      const phrase = Math.sin(t * 0.9) > -0.3 ? 1 : 0;
      const syllable = Math.max(0, Math.sin(t * 31) * 0.5 + Math.sin(t * 13) * 0.5);
      setLevel(phrase * syllable * 0.45);
      frame = requestAnimationFrame(tick);
    };
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, []);

  return (
    <main className="talk" style={{ "--level": mode === "speaking" ? Math.min(1, level * 2) : 0 } as React.CSSProperties}>
      <div className="stage-bg" aria-hidden />
      <div className="talk__glow" aria-hidden />
      <RobotFace
        mode={mode}
        speakLevel={mode === "speaking" ? level : 0}
        listenLevel={mode === "listening" ? level * 0.6 : 0}
      />
      {mode !== "idle" && mode !== "curious" && (
        <StatusPill mode={mode} inputLevel={mode === "listening" ? level * 0.6 : 0} />
      )}
      <div className="demo-bar">
        {MODES.map((m) => (
          <button key={m.mode} data-active={m.mode === mode}
            onClick={() => { setAuto(false); setMode(m.mode); }}>
            {m.label}
          </button>
        ))}
        <button data-active={auto} onClick={() => setAuto((a) => !a)}>วนอัตโนมัติ</button>
      </div>
    </main>
  );
}
