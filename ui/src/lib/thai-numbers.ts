// Captions come from the speech transcript, which spells numbers out in Thai words
// ("สี่พันหนึ่งร้อยบาท"). Visitors read digits faster, so captions show "4,100 บาท".

const DIGITS: Record<string, number> = {
  ศูนย์: 0,
  หนึ่ง: 1,
  เอ็ด: 1,
  สอง: 2,
  ยี่: 2,
  สาม: 3,
  สี่: 4,
  ห้า: 5,
  หก: 6,
  เจ็ด: 7,
  แปด: 8,
  เก้า: 9,
};
const UNITS: Record<string, number> = { สิบ: 10, ร้อย: 100, พัน: 1000, หมื่น: 1e4, แสน: 1e5, ล้าน: 1e6 };

// Longer words first so "สิบ" is not read as something shorter.
const WORDS = [...Object.keys(DIGITS), ...Object.keys(UNITS)].sort((a, b) => b.length - a.length);
const WORD = `(?:${WORDS.join("|")})`;
const RUN = new RegExp(`${WORD}(?: ?${WORD})*(?: ?จุด ?(?:${Object.keys(DIGITS).join("|")})(?: ?(?:${Object.keys(DIGITS).join("|")}))*)?`, "g");
const TOKEN = new RegExp(WORD, "g");

// Thai words that start with a number word but are not numbers.
const NOT_NUMBERS = [
  "สามารถ",
  "สามี",
  "สามัญ",
  "สามัคคี",
  "สามเณร",
  "ห้าม",
  "เก้าอี้",
  "พันธ",
  "หกล้ม",
  "แปดเปื้อน",
];

// A vowel or tone mark right after the match means the word goes on ("สามี").
const CONTINUES = /^[ะ-ฺๅ็-๎]/;
// A leading vowel right before means we are inside another word ("เสี่ยง").
const INSIDE = /[เ-ไ]$/;
// Years and term numbers read better without a thousands comma.
const YEAR_BEFORE = /(?:ปี|พ\.?ศ\.?|ค\.?ศ\.?|ศักราช|ปีการศึกษา|ภาคเรียนที่|ทับ)\s*$/;

/** Reads one run of number words. Returns null when it is not a well-formed number. */
function parse(run: string): number | string | null {
  const [whole, frac] = run.split("จุด").map((s) => s.replace(/ /g, ""));
  const tokens = whole.match(TOKEN) ?? [];
  if (!tokens.length || tokens.join("") !== whole) return null;

  let value: number | string;
  if (tokens.every((t) => t in DIGITS)) {
    if (tokens.some((t) => t === "ยี่" || t === "เอ็ด")) return null;
    // "ศูนย์แปดหนึ่ง" is a phone number or a code: digit by digit.
    value = tokens.length === 1 ? DIGITS[tokens[0]] : tokens.map((t) => DIGITS[t]).join("");
  } else {
    const first = tokens[0] ?? "";
    if (!(first in DIGITS) && first !== "สิบ") return null; // "ร้อยละ", "พันธุ์"
    let high = 0;
    let low = 0;
    let digit: number | null = null;
    let prev = "";
    for (const t of tokens) {
      if (t in DIGITS) {
        if (digit !== null) return null; // two digits in a row with units around
        if (t === "เอ็ด" && !(prev in UNITS)) return null;
        digit = DIGITS[t];
      } else if (t === "ล้าน") {
        high = (high + low + (digit ?? 0)) * 1e6;
        low = 0;
        digit = null;
      } else {
        if (prev === "ยี่" && t !== "สิบ") return null;
        low += (digit ?? 1) * UNITS[t];
        digit = null;
      }
      prev = t;
    }
    if (prev === "ยี่") return null;
    value = high + low + (digit ?? 0);
  }

  if (frac !== undefined) {
    const f = frac.match(TOKEN) ?? [];
    if (!f.length || f.join("") !== frac || f.some((t) => !(t in DIGITS) || t === "ยี่" || t === "เอ็ด")) return null;
    return `${value}.${f.map((t) => DIGITS[t]).join("")}`;
  }
  return value;
}

/** Turns spelled-out Thai numbers in a caption into digits: "สองพันเจ็ดร้อย บาท" -> "2,700 บาท". */
export function numbersToDigits(text: string): string {
  let out = "";
  let last = 0;
  for (const m of text.matchAll(RUN)) {
    const start = m.index;
    const run = m[0].replace(/ +$/, "");
    const before = text.slice(0, start);
    const after = text.slice(start + run.length);
    if (INSIDE.test(before) || CONTINUES.test(after)) continue;
    if (NOT_NUMBERS.some((w) => text.startsWith(w, start))) continue;

    const value = parse(run);
    if (value === null) continue;
    let shown = String(value);
    if (typeof value === "number" && value >= 1000 && !YEAR_BEFORE.test(before)) {
      shown = value.toLocaleString("en-US");
    }
    // Keep digits apart from the Thai words around them.
    const pad = (c: string | undefined) => (c && /[ก-๛]/.test(c) ? " " : "");
    out += text.slice(last, start) + pad(before.at(-1)) + shown + pad(after[0]);
    last = start + run.length;
  }
  out += text.slice(last);
  // "หนึ่ง ทับ หนึ่ง" was read out as a class ("ปวช. 1/1").
  return out.replace(/(\d)\s*ทับ\s*(\d)/g, "$1/$2");
}
