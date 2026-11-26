import { useCallback, useEffect, useRef, useState } from "react";
import { type AgentSettings, type DaemonCommand, loadAgentSettings, useDaemon } from "./daemon";
import { useStcLive } from "./hooks/use-stc-live";
import { type FaceMode, RobotFace } from "./RobotFace";
import { Dock, IdleHero, StatusPill } from "./screens";
import { Slideshow } from "./Slideshow";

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

  const robotMode = daemon.state?.mode;
  const noticed = !inConversation && robotMode === "signage" && !!daemon.state?.personPresent;
  const cooldown = !inConversation && robotMode === "cooldown";
  const dwellSeconds = settings?.dwellSeconds ?? 1.5;
  const hasPosters = daemon.playlist.length > 0;
  const speakLevel = live.audioVolumes.output;

  return (
    <main
      className="app"
      data-phase={inConversation ? "talk" : noticed ? "noticed" : "signage"}
      onClick={onScreenTap}
    >
      {hasPosters ? (
        <Slideshow items={daemon.playlist} />
      ) : (
        !inConversation && <IdleHero noticed={noticed} dwellSeconds={dwellSeconds} />
      )}

      {hasPosters && !inConversation && (
        <Dock noticed={noticed} cooldown={cooldown} dwellSeconds={dwellSeconds} />
      )}

      {inConversation && (
        <section
          className="talk"
          style={{ "--level": Math.min(1, speakLevel * 2) } as React.CSSProperties}
          onClick={(e) => {
            e.stopPropagation();
            // Tap anywhere to cut a long answer short.
            if (shownOrbState === "speaking") live.interrupt();
          }}
        >
          <div className="stage-bg" aria-hidden />
          <div className="talk__glow" aria-hidden />

          <header className="talk__badge">
            <span className="talk__live" aria-hidden />
            {settings?.agentName ?? "เจ้าหน้าที่ประชาสัมพันธ์"}
          </header>

          {live.toolNotification && (
            <div className="talk__tool" key={live.toolNotification.title}>
              <span className="talk__tool-spark" aria-hidden />
              <div>
                <strong>{live.toolNotification.title}</strong>
                <span>{live.toolNotification.message}</span>
              </div>
            </div>
          )}

          <RobotFace mode={faceMode} speakLevel={speakLevel} listenLevel={live.audioVolumes.input} />
          <StatusPill mode={faceMode} inputLevel={live.audioVolumes.input} />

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
      )}

      {live.lastError && !inConversation && <div className="toast">{live.lastError}</div>}

      <StatusDot
        daemonConnected={daemon.connected}
        // Unknown until settings load: don't flash a "no token" warning on startup.
        hasToken={settings?.hasKioskToken ?? true}
        presenceError={daemon.state?.presenceError ?? null}
      />
    </main>
  );
}

/** Small corner indicator for whoever services the robot. */
function StatusDot(props: {
  daemonConnected: boolean;
  hasToken: boolean;
  presenceError: string | null;
}) {
  const problem = !props.daemonConnected
    ? "ไม่ได้เชื่อมต่อ daemon"
    : !props.hasToken
      ? "ยังไม่ได้ตั้ง kiosk token"
      : props.presenceError
        ? `กล้อง: ${props.presenceError}`
        : null;
  // Only shown when something needs a technician; the dock already shows "seen you".
  if (!problem) return null;
  return (
    <div className="status status--bad" title={problem}>
      <span>{problem}</span>
    </div>
  );
}
