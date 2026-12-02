import type { PlaylistItem, PowerState, RobotState, UiState } from "../src/daemon";

export interface Step {
  wait?: number; // ms before this step
  click?: string; // button text
  css?: string; // or a selector to click
  keys?: string[]; // several buttons in a row (PIN pad, keyboard)
  hold?: string; // pointerdown on this selector (gear: hold to open)
}

export interface Scene {
  title: string; // caption for the report
  ui?: UiState;
  state?: RobotState;
  playlist?: PlaylistItem[];
  power?: PowerState;
  live?: Record<string, unknown>;
  health?: unknown[];
  setupStep?: number;
  noDaemon?: boolean;
  dropAfterMs?: number;
  steps?: Step[];
  budget?: number; // virtual ms to run before the screenshot
}

const UI: UiState = {
  setupDone: true,
  hasPin: true,
  paired: true,
  mode: "stationary",
  awaitingChoice: false,
  menuOpen: false,
  volume: 0.7,
  roamReady: true,
  roamReason: null,
  pinLockedSeconds: 0,
  pairing: null,
  wifiAvailable: true,
  version: "0.1.0",
};
const SETUP: UiState = { ...UI, setupDone: false, hasPin: false, paired: false };

const STATE: RobotState = {
  mode: "signage",
  personPresent: false,
  sessionActive: false,
  modeSeconds: 42,
  faces: 0,
  presenceError: null,
  robotMode: "stationary",
  roam: { active: false, reason: null },
  power: null,
};
const SEEN: RobotState = { ...STATE, personPresent: true, faces: 1 };
const TALK: RobotState = { ...STATE, mode: "conversation", personPresent: true, sessionActive: true, faces: 1 };

const POSTERS: PlaylistItem[] = [
  { id: "p1", name: "รับสมัคร", type: "image", url: "/shots/posters/admission.svg", durationSeconds: 8 },
  { id: "p2", name: "Open House", type: "image", url: "/shots/posters/openhouse.svg", durationSeconds: 8 },
  { id: "p3", name: "ทุน", type: "image", url: "/shots/posters/scholarship.svg", durationSeconds: 8 },
];

const PIN = ["1", "2", "3", "4"];
const openMenu: Step[] = [
  { wait: 400, hold: ".gear" },
  { wait: 2300, keys: PIN },
  { css: ".pinpad__ok" },
];

export const SCENES: Record<string, Scene> = {
  "01-splash": { title: "หน้าเริ่มระบบ (รอระบบหุ่นยนต์พร้อม)", noDaemon: true, budget: 1500 },

  "02-setup-welcome": { title: "ตั้งค่าครั้งแรก: หน้าต้อนรับ", ui: SETUP, setupStep: -1 },
  "03-setup-wifi": { title: "ตั้งค่าครั้งแรก ขั้นที่ 1: เลือก Wi-Fi", ui: SETUP, setupStep: 0 },
  "04-setup-wifi-password": {
    title: "ตั้งค่าครั้งแรก ขั้นที่ 1: ใส่รหัส Wi-Fi ด้วยแป้นพิมพ์บนจอ",
    ui: SETUP,
    setupStep: 0,
    steps: [{ wait: 300, click: "STC-Staff" }, { keys: ["s", "t", "c", "2", "0", "2", "6"] }],
  },
  "05-setup-pairing": {
    title: "ตั้งค่าครั้งแรก ขั้นที่ 2: รหัสจับคู่กับ STC Link",
    ui: { ...SETUP, pairing: { state: "waiting", code: "482916", expiresIn: 540, robotName: null, error: null } },
    setupStep: 1,
  },
  "06-setup-paired": {
    title: "ตั้งค่าครั้งแรก ขั้นที่ 2: จับคู่สำเร็จ",
    ui: { ...SETUP, pairing: { state: "paired", code: null, expiresIn: 0, robotName: "หุ่นยนต์ Prim", error: null } },
    setupStep: 1,
  },
  "07-setup-pin": {
    title: "ตั้งค่าครั้งแรก ขั้นที่ 3: ตั้ง PIN เจ้าหน้าที่",
    ui: { ...SETUP, paired: true },
    setupStep: 2,
    steps: [{ wait: 300, keys: ["1", "2", "3"] }],
  },
  "08-setup-health": {
    title: "ตั้งค่าครั้งแรก ขั้นที่ 4: ตรวจความพร้อมของเครื่อง",
    ui: { ...SETUP, paired: true, hasPin: true },
    setupStep: 3,
  },

  "09-mode-chooser": {
    title: "เลือกโหมดการทำงานทุกครั้งที่เปิดเครื่อง (เลือกให้อัตโนมัติใน 10 วินาที)",
    ui: { ...UI, awaitingChoice: true },
    state: STATE,
    budget: 1200,
  },
  "10-mode-chooser-no-roam": {
    title: "เลือกโหมด: เดินรอบพื้นที่ใช้ไม่ได้ (บอกเหตุผล)",
    ui: { ...UI, awaitingChoice: true, roamReady: false, roamReason: "LiDAR ยังไม่พร้อม" },
    state: STATE,
    budget: 1200,
  },

  "11-idle": { title: "รอผู้มาเยือน (ยังไม่มีโปสเตอร์)", ui: UI, state: STATE },
  "12-idle-noticed": {
    title: "กล้องเห็นคนแล้ว: นับถอยหลังก่อนทักทาย",
    ui: UI,
    state: SEEN,
    budget: 900,
  },
  "13-posters": { title: "โหมดป้ายประชาสัมพันธ์: โปสเตอร์ + แถบเชิญชวน", ui: UI, state: STATE, playlist: POSTERS },
  "14-posters-noticed": {
    title: "โหมดป้ายประชาสัมพันธ์: เห็นคนแล้ว",
    ui: UI,
    state: SEEN,
    playlist: POSTERS,
    budget: 900,
  },
  "15-roaming": {
    title: "โหมดเดินรอบพื้นที่",
    ui: { ...UI, mode: "roam" },
    state: { ...STATE, robotMode: "roam", roam: { active: true, reason: null, status: "walking" } },
    playlist: POSTERS,
  },
  "16-paused": {
    title: "โหมดพักงาน",
    ui: { ...UI, mode: "pause" },
    state: { ...STATE, robotMode: "pause", paused: true },
  },

  "17-talk-preparing": {
    title: "สนทนา: กำลังเตรียมพร้อม",
    ui: UI,
    state: TALK,
    live: { isConnecting: true },
  },
  "18-talk-listening": {
    title: "สนทนา: ฟังผู้มาเยือนพูด",
    ui: UI,
    state: TALK,
    live: { isConnected: true, orbState: "listening", input: 0.3, caption: "สวัสดีค่ะ มีอะไรให้พริมช่วยไหมคะ" },
  },
  "19-talk-thinking": {
    title: "สนทนา: กำลังคิด / ค้นข้อมูล",
    ui: UI,
    state: TALK,
    live: { isConnected: true, orbState: "thinking", tool: "กำลังค้นข้อมูลค่าเทอม", caption: "ขอเช็กข้อมูลค่าเทอมในระบบให้สักครู่นะคะ" },
  },
  "20-talk-speaking": {
    title: "สนทนา: กำลังตอบพร้อมคำบรรยาย",
    ui: UI,
    state: TALK,
    live: {
      isConnected: true,
      orbState: "speaking",
      output: 0.35,
      caption: "ค่าเทอมระดับ ปวส. แผนกเทคโนโลยีคอมพิวเตอร์ ภาคเรียนที่ 2/2569 อยู่ที่ประมาณ 2,700 ถึง 4,100 บาท ขึ้นอยู่กับจำนวนหน่วยกิตที่ลงทะเบียนของแต่ละห้องค่ะ อยากให้พริมเช็กห้องไหนเป็นพิเศษไหมคะ",
    },
  },

  "20b-talk-speaking-long": {
    title: "สนทนา: คำตอบยาว แสดงคำบรรยายเต็ม",
    ui: UI,
    state: TALK,
    live: {
      isConnected: true,
      orbState: "speaking",
      output: 0.35,
      caption: "ค่าเทอม ปวส. ภาคเรียนที่ สอง ทับ สองพันห้าร้อยหกสิบเก้า จะแตกต่างกันไปตามแผนกและระบบการเรียนนะคะ อย่างเช่นแผนกเทคโนโลยีคอมพิวเตอร์ ระบบปกติ อยู่ที่ประมาณ สองพันเจ็ดร้อย ถึง สี่พันหนึ่งร้อย บาท ส่วนแผนกก่อสร้างอยู่ที่ประมาณ สามพันห้าร้อย บาท ขึ้นอยู่กับจำนวนหน่วยกิตที่ลงทะเบียนของแต่ละห้องค่ะ ถ้าอยากทราบของห้องไหนเป็นพิเศษ บอกน้องพริมได้เลยนะคะ น้องพริมจะเช็กให้ทันทีค่ะ",
    },
  },
  "21-staff-pin": {
    title: "เมนูเจ้าหน้าที่: กดค้างที่ไอคอนเฟือง แล้วใส่ PIN",
    ui: UI,
    state: STATE,
    steps: [{ wait: 400, hold: ".gear" }, { wait: 2300, keys: ["1", "2"] }],
  },
  "22-staff-menu": { title: "เมนูเจ้าหน้าที่: หน้าหลัก", ui: UI, state: STATE, steps: openMenu, budget: 4500 },
  "23-staff-shutdown-confirm": {
    title: "เมนูเจ้าหน้าที่: ยืนยันปิดเครื่อง",
    ui: UI,
    state: STATE,
    steps: [...openMenu, { wait: 300, click: "⏻ ปิดเครื่อง" }],
    budget: 5000,
  },
  "24-staff-wifi": {
    title: "เมนูเจ้าหน้าที่: Wi-Fi",
    ui: UI,
    state: STATE,
    steps: [...openMenu, { wait: 300, click: "Wi-Fi" }],
    budget: 5000,
  },
  "25-staff-health": {
    title: "เมนูเจ้าหน้าที่: ตรวจความพร้อมของเครื่อง (มีจุดที่ต้องตรวจสอบ)",
    ui: UI,
    state: STATE,
    health: [
      { id: "stc_link", label: "STC Link", status: "ok", detail: "เชื่อมต่อแล้ว" },
      { id: "camera", label: "กล้อง", status: "fail", detail: "เปิดกล้องไม่ได้ ตรวจสอบสายกล้อง" },
      { id: "base", label: "ฐานล้อ", status: "ok", detail: "บอร์ดควบคุมล้อพร้อม" },
      { id: "cliff", label: "กันตกพื้นต่างระดับ", status: "ok", detail: "เห็นพื้นทั้งสองฝั่ง" },
      { id: "ultrasonic", label: "เซนเซอร์ระยะหน้า/หลัง", status: "warn", detail: "ด้านหลังยังไม่ได้ค่า" },
      { id: "power", label: "ระบบปิดเครื่อง", status: "ok", detail: "พร้อม" },
      { id: "lidar", label: "LiDAR", status: "off", detail: "ไม่ได้ติดตั้ง" },
    ],
    steps: [...openMenu, { wait: 300, click: "ตรวจความพร้อมของเครื่อง" }],
    budget: 5000,
  },
  "26-staff-advanced": {
    title: "เมนูเจ้าหน้าที่: ขั้นสูง",
    ui: UI,
    state: STATE,
    steps: [...openMenu, { wait: 300, click: "ขั้นสูง" }],
    budget: 5000,
  },

  "27-power-shutting-down": {
    title: "กำลังปิดเครื่องอย่างปลอดภัย",
    ui: UI,
    state: STATE,
    power: { state: "shutting_down", reason: "staff", error: null },
    budget: 1600,
  },
  "28-power-off": {
    title: "ปิดเครื่องแล้ว (รอไฟดับ)",
    ui: UI,
    state: STATE,
    power: { state: "shutting_down", reason: "staff", error: null },
    dropAfterMs: 200,
    budget: 3500,
  },
};
