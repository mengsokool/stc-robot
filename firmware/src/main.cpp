// STC Robot base controller (ESP32-S3).
//
// The ESP32 owns everything that must stay safe even if the Pi hangs:
//   - motors only move while the host keeps sending drive commands (HOST_TIMEOUT_MS),
//   - cliff sensors (VL53L0X, looking down ahead of and behind the wheels): an edge stops
//     the robot at once; it may then only drive straight away from it,
//   - forward speed is capped by the front ultrasonic, reversing by the rear one,
//   - E-stop (command or optional button input) disables the motor drivers,
//   - main power: closes the self-holding relay at boot and opens it only at the end of
//     a shutdown, once the Pi has halted (src/power.h).
//
// Protocol: one JSON object per line over USB CDC.
//   host -> robot  {"cmd":"drive","v":0.2,"w":0.0}   m/s, rad/s; resend at >= 5 Hz
//                                                     ("brake":true = slow down hard, not gently)
//                  {"cmd":"stop"}
//                  {"cmd":"estop","on":true}          latched until {"cmd":"estop","on":false}
//                  {"cmd":"ping"}                     -> hello
//                  {"cmd":"bench","on":true}          wheels lifted: ignore cliff/distance sensors
//                  {"cmd":"raw","l":0.2,"r":0.2}      bench only: fixed duty per wheel; resend >= 5 Hz
//                  {"cmd":"toffault","bus":false}     bench only: glitch the cliff sensors (recovery test)
//                  {"cmd":"poweroff"}                 the Pi is shutting down: cut power once it has halted
//                  {"cmd":"poweroff","cancel":true}   the Pi could not shut down after all
//   robot -> host  {"t":"hello","fw":"0.2.0","tof":[1,1],"haltPin":true,"button":true}
//                  {"t":"tel",...}                     TELEMETRY_HZ, see sendTelemetry()
//                  {"t":"button","action":"press"}    short press of the power button
//                  {"t":"power","state":"shutting_down","reason":"button"|"pi_halted"|"host"}
//                  {"t":"power","state":"off"}        last words before the relay opens
//                  {"t":"err","msg":"..."}
#include <Arduino.h>
#include <ArduinoJson.h>
#include <Wire.h>
#include "config.h"
#include "drive.h"
#include "power.h"
#include "sensors.h"

static const char* kFirmwareVersion = "0.3.21";

Wheel leftWheel(PIN_L_RPWM, PIN_L_LPWM, PIN_L_EN, PIN_L_ENC_A, PIN_L_ENC_B,
                LEFT_MOTOR_INVERT, LEFT_ENCODER_INVERT);
Wheel rightWheel(PIN_R_RPWM, PIN_R_LPWM, PIN_R_EN, PIN_R_ENC_A, PIN_R_ENC_B,
                 RIGHT_MOTOR_INVERT, RIGHT_ENCODER_INVERT);
DiffDrive drive(leftWheel, rightWheel);

static bool estopLatched = false;   // set by the host
static uint32_t lastDriveMs = 0;    // last drive command
static uint32_t lastHostMs = 0;     // last message of any kind
// Bench calibration (robot on a stand, wheels in the air). The floor sensors see "cliff"
// there, so bench mode ignores them; E-stop, the host watchdog and shutdown still apply.
// Off at every boot; the calibration script switches it off when done.
static bool benchMode = false;
static float rawL = 0, rawR = 0;
static uint32_t lastRawMs = 0;
static char lineBuf[256];
static size_t lineLen = 0;

// ------------------------------------------------------------------- helpers
static bool estopButtonPressed() {
  return PIN_ESTOP_SENSE >= 0 && digitalRead(PIN_ESTOP_SENSE) == LOW;
}

static float batteryVolts() {
  if (PIN_BATTERY_ADC < 0) return NAN;
  return analogReadMilliVolts(PIN_BATTERY_ADC) / 1000.0f * BATTERY_DIVIDER;
}

// Speed multiplier from an obstacle distance: 1 = free, 0 = stop.
static float speedCap(int mm, int stopMm, int slowMm) {
  if (mm < 0) return 1.f;  // nothing seen
  if (mm <= stopMm) return 0.f;
  if (mm >= slowMm) return 1.f;
  return float(mm - stopMm) / float(slowMm - stopMm);
}

static float forwardCap(const Ranges& r) {
  if (r.frontCliff()) return 0.f;
  return speedCap(r.front(), STOP_DISTANCE_MM, SLOW_DISTANCE_MM);
}

static float reverseCap(const Ranges& r) {
  if (r.rearCliff()) return 0.f;
  return speedCap(r.rear(), REAR_STOP_DISTANCE_MM, REAR_SLOW_DISTANCE_MM);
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
  JsonArray use = doc["cliffUse"].to<JsonArray>();  // 0 = reported only, never stops the robot
  for (int i = 0; i < 3; i++)
    if (r.tofInstalled[i]) use.add(sensors::cliffInUse(i) ? 1 : 0);
  JsonArray side = doc["cliffSide"].to<JsonArray>();  // 1 = ahead of the wheels, -1 = behind
  for (int i = 0; i < 3; i++)
    if (r.tofInstalled[i]) side.add(sensors::cliffSide(i));
  // Every address that answers on I2C (wiring check). Expect 0x30, 0x31 for the cliff
  // sensors; 0x29 = a sensor that never got re-addressed; empty = no power / SDA-SCL.
  JsonArray i2c = doc["i2c"].to<JsonArray>();
  for (uint8_t a = 0x08; a < 0x78; a++) {
    Wire.beginTransmission(a);
    if (Wire.endTransmission() == 0) i2c.add(a);
  }
  doc["haltPin"] = power::haltSignalWired();
  doc["button"] = power::buttonWired();
  sendJson(doc);
}

static void sendPowerState() {
  JsonDocument doc;
  doc["t"] = "power";
  doc["state"] = "shutting_down";
  doc["reason"] = power::reason();
  sendJson(doc);
}

// Why it stopped, since boot: cliff flags (and the last one: sensor, reading mm, height mm)
// and drive-command timeouts. For chasing stop-go while driving.
static uint32_t cliffStops = 0, watchdogStops = 0;
static int lastCliff[3] = {-1, 0, 0};

static void sendTelemetry(const Ranges& r, float cap, bool hostAlive, bool estop, bool motorsOn) {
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
  JsonArray cliff = doc["cliff"].to<JsonArray>();
  for (int i = 0; i < 3; i++)
    if (r.tofInstalled[i]) cliff.add(r.cliff[i] ? 1 : 0);
  JsonArray tofH = doc["tofH"].to<JsonArray>();  // height of the floor under each sensor, mm
  for (int i = 0; i < 3; i++)
    if (r.tofInstalled[i]) tofH.add(r.tofHeight[i]);
  JsonArray tofFix = doc["tofFix"].to<JsonArray>();  // [sensor losses, bus recoveries] since boot
  tofFix.add(sensors::tofLossCount());
  tofFix.add(sensors::busRecoveryCount());
  JsonArray us = doc["us"].to<JsonArray>();
  for (int mm : r.ultrasonic) us.add(mm);
  JsonArray edges = doc["usEdges"].to<JsonArray>();  // wiring check, see sensors.h
  edges.add(sensors::echoEdges(0));
  edges.add(sensors::echoEdges(1));
  doc["near"] = r.front();  // front ultrasonic (name kept for the daemon)
  doc["rear"] = r.rear();
  doc["cap"] = serialized(String(cap, 2));
  doc["estop"] = estop;
  doc["host"] = hostAlive;
  JsonArray stops = doc["stops"].to<JsonArray>();
  stops.add(cliffStops);
  stops.add(watchdogStops);
  stops.add(lastCliff[0]);
  stops.add(lastCliff[1]);
  stops.add(lastCliff[2]);
  doc["wheelFault"] = drive.wheelFault();
  doc["faultLatched"] = drive.faultLatched();  // 1 left, 2 right, 3 both: encoder not moving under power
  doc["relay"] = motorsOn;  // motor drivers enabled (name kept for the daemon)
  doc["pwr"] = power::shuttingDown() ? "shutting_down" : "on";
  doc["btn"] = power::buttonPressed();
  doc["halt"] = power::haltSignalHigh();
  if (benchMode) doc["bench"] = true;  // Pi GPIO26: 1 only once the Pi has halted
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
    drive.setTarget(v, w, doc["brake"] | false);
    lastDriveMs = millis();
  } else if (strcmp(cmd, "clearFault") == 0) {
    drive.clearFault();
  } else if (strcmp(cmd, "stop") == 0) {
    drive.stopNow();
  } else if (strcmp(cmd, "estop") == 0) {
    estopLatched = doc["on"] | true;
    if (estopLatched) drive.stopNow();
  } else if (strcmp(cmd, "bench") == 0) {
    benchMode = doc["on"] | false;
    rawL = rawR = 0;
    drive.stopNow();
  } else if (strcmp(cmd, "raw") == 0) {
    if (!benchMode) {
      sendError("raw needs bench mode");
      return;
    }
    float l = doc["l"] | 0.0f, rr = doc["r"] | 0.0f;
    if (!isfinite(l) || !isfinite(rr)) {
      sendError("bad raw values");
      return;
    }
    rawL = constrain(l, -1.0f, 1.0f);
    rawR = constrain(rr, -1.0f, 1.0f);
    lastRawMs = millis();
  } else if (strcmp(cmd, "toffault") == 0) {
    if (benchMode) sensors::simulateTofFault(doc["bus"] | false);
    else sendError("toffault needs bench mode");
  } else if (strcmp(cmd, "ping") == 0) {
    sendHello(r);
  } else if (strcmp(cmd, "poweroff") == 0) {
    if (doc["cancel"] | false) {
      power::cancelShutdown();
    } else {
      drive.stopNow();
      if (!power::shuttingDown()) {
        power::requestShutdown("host");
        sendPowerState();
      }
    }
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
  // Hold the main power on first: the visitor is still pressing the power button.
  power::begin();
  if (PIN_ESTOP_SENSE >= 0) pinMode(PIN_ESTOP_SENSE, INPUT_PULLUP);

  Serial.begin(115200);
  drive.begin();
  sensors::begin();
  sendHello(sensors::poll());
}

void loop() {
  static uint32_t lastControlMs = millis();
  static uint32_t lastTelemetryMs = 0;
  const Ranges& r = sensors::poll();
  readSerial(r);
  // After reading: a command handled just now sets lastDriveMs = millis(), and a "now" taken
  // before it would be older, so now - lastDriveMs wrapped round to ~4 billion ms -> "no
  // command", the watchdog braked. That was the stop-go while driving (more commands, more
  // often), up to 0.3.19.
  const uint32_t now = millis();

  switch (power::poll()) {
    case power::Event::ButtonPress: {
      JsonDocument doc;
      doc["t"] = "button";
      doc["action"] = "press";
      sendJson(doc);
      break;
    }
    case power::Event::ShutdownRequested:
      sendPowerState();
      break;
    case power::Event::None:
      break;
  }

  const bool estop = estopLatched || estopButtonPressed();
  const bool driving = now - lastDriveMs < HOST_TIMEOUT_MS;
  // Motor drivers stay enabled while a host is around (no enable chatter between commands)
  // and switch off on E-stop, during shutdown, or when the host has been silent a while.
  const bool hostAlive = now - lastHostMs < 3000;
  const bool motorsOn = !estop && hostAlive && !power::shuttingDown();

  // A wheel is near an edge: stop right now, don't wait for the next control tick.
  static bool wasCliff = false;
  const bool cliff = !benchMode && r.anyCliff();
  if (cliff && !wasCliff) {
    drive.stopNow();
    cliffStops++;
    for (int i = 0; i < 3; i++)
      if (r.tofInstalled[i] && r.cliff[i]) {
        lastCliff[0] = i;
        lastCliff[1] = r.tof[i];
        lastCliff[2] = r.tofHeight[i];
      }
  }
  wasCliff = cliff;

  if (now - lastControlMs >= 1000 / CONTROL_HZ) {
    float dt = (now - lastControlMs) / 1000.0f;
    lastControlMs = now;
    const bool raw = benchMode && now - lastRawMs < HOST_TIMEOUT_MS;
    if (raw) {
      drive.updateRaw(dt, rawL, rawR, motorsOn);
    } else {
      static bool wasDriving = false;
      if (wasDriving && !driving && (drive.targetV() != 0 || drive.targetW() != 0)) watchdogStops++;
      wasDriving = driving;
      if (!driving) drive.setTarget(0, 0, true);  // watchdog: no fresh command -> stop
      if (benchMode) drive.update(dt, 1.f, 1.f, true, motorsOn);
      else drive.update(dt, forwardCap(r), reverseCap(r), !cliff, motorsOn);
    }
  }

  if (now - lastTelemetryMs >= 1000 / TELEMETRY_HZ) {
    lastTelemetryMs = now;
    sendTelemetry(r, forwardCap(r), hostAlive, estop, motorsOn);
  }
}
