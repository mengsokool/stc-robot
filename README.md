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
- ไม่รองรับฮาร์ดแวร์ของหุ่นยนต์ (ESP32, LiDAR): ต้องใช้ daemon บน Pi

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

### ฮาร์ดแวร์ที่ต้องรู้บน Pi 5

- **Pi 5 ไม่มีแจ็คเสียง 3.5mm** — ใช้การ์ดเสียง USB ต่อเข้าแอมป์ลำโพง (มีช่องไมค์ด้วยยิ่งดี)
- **ไฟ 5V 5A** — ถ้าเลี้ยงจาก XY-3606 (ไม่ใช่อะแดปเตอร์ USB-C PD) ให้ใส่ `usb_max_current_enable=1`
  ใน `/boot/firmware/config.txt` ไม่งั้น Pi จำกัดกระแส USB และ ESP32/webcam/LiDAR อาจหลุด
- **ESP32 เสียบที่พอร์ต "USB"** ของบอร์ด (native USB) ไม่ใช่พอร์ต "COM/UART"

## ฐานล้อ (ESP32-S3) — เฟส 3

firmware อยู่ใน `firmware/` (PlatformIO) เลขขาทั้งหมด, ขนาดล้อ, ความเร็ว และระยะหยุดอยู่ใน
`firmware/include/config.h` — **เช็คให้ตรงกับหุ่นจริงก่อนแฟลช**

**แฟลช** (จากคอมด้วย VS Code + PlatformIO กด Upload หรือบน Pi เองก็ได้):

```bash
pip install platformio            # ครั้งแรก
cd ~/stc-robot/firmware && pio run -t upload
```

**เช็คว่า daemon เห็น ESP32** (`[base] port = "auto"` หาเอง):

```bash
curl -s localhost:8000/api/robot/state | python3 -m json.tool   # ดู "base": connected, tofMm, ultrasonicMm
```

**ทดสอบมอเตอร์ครั้งแรก — ยกล้อให้ลอยก่อนเสมอ** ตั้ง `debug = true` ใน `config.toml` แล้ว restart:

```bash
# เดินหน้าช้า ๆ (หมุนแค่ 0.5 วินาทีต่อคำสั่ง ต้องส่งซ้ำถึงจะหมุนต่อ)
curl -X POST localhost:8000/api/debug/drive -H 'content-type: application/json' -d '{"v":0.1,"w":0}'
# หยุดฉุกเฉิน / ปลด
curl -X POST localhost:8000/api/robot/estop -H 'content-type: application/json' -d '{"on":true}'
curl -X POST localhost:8000/api/robot/estop -H 'content-type: application/json' -d '{"on":false}'
```

ล้อหมุนกลับทาง → สลับ `LEFT/RIGHT_MOTOR_INVERT`; ความเร็วที่วัดได้ติดลบตอนเดินหน้า → สลับ
`LEFT/RIGHT_ENCODER_INVERT`; จากนั้นวัด `WHEEL_DIAMETER_M`, `TRACK_WIDTH_M`, `ENCODER_TICKS_PER_REV`
ของจริง แล้วค่อยปรับ `PID_*`

ความปลอดภัยอยู่ที่ ESP32 เอง: หยุดถ้าไม่ได้คำสั่งเกิน 0.3 วินาที, ไม่ยอมเดินหน้าเมื่อมีของใกล้กว่า
`STOP_DISTANCE_MM`, E-stop และ Pi เงียบเกิน 3 วินาทีจะปิดไดรเวอร์มอเตอร์ (ขา EN) — **ไม่แตะรีเลย์เมน**

### เซนเซอร์บนฐาน (ESP32) แต่ละตัวทำอะไร

| เซนเซอร์ | ติดตรงไหน | หน้าที่ |
|---|---|---|
| VL53L0X #1 / #2 | หน้าล้อซ้าย / ขวา **ชี้ลงพื้น** | กันตกพื้นต่างระดับ: พื้นหายหรือไกลกว่าระยะพื้นของตัวนั้น + `CLIFF_MARGIN_MM` → หยุดทันที ถอยตรงได้อย่างเดียว |
| US-100 #1 | ด้านหน้า ส่วนบน | กันชนของสูงที่ LiDAR มองไม่เห็น (โต๊ะ ชั้นวาง) |
| US-100 #2 | ด้านหลัง | กันชนตอนถอย |
| LiDAR | บนตัวหุ่น (เสียบ Pi) | หาทางเดิน หลบคนและของรอบตัว |

**ตั้งค่ากันตก:** วางหุ่นบนพื้นเรียบ ดูค่า "tof" ใน `/api/robot/state` (หรือแถว "กันตก" ใน `/debug/lidar`)
แล้วใส่ค่าของแต่ละตัวใน `CLIFF_FLOOR_LEFT_MM` / `CLIFF_FLOOR_RIGHT_MM` (หรือรัน `daemon/scripts/test_base.py`) จุดที่เซนเซอร์ส่องควรอยู่หน้าล้อ ≥ 10 ซม. (หุ่นต้องใช้ ~4 ซม. ในการหยุด)
พื้นสีดำมาก/พรมดำอาจไม่สะท้อนแสง → ถูกนับเป็นขอบ (หยุดไว้ก่อนดีกว่าตก) เซนเซอร์กันตกตัวไหนไม่ตอบตอนบูต
หุ่นจะไม่ยอมเดินโหมด roam เลย

### ไฟเมน + ปุ่มเปิด/ปิดปุ่มเดียว

กดปุ่ม → ไฟแบตเข้า 5V stepdown → ESP32 บูตแล้วต่อรีเลย์เมน (`PIN_MAIN_RELAY`, ขา 4) ทันที → ปล่อยปุ่มได้
รีเลย์จะค้างไฟให้ทั้งหุ่นเอง (self-holding) ESP32 จะปลดรีเลย์เมื่อ**ปิดเครื่องเสร็จจริง**เท่านั้น

| ต่อสาย | |
|---|---|
| ตัวต้านทาน 10k จากขา 4 ไปยังระดับที่ทำให้รีเลย์ต่อ (3V3 สำหรับโมดูล trigger HIGH) | ไม่งั้นตอน ESP32 รีเซ็ต/แฟลช ขาจะลอยแล้วไฟดับทั้งหุ่น |
| Pi GPIO26 (ขา 37) → ESP32 ขา 42 + GND ร่วม | Pi บอกว่า "ปิดเสร็จแล้ว ตัดไฟได้" (`dtoverlay=gpio-poweroff,gpiopin=26`, install.sh ใส่ให้) |
| สัญญาณปุ่ม → ESP32 ขา 47 (HIGH ตอนกด) | ต้องแยกจากฝั่งไฟ (ปุ่ม 2 ขั้ว หรือผ่านไดโอด/opto) เพราะหน้าสัมผัสรีเลย์ทำให้ฝั่งไฟมีไฟตลอด |

ปิดเครื่อง (จากเมนูบนจอ หรือกดปุ่มค้าง 3 วินาที): หยุดเดิน → บอก ESP32 → `systemctl poweroff` → Pi ปิดเสร็จ
→ GPIO26 ขึ้น HIGH → ESP32 รอ 3 วินาทีแล้วปลดรีเลย์ ถ้าไม่ได้สัญญาณภายใน 60 วินาทีจะตัดเองกันแบตหมด
พิมพ์ `sudo poweroff` บน Pi เองก็ตัดไฟให้เหมือนกัน; `reboot` ไม่ตัดไฟ; **กดปุ่มค้าง 10 วินาที = ตัดไฟทันที** (ใช้ตอนเครื่องค้าง)

## LiDAR + เดินเอง (roam) — เฟส 4

YDLIDAR **X4** หรือ **X2** เสียบ USB เข้า Pi (ผ่านบอร์ดแปลงที่มากับ LiDAR) แล้วตั้งใน `config.toml`:

```toml
[lidar]
model = "x4"      # หรือ "x2"
[roam]
mode = "roam"     # หรือ "stationary" = ยืนนิ่ง
```

หุ่นจะเดินสุ่มไปเรื่อย ๆ ในพื้นที่ (ไม่ต้องทำแผนที่) หลบคนและสิ่งของ เมื่อกล้องเห็นหน้าคน**หยุดทันที**
แล้วทักและคุยแบบยืนนิ่ง คุยจบ/คนเดินไปแล้วรอ `resume_seconds` ค่อยเดินต่อ

ชั้นความปลอดภัย: LiDAR หลบตั้งแต่ไกล (`roam.stop_distance`) → ESP32 ไม่ยอมเดินหน้าเมื่อ ToF/ultrasonic
เห็นของใกล้กว่า `STOP_DISTANCE_MM` → ESP32 หยุดเองถ้า Pi เงียบเกิน 0.3 วินาที → E-stop ตัดรีเลย์
ถ้าข้อมูล LiDAR หายเกิน 0.6 วินาที หุ่นหยุดรอ ไม่เดินต่อแบบมองไม่เห็น

**ดูภาพ LiDAR สด** ตั้ง `[server] debug = true` แล้วเปิด `http://localhost:8000/debug/lidar` บน Pi
มีปุ่มเริ่มเดิน / ยืนนิ่ง / จำลองว่ามีคน / E-stop ด้านหน้าหุ่นชี้ขึ้นบนเสมอ:
ของที่อยู่ตรงหน้าหุ่นจริงไปโผล่ทิศอื่น → ปรับ `angle_offset_deg`; ซ้ายขวาสลับ → `clockwise = false`;
มีจุดติดตัวหุ่นเอง → เพิ่ม `min_range_m`

**ทดสอบบนคอม (ไม่มีหุ่น)** ใช้ตัวจำลองในตัว: ห้อง 8×6 ม. มีโต๊ะ เสา และคนเดินไปมา

```toml
[server]
debug = true
[presence]
camera = "none"
[base]
port = "sim"
[lidar]
model = "sim"
[roam]
mode = "roam"
```

แล้วเปิด `http://localhost:8000/debug/lidar` ตัวเลข "ชน" ต้องเป็น 0 เสมอ
`tests/test_roam.py` ก็รันตัวจำลอง 2 นาทีและเช็คว่าไม่ชนอะไรเลย

ตั้งโหมดจาก STC Link ได้ด้วย (ช่อง mode ในการตั้งค่าหุ่นยนต์) ค่าจาก dashboard ชนะ `config.toml`

## อัปเดต

```bash
cd ~/stc-robot && bash deploy/update.sh   # git pull, build, restart daemon และ Chromium
# ถ้า firmware เปลี่ยน: cd firmware && pio run -t upload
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
