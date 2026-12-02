#pragma once
#include <Arduino.h>

// Distances in mm; -1 = no valid reading (sensor missing, out of range, or stale).
struct Ranges {
  int tof[3] = {-1, -1, -1};     // VL53L0X cliff sensors, distance to the floor (~30-1200 mm)
  bool cliff[3] = {false, false, false};  // edge / step down seen (or the sensor is broken)
  int ultrasonic[2] = {-1, -1};  // US-100 #1 front (upper body), #2 rear (~20-4500 mm)
  bool tofInstalled[3] = {false, false, false};  // XSHUT pin configured
  bool tofOk[3] = {false, false, false};         // installed and answered on I2C
  int front() const { return ultrasonic[0]; }
  int rear() const { return ultrasonic[1]; }
  bool anyCliff() const { return cliff[0] || cliff[1] || cliff[2]; }
};

namespace sensors {
void begin();
// Non-blocking; call every loop. Returns the latest readings.
const Ranges& poll();
// How many times ECHO of ultrasonic i changed level since boot (0 = nothing arrives).
uint32_t echoEdges(int i);
// False: this cliff sensor is only reported, it never stops the robot (config.h CLIFF_USE_*).
bool cliffInUse(int i);
// Since boot: how often a cliff sensor stopped answering, and how often the I2C bus was freed.
uint32_t tofLossCount();
uint32_t busRecoveryCount();
// Bench check of the recovery: reset every ToF behind the firmware's back (and hold SDA low).
void simulateTofFault(bool hangBus);
}  // namespace sensors
