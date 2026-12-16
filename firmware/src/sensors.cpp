#include "sensors.h"
#include <VL53L0X.h>
#include <Wire.h>
#include <driver/gpio.h>
#include <esp_rom_gpio.h>
#include <soc/gpio_sig_map.h>
#include "config.h"

namespace {
constexpr uint32_t kStaleMs = 300;

// ---------------------------------------------------------------- VL53L0X (up to 3)
const int kXshut[3] = {PIN_TOF_XSHUT_1, PIN_TOF_XSHUT_2, PIN_TOF_XSHUT_3};
// All VL53L0X boot at 0x29; give each its own address while the others are held in reset.
const uint8_t kAddress[3] = {0x30, 0x31, 0x32};
VL53L0X tof[3];
const int kFloorMm[3] = {CLIFF_FLOOR_1_MM, CLIFF_FLOOR_2_MM, CLIFF_FLOOR_3_MM};
const bool kUseCliff[3] = {CLIFF_USE_1, CLIFF_USE_2, CLIFF_USE_3};
const int kCliffSide[3] = {CLIFF_SIDE_1, CLIFF_SIDE_2, CLIFF_SIDE_3};
const int kCliffCos[3] = {CLIFF_COS_1, CLIFF_COS_2, CLIFF_COS_3};  // x100
uint32_t tofReadAt[3] = {0, 0, 0};
uint32_t tofFloorAt[3] = {0, 0, 0};  // last reading that looked like floor
int tofFails[3] = {0, 0, 0};         // failed reads in a row
uint32_t tofRetryAt = 0;
constexpr uint32_t kTofRetryMs = 500;   // a missing sensor is tried again this often
constexpr int kTofLostAfter = 12;       // failed reads in a row: set it up again
constexpr uint32_t kI2cHz = 100000;     // slow on purpose: hand-made wiring next to the motors
uint32_t tofLosses = 0, busRecoveries = 0;

Ranges ranges;

void holdInReset(int i) {
  pinMode(kXshut[i], OUTPUT);
  digitalWrite(kXshut[i], LOW);  // also keeps it off the bus at the shared 0x29
}

void startBus() {
  Wire.begin(PIN_I2C_SDA, PIN_I2C_SCL, kI2cHz);
  Wire.setTimeOut(10);  // a dead bus must not hold up the control loop
}

// Frees a hung bus. Motor noise can leave a sensor waiting in the middle of a byte, holding
// SDA low, or leave the ESP32's I2C driver stuck: clock the sensor out of it, send a STOP
// and start the driver afresh.
void recoverBus() {
  busRecoveries++;
  Wire.end();
  pinMode(PIN_I2C_SDA, INPUT_PULLUP);
  digitalWrite(PIN_I2C_SCL, HIGH);
  pinMode(PIN_I2C_SCL, OUTPUT_OPEN_DRAIN);
  digitalWrite(PIN_I2C_SCL, HIGH);
  for (int i = 0; i < 9; i++) {
    digitalWrite(PIN_I2C_SCL, LOW);
    delayMicroseconds(6);
    digitalWrite(PIN_I2C_SCL, HIGH);
    delayMicroseconds(6);
  }
  digitalWrite(PIN_I2C_SCL, LOW);
  delayMicroseconds(6);
  pinMode(PIN_I2C_SDA, OUTPUT_OPEN_DRAIN);
  digitalWrite(PIN_I2C_SDA, LOW);
  delayMicroseconds(6);
  digitalWrite(PIN_I2C_SCL, HIGH);
  delayMicroseconds(6);
  digitalWrite(PIN_I2C_SDA, HIGH);  // SDA rising while SCL is high = STOP
  delayMicroseconds(6);
  startBus();
}

void markLost(int i) {
  tofLosses++;
  ranges.tofOk[i] = false;
  ranges.tof[i] = -1;
  ranges.cliff[i] = kUseCliff[i];
  holdInReset(i);
}

// Wakes sensor i (it boots at 0x29) and moves it to its own address. The others are
// either already re-addressed or held in reset, so only this one answers at 0x29.
bool initTof(int i) {
  holdInReset(i);
  delay(2);
  pinMode(kXshut[i], INPUT);  // release: the breakout pulls XSHUT up to its own supply
  delay(10);
  tof[i] = VL53L0X();  // forget any old address: a power-cycled sensor is back at 0x29
  tof[i].setTimeout(60);
  if (!tof[i].init()) {
    holdInReset(i);
    return false;
  }
  tof[i].setAddress(kAddress[i]);
  tof[i].setMeasurementTimingBudget(20000);
  tof[i].startContinuous();
  tofFloorAt[i] = millis();  // grace period until the first readings arrive
  tofFails[i] = 0;
  return true;
}

void pollTof() {
  uint32_t now = millis();
  bool retried = false;
  for (int i = 0; i < 3; i++) {
    if (!ranges.tofInstalled[i]) continue;
    if (!ranges.tofOk[i]) {
      ranges.cliff[i] = kUseCliff[i];  // fail safe: a broken cliff sensor can't see the edge
      ranges.tof[i] = -1;
      // Not there at boot (powered later, loose wire)? Try again now and then, one
      // sensor per attempt. The robot is stopped by the cliff flag meanwhile.
      if (!retried && now - tofRetryAt >= kTofRetryMs) {
        retried = true;
        tofRetryAt = now;
        // A sensor that has just reset itself also sits at 0x29 and would answer together
        // with this one: take it down too and set it up in turn.
        bool anyOk = false;
        for (int j = 0; j < 3; j++) {
          if (!ranges.tofOk[j]) continue;
          if (tofFails[j] > 0) markLost(j);
          else anyOk = true;
        }
        if (!anyOk) recoverBus();  // nothing answers: suspect the bus, not the sensors
        ranges.tofOk[i] = initTof(i);
      }
      continue;
    }
    // Continuous mode at ~20 ms; read only when a new result should be waiting.
    if (now - tofReadAt[i] >= 24) {
      uint16_t mm = tof[i].readRangeContinuousMillimeters();
      tofReadAt[i] = now;
      // A sensor that was reset by noise (back at 0x29) does not time out: it just never
      // answers, and the library hands back 0xFFFF at once. Count that as a failure too.
      bool failed = tof[i].timeoutOccurred() || tof[i].last_status != 0 || mm == 0xFFFF;
      tofFails[i] = failed ? tofFails[i] + 1 : 0;
      if (tofFails[i] >= kTofLostAfter) {  // gone (noise, power, wire): start over
        markLost(i);
        continue;
      }
      // Up to ~2 m: a long reading is exactly what a drop looks like.
      bool valid = !failed && mm < 2000;
      ranges.tof[i] = valid ? mm : -1;
      // Floor where it should be: neither a drop (further) nor a step up / low thing (closer).
      // The change along a tilted beam is longer than the height change: scale it by cos.
      if (valid) {
        const int height = ((int)mm - kFloorMm[i]) * kCliffCos[i] / 100;  // + = floor lower
        const int drop = ranges.cliff[i] ? CLIFF_RELEASE_MM : CLIFF_DROP_MM;
        const int up = ranges.cliff[i] ? CLIFF_RELEASE_MM : CLIFF_STEP_UP_MM;
        ranges.tofHeight[i] = -height;  // telemetry: + = higher than the floor
        if (height <= drop && height >= -up) tofFloorAt[i] = now;
        // Far past the limit (a real drop, a stair): at once. Just past it counts like a missing
        // reading: it has to last CLIFF_MISSING_MS (2-3 readings). On rough concrete, with the
        // frame rocking, single readings 15-30 mm off came 10-15 times a minute and each one cut
        // the motors (stopNow): a jerky stop-go while roaming. Waiting costs ~1.5 cm at 0.25 m/s.
        else if (height > 2 * drop || height < -2 * up) tofFloorAt[i] = now - CLIFF_MISSING_MS - 1;
      }
    }
    // Floor too far away, or no echo at all (a drop, or a black surface): stop.
    ranges.cliff[i] = kUseCliff[i] && now - tofFloorAt[i] > CLIFF_MISSING_MS;
  }
}

// ---------------------------------------------------------------- US-100 x2
// Echo pulses are timed in interrupts so the loop never blocks. The two sensors take
// turns (one ping every ULTRASONIC_PERIOD_MS) so one can't hear the other's echo.
struct Sonar {
  int trig, echo;
  volatile uint32_t riseUs = 0, widthUs = 0;
  volatile bool fresh = false;
  volatile uint32_t edges = 0;  // every change seen on ECHO (wiring check: 0 = no signal)
  uint32_t readAt = 0;
};
Sonar sonar[2] = {{PIN_US1_TRIG, PIN_US1_ECHO}, {PIN_US2_TRIG, PIN_US2_ECHO}};
int nextSonar = 0;
uint32_t lastPingMs = 0;

void IRAM_ATTR onEcho(Sonar& s) {
  uint32_t now = micros();
  s.edges++;
  if (digitalRead(s.echo)) {
    s.riseUs = now;
  } else if (s.riseUs) {
    s.widthUs = now - s.riseUs;
    s.riseUs = 0;
    s.fresh = true;
  }
}
void IRAM_ATTR onEcho0() { onEcho(sonar[0]); }
void IRAM_ATTR onEcho1() { onEcho(sonar[1]); }

void pollSonar() {
  uint32_t now = millis();
  for (int i = 0; i < 2; i++) {
    Sonar& s = sonar[i];
    if (s.trig < 0 || s.echo < 0) continue;
    if (s.fresh) {
      noInterrupts();
      uint32_t width = s.widthUs;
      s.fresh = false;
      interrupts();
      int mm = (int)(width * 0.1715f);  // 343 m/s, there and back
      // US-100: ~2 cm to 4.5 m; longer pulses mean "no echo".
      ranges.ultrasonic[i] = (mm >= 20 && mm <= 4500) ? mm : -1;
      s.readAt = now;
    }
    if (now - s.readAt > kStaleMs) ranges.ultrasonic[i] = -1;
  }

  if (now - lastPingMs >= ULTRASONIC_PERIOD_MS) {
    lastPingMs = now;
    for (int tries = 0; tries < 2; tries++) {
      Sonar& s = sonar[nextSonar];
      nextSonar = (nextSonar + 1) % 2;
      if (s.trig < 0 || s.echo < 0) continue;
      s.riseUs = 0;
      digitalWrite(s.trig, HIGH);
      delayMicroseconds(12);  // US-100 / HC-SR04 style: >= 10 us
      digitalWrite(s.trig, LOW);
      break;
    }
  }
}
}  // namespace

bool Ranges::frontCliff() const {
  for (int i = 0; i < 3; i++)
    if (cliff[i] && kCliffSide[i] > 0) return true;
  return false;
}

bool Ranges::rearCliff() const {
  for (int i = 0; i < 3; i++)
    if (cliff[i] && kCliffSide[i] < 0) return true;
  return false;
}

namespace sensors {
void begin() {
  startBus();

  // Hold every ToF in reset, then wake them one at a time and re-address each.
  for (int i = 0; i < 3; i++)
    if (kXshut[i] >= 0) holdInReset(i);
  delay(10);
  for (int i = 0; i < 3; i++) {
    if (kXshut[i] < 0) continue;
    ranges.tofInstalled[i] = true;
    ranges.tofOk[i] = initTof(i);  // a failed one is retried from pollTof()
  }
  tofRetryAt = millis();

  void (*isr[2])() = {onEcho0, onEcho1};
  for (int i = 0; i < 2; i++) {
    Sonar& s = sonar[i];
    if (s.trig < 0 || s.echo < 0) continue;
    pinMode(s.trig, OUTPUT);
    digitalWrite(s.trig, LOW);
    pinMode(s.echo, INPUT);
    attachInterrupt(digitalPinToInterrupt(s.echo), isr[i], CHANGE);
  }
}

const Ranges& poll() {
  pollTof();
  pollSonar();
  return ranges;
}

bool cliffInUse(int i) { return i >= 0 && i < 3 && kUseCliff[i]; }
int cliffSide(int i) { return i >= 0 && i < 3 ? kCliffSide[i] : 1; }
uint32_t tofLossCount() { return tofLosses; }
uint32_t busRecoveryCount() { return busRecoveries; }

void simulateTofFault(bool hangBus) {
  for (int i = 0; i < 3; i++) {
    if (!ranges.tofInstalled[i]) continue;
    holdInReset(i);
    delay(2);
    pinMode(kXshut[i], INPUT);  // back at 0x29, as after a glitch; our state is not updated
  }
  if (hangBus) {
    // Hold SDA low while the I2C driver stays active, as a stuck sensor does.
    gpio_set_level((gpio_num_t)PIN_I2C_SDA, 0);
    esp_rom_gpio_connect_out_signal(PIN_I2C_SDA, SIG_GPIO_OUT_IDX, false, false);
  }
}

uint32_t echoEdges(int i) { return (i >= 0 && i < 2) ? sonar[i].edges : 0; }
}  // namespace sensors
