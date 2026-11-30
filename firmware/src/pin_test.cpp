// Bench test for the motor driver signals, readable with a multimeter. It runs the real
// Wheel code (drive.cpp) with the EN pins left out, so the motors do not run while there is
// PWM; the EN pins are then tested alone, with PWM at 0. Every pin is read back by the chip.
// GPIO4 is left alone, so the main relay stays on.
//   pio run -e pintest -t upload     (put the normal firmware back with: -e base)
#include <Arduino.h>
#include "driver/gpio.h"
#include "config.h"
#include "drive.h"

static Wheel leftWheel(PIN_L_RPWM, PIN_L_LPWM, -1, PIN_L_ENC_A, PIN_L_ENC_B, LEFT_MOTOR_INVERT, LEFT_ENCODER_INVERT);
static Wheel rightWheel(PIN_R_RPWM, PIN_R_LPWM, -1, PIN_R_ENC_A, PIN_R_ENC_B, RIGHT_MOTOR_INVERT, RIGHT_ENCODER_INVERT);
static const int kPins[] = {PIN_L_RPWM, PIN_L_LPWM, PIN_R_RPWM, PIN_R_LPWM, PIN_L_EN, PIN_R_EN};

// Share of the time the pin is HIGH, measured on the pin itself.
static int highPercent(int pin) {
  uint32_t high = 0, n = 0, t0 = micros();
  while (micros() - t0 < 20000) {
    high += gpio_get_level((gpio_num_t)pin);
    n++;
  }
  return (high * 100 + n / 2) / n;
}

static void show(const char* what) {
  for (int s = 0; s < 2; s++) {
    Serial.printf("%-28s", what);
    for (int p : kPins) Serial.printf("  GPIO%d %3d%%", p, highPercent(p));
    Serial.println();
    delay(2300);
  }
}

void setup() {
  for (int p : {PIN_L_EN, PIN_R_EN}) {
    pinMode(p, OUTPUT);
    digitalWrite(p, LOW);
  }
  Serial.begin(115200);
  delay(1500);
  leftWheel.begin();
  rightWheel.begin();
  for (int p : kPins) gpio_input_enable((gpio_num_t)p);
}

void loop() {
  rightWheel.driveRaw(0.3f, 0.02f);
  show("RIGHT fwd 30% (EN off)");
  rightWheel.driveRaw(-0.3f, 0.02f);
  show("RIGHT rev 30% (EN off)");
  rightWheel.stop();
  leftWheel.driveRaw(0.3f, 0.02f);
  show("LEFT  fwd 30% (EN off)");
  leftWheel.driveRaw(-0.3f, 0.02f);
  show("LEFT  rev 30% (EN off)");
  leftWheel.stop();
  digitalWrite(PIN_R_EN, HIGH);
  show("RIGHT EN on, PWM 0");
  digitalWrite(PIN_R_EN, LOW);
  digitalWrite(PIN_L_EN, HIGH);
  show("LEFT  EN on, PWM 0");
  digitalWrite(PIN_L_EN, LOW);
}
