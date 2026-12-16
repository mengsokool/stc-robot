#pragma once
#include <Arduino.h>
#include <ESP32Encoder.h>

// One wheel: IBT-2 (BTS7960) H-bridge + quadrature encoder + PI speed loop.
class Wheel {
 public:
  Wheel(int rpwm, int lpwm, int en, int encA, int encB, bool invertMotor, bool invertEncoder);
  void begin();
  void enable(bool on);
  // Closed-loop speed control; call at CONTROL_HZ with the loop period. gentle: motor power
  // changes at most DUTY_SLEW_PER_S (ordinary driving); false: at once (hard stops).
  void update(float targetMps, float dt, bool gentle = true);
  // Bench calibration: fixed duty, no speed loop (speed is still measured).
  void driveRaw(float duty, float dt);
  void stop();                       // duty 0 and reset the integrator
  float speedMps() const { return speed_; }
  int64_t ticks() const;
  float duty() const { return duty_; }
  // Power on the motor but the encoder doesn't move (a loose encoder wire, or the wheel held):
  // how long, s. The speed loop would otherwise keep raising the power up to full.
  float stuckSeconds() const { return stuck_; }
  // Motors off: keep measuring (so the reported speed is real, not the last one) and reset.
  void idle(float dt) { measure(dt); stuck_ = 0; }

 private:
  void measure(float dt);
  void writeDuty(float duty);        // -1..1
  int rpwm_, lpwm_, en_, encA_, encB_;
  bool invertMotor_, invertEncoder_;
  ESP32Encoder encoder_;
  int64_t lastTicks_ = 0;
  float speed_ = 0, integral_ = 0, duty_ = 0, stuck_ = 0;
};

// Differential drive: (v, w) -> wheel speeds, with acceleration limits and the
// obstacle speed cap applied before the wheels see anything.
class DiffDrive {
 public:
  DiffDrive(Wheel& left, Wheel& right) : left_(left), right_(right) {}
  void begin();
  // m/s, rad/s (clamped to limits). brake: slow down hard instead of gently.
  void setTarget(float v, float w, bool brake = false);
  // forwardCap / reverseCap: 0..1 speed multipliers from the front / rear sensors.
  // turnAllowed = false (cliff under a wheel): no rotation, only straight reversing.
  void update(float dt, float forwardCap, float reverseCap, bool turnAllowed, bool allowed);
  // Bench calibration (wheels off the ground): raw duty per wheel, no ramps, no caps.
  void updateRaw(float dt, float leftDuty, float rightDuty, bool allowed);
  void stopNow();                    // immediate stop, also clears the target
  float measuredV() const;
  float measuredW() const;
  float targetV() const { return targetV_; }
  float targetW() const { return targetW_; }
  // 0 = fine, 1 = left, 2 = right, 3 = both: a wheel got power and its encoder didn't move
  // (held against something, or the encoder isn't seeing it). The motors pause for
  // FAULT_PAUSE_S, then it may try again; FAULT_LATCH_COUNT of them within FAULT_WINDOW_S
  // (a dead encoder, not a jammed wheel) keep them off until a restart or "clearFault".
  int wheelFault() const { return fault_; }
  bool faultLatched() const { return latched_; }
  void clearFault() { fault_ = 0; latched_ = false; faults_ = 0; }

 private:
  int fault_ = 0;
  bool latched_ = false;
  int faults_ = 0;
  float faultT_ = 0, windowT_ = 0;
  Wheel& left_;
  Wheel& right_;
  float targetV_ = 0, targetW_ = 0;  // requested by the host
  float cmdV_ = 0, cmdW_ = 0;        // after ramping and safety
  float accV_ = 0, accW_ = 0;        // how fast cmdV_ / cmdW_ are changing now
  bool brake_ = false;
};
