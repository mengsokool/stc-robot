#include "drive.h"
#include "config.h"

namespace {
constexpr float kMetersPerTick = PI * WHEEL_DIAMETER_M / ENCODER_TICKS_PER_REV;
constexpr uint32_t kPwmMax = (1u << PWM_BITS) - 1;

void pwmAttach(int pin) {
#if ESP_ARDUINO_VERSION_MAJOR >= 3
  ledcAttach(pin, PWM_FREQ_HZ, PWM_BITS);
#else
  // Core 2.x: one LEDC channel per pin, allocated in order.
  static int nextChannel = 0;
  ledcSetup(nextChannel, PWM_FREQ_HZ, PWM_BITS);
  ledcAttachPin(pin, nextChannel);
  nextChannel++;
#endif
}

#if ESP_ARDUINO_VERSION_MAJOR < 3
int channelFor(int pin) {
  // Must mirror the allocation order in pwmAttach (see Wheel::begin call order).
  static int pins[8] = {-1, -1, -1, -1, -1, -1, -1, -1};
  for (int i = 0; i < 8; i++) {
    if (pins[i] == pin) return i;
    if (pins[i] == -1) { pins[i] = pin; return i; }
  }
  return 0;
}
#endif

void pwmWrite(int pin, uint32_t duty) {
#if ESP_ARDUINO_VERSION_MAJOR >= 3
  ledcWrite(pin, duty);
#else
  ledcWrite(channelFor(pin), duty);
#endif
}

float clampf(float x, float lo, float hi) { return x < lo ? lo : (x > hi ? hi : x); }

float approach(float current, float target, float maxStep) {
  if (target > current + maxStep) return current + maxStep;
  if (target < current - maxStep) return current - maxStep;
  return target;
}

// Moves `cmd` towards `target` along an S-curve: the acceleration `acc` builds up and fades
// out at `jerk`, up to `maxUp` (speeding up) or `maxDown` (slowing down).
void sCurve(float& cmd, float& acc, float target, float dt, float maxUp, float maxDown, float jerk) {
  const float d = target - cmd;
  if (fabsf(d) < 1e-4f) {
    cmd = target;
    acc = 0;
    return;
  }
  if (acc * d < 0) acc = 0;  // the goal changed sides: don't keep going the old way
  const bool slowing = fabsf(target) < fabsf(cmd) || target * cmd < 0;
  // Ease off near the goal: sqrt(2 j d) is the acceleration that fades to 0 right there.
  float want = fminf(slowing ? maxDown : maxUp, sqrtf(2 * jerk * fabsf(d)));
  acc = approach(acc, copysignf(want, d), jerk * dt);
  const float step = acc * dt;
  if (fabsf(step) >= fabsf(d)) {
    cmd = target;
    acc = 0;
  } else {
    cmd += step;
  }
}
}  // namespace

Wheel::Wheel(int rpwm, int lpwm, int en, int encA, int encB, bool invertMotor, bool invertEncoder)
    : rpwm_(rpwm), lpwm_(lpwm), en_(en), encA_(encA), encB_(encB),
      invertMotor_(invertMotor), invertEncoder_(invertEncoder) {}

void Wheel::begin() {
  pwmAttach(rpwm_);
  pwmAttach(lpwm_);
#if ESP_ARDUINO_VERSION_MAJOR < 3
  channelFor(rpwm_);
  channelFor(lpwm_);
#endif
  pwmWrite(rpwm_, 0);
  pwmWrite(lpwm_, 0);
  if (en_ >= 0) {
    pinMode(en_, OUTPUT);
    digitalWrite(en_, LOW);
  }
  ESP32Encoder::useInternalWeakPullResistors = puType::up;
  encoder_.attachFullQuad(encA_, encB_);  // hardware pulse counter, 4 counts per cycle
  encoder_.clearCount();
  lastTicks_ = 0;
}

void Wheel::enable(bool on) {
  if (en_ >= 0) digitalWrite(en_, on ? HIGH : LOW);
  if (!on) stop();
}

int64_t Wheel::ticks() const {
  int64_t t = const_cast<ESP32Encoder&>(encoder_).getCount();
  return invertEncoder_ ? -t : t;
}

void Wheel::writeDuty(float duty) {
  duty_ = clampf(duty, -1.f, 1.f);
  float d = invertMotor_ ? -duty_ : duty_;
  uint32_t raw = (uint32_t)(fabsf(d) * kPwmMax);
  // IBT-2: drive one side, hold the other at 0.
  if (d > 0) {
    pwmWrite(lpwm_, 0);
    pwmWrite(rpwm_, raw);
  } else {
    pwmWrite(rpwm_, 0);
    pwmWrite(lpwm_, raw);
  }
}

void Wheel::stop() {
  integral_ = 0;
  writeDuty(0);
}

void Wheel::measure(float dt) {
  int64_t now = ticks();
  float measured = (now - lastTicks_) * kMetersPerTick / dt;
  lastTicks_ = now;
  // Light low-pass: encoder steps at 50 Hz are coarse at walking speeds.
  speed_ = 0.6f * speed_ + 0.4f * measured;
}

void Wheel::driveRaw(float duty, float dt) {
  measure(dt);
  integral_ = 0;
  writeDuty(duty);
}

void Wheel::update(float targetMps, float dt) {
  measure(dt);

  if (fabsf(targetMps) < 0.005f) {
    stop();
    return;
  }

  float error = targetMps - speed_;
  integral_ = clampf(integral_ + error * dt, -0.25f, 0.25f);
  float duty = copysignf(PWM_STATIC_DUTY, targetMps) + PID_FF * targetMps + PID_KP * error + PID_KI * integral_;
  // Jump over the gearbox deadband so small speeds still move the robot. Only from a
  // standstill: a turning wheel keeps going on less, and forcing it up makes it hunt.
  const bool standstill = fabsf(speed_) < 0.01f;
  if (standstill && fabsf(duty) > 0.001f && fabsf(duty) < PWM_MIN_DUTY) duty = copysignf(PWM_MIN_DUTY, duty);
  writeDuty(duty);
}

void DiffDrive::begin() {
  left_.begin();
  right_.begin();
}

void DiffDrive::setTarget(float v, float w, bool brake) {
  brake_ = brake;
  targetV_ = clampf(v, -MAX_LINEAR_MPS, MAX_LINEAR_MPS);
  targetW_ = clampf(w, -MAX_ANGULAR_RPS, MAX_ANGULAR_RPS);
}

void DiffDrive::stopNow() {
  targetV_ = targetW_ = cmdV_ = cmdW_ = accV_ = accW_ = 0;
  left_.stop();
  right_.stop();
}

void DiffDrive::update(float dt, float forwardCap, float reverseCap, bool turnAllowed, bool allowed) {
  if (!allowed) {
    stopNow();
    left_.enable(false);
    right_.enable(false);
    return;
  }
  left_.enable(true);
  right_.enable(true);

  // Front sensors limit forward motion, the rear sensor limits reversing.
  float v = targetV_ > 0 ? targetV_ * forwardCap : targetV_ * reverseCap;
  float w = turnAllowed ? targetW_ : 0.f;

  // Gentle, unless a distance sensor is holding us back or the host wants a quick stop.
  // A distance sensor that only slows us a little does it gently too.
  const bool hard = (brake_ || fabsf(v) < 0.35f * fabsf(targetV_)) && fabsf(v) < fabsf(cmdV_);
  const bool away = brake_ && fabsf(v) > fabsf(cmdV_);  // backing off from an edge: at once
  sCurve(cmdV_, accV_, v, dt, away ? HARD_DECEL_MPS2 : MAX_ACCEL_MPS2, hard ? HARD_DECEL_MPS2 : SOFT_DECEL_MPS2,
         hard || away ? HARD_JERK_MPS3 : SOFT_JERK_MPS3);
  sCurve(cmdW_, accW_, w, dt, MAX_ANG_ACCEL, MAX_ANG_ACCEL * (brake_ ? 2 : 1), MAX_ANG_JERK * (brake_ ? 3 : 1));
  // Hard stops: no ramp when something is at the stop distance or a wheel nears an edge.
  if ((forwardCap <= 0.f && cmdV_ > 0) || (reverseCap <= 0.f && cmdV_ < 0)) cmdV_ = accV_ = 0;
  if (!turnAllowed) cmdW_ = accW_ = 0;

  float half = TRACK_WIDTH_M / 2;
  left_.update(cmdV_ - cmdW_ * half, dt);
  right_.update(cmdV_ + cmdW_ * half, dt);
}

void DiffDrive::updateRaw(float dt, float leftDuty, float rightDuty, bool allowed) {
  targetV_ = targetW_ = cmdV_ = cmdW_ = accV_ = accW_ = 0;
  left_.enable(allowed);
  right_.enable(allowed);
  left_.driveRaw(allowed ? leftDuty : 0, dt);
  right_.driveRaw(allowed ? rightDuty : 0, dt);
}

float DiffDrive::measuredV() const { return (left_.speedMps() + right_.speedMps()) / 2; }
float DiffDrive::measuredW() const { return (right_.speedMps() - left_.speedMps()) / TRACK_WIDTH_M; }
