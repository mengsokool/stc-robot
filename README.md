# STC Robot

ซอฟต์แวร์ฝั่ง Raspberry Pi 5 ของหุ่นยนต์ประชาสัมพันธ์ STC Link

**เฟส 1 (ยืนนิ่ง):** เล่นโปสเตอร์/วิดีโอวนไปเรื่อย ๆ เมื่อกล้องเห็นคนยืนหันหน้าเข้าหาเกิน 1.5 วินาที
จะเปิด live agent (Gemini Live ผ่าน STC Link) ให้ทักทายและคุย เมื่อคนเดินไปหรือเงียบนาน ๆ ก็กลับไปเล่นโปสเตอร์

**เฟส 2:** หุ่นยนต์ลงทะเบียนใน STC Link และมี robot token ของตัวเอง (เพิกถอนได้) — โปสเตอร์อัปโหลดใน
dashboard ของ STC Link แล้วหุ่นยนต์ดึงมาเก็บไว้เอง, ตั้งค่าบางอย่างจาก dashboard ได้ และส่ง heartbeat บอกสถานะ

```
Chromium kiosk (ui/)  ──WebSocket /ws──►  daemon (Python, FastAPI)  ──►  STC Link /api/agent/*
   slideshow + live agent                  กล้อง + YuNet face detector       (ใส่ robot token ให้)
                                           sync โปสเตอร์ + heartbeat   ──►  STC Link /api/v1/robot/*
   เสียงคุยตรงกับ Gemini Live ◄──────────── ephemeral token ──────────────────┘
```

- `daemon/` — state machine, ตรวจจับคน, เสิร์ฟ UI และไฟล์ media, proxy ไป STC Link
  (token อยู่ที่ daemon เท่านั้น ไม่อยู่ในหน้าเว็บ)
- `ui/` — Vite + React; โค้ดเสียง (`src/lib/voice`, `src/hooks/use-stc-live.ts`)
  คัดลอกมาจาก stc-link commit `5827c1c`
- `deploy/` — สคริปต์ติดตั้งบน Pi, systemd service, Chromium kiosk

## ไม่มี Pi? ใช้หน้าจอหุ่นยนต์บนเว็บ

STC Link มีหน้า `/robot` ที่ทำงานแบบเดียวกันในเบราว์เซอร์ (แท็บเล็ต, คอม, กล่องทีวี) โดยไม่ต้องมี daemon:
ลงทะเบียนหุ่นยนต์ใน dashboard แล้วเปิดลิงก์ `https://<stc-link>/robot#rbt_…` ที่หน้า "หุ่นยนต์ประชาสัมพันธ์"
ให้มา (หรือเปิด `/robot` แล้ววาง token) จากนั้นแตะจอหนึ่งครั้งเพื่อเปิดเสียงและกล้อง

ต่างจากแอปบน Pi ตรงที่:
- ตรวจจับคนด้วยกล้องของเบราว์เซอร์ (การเคลื่อนไหว) แทน YuNet จึงแม่นน้อยกว่า
- โปสเตอร์ไม่ได้เก็บไว้ในเครื่อง ถ้าเน็ตหลุดอาจไม่ขึ้น
- ยังไม่รองรับฮาร์ดแวร์ของหุ่นยนต์ (ESP32, LiDAR) ในเฟสถัดไป

หน้าตา (`RobotFace`, `screens`, `Slideshow`, styles) คัดลอกไปไว้ที่ `components/robot/` ของ stc-link
แก้ที่นี่ก่อนแล้วค่อยพอร์ตไป เพื่อให้ทั้งสองที่ตรงกัน

## ติดตั้งบน Pi 5

Raspberry Pi OS Bookworm (64-bit, desktop) + กล้อง (Pi Camera หรือ USB) + ไมค์/ลำโพง

```bash
gh repo clone mengsokool/stc-robot ~/stc-robot && cd ~/stc-robot   # หรือ git clone
STC_ROBOT_TOKEN='rbt_...' bash deploy/install.sh
sudo reboot
```

robot token (`rbt_` + ตัวอักษร hex 64 ตัว) ได้จากการลงทะเบียนหุ่นยนต์ใน STC Link หรือแก้ `robot_token`
ใน `config.toml` เองทีหลัง แล้ว `sudo systemctl restart stc-robot` — ถ้าหุ่นยนต์หายหรือ token หลุด
ให้เพิกถอนใน STC Link (log จะขึ้นว่า token ถูกเพิกถอน 401 แต่หุ่นยนต์ยังเล่นโปสเตอร์ที่เก็บไว้ต่อ)

แบบเดิม (ยังใช้ได้ ถ้าไม่ใส่ robot token): `STC_KIOSK_TOKEN='<ลิงก์ Kiosk URL ทั้งลิงก์>' bash deploy/install.sh`
ลิงก์อยู่ที่ STC Link → Agent → Live → "แชร์ Kiosk URL" — โหมดนี้ใช้ token แค่กับ live agent
และเล่นโปสเตอร์จากโฟลเดอร์ในเครื่องเหมือนเฟส 1

สคริปต์ติดตั้ง Python venv, โมเดลตรวจหน้า, build UI ด้วย Node 18 จาก apt, systemd service
และตั้งให้ Chromium เปิดแบบเต็มจออัตโนมัติหลังล็อกอิน (ต้องตั้ง Pi ให้ auto-login เข้า desktop
ใน `raspi-config` → System Options → Boot / Auto Login)

## อัปเดต

```bash
cd ~/stc-robot && bash deploy/update.sh   # git pull, build, restart daemon และ Chromium
```

## ใส่โปสเตอร์

### จาก STC Link (เมื่อตั้ง `robot_token`)

อัปโหลดภาพ/วิดีโอใน dashboard ของ STC Link (ลำดับ, ช่วงเวลาที่แสดง และระยะเวลาต่อภาพตั้งที่นั่น)
หุ่นยนต์เช็กการเปลี่ยนแปลงทุก 60 วินาที (`media.sync_seconds`) ดาวน์โหลดไฟล์ใหม่เก็บใน `~/stc-robot-media`
แล้วค่อยขึ้นจอเมื่อโหลดครบ โปสเตอร์ที่เอาออกจาก dashboard จะถูกลบจากเครื่องด้วย

- ไม่มีอินเทอร์เน็ต (หรือรีบูตตอนเน็ตหลุด) ก็ยังเล่นโปสเตอร์ชุดล่าสุดที่โหลดไว้ (`.stc-manifest.json` ในโฟลเดอร์)
- ไฟล์ที่ระบบโหลดมาจะขึ้นต้นด้วย `stc-`; ไฟล์อื่นในโฟลเดอร์ไม่ถูกลบ แต่ก็ไม่ถูกเล่นในโหมดนี้
- โหลดไฟล์ไม่สำเร็จ: เล่นเวอร์ชันเก่าต่อ แล้วลองใหม่รอบถัดไป (ดู `mediaSyncError` ใน `/api/robot/state`)
- ค่าที่ตั้งใน STC Link ใช้ทันทีโดยไม่ต้อง restart และทับค่าใน `config.toml`: dwell/absent/cooldown,
  `min_face_width_ratio`, `image_seconds`, `barge_in`, `barge_in_min_rms` (ค่าที่ผิดรูปแบบจะถูกข้ามและขึ้น warning ใน log)
  — `barge_in` มีผลกับการสนทนาครั้งถัดไป (หน้าจออ่านค่าใหม่ทุก 1 นาที)

### จากโฟลเดอร์ในเครื่อง (ไม่มี `robot_token`)

วางไฟล์ใน `~/stc-robot-media` (ตั้งค่าได้ใน `config.toml`) — ระบบเห็นไฟล์ใหม่ภายใน 30 วินาที

- ภาพ: `.jpg .png .webp .svg .gif` · วิดีโอ: `.mp4 .webm .mov` (เล่นแบบไม่มีเสียง)
- เรียงตามชื่อไฟล์ เช่น `01-open-house.jpg`, `02-scholarship.mp4`
- กำหนดเวลาแสดงภาพรายไฟล์: `poster.15s.jpg` = 15 วินาที (ค่าเริ่มต้น 8)

## พัฒนาบน PC

```bash
cd daemon && python -m venv .venv && .venv/Scripts/pip install -e ".[vision,dev]"   # Windows
.venv/Scripts/python -m pytest
bash ../scripts/download-models.sh
```

ตั้ง `config.toml` ให้ `camera = "none"` และ `debug = true` แล้วจำลองว่ามีคน:

```bash
python -m stc_robot --config ../config.toml
curl -X POST localhost:8000/api/debug/presence -H 'content-type: application/json' -d '{"present":true}'
```

UI แบบ hot reload: `cd ui && pnpm dev` (proxy ไป daemon ที่ :8000)

## ดูแลระบบ

```bash
journalctl -u stc-robot -f          # log daemon
sudo systemctl restart stc-robot
curl localhost:8000/api/robot/state # สถานะ + playlist + mediaSyncError
```

จุดสีมุมขวาบนของจอ: เขียว = เห็นคน, แดง = มีปัญหา (มีข้อความบอก), เทา = พร้อม
