import { useCallback, useEffect, useRef, useState } from "react";
import { numbersToDigits } from "./lib/thai-numbers";
import { type AgentSettings, type DaemonCommand, loadAgentSettings, useDaemon } from "./daemon";
import { useStcLive } from "./hooks/use-stc-live";
import { type FaceMode, RobotFace } from "./RobotFace";
import { Dock, IdleHero, StatusPill } from "./screens";
import { Slideshow } from "./Slideshow";
import { GearButton, ModeChooser, PowerScreen, SetupWizard, Splash, StaffMenu } from "./staff/flows";

/**
 * Screen flow:
 *   daemon not up yet        -> Splash
 *   first time               -> SetupWizard (Wi-Fi, STC Link pairing, PIN, health check)
 *   every boot               -> ModeChooser (auto-picks the last mode after 10 s)
 *   shutting down/rebooting  -> PowerScreen
 *   otherwise                -> posters / conversation, plus the hidden staff gear
 */
export function App() {
  const [settings, setSettings] = useState<AgentSettings | null>(null);
  const [menuOpen, setMenuOpen] = useState(false);

  // Settings can change from STC Link's dashboard (via the daemon's manifest sync), so
  // re-read them every minute; the next conversation picks up the new values.
  useEffect(() => {
    const load = () => loadAgentSettings().then(setSettings).catch(() => {});
    load();
    const timer = setInterval(load, 60_000);
    return () => clearInterval(timer);
  }, []);

  const liveRef = useRef<ReturnType<typeof useStcLive> | null>(null);
  const onCommand = useCallback((command: DaemonCommand) => {
    const l = liveRef.current;
    if (!l) return;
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
  const daemonSendRef = useRef(daemon.send);
  daemonSendRef.current = daemon.send;
  const ui = daemon.ui;

  const live = useStcLive({
    agentType: "pr",
    visitorType: settings?.visitorType,
    voiceName: settings?.voiceName,
    model: settings?.model,
    disabledTools: settings?.disabledTools,
    bargeIn: settings?.bargeIn,
    bargeInMinRms: settings?.bargeInMinRms,
    volume: ui?.volume ?? 1,
    // Into the robot's conversation log (logs/ next to config.toml): what went wrong, and when.
    onLog: (entry) => daemonSendRef.current?.({ type: "log", ...entry }),
    autoPresence: false, // the daemon's camera decides when to start
  });
  liveRef.current = live;

  // Report live session lifecycle back to the daemon's state machine.
  const wasActive = useRef(false);
  useEffect(() => {
    const active = live.isConnected || live.isConnecting;
    if (live.isConnected) daemon.send({ type: "session_started" });
    if (wasActive.current && !active) daemon.send({ type: "session_ended" });
    wasActive.current = active;
  }, [live.isConnected, live.isConnecting, daemon.send]);

  // Shutting down: end any conversation before the power goes.
  const power = daemon.power;
  const poweringOff = !!power && power.state !== "on";
  useEffect(() => {
    if (poweringOff) liveRef.current?.disconnect();
  }, [poweringOff]);

  // Errors are for whoever is standing there now; clear them after a while.
  useEffect(() => {
    if (!live.lastError) return;
    const timer = setTimeout(() => liveRef.current?.clearError(), 10_000);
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

  // ---- screens before normal operation ----------------------------------------------
  if (poweringOff && power) return <PowerScreen power={power} daemonConnected={daemon.connected} />;
  if (!ui) return <Splash />;
  // Pairing restarts the daemon; keep the setup on screen through that short disconnect
  // (it would otherwise unmount and start over at the welcome screen).
  if (!ui.setupDone) return <SetupWizard ui={ui} />;
  if (!daemon.connected) return <Splash />;
  if (ui.awaitingChoice) return <ModeChooser ui={ui} />;

  // ---- normal operation -------------------------------------------------------------
  const inConversation = live.isConnected || live.isConnecting;
  const faceMode: FaceMode = live.isConnecting
    ? "preparing"
    : shownOrbState === "speaking"
      ? "speaking"
      : shownOrbState === "thinking"
        ? "thinking"
        : "listening";

  const paused = ui.mode === "pause";
  const onScreenTap = () => {
    if (!inConversation && !paused) daemon.send({ type: "manual_start" });
  };

  const robotMode = daemon.state?.mode;
  const noticed = !paused && !inConversation && robotMode === "signage" && !!daemon.state?.personPresent;
  const cooldown = !inConversation && robotMode === "cooldown";
  const dwellSeconds = settings?.dwellSeconds ?? 1.5;
  const hasPosters = daemon.playlist.length > 0;
  const speakLevel = live.audioVolumes.output;
  const roaming = !!daemon.state?.roam?.active;
  const following = !!daemon.state?.roam?.follow && daemon.state?.roam?.follow?.state !== "done";

  return (
    <main
      className="app"
      data-phase={inConversation ? "talk" : noticed ? "noticed" : "signage"}
      onClick={onScreenTap}
    >
      {hasPosters ? (
        // Video sound only while the posters are what's on: silent while talking (the agent's
        // microphone would hear it) and while paused.
        <Slideshow items={daemon.playlist} sound={!inConversation && !paused && robotMode !== "conversation"} />
      ) : (
        !inConversation && <IdleHero noticed={noticed} dwellSeconds={dwellSeconds} paused={paused} />
      )}

      {hasPosters && !inConversation && !paused && (
        <Dock noticed={noticed} cooldown={cooldown} dwellSeconds={dwellSeconds} />
      )}

      {!inConversation && (roaming || (paused && hasPosters)) && (
        <div className="hint-pill" aria-live="polite">
          {paused ? "พักงานชั่วคราว" : following ? "กำลังเดินตาม · แตะหน้าจอเพื่อให้หยุด" : "กำลังเดิน · แตะหน้าจอเพื่อให้หยุด"}
        </div>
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

          {/* One quiet line while a tool runs: its name only, never raw tool output. */}
          {live.toolNotification && shownOrbState === "thinking" && (
            <p className="talk__tool" key={live.toolNotification.title}>{live.toolNotification.title}…</p>
          )}

          <RobotFace mode={faceMode} speakLevel={speakLevel} listenLevel={live.audioVolumes.input} />
          <StatusPill mode={faceMode} inputLevel={live.audioVolumes.input} />

          <Caption text={live.caption} />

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

      {(live.lastError || power?.error) && !inConversation && (
        <div className="toast">{live.lastError ?? power?.error}</div>
      )}

      <StatusDot
        daemonConnected={daemon.connected}
        paired={ui.paired}
        presenceError={daemon.state?.presenceError ?? null}
      />

      {!inConversation && <GearButton onOpen={() => setMenuOpen(true)} />}
      {menuOpen && <StaffMenu ui={ui} onClose={() => setMenuOpen(false)} />}
    </main>
  );
}

/** Everything the agent says in this reply, in full; the next reply replaces it. */
function Caption({ text }: { text: string }) {
  if (!text) return <p className="caption" aria-hidden />;
  const shown = numbersToDigits(text);
  // Long replies get smaller type so the whole reply still fits under the face.
  const size = shown.length > 260 ? "s" : shown.length > 130 ? "m" : "l";
  return (
    <p className="caption" data-size={size} aria-live="polite">
      {shown}
    </p>
  );
}

/** Small corner indicator for whoever services the robot. */
function StatusDot(props: { daemonConnected: boolean; paired: boolean; presenceError: string | null }) {
  const problem = !props.daemonConnected
    ? "ระบบหุ่นยนต์ไม่ตอบสนอง"
    : !props.paired
      ? "ยังไม่ได้จับคู่กับ STC Link"
      : props.presenceError
        ? "กล้องมีปัญหา"
        : null;
  // Only shown when something needs a technician; the dock already shows "seen you".
  if (!problem) return null;
  return (
    <div className="status status--bad" title={problem}>
      <span>{problem}</span>
    </div>
  );
}
