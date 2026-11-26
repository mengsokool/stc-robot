#pragma once
#include <Arduino.h>
#include <ESP32Encoder.h>

// One wheel: IBT-2 (BTS7960) H-bridge + quadrature encoder + PI speed loop.
class Wheel {
 public:
  Wheel(int rpwm, int lpwm, int en, int encA, int encB, bool invertMotor, bool invertEncoder);
  void begin();
  void enable(bool on);
  // Closed-loop speed control; call at CONTROL_HZ with the loop period.
  void update(float targetMps, float dt);
  void stop();                       // duty 0 and reset the integrator
  float speedMps() const { return speed_; }
  int64_t ticks() const;
  float duty() const { return duty_; }

 private:
  void writeDuty(float duty);        // -1..1
  int rpwm_, lpwm_, en_, encA_, encB_;
  bool invertMotor_, invertEncoder_;
  ESP32Encoder encoder_;
  int64_t lastTicks_ = 0;
  float speed_ = 0, integral_ = 0, duty_ = 0;
};

// Differential drive: (v, w) -> wheel speeds, with acceleration limits and the
// obstacle speed cap applied before the wheels see anything.
class DiffDrive {
 public:
  DiffDrive(Wheel& left, Wheel& right) : left_(left), right_(right) {}
  void begin();
  void setTarget(float v, float w);  // m/s, rad/s (clamped to limits)
  // forwardCap: 0..1 multiplier for forward speed from the obstacle sensors.
  void update(float dt, float forwardCap, bool allowed);
  void stopNow();                    // immediate stop, also clears the target
  float measuredV() const;
  float measuredW() const;
  float targetV() const { return targetV_; }
  float targetW() const { return targetW_; }

 private:
  Wheel& left_;
  Wheel& right_;
  float targetV_ = 0, targetW_ = 0;  // requested by the host
  float cmdV_ = 0, cmdW_ = 0;        // after ramping and safety
};
