import { useCallback, useEffect, useRef, useState } from "react";
import { type AgentSettings, type DaemonCommand, loadAgentSettings, useDaemon } from "./daemon";
import { useStcLive } from "./hooks/use-stc-live";
import { type FaceMode, RobotFace } from "./RobotFace";
import { Slideshow } from "./Slideshow";

// The mic is closed while the agent speaks (barge_in = "off"), so tell visitors when to talk
// and give them a way to stop a long answer.
const STATUS_TEXT = {
  connecting: "กำลังเตรียมพร้อม…",
  idle: "พูดได้เลย",
  thinking: "กำลังคิด…",
  speaking: "แตะจอเพื่อหยุดพูด",
} as const;

export function App() {
  const [settings, setSettings] = useState<AgentSettings | null>(null);

  // Settings can change from STC Link's dashboard (via the daemon's manifest sync), so
  // re-read them every minute; the next conversation picks up the new values.
  useEffect(() => {
    const load = () => loadAgentSettings().then(setSettings).catch(() => {});
    load();
    const timer = setInterval(load, 60_000);
    return () => clearInterval(timer);
  }, []);

  const live = useStcLive({
    agentType: "pr",
    visitorType: settings?.visitorType,
    voiceName: settings?.voiceName,
    model: settings?.model,
    disabledTools: settings?.disabledTools,
    bargeIn: settings?.bargeIn,
    bargeInMinRms: settings?.bargeInMinRms,
    autoPresence: false, // the daemon's camera decides when to start
  });

  const liveRef = useRef(live);
  liveRef.current = live;

  const onCommand = useCallback((command: DaemonCommand) => {
    const l = liveRef.current;
    if (command === "start_conversation") {
      if (!l.isConnected && !l.isConnecting) {
        l.clearError();
        l.connect({ proactiveGreeting: true });
      }
    } else if (command === "end_conversation") {
      l.disconnect();
    }
  }, []);

  const daemon = useDaemon(onCommand);

  // Report live session lifecycle back to the daemon's state machine.
  const wasActive = useRef(false);
  useEffect(() => {
    const active = live.isConnected || live.isConnecting;
    if (live.isConnected) daemon.send({ type: "session_started" });
    if (wasActive.current && !active) daemon.send({ type: "session_ended" });
    wasActive.current = active;
  }, [live.isConnected, live.isConnecting, daemon.send]);

  // Errors are for whoever is standing there now; clear them after a while.
  useEffect(() => {
    if (!live.lastError) return;
    const timer = setTimeout(() => liveRef.current.clearError(), 10_000);
    return () => clearTimeout(timer);
  }, [live.lastError]);

  // Playback flickers to "idle" between the first audio chunks of a reply; only show
  // "your turn" once the agent has been quiet for a moment, so the cue doesn't blink.
  const [shownOrbState, setShownOrbState] = useState(live.orbState);
  useEffect(() => {
    if (live.orbState !== "idle") {
      setShownOrbState(live.orbState);
      return;
    }
    const timer = setTimeout(() => setShownOrbState("idle"), 600);
    return () => clearTimeout(timer);
  }, [live.orbState]);

  const inConversation = live.isConnected || live.isConnecting;
  const status = live.isConnecting ? STATUS_TEXT.connecting : STATUS_TEXT[shownOrbState];
  const faceMode: FaceMode = live.isConnecting
    ? "preparing"
    : shownOrbState === "speaking"
      ? "speaking"
      : shownOrbState === "thinking"
        ? "thinking"
        : "listening";

  const onScreenTap = () => {
    if (!inConversation) daemon.send({ type: "manual_start" });
  };

  return (
    <main className={`app ${inConversation ? "app--talking" : ""}`} onClick={onScreenTap}>
      <Slideshow items={daemon.playlist} />

      {inConversation ? (
        <section
          className="talk"
          onClick={(e) => {
            e.stopPropagation();
            // Tap anywhere to cut a long answer short.
            if (shownOrbState === "speaking") live.interrupt();
          }}
        >
          <RobotFace
            mode={faceMode}
            speakLevel={live.audioVolumes.output}
            listenLevel={live.audioVolumes.input}
          />
          <p className="talk__status" data-state={faceMode}>{status}</p>
          {live.toolNotification && (
            <p className="talk__tool">
              <strong>{live.toolNotification.title}</strong> {live.toolNotification.message}
            </p>
          )}
          <button
            className="talk__end"
            onClick={(e) => {
              e.stopPropagation();
              live.disconnect();
            }}
          >
            จบการสนทนา
          </button>
        </section>
      ) : (
        <div className="hint">แตะหน้าจอ หรือยืนหน้ากล้อง เพื่อคุยกับเรา</div>
      )}

      {live.lastError && !inConversation && <div className="toast">{live.lastError}</div>}

      <StatusDot
        daemonConnected={daemon.connected}
        hasToken={settings?.hasKioskToken ?? false}
        presenceError={daemon.state?.presenceError ?? null}
        personPresent={daemon.state?.personPresent ?? false}
      />
    </main>
  );
}

/** Small corner indicator for whoever services the robot. */
function StatusDot(props: {
  daemonConnected: boolean;
  hasToken: boolean;
  presenceError: string | null;
  personPresent: boolean;
}) {
  const problem = !props.daemonConnected
    ? "ไม่ได้เชื่อมต่อ daemon"
    : !props.hasToken
      ? "ยังไม่ได้ตั้ง kiosk token"
      : props.presenceError
        ? `กล้อง: ${props.presenceError}`
        : null;
  return (
    <div className={`status ${problem ? "status--bad" : props.personPresent ? "status--seen" : ""}`}
      title={problem ?? (props.personPresent ? "เห็นผู้มาเยือน" : "พร้อม")}>
      {problem && <span>{problem}</span>}
    </div>
  );
}
