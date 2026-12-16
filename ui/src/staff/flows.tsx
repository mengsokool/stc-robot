import { useEffect, useRef, useState } from "react";
import { api, lock, unlock, type PowerState, type UiState, type WorkMode } from "../daemon";
import { RobotFace } from "../RobotFace";
import { PinPad } from "./inputs";
import { BluetoothPanel, HealthList, PairingPanel, SpeakerTest, WifiPanel } from "./panels";

// ---------------------------------------------------------------- splash

export function Splash({ text = "กำลังเริ่มระบบ" }: { text?: string }) {
  return (
    <div className="splash">
      <div className="stage-bg" aria-hidden />
      <RobotFace className="splash__face" mode="preparing" speakLevel={0} listenLevel={0} />
      <p className="splash__text">{text}<span className="dots" aria-hidden /></p>
    </div>
  );
}

// ---------------------------------------------------------------- first-time setup

const STEPS = ["Wi-Fi", "STC Link", "PIN", "ตรวจเครื่อง"] as const;
const STEP_KEY = "stc-robot.setup-step";

export function SetupWizard({ ui }: { ui: UiState }) {
  // -1 = welcome. Remembered for this browser session, so a reload carries on where it was.
  const [step, setStep] = useState(() => Number(sessionStorage.getItem(STEP_KEY) ?? -1));
  useEffect(() => sessionStorage.setItem(STEP_KEY, String(step)), [step]);
  const [pinFirst, setPinFirst] = useState<string | null>(null);
  const [pinError, setPinError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [finishError, setFinishError] = useState<string | null>(null);

  // Which way we're moving, so a finished step is skipped in that direction.
  const dir = useRef<1 | -1>(1);
  const next = () => {
    dir.current = 1;
    setStep((s) => s + 1);
  };
  const back = () => {
    dir.current = -1;
    setPinFirst(null);
    setPinError(null);
    setFinishError(null);
    setStep((s) => s - 1);
  };

  // Skip what's already done (e.g. token from the installer, PIN set before a restart),
  // going forward or back. A set PIN is changed from the staff menu, not here.
  useEffect(() => {
    const done =
      (step === 0 && !ui.wifiAvailable) || (step === 1 && ui.paired) || (step === 2 && ui.hasPin);
    if (done) setStep((s) => s + dir.current);
  }, [step, ui.wifiAvailable, ui.paired, ui.hasPin]);

  const savePin = async (pin: string) => {
    if (!pinFirst) {
      setPinFirst(pin);
      setPinError(null);
      return;
    }
    if (pin !== pinFirst) {
      setPinFirst(null);
      setPinError("PIN ไม่ตรงกัน เริ่มใหม่อีกครั้ง");
      return;
    }
    setBusy(true);
    try {
      await api("/api/robot/pin", { body: { pin } });
      next();
    } catch (e) {
      setPinFirst(null);
      setPinError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const finish = async () => {
    setBusy(true);
    try {
      await api("/api/robot/setup-done", { body: {} });
      sessionStorage.removeItem(STEP_KEY);
    } catch (e) {
      setFinishError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  if (step < 0) {
    return (
      <div className="screen screen--center">
        <div className="stage-bg" aria-hidden />
        <RobotFace className="welcome__face" mode="idle" speakLevel={0} listenLevel={0} />
        <h1 className="headline">สวัสดี มาตั้งค่าหุ่นยนต์กัน</h1>
        <p className="lead">ใช้เวลาประมาณ 3 นาที ทำครั้งเดียว</p>
        <button className="button button--big" onClick={next}>เริ่มตั้งค่า</button>
      </div>
    );
  }

  return (
    <div className="screen">
      <div className="wizard-top">
        <button className="back-button" onClick={back} disabled={busy}>
          <svg viewBox="0 0 24 24" aria-hidden><path d="M15 5l-7 7 7 7" /></svg>
          ย้อนกลับ
        </button>
        <header className="steps" aria-label="ขั้นตอน">
          {STEPS.map((label, i) => (
            <span key={label} data-state={i < step ? "done" : i === step ? "now" : "todo"}>
              <i>{i < step ? "✓" : i + 1}</i>
              {label}
            </span>
          ))}
        </header>
      </div>

      <section className="screen__body">
        {step === 0 && (
          <>
            <h2 className="title">เชื่อมต่อ Wi-Fi</h2>
            <WifiPanel onConnected={next} />
            <div className="screen__footer">
              <button className="button button--ghost" onClick={next}>ต่อไป</button>
            </div>
          </>
        )}
        {step === 1 && (
          <>
            <h2 className="title">จับคู่กับ STC Link</h2>
            <PairingPanel ui={ui} onDone={next} />
            <div className="screen__footer">
              <button className="link-button" onClick={next}>ข้ามไปก่อน</button>
            </div>
          </>
        )}
        {step === 2 && (
          <PinPad
            title={pinFirst ? "ใส่ PIN อีกครั้ง" : "ตั้ง PIN เจ้าหน้าที่"}
            hint={pinFirst ? "ยืนยันให้ตรงกับครั้งแรก" : "ตัวเลข 4–6 หลัก ใช้เข้าเมนูตั้งค่าและปิดเครื่อง"}
            error={pinError}
            busy={busy}
            onSubmit={savePin}
          />
        )}
        {step === 3 && (
          <>
            <h2 className="title">ตรวจความพร้อมของเครื่อง</h2>
            <HealthList />
            {finishError && <p className="error-text">{finishError}</p>}
            <div className="screen__footer">
              <SpeakerTest volume={ui.volume} />
              <button className="button" disabled={busy} onClick={finish}>เสร็จสิ้น</button>
            </div>
          </>
        )}
      </section>
    </div>
  );
}

// ---------------------------------------------------------------- mode chooser

const AUTO_PICK_SECONDS = 10;

const ICONS = {
  // Standing at a spot: a figure on a location ring.
  stationary: (
    <svg viewBox="0 0 64 64" aria-hidden>
      <circle cx="32" cy="14" r="6" />
      <path d="M32 22v20M22 30h20M32 42l-7 10M32 42l7 10" />
      <ellipse cx="32" cy="56" rx="16" ry="4" />
    </svg>
  ),
  // Walking around: a winding path with an arrow.
  roam: (
    <svg viewBox="0 0 64 64" aria-hidden>
      <path d="M10 52c10 0 10-14 20-14s10 14 20 0 4-24-8-24" />
      <path d="M36 8l6 6-6 6" />
      <circle cx="10" cy="52" r="3" />
    </svg>
  ),
};

export function ModeChooser({ ui }: { ui: UiState }) {
  const preferred: WorkMode = ui.mode === "roam" && ui.roamReady ? "roam" : "stationary";
  const [left, setLeft] = useState(AUTO_PICK_SECONDS);
  const [auto, setAuto] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const picked = useRef(false);

  const choose = async (mode: WorkMode) => {
    if (picked.current) return;
    picked.current = true;
    try {
      await api("/api/robot/mode", { body: { mode } });
    } catch (e) {
      picked.current = false;
      setError((e as Error).message);
    }
  };

  useEffect(() => {
    if (!auto) return;
    if (left <= 0) {
      void choose(preferred);
      return;
    }
    const t = setTimeout(() => setLeft((s) => s - 1), 1000);
    return () => clearTimeout(t);
  }, [auto, left]); // eslint-disable-line react-hooks/exhaustive-deps

  const card = (mode: "stationary" | "roam", title: string, text: string, disabledReason?: string | null) => (
    <button
      className="mode-card"
      data-preferred={auto && preferred === mode}
      disabled={!!disabledReason}
      onClick={(e) => {
        e.stopPropagation();
        void choose(mode);
      }}
    >
      <span className="mode-card__icon">{ICONS[mode]}</span>
      <strong>{title}</strong>
      <span>{disabledReason ?? text}</span>
      {auto && preferred === mode && (
        <svg className="mode-card__ring" viewBox="0 0 100 100" aria-hidden>
          <circle cx="50" cy="50" r="46" pathLength={100} style={{ animationDuration: `${AUTO_PICK_SECONDS}s` }} />
        </svg>
      )}
    </button>
  );

  return (
    <div className="screen screen--center" onClick={() => setAuto(false)}>
      <div className="stage-bg" aria-hidden />
      <h1 className="headline">วันนี้ให้หุ่นยนต์ทำงานแบบไหน</h1>
      <div className="mode-cards">
        {card("stationary", "ยืนประจำจุด", "โชว์โปสเตอร์ ทักทายคนที่เดินเข้ามา")}
        {card("roam", "เดินรอบพื้นที่", "เดินไปเรื่อย ๆ เจอคนแล้วหยุดคุย", ui.roamReady ? null : ui.roamReason)}
      </div>
      <p className="lead">
        {error ?? (auto ? `เลือก${preferred === "roam" ? "เดินรอบพื้นที่" : "ยืนประจำจุด"}ให้อัตโนมัติใน ${left} วินาที` : "แตะเพื่อเลือก")}
      </p>
    </div>
  );
}

// ---------------------------------------------------------------- staff menu

const MODE_LABELS: Record<WorkMode, string> = {
  stationary: "ยืนประจำจุด",
  roam: "เดินรอบพื้นที่",
  pause: "พักงาน",
};
const MENU_IDLE_MS = 60_000;
const HOLD_MS = 2000;

/** Tiny gear in the corner: hold it to open the PIN pad. */
export function GearButton({ onOpen }: { onOpen: () => void }) {
  const [holding, setHolding] = useState(false);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const start = (e: React.PointerEvent) => {
    e.stopPropagation();
    setHolding(true);
    timer.current = setTimeout(() => {
      setHolding(false);
      onOpen();
    }, HOLD_MS);
  };
  const cancel = () => {
    if (timer.current) clearTimeout(timer.current);
    setHolding(false);
  };
  return (
    <button
      className="gear"
      data-holding={holding}
      aria-label="ตั้งค่า (กดค้าง)"
      onPointerDown={start}
      onPointerUp={cancel}
      onPointerLeave={cancel}
      onPointerCancel={cancel}
      onClick={(e) => e.stopPropagation()}
      onContextMenu={(e) => e.preventDefault()}
    >
      <svg viewBox="0 0 24 24" aria-hidden>
        <path d="M12 8.5a3.5 3.5 0 1 0 0 7 3.5 3.5 0 0 0 0-7Zm8.2 4.7-1.7-.3a6.8 6.8 0 0 1-.6 1.5l1 1.4-1.4 1.4-1.4-1a6.8 6.8 0 0 1-1.5.6l-.3 1.7h-2l-.3-1.7a6.8 6.8 0 0 1-1.5-.6l-1.4 1-1.4-1.4 1-1.4a6.8 6.8 0 0 1-.6-1.5l-1.7-.3v-2l1.7-.3c.1-.5.3-1 .6-1.5l-1-1.4 1.4-1.4 1.4 1c.5-.3 1-.5 1.5-.6l.3-1.7h2l.3 1.7c.5.1 1 .3 1.5.6l1.4-1 1.4 1.4-1 1.4c.3.5.5 1 .6 1.5l1.7.3v2Z" />
      </svg>
      {holding && (
        <svg className="gear__ring" viewBox="0 0 100 100" aria-hidden>
          <circle cx="50" cy="50" r="46" pathLength={100} style={{ animationDuration: `${HOLD_MS}ms` }} />
        </svg>
      )}
    </button>
  );
}

type Page = "main" | "wifi" | "bluetooth" | "stc" | "health" | "advanced" | "pin";

export function StaffMenu({ ui, onClose }: { ui: UiState; onClose: () => void }) {
  const [unlocked, setUnlocked] = useState(false);
  const [pinError, setPinError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [page, setPage] = useState<Page>("main");
  const [confirm, setConfirm] = useState<"shutdown" | "reboot" | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [volume, setVolume] = useState(ui.volume);
  const idle = useRef<ReturnType<typeof setTimeout> | null>(null);

  const close = () => {
    void lock();
    onClose();
  };
  const poke = () => {
    if (idle.current) clearTimeout(idle.current);
    idle.current = setTimeout(close, MENU_IDLE_MS);
  };
  useEffect(() => {
    poke();
    return () => {
      if (idle.current) clearTimeout(idle.current);
    };
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  const tryUnlock = async (pin: string) => {
    setBusy(true);
    try {
      await unlock(pin);
      setUnlocked(true);
      setPinError(null);
    } catch (e) {
      setPinError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const run = async (fn: () => Promise<unknown>, ok?: string) => {
    setMessage(null);
    try {
      await fn();
      if (ok) setMessage(ok);
    } catch (e) {
      setMessage((e as Error).message);
    }
  };

  const setMode = (mode: WorkMode) => run(() => api("/api/robot/mode", { body: { mode } }));
  const saveVolume = (v: number) => {
    setVolume(v);
    void api("/api/robot/volume", { body: { volume: v } }).catch(() => {});
  };
  const power = (action: "shutdown" | "reboot") =>
    run(async () => {
      await api("/api/robot/power", { body: { action } });
      onClose(); // the power screen takes over
    });

  const back = (title: string) => (
    <header className="menu__head">
      <button className="link-button" onClick={() => setPage("main")}>‹ กลับ</button>
      <h2>{title}</h2>
      <span />
    </header>
  );

  return (
    <div className="menu" onPointerDown={poke} onClick={(e) => e.stopPropagation()}>
      {!unlocked ? (
        <PinPad
          title="ใส่ PIN เจ้าหน้าที่"
          error={pinError}
          busy={busy}
          onSubmit={tryUnlock}
          onCancel={close}
        />
      ) : (
        <div className="menu__sheet">
          {page === "main" && (
            <>
              <header className="menu__head">
                <span />
                <h2>ตั้งค่า</h2>
                <button className="icon-button" onClick={close} aria-label="ปิด">✕</button>
              </header>

              <div className="menu__power">
                <button className="button button--danger button--big" onClick={() => setConfirm("shutdown")}>
                  ⏻ ปิดเครื่อง
                </button>
                <button className="button button--ghost button--big" onClick={() => setConfirm("reboot")}>
                  ↻ รีสตาร์ต
                </button>
              </div>

              <h3 className="menu__label">โหมดการทำงาน</h3>
              <div className="segmented" role="radiogroup">
                {(["stationary", "roam", "pause"] as WorkMode[]).map((m) => (
                  <button
                    key={m}
                    role="radio"
                    aria-checked={ui.mode === m}
                    data-on={ui.mode === m}
                    disabled={m === "roam" && !ui.roamReady}
                    onClick={() => setMode(m)}
                  >
                    {MODE_LABELS[m]}
                  </button>
                ))}
              </div>
              {!ui.roamReady && <p className="muted small">เดินรอบพื้นที่ใช้ไม่ได้: {ui.roamReason}</p>}
              {ui.mode === "pause" && <p className="muted small">พักงาน: โชว์โปสเตอร์อย่างเดียว ไม่ทักทาย ไม่เดิน</p>}

              <h3 className="menu__label">ระดับเสียง</h3>
              <div className="volume">
                <input
                  type="range"
                  min={0}
                  max={100}
                  value={Math.round(volume * 100)}
                  onChange={(e) => saveVolume(Number(e.target.value) / 100)}
                />
                <span>{Math.round(volume * 100)}%</span>
                <SpeakerTest volume={volume} />
              </div>

              <ul className="list list--nav">
                <li><button className="list__row" onClick={() => setPage("wifi")}><span className="list__main">Wi-Fi</span><span className="list__side">›</span></button></li>
                <li><button className="list__row" onClick={() => setPage("bluetooth")}><span className="list__main">ลำโพงบลูทูธ</span><span className="list__side">›</span></button></li>
                <li><button className="list__row" onClick={() => setPage("stc")}><span className="list__main">STC Link</span><span className="list__side">{ui.paired ? "เชื่อมต่อแล้ว" : "ยังไม่จับคู่"} ›</span></button></li>
                <li><button className="list__row" onClick={() => setPage("health")}><span className="list__main">ตรวจความพร้อมของเครื่อง</span><span className="list__side">›</span></button></li>
                <li><button className="list__row" onClick={() => setPage("advanced")}><span className="list__main">ขั้นสูง</span><span className="list__side">›</span></button></li>
              </ul>
              {message && <p className="error-text">{message}</p>}
            </>
          )}

          {page === "wifi" && (<>{back("Wi-Fi")}<WifiPanel /></>)}
          {page === "bluetooth" && (<>{back("ลำโพงบลูทูธ")}<BluetoothPanel /></>)}
          {page === "stc" && (<>{back("STC Link")}<PairingPanel ui={ui} /></>)}
          {page === "health" && (<>{back("ตรวจความพร้อมของเครื่อง")}<HealthList /></>)}
          {page === "advanced" && (
            <>
              {back("ขั้นสูง")}
              <ul className="list list--nav">
                <li><button className="list__row" onClick={() => setPage("pin")}><span className="list__main">เปลี่ยน PIN</span><span className="list__side">›</span></button></li>
                <li>
                  <button
                    className="list__row"
                    onClick={() => run(() => api("/api/robot/estop", { body: { on: false } }), "ปลดหยุดฉุกเฉินแล้ว")}
                  >
                    <span className="list__main">ปลดหยุดฉุกเฉิน</span>
                    <span className="list__side">ให้ล้อกลับมาทำงาน</span>
                  </button>
                </li>
              </ul>
              {message && <p className="muted">{message}</p>}
              <p className="muted small">เวอร์ชัน {ui.version}</p>
            </>
          )}
          {page === "pin" && (
            <ChangePin onDone={(ok) => { setPage("main"); setMessage(ok ? "เปลี่ยน PIN แล้ว" : null); }} />
          )}
        </div>
      )}

      {confirm && (
        <div className="dialog" role="alertdialog" aria-modal>
          <div className="dialog__box">
            <h2>{confirm === "shutdown" ? "ปิดเครื่องหุ่นยนต์ใช่ไหม?" : "รีสตาร์ตหุ่นยนต์ใช่ไหม?"}</h2>
            <p>
              {confirm === "shutdown"
                ? "หุ่นยนต์จะหยุดทำงานและตัดไฟทั้งหมด เปิดใหม่ด้วยปุ่มเปิดเครื่อง"
                : "หุ่นยนต์จะหยุดทำงานประมาณ 1 นาที แล้วกลับมาเอง"}
            </p>
            <div className="row-buttons">
              <button className="button button--ghost" onClick={() => setConfirm(null)}>ยกเลิก</button>
              <button
                className={confirm === "shutdown" ? "button button--danger" : "button"}
                onClick={() => { const a = confirm; setConfirm(null); void power(a); }}
              >
                {confirm === "shutdown" ? "ปิดเครื่อง" : "รีสตาร์ต"}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

function ChangePin({ onDone }: { onDone: (ok: boolean) => void }) {
  const [first, setFirst] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const submit = async (pin: string) => {
    if (!first) return setFirst(pin);
    if (pin !== first) {
      setFirst(null);
      return setError("PIN ไม่ตรงกัน เริ่มใหม่อีกครั้ง");
    }
    try {
      await api("/api/robot/pin", { body: { pin } });
      onDone(true);
    } catch (e) {
      setFirst(null);
      setError((e as Error).message);
    }
  };
  return (
    <PinPad
      title={first ? "ใส่ PIN ใหม่อีกครั้ง" : "ตั้ง PIN ใหม่"}
      hint="ตัวเลข 4–6 หลัก"
      error={error}
      onSubmit={submit}
      onCancel={() => onDone(false)}
    />
  );
}

// ---------------------------------------------------------------- power

export function PowerScreen({ power, daemonConnected }: { power: PowerState; daemonConnected: boolean }) {
  const shutdown = power.state === "shutting_down";
  const [tick, setTick] = useState(0);
  useEffect(() => {
    const t = setInterval(() => setTick((n) => n + 1), 700);
    return () => clearInterval(t);
  }, []);

  if (!daemonConnected && tick > 2) {
    return (
      <div className="power power--off">
        <p>{shutdown ? "ปิดเครื่องแล้ว" : "กำลังเริ่มใหม่…"}</p>
        {shutdown && <span>ไฟจะดับภายในไม่กี่วินาที</span>}
      </div>
    );
  }
  const steps = ["หยุดเดิน", "จบการสนทนา", "บันทึกข้อมูล", shutdown ? "ปิดระบบ" : "เริ่มระบบใหม่"];
  return (
    <div className="power">
      <h1 className="headline">{shutdown ? "กำลังปิดเครื่อง" : "กำลังรีสตาร์ต"}</h1>
      <ol className="power__steps">
        {steps.map((s, i) => {
          const state = i < Math.min(tick, 3) ? "done" : i === Math.min(tick, 3) ? "now" : "todo";
          return (
            <li key={s} data-state={state}>
              <i aria-hidden>{state === "done" ? "✓" : ""}</i>
              {s}
            </li>
          );
        })}
      </ol>
      <p className="muted">อย่าเพิ่งถอดปลั๊กหรือกดปุ่มเครื่อง</p>
    </div>
  );
}
