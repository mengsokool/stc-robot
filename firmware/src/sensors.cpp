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
uint32_t tofReadAt[3] = {0, 0, 0};
uint32_t tofFloorAt[3] = {0, 0, 0};  // last reading that looked like floor

Ranges ranges;

void pollTof() {
  uint32_t now = millis();
  for (int i = 0; i < 3; i++) {
    if (!ranges.tofInstalled[i]) continue;
    if (!ranges.tofOk[i]) {
      ranges.cliff[i] = true;  // fail safe: a broken cliff sensor can't see the edge
      continue;
    }
    // Continuous mode at ~33 ms; read only when a new result should be waiting.
    if (now - tofReadAt[i] >= 35) {
      uint16_t mm = tof[i].readRangeContinuousMillimeters();
      tofReadAt[i] = now;
      // Up to ~2 m: a long reading is exactly what a drop looks like.
      bool valid = !tof[i].timeoutOccurred() && mm < 2000;
      ranges.tof[i] = valid ? mm : -1;
      if (valid && mm <= CLIFF_FLOOR_MM + CLIFF_MARGIN_MM) tofFloorAt[i] = now;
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
  uint32_t readAt = 0;
};
Sonar sonar[2] = {{PIN_US1_TRIG, PIN_US1_ECHO}, {PIN_US2_TRIG, PIN_US2_ECHO}};
int nextSonar = 0;
uint32_t lastPingMs = 0;

void IRAM_ATTR onEcho(Sonar& s) {
  uint32_t now = micros();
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
  for (int i = 0; i < 3; i++) {
    if (kXshut[i] < 0) continue;
    pinMode(kXshut[i], OUTPUT);
    digitalWrite(kXshut[i], LOW);
  }
  delay(10);
  for (int i = 0; i < 3; i++) {
    if (kXshut[i] < 0) continue;
    ranges.tofInstalled[i] = true;
    pinMode(kXshut[i], INPUT);  // release: the breakout pulls XSHUT up to its own supply
    delay(10);
    tof[i].setTimeout(60);
    if (tof[i].init()) {
      tof[i].setAddress(kAddress[i]);
      tof[i].setMeasurementTimingBudget(33000);
      tof[i].startContinuous();
      ranges.tofOk[i] = true;
      tofFloorAt[i] = millis();  // grace period until the first readings arrive
    } else {
      ranges.tofOk[i] = false;
      pinMode(kXshut[i], OUTPUT);
      digitalWrite(kXshut[i], LOW);  // keep a failed sensor off the bus at 0x29
    }
  }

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
}  // namespace sensors
