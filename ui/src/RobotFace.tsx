import { useEffect, useId, useRef } from "react";

/** What the robot is doing; each has its own expression. */
export type FaceMode = "idle" | "curious" | "preparing" | "listening" | "thinking" | "speaking";

interface Props {
  mode: FaceMode;
  /** Just the eyes, cropped tight (for the small face on the poster screen). */
  eyesOnly?: boolean;
  className?: string;
  /** Agent voice level 0..1 (drives the mouth while speaking). */
  speakLevel: number;
  /** Visitor voice level 0..1 (eyes brighten while listening). */
  listenLevel: number;
}

// Face geometry in viewBox units (800 x 480).
const EYE_L = { x: 290, y: 205 };
const EYE_R = { x: 510, y: 205 };
const EYE_W = 118;
const EYE_H = 190;
const MOUTH = { x: 400, y: 352, halfWidth: 62 };

/** Target expression per mode. Values are blended toward every frame. */
interface Pose {
  eyeOpen: number; // 1 = fully open, ~0.1 = closed
  eyeScale: number;
  gazeX: number;
  gazeY: number;
  glow: number; // 0..1 brightness of the glow and the dots inside the eyes
  smile: number; // -1 frown .. 1 big smile
  mouthWidth: number; // multiplier of halfWidth
  mouthX: number;
  mouthOpen: number; // 0 closed .. 1 wide open
}

function targetPose(mode: FaceMode, t: number, speak: number, listen: number): Pose {
  switch (mode) {
    case "idle": {
      // Nobody around: relaxed, softly glowing, drifting gaze, small content smile.
      const drift = Math.sin(t * 0.35);
      return {
        eyeOpen: 0.88, eyeScale: 0.98, gazeX: 22 * drift, gazeY: 4 * Math.sin(t * 0.5),
        glow: 0.55 + 0.15 * Math.sin(t * 1.3), smile: 0.5, mouthWidth: 0.7, mouthX: 6 * drift, mouthOpen: 0,
      };
    }
    case "curious":
      // Someone stopped in front: eyes go big and bright, a little "oh!" smile.
      return {
        eyeOpen: 1.08, eyeScale: 1.12, gazeX: 0, gazeY: -4,
        glow: 1, smile: 0.7, mouthWidth: 0.55, mouthX: 0, mouthOpen: 0.22,
      };
    case "preparing": {
      // Waking up: sleepy half-closed eyes that slowly brighten and dim.
      const pulse = 0.5 + 0.5 * Math.sin(t * 2.4);
      return {
        eyeOpen: 0.32 + 0.08 * pulse, eyeScale: 0.94, gazeX: 0, gazeY: 6,
        glow: 0.35 + 0.35 * pulse, smile: 0, mouthWidth: 0.45, mouthX: 0, mouthOpen: 0,
      };
    }
    case "thinking": {
      // Looking up and to the side, glancing back and forth, mouth pulled to one side.
      // Glances up-right, then up-left, every ~1.7s.
      const side = Math.sin(t * 1.85) > 0 ? 1 : -1;
      return {
        eyeOpen: 0.62, eyeScale: 0.95, gazeX: 46 * side, gazeY: -36,
        glow: 0.7 + 0.2 * Math.sin(t * 6), smile: -0.2, mouthWidth: 0.42, mouthX: 34 * side, mouthOpen: 0,
      };
    }
    case "speaking":
      return {
        eyeOpen: 0.92, eyeScale: 1, gazeX: 0, gazeY: 0,
        glow: 0.85 + 0.15 * speak, smile: 0.45, mouthWidth: 0.9, mouthX: 0,
        mouthOpen: Math.min(1, speak * 2.4),
      };
    case "listening":
    default:
      // Attentive: wide open, slightly larger eyes, gentle smile; brightens when the visitor talks.
      return {
        eyeOpen: 1, eyeScale: 1.06, gazeX: 0, gazeY: 0,
        glow: Math.min(1, 0.8 + listen * 0.8), smile: 0.75, mouthWidth: 0.8, mouthX: 0, mouthOpen: 0,
      };
  }
}

function lerp(a: number, b: number, k: number) {
  return a + (b - a) * k;
}

/**
 * Glowing capsule-eyed robot face. Animated with requestAnimationFrame writing SVG
 * attributes directly (no React re-render per frame), so it stays smooth on a Pi.
 */
export function RobotFace({ mode, speakLevel, listenLevel, eyesOnly = false, className }: Props) {
  const id = useId().replace(/:/g, "");
  const input = useRef({ mode, speakLevel, listenLevel });
  useEffect(() => {
    input.current = { mode, speakLevel, listenLevel };
  });

  const eyeL = useRef<SVGGElement>(null);
  const eyeR = useRef<SVGGElement>(null);
  const glowRefs = useRef<SVGGElement>(null);
  const mouth = useRef<SVGPathElement>(null);

  useEffect(() => {
    const pose: Pose = { ...targetPose("preparing", 0, 0, 0) };
    let speak = 0;
    let listen = 0;
    let nextBlink = performance.now() + 2500;
    let blinkStart = -1;
    let microX = 0;
    let microY = 0;
    let nextSaccade = performance.now() + 1500;
    let frame = 0;
    let last = performance.now();

    const tick = (now: number) => {
      const dt = Math.min(0.05, (now - last) / 1000);
      last = now;
      const t = now / 1000;
      const cur = input.current;

      // Smooth audio levels: fast attack, slower release (reads as syllables, not jitter).
      speak = cur.speakLevel > speak ? lerp(speak, cur.speakLevel, 0.6) : lerp(speak, cur.speakLevel, 0.18);
      listen = lerp(listen, cur.listenLevel, 0.2);

      const target = targetPose(cur.mode, t, speak, listen);
      const k = 1 - Math.pow(0.0015, dt); // ~frame-rate independent easing
      for (const key of Object.keys(pose) as (keyof Pose)[]) {
        // The mouth follows the voice quickly; everything else eases.
        pose[key] = lerp(pose[key], target[key], key === "mouthOpen" ? Math.min(1, k * 3) : k);
      }

      // Small idle eye movements so the face feels alive (not while thinking: it has its own).
      if (now > nextSaccade) {
        const still = cur.mode === "thinking" || cur.mode === "preparing";
        // Idle looks around more widely, like someone waiting.
        const range = cur.mode === "idle" ? 3 : 1;
        microX = still ? 0 : (Math.random() - 0.5) * 14 * range;
        microY = still ? 0 : (Math.random() - 0.5) * 8 * range;
        nextSaccade = now + 1200 + Math.random() * 2600;
      }

      // Blink every few seconds (~140ms), occasionally twice.
      if (blinkStart < 0 && now > nextBlink && cur.mode !== "preparing") blinkStart = now;
      let blink = 1;
      if (blinkStart >= 0) {
        const p = (now - blinkStart) / 140;
        if (p >= 1) {
          blinkStart = -1;
          nextBlink = now + (Math.random() < 0.15 ? 180 : 2600 + Math.random() * 3200);
        } else {
          blink = 1 - 0.9 * Math.sin(p * Math.PI);
        }
      }

      const gx = pose.gazeX + microX;
      const gy = pose.gazeY + microY;
      // Change the capsule's height (not a scale) so a half-closed eye keeps round ends
      // and an even outline.
      const h = Math.max(EYE_W * 0.16, EYE_H * pose.eyeOpen * blink);
      const rx = Math.min(EYE_W, h) / 2;
      for (const [el, c] of [[eyeL.current, EYE_L], [eyeR.current, EYE_R]] as const) {
        if (!el) continue;
        el.setAttribute(
          "transform",
          `translate(${(c.x + gx).toFixed(1)} ${(c.y + gy).toFixed(1)}) scale(${pose.eyeScale.toFixed(3)})`,
        );
        for (const r of el.querySelectorAll("rect")) {
          r.setAttribute("y", (-h / 2).toFixed(1));
          r.setAttribute("height", h.toFixed(1));
          r.setAttribute("rx", rx.toFixed(1));
        }
      }
      if (glowRefs.current) glowRefs.current.style.opacity = pose.glow.toFixed(3);

      // Mouth: two quadratic curves sharing end points. Closed = one smiling line;
      // open = the lower lip drops to make a rounded mouth shape.
      const hw = MOUTH.halfWidth * pose.mouthWidth * (1 - pose.mouthOpen * 0.25);
      const x0 = MOUTH.x + pose.mouthX - hw;
      const x1 = MOUTH.x + pose.mouthX + hw;
      const y = MOUTH.y + gy * 0.25;
      const curve = pose.smile * 26;
      const upper = y + curve - pose.mouthOpen * 10;
      const lower = y + curve + pose.mouthOpen * 64;
      const cx = MOUTH.x + pose.mouthX;
      mouth.current?.setAttribute(
        "d",
        `M ${x0.toFixed(1)} ${y.toFixed(1)} Q ${cx.toFixed(1)} ${upper.toFixed(1)} ${x1.toFixed(1)} ${y.toFixed(1)} ` +
          `Q ${cx.toFixed(1)} ${lower.toFixed(1)} ${x0.toFixed(1)} ${y.toFixed(1)} Z`,
      );
      mouth.current?.style.setProperty("fill-opacity", Math.min(0.85, pose.mouthOpen * 2).toFixed(3));

      frame = requestAnimationFrame(tick);
    };
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, []);

  // An eye drawn centred on (0,0) so scale() squashes it around its own middle.
  const eye = (ref: React.RefObject<SVGGElement | null>) => (
    <g ref={ref}>
      <rect x={-EYE_W / 2} y={-EYE_H / 2} width={EYE_W} height={EYE_H} rx={EYE_W / 2}
        fill={`url(#${id}-inner)`} />
      <rect x={-EYE_W / 2} y={-EYE_H / 2} width={EYE_W} height={EYE_H} rx={EYE_W / 2}
        fill={`url(#${id}-dots)`} mask={`url(#${id}-dotmask)`} />
      <rect x={-EYE_W / 2} y={-EYE_H / 2} width={EYE_W} height={EYE_H} rx={EYE_W / 2}
        fill="none" stroke="#ffb36b" strokeWidth={7} />
    </g>
  );

  return (
    <svg
      className={className ?? "face"}
      viewBox={eyesOnly ? "150 70 500 270" : "0 0 800 480"}
      role="img"
      aria-label={`robot ${mode}`}
    >
      <defs>
        {/* Warm core inside each eye */}
        <radialGradient id={`${id}-inner`} cx="50%" cy="55%" r="60%">
          <stop offset="0%" stopColor="#ff8a2a" stopOpacity="0.55" />
          <stop offset="60%" stopColor="#c2410c" stopOpacity="0.18" />
          <stop offset="100%" stopColor="#000" stopOpacity="0" />
        </radialGradient>
        {/* Halftone dots, brightest in the middle */}
        <pattern id={`${id}-dots`} width="9" height="9" patternUnits="userSpaceOnUse">
          <circle cx="4.5" cy="4.5" r="1.6" fill="#ffc48a" />
        </pattern>
        <radialGradient id={`${id}-dotfade`} cx="50%" cy="55%" r="55%">
          <stop offset="0%" stopColor="#fff" stopOpacity="0.9" />
          <stop offset="100%" stopColor="#fff" stopOpacity="0" />
        </radialGradient>
        <mask id={`${id}-dotmask`} maskContentUnits="objectBoundingBox">
          <rect width="1" height="1" fill={`url(#${id}-dotfade)`} />
        </mask>
        <filter id={`${id}-glow`} x="-50%" y="-50%" width="200%" height="200%">
          <feGaussianBlur stdDeviation="14" />
        </filter>
      </defs>

      {/* Glow layer: a blurred copy behind the crisp face, faded by `glow` */}
      <g ref={glowRefs} filter={`url(#${id}-glow)`} className="face__glow">
        <use href={`#${id}-features`} />
      </g>
      <g id={`${id}-features`}>
        {eye(eyeL)}
        {eye(eyeR)}
        <path ref={mouth} fill="#ff8a2a" stroke="#ffb36b" strokeWidth={7}
          strokeLinecap="round" strokeLinejoin="round" visibility={eyesOnly ? "hidden" : undefined} />
      </g>
    </svg>
  );
}
