// Stands in for hooks/use-stc-live: the conversation state comes from the scene.
export const TOOL_TITLES: Record<string, string> = {};
const noop = () => {};

export function useStcLive(_options: unknown = {}) {
  const l = (window as any).__shotLive ?? {};
  return {
    isConnected: !!l.isConnected,
    isConnecting: !!l.isConnecting,
    isMuted: false,
    orbState: l.orbState ?? "idle",
    presenceStatus: "idle",
    audioVolumes: { input: l.input ?? 0, output: l.output ?? 0 },
    currentTheme: null,
    toolNotification: l.tool ? { title: l.tool } : null,
    caption: l.caption ?? "",
    currentAgentThought: "",
    transcripts: [],
    events: [],
    loadedTools: [],
    connect: noop,
    disconnect: noop,
    toggleMute: noop,
    interrupt: noop,
    sendTextMessage: noop,
    setCurrentTheme: noop,
    dismissNotification: noop,
    clearEvents: noop,
    reloadTools: noop,
    lastError: l.error ?? null,
    clearError: noop,
  };
}
