// Renders one screen of the robot UI on mock data: /shots.html?scene=<name>.
// The daemon (fetch + WebSocket) and the Gemini Live hook are faked; everything else is
// the real App. Each scene may run a few clicks after it mounts (see `steps`).
import "@fontsource/chakra-petch/thai-600.css";
import "@fontsource/chakra-petch/thai-700.css";
import "@fontsource/chakra-petch/latin-600.css";
import "@fontsource/chakra-petch/latin-700.css";
import "@fontsource/anuphan/thai-400.css";
import "@fontsource/anuphan/thai-500.css";
import "@fontsource/anuphan/latin-400.css";
import "@fontsource/anuphan/latin-500.css";
import "../src/styles.css";
import { SCENES, type Step } from "./scenes";

const name = new URLSearchParams(location.search).get("scene") ?? "";
const scene = SCENES[name];
if (!scene) {
  document.body.innerHTML = `<pre style="color:#fff">unknown scene "${name}"\n${Object.keys(SCENES).join("\n")}</pre>`;
  throw new Error("unknown scene");
}

(window as any).__shotLive = scene.live ?? {};
if (scene.setupStep !== undefined) sessionStorage.setItem("stc-robot.setup-step", String(scene.setupStep));
else sessionStorage.removeItem("stc-robot.setup-step");

// ---- fake daemon HTTP API
const routes: Record<string, unknown> = {
  "/api/robot/config": {
    agentName: "พริม · ผู้ช่วยประชาสัมพันธ์",
    visitorType: "visitor",
    voiceName: "Aoede",
    model: "gemini",
    hasKioskToken: false,
    dwellSeconds: 1.5,
  },
  "/api/robot/health": { checks: scene.health ?? HEALTH_OK() },
  "/api/robot/wifi": {
    available: true,
    networks: [
      { ssid: "SURINTECH WIFI", signal: 92, secure: true, active: true },
      { ssid: "STC-Staff", signal: 71, secure: true, active: false },
      { ssid: "STC-Guest", signal: 58, secure: false, active: false },
      { ssid: "Library 2F", signal: 34, secure: true, active: false },
      { ssid: "Lab-IoT", signal: 18, secure: true, active: false },
    ],
  },
  "/api/robot/unlock": { session: "shot" },
};
window.fetch = async (input: RequestInfo | URL) => {
  const url = typeof input === "string" ? input : input instanceof URL ? input.pathname : input.url;
  const path = new URL(url, location.href).pathname;
  return new Response(JSON.stringify(routes[path] ?? {}), {
    status: 200,
    headers: { "Content-Type": "application/json" },
  });
};

// ---- fake daemon WebSocket
class FakeSocket {
  static instances = 0;
  readyState = 0;
  onopen: ((e: unknown) => void) | null = null;
  onmessage: ((e: { data: string }) => void) | null = null;
  onclose: ((e: unknown) => void) | null = null;
  onerror: ((e: unknown) => void) | null = null;
  constructor(_url: string) {
    // Reconnects after a scripted drop never open (the daemon is "gone").
    if (FakeSocket.instances++ > 0 && scene.dropAfterMs !== undefined) return;
    if (scene.noDaemon) return;
    setTimeout(() => {
      this.readyState = 1;
      this.onopen?.({});
      const push = (m: unknown) => this.onmessage?.({ data: JSON.stringify(m) });
      if (scene.state) push({ type: "state", state: scene.state });
      if (scene.playlist) push({ type: "playlist", items: scene.playlist });
      if (scene.ui) push({ type: "ui", ui: scene.ui });
      if (scene.power) push({ type: "power", ...scene.power });
      if (scene.dropAfterMs !== undefined)
        setTimeout(() => {
          this.readyState = 3;
          this.onclose?.({});
        }, scene.dropAfterMs);
    }, 30);
  }
  send() {}
  close() {}
}
(window as any).WebSocket = FakeSocket;

// ---- scripted interaction
const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));
function byText(text: string): HTMLElement {
  const buttons = [...document.querySelectorAll<HTMLElement>("button")];
  const exact = buttons.find((el) => el.textContent?.trim() === text);
  if (exact) return exact;
  const all = [...document.querySelectorAll<HTMLElement>("button, li, span")];
  const hit = all.find((el) => el.textContent?.trim() === text) ?? all.find((el) => el.textContent?.includes(text));
  if (!hit) throw new Error(`no element with text "${text}"`);
  return hit.closest("button") ?? hit;
}
async function run(steps: Step[]) {
  for (const s of steps) {
    await sleep(s.wait ?? 250);
    if (s.click) byText(s.click).click();
    if (s.css) document.querySelector<HTMLElement>(s.css)?.click();
    if (s.keys) for (const k of s.keys) { byText(k).click(); await sleep(40); }
    if (s.hold) {
      const el = document.querySelector<HTMLElement>(s.hold)!;
      el.dispatchEvent(new PointerEvent("pointerdown", { bubbles: true }));
    }
  }
  document.documentElement.dataset.ready = "1";
}

const { App } = await import("../src/App");
const { StrictMode } = await import("react");
const { createRoot } = await import("react-dom/client");
createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
void run(scene.steps ?? []);

function HEALTH_OK() {
  return [
    { id: "stc_link", label: "STC Link", status: "ok", detail: "เชื่อมต่อแล้ว" },
    { id: "camera", label: "กล้อง", status: "ok", detail: "พร้อมมองหาผู้มาเยือน" },
    { id: "base", label: "ฐานล้อ", status: "ok", detail: "บอร์ดควบคุมล้อพร้อม" },
    { id: "cliff", label: "กันตกพื้นต่างระดับ", status: "ok", detail: "เห็นพื้นทั้งสองฝั่ง" },
    { id: "ultrasonic", label: "เซนเซอร์ระยะหน้า/หลัง", status: "ok", detail: "ทำงานทั้งสองด้าน" },
    { id: "power", label: "ระบบปิดเครื่อง", status: "ok", detail: "พร้อม" },
    { id: "lidar", label: "LiDAR", status: "ok", detail: "สแกนอยู่ 11 รอบ/วินาที" },
  ];
}
