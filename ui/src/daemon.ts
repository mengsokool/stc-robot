import { useCallback, useEffect, useRef, useState } from "react";

export type RobotMode = "signage" | "conversation" | "cooldown";

export interface RobotState {
  mode: RobotMode;
  personPresent: boolean;
  sessionActive: boolean;
  paused?: boolean;
  modeSeconds: number;
  faces: number;
  presenceError: string | null;
  robotMode?: WorkMode;
  roam?: { active: boolean; reason: string | null; status?: string; follow?: { state: string } };
  power?: PowerState | null;
}

export type WorkMode = "stationary" | "roam" | "pause";

export interface PowerState {
  state: "on" | "shutting_down" | "rebooting";
  reason: string | null;
  error: string | null;
}

/** First-time setup, mode choice and staff menu state (daemon staff.py ui_snapshot). */
export interface UiState {
  setupDone: boolean;
  hasPin: boolean;
  paired: boolean;
  mode: WorkMode;
  awaitingChoice: boolean;
  menuOpen: boolean;
  volume: number;
  roamReady: boolean;
  roamReason: string | null;
  pinLockedSeconds: number;
  pairing: { state: "idle" | "waiting" | "paired" | "error"; code: string | null; expiresIn: number;
             robotName: string | null; error: string | null } | null;
  wifiAvailable: boolean;
  version: string;
}

export interface HealthCheck {
  id: string;
  label: string;
  status: "ok" | "warn" | "fail" | "off";
  detail: string;
}

export interface PlaylistItem {
  id: string;
  name: string;
  type: "image" | "video";
  url: string;
  durationSeconds?: number;
}

export type DaemonCommand = "start_conversation" | "end_conversation";

type ServerMessage =
  | { type: "state"; state: RobotState }
  | { type: "playlist"; items: PlaylistItem[] }
  | { type: "command"; command: DaemonCommand }
  | { type: "ui"; ui: UiState }
  | ({ type: "power" } & PowerState)
  | { type: "button"; action: string };

export type ClientMessage =
  | { type: "session_started" | "session_ended" | "manual_start" }
  | ({ type: "log" } & Record<string, unknown>);

/** Keeps a WebSocket open to the robot daemon (reconnecting) and exposes its state. */
export function useDaemon(onCommand: (command: DaemonCommand) => void) {
  const [connected, setConnected] = useState(false);
  const [state, setState] = useState<RobotState | null>(null);
  const [playlist, setPlaylist] = useState<PlaylistItem[]>([]);
  const [ui, setUi] = useState<UiState | null>(null);
  const [power, setPower] = useState<PowerState | null>(null);
  const wsRef = useRef<WebSocket | null>(null);
  const onCommandRef = useRef(onCommand);
  onCommandRef.current = onCommand;

  useEffect(() => {
    let closed = false;
    let retry: ReturnType<typeof setTimeout> | undefined;

    const open = () => {
      const proto = location.protocol === "https:" ? "wss" : "ws";
      const ws = new WebSocket(`${proto}://${location.host}/ws`);
      wsRef.current = ws;
      ws.onopen = () => setConnected(true);
      ws.onmessage = (event) => {
        let msg: ServerMessage;
        try {
          msg = JSON.parse(event.data);
        } catch {
          return;
        }
        if (msg.type === "state") setState(msg.state);
        else if (msg.type === "playlist") setPlaylist(msg.items);
        else if (msg.type === "command") onCommandRef.current(msg.command);
        else if (msg.type === "ui") setUi(msg.ui);
        else if (msg.type === "power") setPower({ state: msg.state, reason: msg.reason, error: msg.error });
      };
      ws.onclose = () => {
        setConnected(false);
        if (wsRef.current === ws) wsRef.current = null;
        if (!closed) retry = setTimeout(open, 2000);
      };
    };

    open();
    return () => {
      closed = true;
      clearTimeout(retry);
      wsRef.current?.close();
    };
  }, []);

  const send = useCallback((message: ClientMessage) => {
    const ws = wsRef.current;
    if (ws && ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify(message));
  }, []);

  return { connected, state, playlist, ui, power: power ?? state?.power ?? null, send };
}

export interface AgentSettings {
  agentName: string;
  visitorType: string;
  voiceName: string;
  model: string;
  disabledTools: string[];
  bargeIn: "strict" | "normal" | "off";
  bargeInMinRms: number;
  dwellSeconds: number;
  hasKioskToken: boolean;
}

/** Robot defaults from the daemon, overridden by the live config set in STC Link's dashboard. */
export async function loadAgentSettings(): Promise<AgentSettings> {
  const robot = await fetch("/api/robot/config").then((r) => r.json());
  const settings: AgentSettings = {
    agentName: robot.agentName,
    visitorType: robot.visitorType,
    voiceName: robot.voiceName,
    model: robot.model,
    disabledTools: [],
    bargeIn: robot.bargeIn ?? "off",
    bargeInMinRms: robot.bargeInMinRms ?? 0.06,
    dwellSeconds: robot.dwellSeconds ?? 1.5,
    hasKioskToken: robot.hasKioskToken,
  };
  if (!robot.hasKioskToken) return settings;
  try {
    const res = await fetch("/api/agent/live-config");
    if (res.ok) {
      const { config } = await res.json();
      if (config?.visitorType) settings.visitorType = config.visitorType;
      if (config?.voiceName) settings.voiceName = config.voiceName;
      if (config?.model) settings.model = config.model;
      if (config?.enabledTools && typeof config.enabledTools === "object") {
        settings.disabledTools = Object.entries(config.enabledTools as Record<string, boolean>)
          .filter(([, on]) => on === false)
          .map(([name]) => name);
      }
    }
  } catch {
    // Offline: keep the robot defaults.
  }
  return settings;
}

// ---------------------------------------------------------------- staff API

let session: string | null = null;

export class ApiError extends Error {
  constructor(message: string, readonly status: number) {
    super(message);
  }
}

/** Calls the daemon's local API. Error messages come back in plain Thai, ready to show. */
export async function api<T = unknown>(path: string, init: { method?: string; body?: unknown } = {}): Promise<T> {
  const res = await fetch(path, {
    method: init.method ?? (init.body === undefined ? "GET" : "POST"),
    headers: {
      ...(init.body === undefined ? {} : { "Content-Type": "application/json" }),
      ...(session ? { "X-Robot-Session": session } : {}),
    },
    body: init.body === undefined ? undefined : JSON.stringify(init.body),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const detail = typeof data?.detail === "string" ? data.detail : "ทำรายการไม่สำเร็จ ลองใหม่อีกครั้ง";
    throw new ApiError(detail, res.status);
  }
  return data as T;
}

export async function unlock(pin: string) {
  const { session: s } = await api<{ session: string }>("/api/robot/unlock", { body: { pin } });
  session = s;
}

export async function lock() {
  await api("/api/robot/lock", { body: {} }).catch(() => {});
  session = null;
}
