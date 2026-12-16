import { useCallback, useEffect, useState } from "react";
import { api, type HealthCheck, type UiState } from "../daemon";
import { Keyboard } from "./inputs";

// ---------------------------------------------------------------- health

const STATUS_TEXT: Record<HealthCheck["status"], string> = {
  ok: "พร้อม",
  warn: "ควรตรวจสอบ",
  fail: "มีปัญหา",
  off: "ไม่ได้ใช้",
};

export function HealthList({ refreshMs = 2000 }: { refreshMs?: number }) {
  const [checks, setChecks] = useState<HealthCheck[] | null>(null);
  useEffect(() => {
    let alive = true;
    const load = () =>
      api<{ checks: HealthCheck[] }>("/api/robot/health")
        .then((h) => alive && setChecks(h.checks))
        .catch(() => {});
    load();
    const timer = setInterval(load, refreshMs);
    return () => {
      alive = false;
      clearInterval(timer);
    };
  }, [refreshMs]);

  if (!checks) return <p className="muted">กำลังตรวจ…</p>;
  return (
    <ul className="health">
      {checks.map((c) => (
        <li key={c.id} data-status={c.status}>
          <span className="health__dot" aria-hidden />
          <span className="health__label">{c.label}</span>
          <span className="health__detail">{c.status === "ok" ? c.detail : `${STATUS_TEXT[c.status]} · ${c.detail}`}</span>
        </li>
      ))}
    </ul>
  );
}

/** Plays a short chime through the same path the agent's voice uses (volume included). */
export function SpeakerTest({ volume }: { volume: number }) {
  const play = () => {
    const ctx = new AudioContext();
    const gain = ctx.createGain();
    gain.connect(ctx.destination);
    [660, 880, 1320].forEach((f, i) => {
      const osc = ctx.createOscillator();
      const t = ctx.currentTime + i * 0.18;
      osc.frequency.value = f;
      osc.connect(gain);
      gain.gain.setValueAtTime(0.0001, t);
      gain.gain.exponentialRampToValueAtTime(0.4 * Math.max(0.01, volume), t + 0.02);
      gain.gain.exponentialRampToValueAtTime(0.0001, t + 0.16);
      osc.start(t);
      osc.stop(t + 0.17);
    });
    setTimeout(() => void ctx.close(), 1200);
  };
  return <button className="button button--ghost" onClick={play}>ทดสอบลำโพง</button>;
}

// ---------------------------------------------------------------- pairing

export function PairingPanel({ ui, onDone }: { ui: UiState; onDone?: () => void }) {
  const [error, setError] = useState<string | null>(null);
  const pairing = ui.pairing;

  useEffect(() => {
    if (ui.paired) return;
    api("/api/robot/pairing", { body: {} }).catch((e) => setError(e.message));
  }, [ui.paired]);

  if (ui.paired) {
    return (
      <div className="panel-center">
        <p className="big-check" aria-hidden>✓</p>
        <h3>เชื่อมต่อ STC Link แล้ว</h3>
        {onDone && <button className="button" onClick={onDone}>ต่อไป</button>}
      </div>
    );
  }
  if (pairing?.state === "paired") {
    return (
      <div className="panel-center">
        <p className="big-check" aria-hidden>✓</p>
        <h3>จับคู่สำเร็จ{pairing.robotName ? ` · ${pairing.robotName}` : ""}</h3>
        <p className="muted">กำลังเริ่มระบบใหม่…</p>
      </div>
    );
  }
  const code = pairing?.code;
  return (
    <div className="panel-center">
      <p className="muted">ใน STC Link ไปที่ หุ่นยนต์ › เพิ่มหุ่นยนต์ แล้วพิมพ์รหัสนี้</p>
      <p className="pair-code" aria-live="polite">
        {code ? `${code.slice(0, 3)} ${code.slice(3)}` : "··· ···"}
      </p>
      <p className="muted">
        {pairing?.state === "error" || error
          ? pairing?.error ?? error
          : code
            ? `รหัสใช้ได้อีก ${Math.ceil((pairing?.expiresIn ?? 0) / 60)} นาที · รอการยืนยัน…`
            : "กำลังขอรหัส…"}
      </p>
    </div>
  );
}

// ---------------------------------------------------------------- Wi-Fi

interface Network {
  ssid: string;
  signal: number;
  secure: boolean;
  active: boolean;
}

function Bars({ signal }: { signal: number }) {
  const n = signal > 75 ? 4 : signal > 50 ? 3 : signal > 25 ? 2 : 1;
  return (
    <span className="bars" aria-label={`สัญญาณ ${signal}%`}>
      {[1, 2, 3, 4].map((i) => <i key={i} data-on={i <= n} />)}
    </span>
  );
}

export function WifiPanel({ onConnected }: { onConnected?: () => void }) {
  const [networks, setNetworks] = useState<Network[] | null>(null);
  const [available, setAvailable] = useState(true);
  const [picked, setPicked] = useState<Network | null>(null);
  const [password, setPassword] = useState("");
  const [show, setShow] = useState(false);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);

  const scan = useCallback(() => {
    setNetworks(null);
    api<{ available: boolean; networks: Network[]; error?: string }>("/api/robot/wifi")
      .then((r) => {
        setAvailable(r.available);
        setNetworks(r.networks);
        if (r.error) setMessage(r.error);
      })
      .catch((e) => {
        setNetworks([]);
        setMessage(e.message);
      });
  }, []);
  useEffect(scan, [scan]);

  const connect = async (net: Network, pw: string) => {
    setBusy(true);
    setMessage(null);
    try {
      await api("/api/robot/wifi", { body: { ssid: net.ssid, password: pw } });
      setPicked(null);
      setPassword("");
      scan();
      onConnected?.();
    } catch (e) {
      setMessage((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  if (!available) return <p className="muted">เครื่องนี้ตั้งค่า Wi-Fi จากหน้าจอไม่ได้</p>;

  if (picked) {
    return (
      <div className="wifi-join">
        <h3>{picked.ssid}</h3>
        <div className="field">
          <span className="field__value">{show ? password : "•".repeat(password.length) || " "}</span>
          <button className="link-button" onClick={() => setShow((s) => !s)}>{show ? "ซ่อน" : "แสดง"}</button>
        </div>
        {message && <p className="error-text">{message}</p>}
        <Keyboard onKey={(k) => setPassword((p) => p + k)} onBackspace={() => setPassword((p) => p.slice(0, -1))} />
        <div className="row-buttons">
          <button className="button button--ghost" onClick={() => { setPicked(null); setPassword(""); setMessage(null); }}>
            ย้อนกลับ
          </button>
          <button className="button" disabled={busy || password.length < 8} onClick={() => connect(picked, password)}>
            {busy ? "กำลังเชื่อมต่อ…" : "เชื่อมต่อ"}
          </button>
        </div>
      </div>
    );
  }

  return (
    <div className="wifi">
      {message && <p className="error-text">{message}</p>}
      {!networks ? (
        <p className="muted">กำลังค้นหาเครือข่าย…</p>
      ) : networks.length === 0 ? (
        <p className="muted">ไม่พบเครือข่าย</p>
      ) : (
        <ul className="list">
          {networks.map((n) => (
            <li key={n.ssid}>
              <button
                className="list__row"
                disabled={busy || n.active}
                onClick={() => (n.secure ? setPicked(n) : connect(n, ""))}
              >
                <span className="list__main">{n.ssid}</span>
                <span className="list__side">
                  {n.active ? "เชื่อมต่ออยู่" : n.secure ? "🔒" : ""}
                  <Bars signal={n.signal} />
                </span>
              </button>
            </li>
          ))}
        </ul>
      )}
      <button className="link-button" onClick={scan}>ค้นหาใหม่</button>
    </div>
  );
}

// ---------------------------------------------------------------- Bluetooth speaker

interface Speaker {
  mac: string;
  name: string;
  paired: boolean;
  connected: boolean;
}

export function BluetoothPanel() {
  const [devices, setDevices] = useState<Speaker[] | null>(null);
  const [available, setAvailable] = useState(true);
  const [scanning, setScanning] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);

  const load = useCallback((scan: boolean) => {
    if (scan) setScanning(true);
    api<{ available: boolean; devices: Speaker[]; error?: string }>(`/api/robot/bluetooth${scan ? "?scan=1" : ""}`)
      .then((r) => {
        setAvailable(r.available);
        setDevices(r.devices);
        if (r.error) setMessage(r.error);
      })
      .catch((e) => {
        setDevices((d) => d ?? []);
        setMessage((e as Error).message);
      })
      .finally(() => setScanning(false));
  }, []);
  useEffect(() => load(false), [load]);

  const act = async (dev: Speaker, action: "connect" | "disconnect" | "forget") => {
    setBusy(dev.mac);
    setMessage(null);
    try {
      const r = await api<{ message: string }>("/api/robot/bluetooth", { body: { mac: dev.mac, action } });
      setMessage(r.message);
      load(false);
    } catch (e) {
      setMessage((e as Error).message);
    } finally {
      setBusy(null);
    }
  };

  if (!available) return <p className="muted">เครื่องนี้ไม่มีบลูทูธ</p>;

  return (
    <div className="wifi">
      <p className="muted small">เปิดลำโพงให้อยู่ในโหมดจับคู่ แล้วกด “ค้นหาลำโพง” เมื่อต่อแล้ว เสียงของหุ่นจะออกที่ลำโพงนั้น และหุ่นจะต่อให้เองเมื่อเปิดลำโพงครั้งต่อไป</p>
      {message && <p className="error-text">{message}</p>}
      {!devices ? (
        <p className="muted">กำลังโหลด…</p>
      ) : devices.length === 0 ? (
        <p className="muted">{scanning ? "กำลังค้นหา…" : "ยังไม่พบลำโพง"}</p>
      ) : (
        <ul className="list">
          {devices.map((d) => (
            <li key={d.mac}>
              <div className="list__row">
                <span className="list__main">{d.name}</span>
                <span className="list__side">
                  {busy === d.mac ? (
                    "กำลังดำเนินการ…"
                  ) : d.connected ? (
                    <>
                      เชื่อมต่ออยู่
                      <button className="link-button" disabled={!!busy} onClick={() => act(d, "disconnect")}>ตัดการเชื่อมต่อ</button>
                    </>
                  ) : (
                    <>
                      <button className="link-button" disabled={!!busy} onClick={() => act(d, "connect")}>เชื่อมต่อ</button>
                      {d.paired && (
                        <button className="link-button" disabled={!!busy} onClick={() => act(d, "forget")}>ลืม</button>
                      )}
                    </>
                  )}
                </span>
              </div>
            </li>
          ))}
        </ul>
      )}
      <button className="link-button" disabled={scanning || !!busy} onClick={() => load(true)}>
        {scanning ? "กำลังค้นหา… (ประมาณ 10 วินาที)" : "ค้นหาลำโพง"}
      </button>
    </div>
  );
}
