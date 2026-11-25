# STC Robot

ซอฟต์แวร์ฝั่ง Raspberry Pi 5 ของหุ่นยนต์ประชาสัมพันธ์ STC Link

**เฟส 1 (ยืนนิ่ง):** เล่นโปสเตอร์/วิดีโอวนไปเรื่อย ๆ เมื่อกล้องเห็นคนยืนหันหน้าเข้าหาเกิน 1.5 วินาที
จะเปิด live agent (Gemini Live ผ่าน STC Link) ให้ทักทายและคุย เมื่อคนเดินไปหรือเงียบนาน ๆ ก็กลับไปเล่นโปสเตอร์

```
Chromium kiosk (ui/)  ──WebSocket /ws──►  daemon (Python, FastAPI)  ──►  STC Link /api/agent/*
   slideshow + live agent                  กล้อง + YuNet face detector       (ใส่ kiosk token ให้)
   เสียงคุยตรงกับ Gemini Live ◄──────────── ephemeral token ──────────────────┘
```

- `daemon/` — state machine, ตรวจจับคน, เสิร์ฟ UI และไฟล์ media, proxy ไป STC Link
  (kiosk token อยู่ที่ daemon เท่านั้น ไม่อยู่ในหน้าเว็บ)
- `ui/` — Vite + React; โค้ดเสียง (`src/lib/voice`, `src/hooks/use-stc-live.ts`)
  คัดลอกมาจาก stc-link commit `5827c1c`
- `deploy/` — สคริปต์ติดตั้งบน Pi, systemd service, Chromium kiosk

## ติดตั้งบน Pi 5

Raspberry Pi OS Bookworm (64-bit, desktop) + กล้อง (Pi Camera หรือ USB) + ไมค์/ลำโพง

```bash
gh repo clone mengsokool/stc-robot ~/stc-robot && cd ~/stc-robot   # หรือ git clone
STC_KIOSK_TOKEN='<ลิงก์ Kiosk URL ทั้งลิงก์>' bash deploy/install.sh
sudo reboot
```

ลิงก์ Kiosk URL อยู่ที่ STC Link → Agent → Live → "แชร์ Kiosk URL" (ใส่ทั้งลิงก์หรือเฉพาะท่อนหลัง
`/kiosk/` ก็ได้) หรือแก้ `kiosk_token` ใน `config.toml` เองทีหลัง แล้ว `sudo systemctl restart stc-robot`

สคริปต์ติดตั้ง Python venv, โมเดลตรวจหน้า, build UI ด้วย Node 18 จาก apt, systemd service
และตั้งให้ Chromium เปิดแบบเต็มจออัตโนมัติหลังล็อกอิน (ต้องตั้ง Pi ให้ auto-login เข้า desktop
ใน `raspi-config` → System Options → Boot / Auto Login)

## อัปเดต

```bash
cd ~/stc-robot && bash deploy/update.sh   # git pull, build, restart daemon และ Chromium
```

## ใส่โปสเตอร์

วางไฟล์ใน `~/stc-robot-media` (ตั้งค่าได้ใน `config.toml`) — ระบบเห็นไฟล์ใหม่ภายใน 30 วินาที

- ภาพ: `.jpg .png .webp .svg .gif` · วิดีโอ: `.mp4 .webm .mov` (เล่นแบบไม่มีเสียง)
- เรียงตามชื่อไฟล์ เช่น `01-open-house.jpg`, `02-scholarship.mp4`
- กำหนดเวลาแสดงภาพรายไฟล์: `poster.15s.jpg` = 15 วินาที (ค่าเริ่มต้น 8)

ในเฟส 2 สื่อจะดึงจาก STC Link แทนโฟลเดอร์นี้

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
curl localhost:8000/api/robot/state # สถานะ + playlist
```

จุดสีมุมขวาบนของจอ: เขียว = เห็นคน, แดง = มีปัญหา (มีข้อความบอก), เทา = พร้อม
