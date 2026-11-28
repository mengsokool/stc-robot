# งานต่อ: calibrate มอเตอร์ / encoder ของฐานล้อหุ่น Prim

คุณ (Claude Code) จะช่วยผม calibrate ฐานล้อของหุ่นยนต์ประชาสัมพันธ์ "Prim" ในรีโป `stc-robot`
ตอบเป็นภาษาไทย ทำทีละขั้น และ **ถามผมก่อนทุกครั้งว่าอุปกรณ์ต่ออยู่ยังไง** (ESP32 เสียบคอมหรือเสียบ Pi, Pi เปิดอยู่ไหม, ล้อยกลอยหรือวางพื้น) อย่าเดาเอง

## ระบบโดยย่อ
- **ESP32-S3** (`firmware/`, PlatformIO env `base`) คุมมอเตอร์ 2 ล้อผ่าน IBT-2 (BTS7960) อ่าน encoder แบบ full quad (4 counts/cycle) และมี PID ความเร็วต่อล้อ
  - คุยกับโฮสต์ผ่าน USB CDC เป็น JSON บรรทัดละ 1 ข้อความ (protocol อยู่หัวไฟล์ `firmware/src/main.cpp`)
  - ส่ง telemetry 20 Hz มีฟิลด์ `enc`, `duty`, `v`, `w`, `cap`, `estop`, `host`, `relay` ฯลฯ
- **Raspberry Pi 5** รัน daemon Python (`daemon/`) ที่ถือพอร์ต `/dev/ttyACM0` ไว้ตลอด
  - ก่อนรันสคริปต์ทดสอบบน Pi ต้องหยุด daemon ชั่วคราวด้วย `kill -STOP <MainPID ของ daemon>` แล้วคืนด้วย `kill -CONT` ทุกครั้ง
- **ความปลอดภัยในเฟิร์มแวร์:**
  - ล้อหยุดเองถ้าไม่ได้รับคำสั่ง drive เกิน 300 ms
  - ไดรเวอร์มอเตอร์ปิดเองถ้าโฮสต์เงียบเกิน 3 s
  - เซนเซอร์กันตก (ToF) และอัลตราโซนิกหน้า/หลังจำกัดความเร็ว
  - ระบบไฟหลักเป็นรีเลย์ self-hold: กดปุ่มเปิดเครื่องค้าง 10 s เพื่อตัดไฟทันที

## สิ่งที่เตรียมไว้แล้ว
- **เฟิร์มแวร์ 0.3.4:**
  - `{"cmd":"bench","on":true}` ใช้ตอนยกล้อลอย: ปิดการตัดสินใจจากเซนเซอร์กันตกและเซนเซอร์ระยะ (ตอนยกล้อ ToF จะเห็นว่าข้างล่างโล่ง)
    - E-stop, watchdog และ shutdown ยังทำงาน
    - ทุกครั้งที่บูตโหมดนี้จะปิดเอง
  - `{"cmd":"raw","l":0.2,"r":0.2}` สั่ง duty ตรงต่อล้อ ใช้ได้เฉพาะใน bench ต้องส่งซ้ำอย่างน้อย 5 Hz
- **`daemon/scripts/calibrate_motors.py`:** รันทีละขั้น (ดู docstring หัวไฟล์) ทดสอบกับบอร์ดจำลองแล้ว แต่ **ยังไม่เคยรันกับบอร์ดจริง**
  - bench (ยกล้อลอย):
    - `dir` ทิศมอเตอร์และ encoder
    - `ticks` หมุนล้อด้วยมือ 10 รอบ ได้ tick ต่อรอบ
    - `deadband` ได้ `PWM_MIN_DUTY`
    - `ff` ได้ความเร็วสูงสุดและ `PID_FF`
    - `pid` ดูว่าความเร็วจริงตามค่าที่สั่งไหม
  - floor (วางพื้น ผ่าน Pi):
    - `straight --dist 2` ได้ `WHEEL_DIAMETER_M` จากระยะจริงที่วัด
    - `spin --turns 2` ได้ `TRACK_WIDTH_M` จากมุมจริง
  - ตัวเลือกเรขาคณิต: `--tpr` `--wheel` `--track` ใส่ค่าใหม่ที่ได้จากขั้นก่อนหน้า
  - พอร์ต: `--port COM6` บน Windows หรือ `/dev/ttyACM0` บน Pi

## ค่าปัจจุบันใน `firmware/include/config.h` (เดาไว้ทั้งหมด ยังไม่ได้วัด)
```
LEFT_MOTOR_INVERT 0   RIGHT_MOTOR_INVERT 1   LEFT_ENCODER_INVERT 0   RIGHT_ENCODER_INVERT 1
WHEEL_DIAMETER_M 0.100   TRACK_WIDTH_M 0.360   ENCODER_TICKS_PER_REV 1320
PWM_MIN_DUTY 0.12   PID_KP 1.6   PID_KI 4.0   PID_FF 2.2
MAX_LINEAR_MPS 0.35   MAX_ANGULAR_RPS 1.20   MAX_ACCEL_MPS2 0.40
```
- ถ้ารู้รุ่นมอเตอร์ ให้คำนวณค่าตั้งต้น `ticks = PPR ต่อช่องที่แกนมอเตอร์ × อัตราทด × 4` แล้วใช้ขั้น `ticks` ยืนยัน
- datasheet มักเขียนค่าที่คูณ 4 มาแล้ว หรือนับที่แกนล้อแล้ว และอัตราทดจริงมักไม่ตรงกับตัวเลขกลมๆ

## ลำดับงาน
1. **รอบ bench:** ESP32 เสียบคอม Windows ยกล้อลอย ต่อแบตเข้าไดรเวอร์แล้ว
   1. แฟลชเฟิร์มแวร์ 0.3.4
   2. รันขั้น `dir` → `ticks` → `deadband` → `ff`
   3. แก้ `config.h` แล้วแฟลชใหม่
   4. รัน `pid` ยืนยัน ถ้าความเร็วจริงต่างจากค่าที่สั่งเกิน 10% หรือแกว่ง ให้จูน KP/KI
   - ขั้น `dir`: ให้ผมดูว่าล้อหมุนไปทางหน้าหุ่นไหม ถ้าล้อหมุนกลับ ให้กลับทั้ง `*_MOTOR_INVERT` และ `*_ENCODER_INVERT`
   - **ห้ามรัน `pid` หรือสั่ง `drive` ถ้าทิศยังไม่ถูก** PID จะเร่งจนสุด
2. **รอบ floor:** ย้าย USB ไปเสียบ Pi แล้วสั่งผ่าน SSH
   1. วางหุ่นบนพื้นโล่ง แปะเทปจุดเริ่ม
   2. รัน `straight` แล้วให้ผมวัดระยะจริง
   3. รัน `spin` แล้วให้ผมบอกมุมจริง
   4. คำนวณค่าใหม่ ย้าย USB กลับคอม แฟลชครั้งเดียว และรัน `straight` ซ้ำเพื่อยืนยัน
   - ความเร็วเริ่มที่ 0.15 m/s
3. ลบโหมด bench ออกจากเฟิร์มแวร์ไม่ต้อง เก็บไว้ใช้ตอนซ่อมบำรุง
4. อัปเดตคอมเมนต์ใน `config.h` ว่าวัดเมื่อไหร่และวัดยังไง (ทำแบบเดียวกับค่า `CLIFF_FLOOR_*`)

## วิธีทำงาน
- **build/flash บน Windows:**
  - `C:\Users\<you>\.platformio\penv\Scripts\pio.exe run -e base -t upload --upload-port COMx` (รันในโฟลเดอร์ `firmware/`)
  - ESP32 มี 2 พอร์ต: native USB (303A:1001) ใช้คุยและแฟลช ส่วน CH343 ใช้แฟลชได้อย่างเดียว
  - ใช้ Python ใน penv ของ PlatformIO (มี pyserial อยู่แล้ว) รันสคริปต์
- **บน Pi:**
  - ใช้ `daemon/.venv/bin/python daemon/scripts/calibrate_motors.py ...`
  - Pi ไม่มีสิทธิ์ GitHub: ซิงก์โค้ดด้วย `git bundle` จากคอม (`git bundle create x.bundle main` → scp → `git pull x.bundle main` บน Pi)
  - ไฟล์ที่ไม่อยู่ใน git บน Pi: `~/stc-robot/config.toml` ห้ามทับ
- **ห้ามทำ:**
  - ห้ามใส่รหัสผ่านแทนผม คำสั่ง `sudo` ให้ผมพิมพ์เอง
  - ห้ามใช้ `pkill -f` กว้างๆ บน Pi (เคยฆ่า SSH ตัวเอง)
  - ห้ามแตะสายรีเลย์ไฟหลักหรือค่า `RELAY_*` / `PIN_PI_HALTED` (ตรวจบนฮาร์ดแวร์แล้ว)
- commit/push เฉพาะตอนผมสั่ง และห้าม commit `firmware/.vscode/`, `config.toml`
- ถ้ามีอะไรผิดปกติระหว่างล้อหมุน ให้สั่ง `stop` ก่อน แล้วค่อยวิเคราะห์

เริ่มจากถามผมว่าตอนนี้อุปกรณ์ต่ออยู่ยังไง และมอเตอร์เป็นรุ่นอะไร
