#include "sensors.h"
#include <VL53L0X.h>
#include <Wire.h>
#include "config.h"

namespace {
constexpr uint32_t kStaleMs = 300;

// ---------------------------------------------------------------- VL53L0X (up to 3)
const int kXshut[3] = {PIN_TOF_XSHUT_1, PIN_TOF_XSHUT_2, PIN_TOF_XSHUT_3};
// All VL53L0X boot at 0x29; give each its own address while the others are held in reset.
const uint8_t kAddress[3] = {0x30, 0x31, 0x32};
VL53L0X tof[3];
const int kFloorMm[3] = {CLIFF_FLOOR_LEFT_MM, CLIFF_FLOOR_RIGHT_MM, CLIFF_FLOOR_3_MM};
uint32_t tofReadAt[3] = {0, 0, 0};
uint32_t tofFloorAt[3] = {0, 0, 0};  // last reading that looked like floor
int tofTimeouts[3] = {0, 0, 0};      // I2C timeouts in a row
uint32_t tofRetryAt = 0;
constexpr uint32_t kTofRetryMs = 2000;  // a missing sensor is tried again this often
constexpr int kTofLostAfter = 30;       // timeouts in a row (~1 s): treat as unplugged

Ranges ranges;

void holdInReset(int i) {
  pinMode(kXshut[i], OUTPUT);
  digitalWrite(kXshut[i], LOW);  // also keeps it off the bus at the shared 0x29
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
  tof[i].setMeasurementTimingBudget(33000);
  tof[i].startContinuous();
  tofFloorAt[i] = millis();  // grace period until the first readings arrive
  tofTimeouts[i] = 0;
  return true;
}

void pollTof() {
  uint32_t now = millis();
  bool retried = false;
  for (int i = 0; i < 3; i++) {
    if (!ranges.tofInstalled[i]) continue;
    if (!ranges.tofOk[i]) {
      ranges.cliff[i] = true;  // fail safe: a broken cliff sensor can't see the edge
      ranges.tof[i] = -1;
      // Not there at boot (powered later, loose wire)? Try again now and then, one
      // sensor per attempt. The robot is stopped by the cliff flag meanwhile.
      if (!retried && now - tofRetryAt >= kTofRetryMs) {
        retried = true;
        tofRetryAt = now;
        ranges.tofOk[i] = initTof(i);
      }
      continue;
    }
    // Continuous mode at ~33 ms; read only when a new result should be waiting.
    if (now - tofReadAt[i] >= 35) {
      uint16_t mm = tof[i].readRangeContinuousMillimeters();
      tofReadAt[i] = now;
      bool timeout = tof[i].timeoutOccurred();
      tofTimeouts[i] = timeout ? tofTimeouts[i] + 1 : 0;
      if (tofTimeouts[i] >= kTofLostAfter) {  // gone (power, wire): start over
        ranges.tofOk[i] = false;
        holdInReset(i);
        continue;
      }
      // Up to ~2 m: a long reading is exactly what a drop looks like.
      bool valid = !timeout && mm < 2000;
      ranges.tof[i] = valid ? mm : -1;
      if (valid && mm <= kFloorMm[i] + CLIFF_MARGIN_MM) tofFloorAt[i] = now;
    }
    // Floor too far away, or no echo at all (a drop, or a black surface): stop.
    ranges.cliff[i] = now - tofFloorAt[i] > CLIFF_MISSING_MS;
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

namespace sensors {
void begin() {
  Wire.begin(PIN_I2C_SDA, PIN_I2C_SCL, 400000);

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

uint32_t echoEdges(int i) { return (i >= 0 && i < 2) ? sonar[i].edges : 0; }
}  // namespace sensors
