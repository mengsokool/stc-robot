#pragma once
#include <Arduino.h>

// Distances in mm; -1 = no valid reading (sensor missing, out of range, or stale).
struct Ranges {
  int tof[3] = {-1, -1, -1};     // VL53L0X #1..#3 (~30-1200 mm)
  int ultrasonic[2] = {-1, -1};  // US-100 #1, #2 (~20-4500 mm)
  bool tofInstalled[3] = {false, false, false};  // XSHUT pin configured
  bool tofOk[3] = {false, false, false};         // installed and answered on I2C
  // Closest valid obstacle ahead, or -1 when nothing is seen.
  int nearestFront() const;
};

namespace sensors {
void begin();
// Non-blocking; call every loop. Returns the latest readings.
const Ranges& poll();
}  // namespace sensors
