/**
 * Copied from stc-link hooks/use-stc-live.ts (commit 5827c1c, plus the barge-in
 * options added after it). Robot changes:
 * - `disabledTools` option (respects tools turned off in STC Link's live config)
 * - no browser alert() on connection errors (the kiosk has no one to dismiss it);
 *   the error is exposed as `lastError` instead
 * Requests go to relative /api/agent/* paths, which the robot daemon proxies to
 * STC Link and signs with the kiosk token, so no token lives in the browser.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import { AudioRecorder, AudioStreamPlayer, type BargeInMode } from "@/lib/voice/audio-streamer";
import { GeminiLiveClient, type ToolDeclaration } from "@/lib/voice/gemini-live-client";
import { PresenceDetector } from "@/lib/voice/presence-detector";
import { type OrbTheme } from "@/lib/voice/themes";

export interface UseStcLiveOptions {
  agentType?: "pr" | "stc";
  visitorType?: "prospective_student" | "parent" | "general_visitor" | string;
  voiceName?: string;
  model?: string;
  temperature?: number;
  initialTheme?: OrbTheme;
  enabledTools?: string[];
  disabledTools?: string[];
  kioskToken?: string;
  autoPresence?: boolean;
  /**
   * How easily speech interrupts the agent. "off" (default): the agent always finishes its
   * reply and the mic pauses while it talks; stop it with interrupt(). "strict": only loud,
   * sustained speech from someone at the device interrupts. "normal": any speech interrupts.
   */
  bargeIn?: BargeInMode;
  /** Mic RMS (0..1) needed to interrupt in "strict" mode; raise it if nearby voices still cut in. */
  bargeInMinRms?: number;
  /** Receives what happens in a conversation, for the robot's conversation log. */
  onLog?: (entry: LiveLogEntry) => void;
  /** 0..1 playback volume for the agent's voice. */
  volume?: number;
}

/** Gemini Live `realtimeInputConfig` for each barge-in mode (values verified against the Live API). */
function realtimeInputConfigFor(mode: BargeInMode): Record<string, unknown> | undefined {
  if (mode === "off") {
    return { activityHandling: "NO_INTERRUPTION" };
  }
  if (mode === "strict") {
    return {
      automaticActivityDetection: {
        startOfSpeechSensitivity: "START_SENSITIVITY_LOW",
        endOfSpeechSensitivity: "END_SENSITIVITY_LOW",
        // Speech must last this long before it counts as the user starting to talk.
        prefixPaddingMs: 300,
        silenceDurationMs: 800,
      },
    };
  }
  return undefined;
}

export interface LiveLogEntry {
  kind: "start" | "end" | "user" | "agent" | "tool" | "tool_result" | "event";
  session: number;
  text?: string;
  name?: string;
  args?: unknown;
  model?: string;
  ms?: number;
  error?: string;
}

export interface LiveLogEvent {
  id: string;
  timestamp: Date;
  type: "system" | "tool_call" | "tool_result" | "speech" | "error";
  title: string;
  detail?: string;
  payload?: any;
  durationMs?: number;
}

export interface LiveTranscriptItem {
  id: string;
  role: "user" | "agent";
  text: string;
  timestamp: Date;
}

export const TOOL_TITLES: Record<string, string> = {
  searchKnowledge: "ค้นหาคลังความรู้สถาบัน",
  getLocation: "ค้นหาสถานที่ / อาคารเรียน",
  getAppContext: "ตรวจสอบข้อมูลระบบ",
  escalateToStaff: "ส่งต่อคำถามถึงเจ้าหน้าที่",
  checkTicketStatus: "ตรวจสอบสถานะ Ticket",
  getRoutableStaff: "ค้นหาเจ้าหน้าที่ผู้รับผิดชอบ",
  getLineConnectedStaff: "ตรวจสอบเจ้าหน้าที่ในระบบ",
  robot_status: "ตรวจสถานะตัวพริม",
  robot_look: "ดูภาพจากกล้อง",
  robot_volume: "ปรับความดังเสียง",
  robot_turn_to_person: "หันหาผู้มาเยือน",
  robot_turn: "หมุนตัว",
  robot_step_back: "ถอยหลัง",
  robot_stop: "หยุดเคลื่อนที่",
  robot_follow: "เตรียมเดินตาม",
};

const MAX_TOOL_OUTPUT_CHARS = 24_000;

/**
 * A lookup that returns a whole table fills the model's memory: replies get slow, then stop
 * coming. Cut it and say so, so the model asks again for less.
 */
function limitToolOutput(output: any): any {
  const text = JSON.stringify(output) ?? "";
  if (text.length <= MAX_TOOL_OUTPUT_CHARS) return output;
  return {
    truncated: true,
    note: "ข้อมูลยาวเกินไปจึงถูกตัด ให้เรียกใหม่โดยระบุเงื่อนไขให้แคบลง (เช่น แผนก) ถ้ายังไม่เห็นคำตอบ",
    data: text.slice(0, MAX_TOOL_OUTPUT_CHARS),
  };
}

export function useStcLive(options: UseStcLiveOptions = {}) {
  const {
    agentType = "pr",
    visitorType = "general_visitor",
    voiceName = "Kore",
    model = "models/gemini-3.1-flash-live-preview",
    temperature = 0.2,
    initialTheme = "default",
    enabledTools,
    disabledTools,
    kioskToken,
    autoPresence = false,
    bargeIn = "off",
    bargeInMinRms,
    volume = 1,
    onLog,
  } = options;
  const onLogRef = useRef(onLog);
  onLogRef.current = onLog;
  const sessionRef = useRef(0);
  const heardRef = useRef("");
  const saidRef = useRef("");
  const logEntry = (entry: Omit<LiveLogEntry, "session">) => {
    try {
      onLogRef.current?.({ ...entry, session: sessionRef.current });
    } catch {}
  };
  // What the visitor said is complete once the agent starts to answer (or a tool is called).
  const flushHeard = () => {
    const text = heardRef.current.replace(/\s+/g, " ").trim();
    heardRef.current = "";
    if (text) logEntry({ kind: "user", text });
  };
  const flushSaid = () => {
    const text = saidRef.current.replace(/\s+/g, " ").trim();
    saidRef.current = "";
    if (text) logEntry({ kind: "agent", text });
  };
  // What the agent is saying right now, for on-screen captions. Cleared a moment after
  // each reply ends so the screen goes back to just the face.
  const [caption, setCaption] = useState("");
  const captionClearRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const captionNewTurnRef = useRef(true);
  const volumeRef = useRef(volume);
  const [lastError, setLastError] = useState<string | null>(null);

  const [isConnected, setIsConnected] = useState(false);
  const [isConnecting, setIsConnecting] = useState(false);
  const [isMuted, setIsMuted] = useState(false);
  const [orbState, setOrbState] = useState<"idle" | "thinking" | "speaking">("idle");
  const [presenceStatus, setPresenceStatus] = useState<"idle" | "detecting" | "present" | "cooldown">("idle");
  const [currentTheme, setCurrentTheme] = useState<OrbTheme>(initialTheme);
  const [audioVolumes, setAudioVolumes] = useState<{ input: number; output: number }>({
    input: 0,
    output: 0,
  });
  const [toolNotification, setToolNotification] = useState<{
    title: string;
    message: string;
  } | null>(null);
  const [events, setEvents] = useState<LiveLogEvent[]>([]);
  const [transcripts, setTranscripts] = useState<LiveTranscriptItem[]>([]);
  const [currentAgentThought, setCurrentAgentThought] = useState<string>("");
  const [loadedTools, setLoadedTools] = useState<Array<{ name: string; description: string; isMcp: boolean }>>([]);

  const clientRef = useRef<GeminiLiveClient | null>(null);
  // Bumped by every connect and every disconnect. Connecting takes a few seconds (token,
  // instructions, tools); one ended meanwhile ("end" pressed while it said preparing) must
  // not go on and open a session that then greets the next person out of nowhere.
  const attemptRef = useRef(0);
  const recorderRef = useRef<AudioRecorder | null>(null);
  const playerRef = useRef<AudioStreamPlayer | null>(null);
  useEffect(() => {
    volumeRef.current = volume;
    playerRef.current?.setVolume(volume);
  }, [volume]);
  const presenceDetectorRef = useRef<PresenceDetector | null>(null);
  const notificationTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const idleSleepTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const rawToolsRef = useRef<ToolDeclaration[]>([]);
  // Agent reply state for the mic gate: a reply is "active" from its first audio chunk until
  // Gemini reports turnComplete/interrupted, and audio may keep playing after that.
  const agentTurnActiveRef = useRef(false);
  const agentPlayingRef = useRef(false);
  // Set by interrupt(): drop the rest of the current reply that Gemini is still streaming.
  const dropAgentAudioRef = useRef(false);
  const syncMicGate = () => {
    recorderRef.current?.setAgentSpeaking(
      agentTurnActiveRef.current || agentPlayingRef.current || pendingToolsRef.current.size > 0
    );
  };
  // Tool calls Gemini is still waiting on. The mic is gated like during a reply, so noise at
  // the device can't make Gemini abandon the question it is looking up.
  const pendingToolsRef = useRef<Map<string, number>>(new Map()); // call id -> when it started
  const lastAgentAudioRef = useRef(0);
  const watchdogRef = useRef<ReturnType<typeof setInterval> | null>(null);
  const thinkingTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const isPreloadingToolsRef = useRef<boolean>(false);

  const prefetchTools = useCallback(async () => {
    if (isPreloadingToolsRef.current) return;
    isPreloadingToolsRef.current = true;

    try {
      const authHeaders: Record<string, string> = kioskToken
        ? { "X-Kiosk-Token": kioskToken }
        : {};

      const toolsRes = await fetch("/api/agent/live-tools", {
        headers: authHeaders,
      });

      if (toolsRes.ok) {
        const toolsData = await toolsRes.json();
        if (Array.isArray(toolsData.tools)) {
          const mcpNames = new Set(toolsData.mcpToolNames || []);
          rawToolsRef.current = toolsData.tools;
          setLoadedTools(
            toolsData.tools.map((t: ToolDeclaration) => ({
              name: t.name,
              description: t.description,
              isMcp: mcpNames.has(t.name),
            }))
          );
        }
      }
    } catch (err) {
      console.warn("[useStcLive] Error pre-loading tools:", err);
    } finally {
      isPreloadingToolsRef.current = false;
    }
  }, [kioskToken]);

  useEffect(() => {
    prefetchTools();
  }, [prefetchTools]);

  const addEvent = useCallback(
    (
      type: LiveLogEvent["type"],
      title: string,
      detail?: string,
      payload?: any,
      durationMs?: number
    ) => {
      const newEvent: LiveLogEvent = {
        id: Math.random().toString(36).slice(2, 9),
        timestamp: new Date(),
        type,
        title,
        detail,
        payload,
        durationMs,
      };
      setEvents((prev) => [newEvent, ...prev].slice(0, 50));
    },
    []
  );

  const clearEvents = useCallback(() => {
    setEvents([]);
    setTranscripts([]);
  }, []);

  const showNotification = useCallback((title: string, message: string, durationMs = 6000) => {
    if (notificationTimerRef.current) clearTimeout(notificationTimerRef.current);
    setToolNotification({ title, message });
    notificationTimerRef.current = setTimeout(() => {
      setToolNotification(null);
    }, durationMs);
  }, []);

  const dismissNotification = useCallback(() => {
    if (notificationTimerRef.current) clearTimeout(notificationTimerRef.current);
    setToolNotification(null);
  }, []);

  const toggleMute = useCallback(() => {
    if (!recorderRef.current) return;
    const newMuted = !isMuted;
    recorderRef.current.setMuted(newMuted);
    setIsMuted(newMuted);
    addEvent("system", newMuted ? "ปิดไมโครโฟน (Muted)" : "เปิดไมโครโฟน (Unmuted)");
  }, [addEvent, isMuted]);

  const interrupt = useCallback(() => {
    if (playerRef.current) {
      playerRef.current.interrupt();
    }
    // Gemini does not know we stopped locally; ignore the rest of this reply until it ends.
    if (agentTurnActiveRef.current) dropAgentAudioRef.current = true;
    agentTurnActiveRef.current = false;
    agentPlayingRef.current = false;
    syncMicGate();
    setOrbState("idle");
    addEvent("system", "ขัดจังหวะการพูด (Barge-in Interrupted)");
  }, [addEvent]);

  const resetIdleSleepTimer = useCallback((timeoutMs = 35000) => {
    if (idleSleepTimerRef.current) clearTimeout(idleSleepTimerRef.current);
    idleSleepTimerRef.current = setTimeout(() => {
      console.log("[useStcLive] Idle sleep triggered after timeout");
      disconnect();
    }, timeoutMs);
  }, []);

  const disconnect = useCallback(() => {
    attemptRef.current++;
    if (idleSleepTimerRef.current) {
      clearTimeout(idleSleepTimerRef.current);
      idleSleepTimerRef.current = null;
    }
    if (thinkingTimerRef.current) clearTimeout(thinkingTimerRef.current);
    if (watchdogRef.current) clearInterval(watchdogRef.current);
    watchdogRef.current = null;
    pendingToolsRef.current.clear();

    try {
      recorderRef.current?.stop();
    } catch (e) {
      console.warn("[useStcLive] Error stopping recorder:", e);
    }
    try {
      playerRef.current?.stop();
    } catch (e) {
      console.warn("[useStcLive] Error stopping player:", e);
    }
    try {
      clientRef.current?.disconnect();
    } catch (e) {
      console.warn("[useStcLive] Error disconnecting client:", e);
    }

    if (clientRef.current || sessionRef.current) {
      flushHeard();
      flushSaid();
      logEntry({ kind: "end" });
    }
    sessionRef.current = 0;
    recorderRef.current = null;
    playerRef.current = null;
    clientRef.current = null;

    setIsConnected(false);
    setIsConnecting(false);
    setIsMuted(false);
    setOrbState("idle");
    setAudioVolumes({ input: 0, output: 0 });
    setCurrentAgentThought("");
    addEvent("system", "สิ้นสุดการเชื่อมต่อเสียง (เข้าสู่โหมดรอต้อนรับ)");

    // Put presence detector in cooldown so it doesn't immediately re-trigger
    presenceDetectorRef.current?.triggerCooldown();
  }, [addEvent]);

  const sendTextMessage = useCallback(
    (text: string) => {
      if (!clientRef.current || !isConnected) return;
      clientRef.current.sendTextMessage(text);
      addEvent("speech", `ผู้ใช้ส่งคำสั่งข้อความ: "${text}"`);
      setTranscripts((prev) => [
        ...prev,
        {
          id: Math.random().toString(36).slice(2, 9),
          role: "user",
          text,
          timestamp: new Date(),
        },
      ]);
    },
    [addEvent, isConnected]
  );

  const connect = useCallback(async (connectOptions?: { proactiveGreeting?: boolean }) => {
    const attempt = ++attemptRef.current;
    // Ended (or started again) while we were still preparing: stop here.
    const cancelled = () => attemptRef.current !== attempt;
    try {
      // Guard against duplicate/ghost clients: disconnect any active session first
      if (clientRef.current) {
        try {
          clientRef.current.disconnect();
        } catch {}
        clientRef.current = null;
      }
      if (recorderRef.current) {
        try {
          recorderRef.current.stop();
        } catch {}
        recorderRef.current = null;
      }
      if (playerRef.current) {
        try {
          playerRef.current.stop();
        } catch {}
        playerRef.current = null;
      }

      setIsConnecting(true);
      sessionRef.current = Date.now();
      heardRef.current = saidRef.current = "";
      logEntry({ kind: "start", model });
      agentTurnActiveRef.current = false;
      agentPlayingRef.current = false;
      dropAgentAudioRef.current = false;
      pendingToolsRef.current.clear();
      dismissNotification();
      resetIdleSleepTimer(40000);
      addEvent("system", "กำลังเริ่มเซสชัน PR Agent...", `Visitor: ${visitorType}, Voice: ${voiceName}`);

      const authHeaders: Record<string, string> = kioskToken
        ? { "X-Kiosk-Token": kioskToken }
        : {};

      // 1. Fetch a short-lived ephemeral token (the real API key never reaches the browser)
      const tokenRes = await fetch("/api/agent/live-token", {
        method: "POST",
        headers: authHeaders,
      });
      if (!tokenRes.ok) {
        throw new Error("ไม่สามารถขอสิทธิ์เชื่อมต่อ Gemini Live ได้");
      }
      const { token: liveToken } = await tokenRes.json();
      if (cancelled()) return;
      if (!liveToken) {
        throw new Error("สิทธิ์เชื่อมต่อ Gemini Live ไม่พร้อมใช้งาน");
      }

      // 2. Fetch System Instruction tailored for PR Kiosk Agent
      const instrRes = await fetch("/api/agent/live-instructions", {
        method: "POST",
        headers: { "Content-Type": "application/json", ...authHeaders },
        body: JSON.stringify({
          agentType,
          visitorType,
          userRole: "guest",
        }),
      });
      if (!instrRes.ok) {
        throw new Error("ไม่สามารถดึง System Instructions สำหรับ PR Agent ได้");
      }
      const { systemInstruction } = await instrRes.json();
      if (cancelled()) return;

      // 3. Fresh tool list for every conversation (the daemon adds the robot's own tools,
      // which can change while the page stays open); the pre-loaded list is only a fallback.
      let tools: ToolDeclaration[] = rawToolsRef.current;
      {
        try {
          const toolsRes = await fetch("/api/agent/live-tools", {
            headers: authHeaders,
          });
          if (toolsRes.ok) {
            const toolsData = await toolsRes.json();
            if (Array.isArray(toolsData.tools)) {
              rawToolsRef.current = toolsData.tools;
              tools = toolsData.tools;
              const mcpNames = new Set(toolsData.mcpToolNames || []);
              setLoadedTools(
                toolsData.tools.map((t: ToolDeclaration) => ({
                  name: t.name,
                  description: t.description,
                  isMcp: mcpNames.has(t.name),
                }))
              );
            }
          }
        } catch (err) {
          console.warn("[useStcLive] Could not load tool declarations:", err);
        }
      }

      if (cancelled()) return;
      if (enabledTools !== undefined) {
        tools = tools.filter((t) => enabledTools.includes(t.name));
      }
      if (disabledTools !== undefined && disabledTools.length > 0) {
        tools = tools.filter((t) => !disabledTools.includes(t.name));
      }
      addEvent(
        "system",
        `โหลด Tools เรียบร้อย (${tools.length} รายการ)`,
        tools.map((t) => t.name).join(", ")
      );

      // 4. Initialize 24kHz Native Audio Player
      const player = new AudioStreamPlayer(
        (vol) => {
          setAudioVolumes((prev) => ({ ...prev, output: vol }));
          if (vol > 0.05) resetIdleSleepTimer(35000);
        },
        (isPlaying) => {
          setOrbState(isPlaying ? "speaking" : pendingToolsRef.current.size > 0 ? "thinking" : "idle");
          if (isPlaying) resetIdleSleepTimer(35000);
          // Stricter mic rules apply only while the agent is talking.
          agentPlayingRef.current = isPlaying;
          syncMicGate();
          // The caption stays up until the voice has finished, then fades a moment later.
          if (captionClearRef.current) clearTimeout(captionClearRef.current);
          if (!isPlaying && captionNewTurnRef.current) {
            captionClearRef.current = setTimeout(() => setCaption(""), 5000);
          }
        }
      );
      player.setVolume(volumeRef.current);
      playerRef.current = player;

      // 5. Construct WebSocket URL
      const wsUrl = `wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContentConstrained?access_token=${encodeURIComponent(liveToken)}`;

      // 7. Initialize AudioRecorder with True VAD & Instant Speech Turn Signaling
      let lastInputVolTime = 0;
      const recorder = new AudioRecorder({
        bargeIn,
        bargeInMinRms,
        onAudioData: (base64PCM) => {
          if (clientRef.current) {
            clientRef.current.sendAudioChunk(base64PCM);
          }
        },
        onVolumeChange: (vol) => {
          const now = Date.now();
          if (vol > 0.12) resetIdleSleepTimer(35000);
          if (now - lastInputVolTime > 40) {
            lastInputVolTime = now;
            setAudioVolumes((prev) => ({ ...prev, input: vol }));
          }
        },
        onSpeechStart: () => {
          // Keep audio streaming active; do NOT arbitrarily kill agent playback on transient mic bumps.
          // Gemini Live Multimodal API natively detects if the input audio is genuine human interruption
          // and dispatches serverContent.interrupted.
        },
        onSpeechEnd: () => {
          // We stop sending audio when the visitor goes quiet, so tell Gemini the stream paused:
          // it then answers at once. (audioStreamEnd does not interrupt it; see the client.)
          if (!clientRef.current) return;
          clientRef.current.sendAudioStreamEnd();
          if (agentTurnActiveRef.current || agentPlayingRef.current) return;
          setOrbState("thinking");
          // It may have been only noise, which Gemini does not answer.
          if (thinkingTimerRef.current) clearTimeout(thinkingTimerRef.current);
          thinkingTimerRef.current = setTimeout(() => {
            const busy =
              agentTurnActiveRef.current || agentPlayingRef.current || pendingToolsRef.current.size > 0;
            if (!busy) setOrbState("idle");
          }, 8000);
        },
      });
      recorderRef.current = recorder;

      const client = new GeminiLiveClient({
        wsUrl,
        model,
        voiceName,
        temperature,
        systemInstruction,
        tools,
        realtimeInputConfig: realtimeInputConfigFor(bargeIn),
        onOpen: async () => {
          if (clientRef.current !== client) {
            client.disconnect(); // ended while the socket was opening
            return;
          }
          setIsConnected(true);
          setIsConnecting(false);
          setOrbState("idle");
          resetIdleSleepTimer(35000);
          addEvent("system", "เชื่อมต่อระบบประชาสัมพันธ์สำเร็จ พร้อมรับฟัง", model);
          // The mic is closed while the agent talks or looks something up. If the event that
          // should reopen it never comes, the conversation would hang until it is ended by hand.
          if (watchdogRef.current) clearInterval(watchdogRef.current);
          watchdogRef.current = setInterval(() => {
            if (clientRef.current !== client) return;
            const now = Date.now();
            let released = "";
            if (player.releaseIfStalled(now)) {
              agentPlayingRef.current = false;
              released = "playback";
            }
            if (
              (agentTurnActiveRef.current || dropAgentAudioRef.current) &&
              !agentPlayingRef.current &&
              now - lastAgentAudioRef.current > 6000
            ) {
              agentTurnActiveRef.current = false;
              dropAgentAudioRef.current = false;
              released = "turn";
            }
            for (const [id, startedAt] of pendingToolsRef.current) {
              if (now - startedAt > 30000) {
                pendingToolsRef.current.delete(id);
                released = "tool";
              }
            }
            if (released) {
              console.warn("[useStcLive] Reopened the mic, stuck on:", released);
              logEntry({ kind: "event", text: `mic reopened, stuck on ${released}` });
              syncMicGate();
              setOrbState("idle");
            }
            if (recorder.isStalled) {
              console.warn("[useStcLive] Microphone stalled, reopening it");
              logEntry({ kind: "event", text: "microphone stalled, reopening" });
              recorder
                .restart()
                .then(() => {
                  if (recorderRef.current !== recorder) recorder.stop(); // ended meanwhile
                })
                .catch((e) => console.error("[useStcLive] Microphone restart failed:", e));
            }
          }, 1000);
          try {
            // Start microphone streaming ONLY after WebSocket setup is confirmed by Google
            await recorder.start();
            if (recorderRef.current !== recorder) recorder.stop(); // ended meanwhile
          } catch (micErr: any) {
            console.error("[useStcLive] Microphone start error:", micErr);
            addEvent("error", "ไม่สามารถเปิดไมโครโฟนได้", micErr?.message);
          }
          if (clientRef.current !== client) return;

          // If triggered by presence, proactively greet the visitor first
          if (connectOptions?.proactiveGreeting) {
            addEvent("speech", "ทักทายผู้มาเยือนอัตโนมัติ (Proactive Greeting)");
            setTimeout(() => {
              if (clientRef.current === client) client.sendInitialGreeting();
            }, 150);
          }
        },
        onClose: () => {
          // A session replaced by a newer one closes late: it must not end the new one.
          if (clientRef.current === client) disconnect();
        },
        onError: (err) => {
          if (clientRef.current !== client) return;
          console.error("[useStcLive] WebSocket error:", err);
          logEntry({ kind: "event", error: `websocket error: ${String(err)}` });
          addEvent("error", "การเชื่อมต่อ WebSocket ขัดข้อง", String(err));
          disconnect();
        },
        onAudioData: (base64Audio) => {
          if (clientRef.current !== client) return; // ended: say nothing more
          lastAgentAudioRef.current = Date.now();
          if (dropAgentAudioRef.current) return;
          if (!agentTurnActiveRef.current) {
            agentTurnActiveRef.current = true;
            syncMicGate();
          }
          player.playChunk(base64Audio);
        },
        onInputTranscript: (text) => {
          heardRef.current += text;
        },
        onOutputTranscript: (text) => {
          flushHeard();
          saidRef.current += text;
          if (captionClearRef.current) clearTimeout(captionClearRef.current);
          const fresh = captionNewTurnRef.current;
          captionNewTurnRef.current = false;
          setCaption((prev) => (fresh ? text : prev + text).replace(/\s+/g, " ").trimStart());
        },
        onTextData: (text) => {
          setCurrentAgentThought((prev) => {
            const next = prev ? `${prev} ${text}` : text;
            return next;
          });
        },
        onToolCall: async (call) => {
          const startTime = performance.now();
          pendingToolsRef.current.set(call.id, Date.now());
          flushHeard();
          flushSaid();
          logEntry({ kind: "tool", name: call.name, args: call.args });
          syncMicGate();
          resetIdleSleepTimer(35000);
          // Answer the call, unless Gemini cancelled it or the session ended meanwhile.
          const respond = (response: Record<string, unknown>) => {
            logEntry({ kind: "tool_result", name: call.name, ms: Math.round(performance.now() - startTime), text: JSON.stringify(response).slice(0, 1500) });
            if (clientRef.current !== client || !pendingToolsRef.current.delete(call.id)) return;
            syncMicGate();
            resetIdleSleepTimer(35000);
            client.sendToolResponse([{ id: call.id, name: call.name, response }]);
          };
          setOrbState("thinking");
          const toolTitle = TOOL_TITLES[call.name] || call.name;
          showNotification(toolTitle, `กำลังประมวลผลคำสั่ง...`);
          addEvent(
            "tool_call",
            `เรียกใช้เครื่องมือ: ${toolTitle}`,
            JSON.stringify(call.args),
            call.args
          );

          try {
            const execRes = await fetch("/api/agent/live-tools", {
              method: "POST",
              headers: { "Content-Type": "application/json", ...authHeaders },
              body: JSON.stringify({
                toolName: call.name,
                args: call.args,
                userRole: "guest",
              }),
              signal: AbortSignal.timeout(20000),
            });

            const { result, error } = await execRes.json();
            // robot_look: the picture goes to the model as an image, not as text in the reply.
            const image = result?.image;
            if (image && typeof image.data === "string") {
              delete result.image;
              const mime = image.mimeType || "image/jpeg";
              // A lone frame on the video stream was only taken in once the next one came, so
              // Prim answered from the picture before (one look behind). Send it twice and give
              // the model a moment to take it in before it gets the result and answers.
              if (clientRef.current === client) client.sendImage(image.data, mime);
              await new Promise((r) => setTimeout(r, 400));
              if (clientRef.current === client) client.sendImage(image.data, mime);
              await new Promise((r) => setTimeout(r, 600));
            }
            const durationMs = Math.round(performance.now() - startTime);
            const output = limitToolOutput(error ? { error } : result ?? { success: true });

            // Format Thai summary for notification
            let summaryMessage = "ประมวลผลสำเร็จ";
            const isToolError = output?.isError || output?.error || (typeof output?.content?.[0]?.text === "string" && output.content[0].text.includes("error"));

            if (isToolError) {
              summaryMessage = output?.error || output?.content?.[0]?.text || "เกิดข้อผิดพลาดในการเรียกใช้เครื่องมือ";
            } else if (call.name === "searchKnowledge") {
              const count = output?.results?.length ?? 0;
              summaryMessage = count > 0 ? `พบข้อมูลในคลัง ${count} รายการ` : "ไม่พบข้อมูลในคลังความรู้";
            } else if (call.name === "getLocation") {
              summaryMessage = output?.message ? String(output.message).slice(0, 80) : "ค้นหาเสร็จสิ้น";
            } else if (call.name === "escalateToStaff") {
              summaryMessage = output?.ok ? "บันทึกเรื่องให้เจ้าหน้าที่เรียบร้อย" : "ไม่สามารถส่งเรื่องได้";
            } else if (typeof output?.content?.[0]?.text === "string") {
              summaryMessage = output.content[0].text.slice(0, 80);
            }

            showNotification(toolTitle, summaryMessage);
            addEvent(
              isToolError ? "error" : "tool_result",
              `ผลลัพธ์: ${toolTitle} (${durationMs}ms)`,
              summaryMessage,
              output,
              durationMs
            );

            respond(output);
          } catch (e: any) {
            console.error(`[useStcLive] Tool execution error for ${call.name}:`, e);
            addEvent("error", `ข้อผิดพลาดใน Tool: ${call.name}`, e?.message);
            respond({ error: e?.message || "Tool execution failed" });
          }
        },
        onToolCallCancelled: (ids) => {
          logEntry({ kind: "event", text: `tool call cancelled (${ids.length})` });
          ids.forEach((id) => pendingToolsRef.current.delete(id));
          syncMicGate();
          if (pendingToolsRef.current.size === 0 && !agentPlayingRef.current) setOrbState("idle");
          addEvent("system", "ยกเลิกการเรียกเครื่องมือ (ผู้ใช้พูดต่อ)");
        },
        onInterrupted: () => {
          flushSaid();
          logEntry({ kind: "event", text: "interrupted" });
          captionNewTurnRef.current = true;
          setCaption("");
          player.interrupt();
          agentTurnActiveRef.current = false;
          dropAgentAudioRef.current = false;
          syncMicGate();
          setOrbState("idle");
          addEvent("speech", "ผู้ใช้พูดแทรก (Barge-in detected)");
        },
        onTurnComplete: () => {
          flushHeard();
          flushSaid();
          captionNewTurnRef.current = true;
          // Text arrives ahead of the voice: clear only once playback is over (see the player).
          if (captionClearRef.current) clearTimeout(captionClearRef.current);
          if (!playerRef.current?.isPlaying) {
            captionClearRef.current = setTimeout(() => setCaption(""), 5000);
          }
          agentTurnActiveRef.current = false;
          dropAgentAudioRef.current = false;
          syncMicGate();
          playerRef.current?.resetTurn();
          setTimeout(() => {
            // A spoken "let me check" can end its turn while the lookup still runs.
            if (!playerRef.current?.isPlaying && pendingToolsRef.current.size === 0) {
              setOrbState("idle");
            }
          }, 100);
        },
      });

      if (cancelled()) return;
      clientRef.current = client;
      client.connect();
    } catch (err: any) {
      if (cancelled()) return; // ended meanwhile: nothing to report
      console.error("[useStcLive] Connection error:", err);
      logEntry({ kind: "event", error: `could not connect: ${err?.message ?? err}` });
      addEvent("error", "ไม่สามารถเชื่อมต่อระบบเสียงได้", err?.message);
      setLastError(err?.message || "ไม่สามารถเชื่อมต่อระบบเสียงได้");
      disconnect();
    }
  }, [
    addEvent,
    agentType,
    disconnect,
    dismissNotification,
    enabledTools,
    disabledTools,
    model,
    showNotification,
    visitorType,
    voiceName,
    bargeIn,
    bargeInMinRms,
  ]);

  // Stable ref callbacks so detector effect NEVER re-triggers during connections
  const isConnectedRef = useRef(isConnected);
  isConnectedRef.current = isConnected;
  const isConnectingRef = useRef(isConnecting);
  isConnectingRef.current = isConnecting;
  const connectRef = useRef(connect);
  connectRef.current = connect;
  const addEventRef = useRef(addEvent);
  addEventRef.current = addEvent;

  // 8. Presence & Proactive Ambient Detection Lifecycle
  useEffect(() => {
    if (!autoPresence) {
      if (presenceDetectorRef.current) {
        presenceDetectorRef.current.stop();
        presenceDetectorRef.current = null;
      }
      setPresenceStatus("idle");
      return;
    }

    const detector = new PresenceDetector({
      dwellTimeMs: 1400, // 1.4s of deliberate pause in front of camera
      cooldownMs: 30000,
      onUserApproached: () => {
        if (!isConnectedRef.current && !isConnectingRef.current) {
          addEventRef.current(
            "speech",
            "ตรวจพบผู้มาเยือนหน้าตู้ Kiosk!",
            "กำลังเปิดระบบและกล่าวทักทายต้อนรับ..."
          );
          connectRef.current({ proactiveGreeting: true });
        }
      },
      onStatusChange: (status) => {
        setPresenceStatus(status);
      },
    });

    presenceDetectorRef.current = detector;
    detector.start().catch((err) => {
      console.warn("[useStcLive] Could not start presence detector:", err);
    });

    return () => {
      detector.stop();
      presenceDetectorRef.current = null;
    };
  }, [autoPresence]);

  // Comprehensive unmount & route departure cleanup
  useEffect(() => {
    const handleBeforeUnload = () => {
      try {
        recorderRef.current?.stop();
        playerRef.current?.stop();
        clientRef.current?.disconnect();
        presenceDetectorRef.current?.stop();
      } catch {}
    };

    window.addEventListener("pagehide", handleBeforeUnload);
    window.addEventListener("beforeunload", handleBeforeUnload);

    return () => {
      window.removeEventListener("pagehide", handleBeforeUnload);
      window.removeEventListener("beforeunload", handleBeforeUnload);

      if (notificationTimerRef.current) clearTimeout(notificationTimerRef.current);
      if (idleSleepTimerRef.current) clearTimeout(idleSleepTimerRef.current);
      if (thinkingTimerRef.current) clearTimeout(thinkingTimerRef.current);
      if (watchdogRef.current) clearInterval(watchdogRef.current);

      try {
        presenceDetectorRef.current?.stop();
      } catch (e) {
        console.warn("[useStcLive] Error stopping presence detector on unmount:", e);
      }
      presenceDetectorRef.current = null;

      try {
        recorderRef.current?.stop();
      } catch (e) {
        console.warn("[useStcLive] Error stopping recorder on unmount:", e);
      }
      recorderRef.current = null;

      try {
        playerRef.current?.stop();
      } catch (e) {
        console.warn("[useStcLive] Error stopping player on unmount:", e);
      }
      playerRef.current = null;

      try {
        clientRef.current?.disconnect();
      } catch (e) {
        console.warn("[useStcLive] Error disconnecting client on unmount:", e);
      }
      clientRef.current = null;
    };
  }, []);

  return {
    isConnected,
    isConnecting,
    isMuted,
    orbState,
    presenceStatus,
    audioVolumes,
    currentTheme,
    toolNotification,
    caption,
    currentAgentThought,
    transcripts,
    events,
    loadedTools,
    connect,
    disconnect,
    toggleMute,
    interrupt,
    sendTextMessage,
    setCurrentTheme,
    dismissNotification,
    clearEvents,
    reloadTools: prefetchTools,
    lastError,
    clearError: () => setLastError(null),
  };
}
