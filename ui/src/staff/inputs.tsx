import { useState } from "react";

/** Big numeric keypad with dots: for the staff PIN. */
export function PinPad({
  length = 6,
  minLength = 4,
  title,
  hint,
  error,
  busy,
  onSubmit,
  onCancel,
}: {
  length?: number;
  minLength?: number;
  title: string;
  hint?: string;
  error?: string | null;
  busy?: boolean;
  onSubmit: (pin: string) => void;
  onCancel?: () => void;
}) {
  const [pin, setPin] = useState("");
  const press = (d: string) => !busy && setPin((p) => (p.length < length ? p + d : p));
  const submit = () => {
    if (pin.length >= minLength && !busy) {
      onSubmit(pin);
      setPin("");
    }
  };
  return (
    <div className="pinpad">
      <h2 className="pinpad__title">{title}</h2>
      {hint && <p className="pinpad__hint">{hint}</p>}
      <div className="pinpad__dots" data-error={!!error}>
        {Array.from({ length }, (_, i) => (
          <span key={i} data-on={i < pin.length} data-optional={i >= minLength} />
        ))}
      </div>
      <p className="pinpad__error" role="alert">{error ?? " "}</p>
      <div className="pinpad__keys">
        {["1", "2", "3", "4", "5", "6", "7", "8", "9"].map((d) => (
          <button key={d} onClick={() => press(d)}>{d}</button>
        ))}
        <button className="pinpad__aux" onClick={() => setPin((p) => p.slice(0, -1))} aria-label="ลบ">⌫</button>
        <button onClick={() => press("0")}>0</button>
        <button className="pinpad__ok" disabled={pin.length < minLength || busy} onClick={submit} aria-label="ตกลง">
          ✓
        </button>
      </div>
      {onCancel && (
        <button className="link-button" onClick={onCancel}>ยกเลิก</button>
      )}
    </div>
  );
}

const ROWS = {
  lower: ["1234567890", "qwertyuiop", "asdfghjkl", "zxcvbnm"],
  upper: ["1234567890", "QWERTYUIOP", "ASDFGHJKL", "ZXCVBNM"],
  symbols: ["1234567890", "!@#$%^&*()", "-_=+[]{};:", "'\",.<>/?\\|~`"],
};

/** On-screen keyboard for Wi-Fi passwords (the kiosk has no system keyboard). */
export function Keyboard({ onKey, onBackspace }: { onKey: (k: string) => void; onBackspace: () => void }) {
  const [layout, setLayout] = useState<keyof typeof ROWS>("lower");
  return (
    <div className="keyboard">
      {ROWS[layout].map((row, r) => (
        <div className="keyboard__row" key={r}>
          {r === 3 && layout !== "symbols" && (
            <button className="keyboard__wide" onClick={() => setLayout(layout === "lower" ? "upper" : "lower")}>
              {layout === "upper" ? "⇩" : "⇧"}
            </button>
          )}
          {[...row].map((k) => (
            <button key={k} onClick={() => onKey(k)}>{k}</button>
          ))}
          {r === 3 && <button className="keyboard__wide" onClick={onBackspace} aria-label="ลบ">⌫</button>}
        </div>
      ))}
      <div className="keyboard__row">
        <button className="keyboard__wide" onClick={() => setLayout(layout === "symbols" ? "lower" : "symbols")}>
          {layout === "symbols" ? "abc" : "#+="}
        </button>
        <button className="keyboard__space" onClick={() => onKey(" ")}>เว้นวรรค</button>
      </div>
    </div>
  );
}
