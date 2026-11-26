// STC Robot base controller (ESP32-S3).
//
// The ESP32 owns everything that must stay safe even if the mini PC hangs:
//   - motors only move while the host keeps sending drive commands (HOST_TIMEOUT_MS),
//   - forward speed is capped by the nearest obstacle (VL53L0X x2 + US-100 x2),
//   - E-stop (command or optional button input) stops the motors and opens the relay.
//
// Protocol: one JSON object per line over USB CDC.
//   host -> robot  {"cmd":"drive","v":0.2,"w":0.0}   m/s, rad/s; resend at >= 5 Hz
//                  {"cmd":"stop"}
//                  {"cmd":"estop","on":true}          latched until {"cmd":"estop","on":false}
//                  {"cmd":"ping"}                     -> hello
//   robot -> host  {"t":"hello","fw":"0.1.0","tof":[1,1]}   one entry per installed VL53L0X
//                  {"t":"tel",...}                     TELEMETRY_HZ, see sendTelemetry()
//                  {"t":"err","msg":"..."}
#include <Arduino.h>
#include <ArduinoJson.h>
#include "config.h"
#include "drive.h"
#include "sensors.h"

static const char* kFirmwareVersion = "0.1.0";

Wheel leftWheel(PIN_L_RPWM, PIN_L_LPWM, PIN_L_EN, PIN_L_ENC_A, PIN_L_ENC_B,
                LEFT_MOTOR_INVERT, LEFT_ENCODER_INVERT);
Wheel rightWheel(PIN_R_RPWM, PIN_R_LPWM, PIN_R_EN, PIN_R_ENC_A, PIN_R_ENC_B,
                 RIGHT_MOTOR_INVERT, RIGHT_ENCODER_INVERT);
DiffDrive drive(leftWheel, rightWheel);

static bool estopLatched = false;   // set by the host
static uint32_t lastDriveMs = 0;    // last drive command
static uint32_t lastHostMs = 0;     // last message of any kind
static bool relayClosed = false;
static char lineBuf[256];
static size_t lineLen = 0;

// ------------------------------------------------------------------- helpers
static void setRelay(bool closed) {
  relayClosed = closed;
  if (PIN_MOTOR_RELAY < 0) return;
  digitalWrite(PIN_MOTOR_RELAY, (closed ^ RELAY_ACTIVE_LOW) ? HIGH : LOW);
}

static bool estopButtonPressed() {
  return PIN_ESTOP_SENSE >= 0 && digitalRead(PIN_ESTOP_SENSE) == LOW;
}

static float batteryVolts() {
  if (PIN_BATTERY_ADC < 0) return NAN;
  return analogReadMilliVolts(PIN_BATTERY_ADC) / 1000.0f * BATTERY_DIVIDER;
}

// Forward speed multiplier from the nearest obstacle: 1 = free, 0 = stop.
static float forwardCap(int nearestMm) {
  if (nearestMm < 0) return 1.f;  // nothing seen
  if (nearestMm <= STOP_DISTANCE_MM) return 0.f;
  if (nearestMm >= SLOW_DISTANCE_MM) return 1.f;
  return float(nearestMm - STOP_DISTANCE_MM) / float(SLOW_DISTANCE_MM - STOP_DISTANCE_MM);
}

static void sendJson(JsonDocument& doc) {
  serializeJson(doc, Serial);
  Serial.write('\n');
}

static void sendError(const char* msg) {
  JsonDocument doc;
  doc["t"] = "err";
  doc["msg"] = msg;
  sendJson(doc);
}

static void sendHello(const Ranges& r) {
  JsonDocument doc;
  doc["t"] = "hello";
  doc["fw"] = kFirmwareVersion;
  // One entry per installed VL53L0X: 1 = answered on I2C, 0 = missing/broken.
  JsonArray tof = doc["tof"].to<JsonArray>();
  for (int i = 0; i < 3; i++)
    if (r.tofInstalled[i]) tof.add(r.tofOk[i] ? 1 : 0);
  sendJson(doc);
}

static void sendTelemetry(const Ranges& r, float cap, bool hostAlive, bool estop) {
  JsonDocument doc;
  doc["t"] = "tel";
  doc["ms"] = millis();
  doc["v"] = serialized(String(drive.measuredV(), 3));
  doc["w"] = serialized(String(drive.measuredW(), 3));
  doc["tv"] = serialized(String(drive.targetV(), 3));
  doc["tw"] = serialized(String(drive.targetW(), 3));
  JsonArray enc = doc["enc"].to<JsonArray>();
  enc.add(leftWheel.ticks());
  enc.add(rightWheel.ticks());
  JsonArray duty = doc["duty"].to<JsonArray>();
  duty.add(serialized(String(leftWheel.duty(), 2)));
  duty.add(serialized(String(rightWheel.duty(), 2)));
  JsonArray tof = doc["tof"].to<JsonArray>();
  for (int i = 0; i < 3; i++)
    if (r.tofInstalled[i]) tof.add(r.tof[i]);
  JsonArray us = doc["us"].to<JsonArray>();
  for (int mm : r.ultrasonic) us.add(mm);
  doc["near"] = r.nearestFront();
  doc["cap"] = serialized(String(cap, 2));
  doc["estop"] = estop;
  doc["host"] = hostAlive;
  doc["relay"] = relayClosed;
  float bat = batteryVolts();
  if (isnan(bat)) doc["bat"] = nullptr;
  else doc["bat"] = serialized(String(bat, 2));
  sendJson(doc);
}

// ------------------------------------------------------------------- commands
static void handleLine(const char* line, const Ranges& r) {
  JsonDocument doc;
  if (deserializeJson(doc, line)) {
    sendError("bad json");
    return;
  }
  const char* cmd = doc["cmd"] | "";
  lastHostMs = millis();

  if (strcmp(cmd, "drive") == 0) {
    float v = doc["v"] | 0.0f;
    float w = doc["w"] | 0.0f;
    if (!isfinite(v) || !isfinite(w)) {
      sendError("bad drive values");
      return;
    }
    drive.setTarget(v, w);
    lastDriveMs = millis();
  } else if (strcmp(cmd, "stop") == 0) {
    drive.stopNow();
  } else if (strcmp(cmd, "estop") == 0) {
    estopLatched = doc["on"] | true;
    if (estopLatched) drive.stopNow();
  } else if (strcmp(cmd, "ping") == 0) {
    sendHello(r);
  } else {
    sendError("unknown cmd");
  }
}

static void readSerial(const Ranges& r) {
  while (Serial.available()) {
    char c = (char)Serial.read();
    if (c == '\n' || c == '\r') {
      if (lineLen) {
        lineBuf[lineLen] = 0;
        handleLine(lineBuf, r);
        lineLen = 0;
      }
    } else if (lineLen < sizeof(lineBuf) - 1) {
      lineBuf[lineLen++] = c;
    } else {
      lineLen = 0;  // overlong line: drop it
      sendError("line too long");
    }
  }
}

// ------------------------------------------------------------------- main
void setup() {
  // Motor power off first, before anything else can go wrong.
  if (PIN_MOTOR_RELAY >= 0) pinMode(PIN_MOTOR_RELAY, OUTPUT);
  setRelay(false);
  if (PIN_ESTOP_SENSE >= 0) pinMode(PIN_ESTOP_SENSE, INPUT_PULLUP);

  Serial.begin(115200);
  drive.begin();
  sensors::begin();
  sendHello(sensors::poll());
}

void loop() {
  static uint32_t lastControlMs = millis();
  static uint32_t lastTelemetryMs = 0;
  const uint32_t now = millis();

  const Ranges& r = sensors::poll();
  readSerial(r);

  const bool estop = estopLatched || estopButtonPressed();
  const bool driving = now - lastDriveMs < HOST_TIMEOUT_MS;
  // Keep motor power on while a host is around (avoids relay chatter between commands);
  // cut it on E-stop or when the host has been silent for a few seconds.
  const bool hostAlive = now - lastHostMs < 3000;
  setRelay(!estop && hostAlive);

  if (now - lastControlMs >= 1000 / CONTROL_HZ) {
    float dt = (now - lastControlMs) / 1000.0f;
    lastControlMs = now;
    if (!driving) drive.setTarget(0, 0);  // watchdog: no fresh command -> stop
    drive.update(dt, forwardCap(r.nearestFront()), !estop && relayClosed);
  }

  if (now - lastTelemetryMs >= 1000 / TELEMETRY_HZ) {
    lastTelemetryMs = now;
    sendTelemetry(r, forwardCap(r.nearestFront()), hostAlive, estop);
  }
}
