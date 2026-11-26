import { useCallback, useEffect, useRef, useState } from "react";

export type RobotMode = "signage" | "conversation" | "cooldown";

export interface RobotState {
  mode: RobotMode;
  personPresent: boolean;
  sessionActive: boolean;
  modeSeconds: number;
  faces: number;
  presenceError: string | null;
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
  | { type: "command"; command: DaemonCommand };

export type ClientMessage = { type: "session_started" | "session_ended" | "manual_start" };

/** Keeps a WebSocket open to the robot daemon (reconnecting) and exposes its state. */
export function useDaemon(onCommand: (command: DaemonCommand) => void) {
  const [connected, setConnected] = useState(false);
  const [state, setState] = useState<RobotState | null>(null);
  const [playlist, setPlaylist] = useState<PlaylistItem[]>([]);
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

  return { connected, state, playlist, send };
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
