#pragma once
// ============================================================================
//  Everything that depends on the actual wiring and the robot's body.
//  CHECK EVERY PIN against your wiring before the first power-on with motors.
//
//  ESP32-S3 N16R8 pins to avoid: 0, 3, 45, 46 (strapping), 19, 20 (USB),
//  26-32 (flash), 33-37 (octal PSRAM), 43, 44 (UART0 / boot log).
//  Set a pin to -1 when it is not wired.
// ============================================================================

// ---- I2C: VL53L0X CLIFF sensors (SDA/SCL shared, one XSHUT each, -1 = not installed) ---
// Mounted in front of each drive wheel, looking DOWN at the floor, angled forward so the
// spot lands >= 10 cm ahead of the wheel (the robot needs ~4 cm to stop from 0.25 m/s).
// A reading much longer than the floor (or no reading at all) = edge / step down.
#define PIN_I2C_SDA        40
#define PIN_I2C_SCL        41
#define PIN_TOF_XSHUT_1    38   // cliff sensor, LEFT wheel
#define PIN_TOF_XSHUT_2    39   // cliff sensor, RIGHT wheel
#define PIN_TOF_XSHUT_3    -1   // not installed

// ---- 2x US-100 ultrasonic in TRIG/ECHO mode (jumper on the back REMOVED) --------
// ECHO is 5V when the US-100 runs on 5V: keep the voltage divider (3.3k) on each ECHO.
#define PIN_US1_TRIG       5    // US-100 #1: FRONT, upper body (tables, shelves the LiDAR's plane misses)
#define PIN_US1_ECHO       6
#define PIN_US2_TRIG       7    // US-100 #2: REAR (reversing)
#define PIN_US2_ECHO       21
// Never use GPIO 33-37 here: on the N16R8 they are wired to the octal PSRAM.
#if PIN_US2_ECHO >= 33 && PIN_US2_ECHO <= 37
#error "PIN_US2_ECHO is on a PSRAM pin (33-37) of the ESP32-S3 N16R8"
#endif

// ---- Left motor: IBT-2 (BTS7960) --------------------------------------------
#define PIN_L_RPWM         15   // forward
#define PIN_L_LPWM         16   // reverse
#define PIN_L_EN           2    // R_EN + L_EN tied together
#define PIN_L_ENC_A        8
#define PIN_L_ENC_B        9

// ---- Right motor: IBT-2 (BTS7960) -------------------------------------------
#define PIN_R_RPWM         17
#define PIN_R_LPWM         18
#define PIN_R_EN           1    // R_EN + L_EN tied together
#define PIN_R_ENC_A        10
#define PIN_R_ENC_B        11

// ---- Main power (self-holding relay) -------------------------------------------
// The push button feeds the battery to the 5V buck, the ESP32 boots and closes this
// relay at once; the relay then keeps the WHOLE robot powered after the button is
// released. Opening it switches everything off (Pi, ESP32, motors), so the firmware only
// does that at the end of a shutdown (see src/power.h). E-stop never touches it.
//
// The relay module is a 5V one; a 3.3V pin wired straight to IN works only one way
// (tested 2026-11-27: on L it never lets go, on H it never pulls in). The robot's wiring:
//
//   module jumper on H
//   GPIO4 ── LED (cathode at GPIO4, anode at IN) ── IN ──[1k]── 5V (module VCC)
//
//   GPIO HIGH: the LED blocks, the 1k lifts IN to 5V        -> relay ON
//   GPIO LOW:  IN is pulled down through the LED (~1.8V)     -> relay OFF
//   pin floating (ESP32 reset, flashing): IN at 5V          -> relay stays ON
//
// So the power also stays on while the ESP32 resets or is flashed.
#define PIN_MAIN_RELAY     4    // IN of the main relay module, through the LED
#define RELAY_ACTIVE_LOW   0    // 1: the relay closes when this pin is LOW
#define RELAY_OPEN_DRAIN   0    // 1: "off" = release the pin instead of driving it
// Pi 5 "safe to cut power" signal. In /boot/firmware/config.txt on the Pi:
//   dtoverlay=gpio-poweroff,gpiopin=26
// Pi GPIO26 (header pin 37) goes HIGH once the Pi has fully shut down.
// Wire Pi GPIO26 -> this pin, plus a common GND. -1 = not wired (timeout only).
// GPIO46 is a strapping pin, but it only matters together with GPIO0 held LOW (the
// BOOT button); the Pi keeps GPIO26 LOW while it runs and at power-on anyway.
#define PIN_PI_HALTED      46
#define POWEROFF_DELAY_MS    3000    // after the Pi reports halted, before cutting
#define POWEROFF_TIMEOUT_MS  60000   // cut anyway this long after a shutdown request
// Power button sense: reads whether the button is pressed while the robot is on.
// Needs its own signal (2nd pole of the button, or a diode/opto) because the relay
// contacts keep the button's power side live. -1 = not wired.
#define PIN_POWER_BUTTON   47
#define BUTTON_ACTIVE_HIGH 1    // 1: pin goes HIGH (3V3) while pressed
#define BUTTON_SHUTDOWN_MS  3000    // hold this long -> safe shutdown
#define BUTTON_FORCE_OFF_MS 10000   // hold this long -> cut power now (system frozen)
// Optional input that reads the E-stop button (LOW = pressed). -1 = not wired.
#define PIN_ESTOP_SENSE    -1
// Optional battery voltage through a divider into an ADC1 pin (GPIO 13 is free). -1 = not wired.
#define PIN_BATTERY_ADC    -1
#define BATTERY_DIVIDER    5.7f  // (R1 + R2) / R2, e.g. 47k + 10k

// ---- Motor direction / encoder polarity (flip if a wheel runs backwards) -----
#define LEFT_MOTOR_INVERT    0
#define RIGHT_MOTOR_INVERT   1   // mirrored mounting: usually the right side is inverted
#define LEFT_ENCODER_INVERT  0
#define RIGHT_ENCODER_INVERT 1

// ---- Robot body (measure yours) -----------------------------------------------
#define WHEEL_DIAMETER_M     0.100f  // wheel diameter
#define TRACK_WIDTH_M        0.360f  // distance between the two wheel centres
#define ENCODER_TICKS_PER_REV 1320   // encoder counts per WHEEL turn (motor CPR x gear ratio x 4 for full quad)

// ---- Limits -------------------------------------------------------------------
#define MAX_LINEAR_MPS       0.60f   // half a walking pace; what the sensors can still stop in time
#define MAX_ANGULAR_RPS      1.80f
// Speed changes follow an S-curve (limited jerk), so a tall robot starts and stops gently.
#define MAX_ACCEL_MPS2       0.40f   // speeding up
#define SOFT_DECEL_MPS2      0.50f   // ordinary slowing down and stopping
#define SOFT_JERK_MPS3       1.00f
#define HARD_DECEL_MPS2      1.20f   // something is close, "brake", or the host went silent
#define HARD_JERK_MPS3       8.00f
#define MAX_ANG_ACCEL        4.00f   // rad/s^2
#define MAX_ANG_JERK         20.0f   // rad/s^3
#define PWM_FREQ_HZ          20000   // above hearing range
#define PWM_BITS             10
#define PWM_MIN_DUTY         0.13f   // below this the gear motors don't start (measured 2026-11-30, wheels lifted)

// ---- Safety distances (mm) ------------------------------------------------------
// Front ultrasonic (upper body): forward motion is refused closer than STOP, slowed below SLOW.
#define STOP_DISTANCE_MM     200
#define SLOW_DISTANCE_MM     700
// Rear ultrasonic: the same for reversing.
#define REAR_STOP_DISTANCE_MM 250
#define REAR_SLOW_DISTANCE_MM 600
// Cliff sensors: distance from the sensor to flat floor along its beam. MEASURE IT on
// your robot (telemetry "tof") and set it here. A reading longer than
// CLIFF_FLOOR_MM + CLIFF_MARGIN_MM, or no valid reading for CLIFF_MISSING_MS, is a cliff:
// the robot stops at once and may only reverse until the floor is back.
// Per sensor (left wheel, right wheel, 3rd): the two are not mounted at the same height.
// Measured 2026-11-27 on flat floor: left 113 mm, right 184 mm.
#define CLIFF_FLOOR_LEFT_MM  113
#define CLIFF_FLOOR_RIGHT_MM 184
#define CLIFF_FLOOR_3_MM     80
// 0 = the sensor is read and reported but never stops the robot (don't trust it yet).
// 2026-11-30: the right one reads ~178 mm where 80 mm was measured, so it may not be
// looking at the floor. THERE IS NO EDGE PROTECTION ON A SIDE THAT IS 0: no stairs or steps.
#define CLIFF_USE_LEFT       1
#define CLIFF_USE_RIGHT      0
#define CLIFF_USE_3          1
#define CLIFF_MARGIN_MM      25      // a step down deeper than this is an edge (readings: +-5 mm)
#define CLIFF_STEP_UP_MM     25      // the floor this much CLOSER = a step up or a low obstacle: stop too
#define CLIFF_MISSING_MS     60      // two bad readings in a row
#define HOST_TIMEOUT_MS      300     // no drive command for this long -> stop (host crashed/unplugged)

// ---- Speed controller (per wheel, on wheel speed in m/s) -------------------------
#define PID_KP               1.6f
#define PID_KI               4.0f
// Open-loop duty = PWM_STATIC_DUTY + PID_FF * speed. Measured 2026-11-30 with the wheels lifted,
// both wheels alike; the loop adds what the load on the floor needs.
#define PID_FF               0.6f
#define PWM_STATIC_DUTY      0.09f   // friction: the duty that only just keeps a wheel turning

// ---- Loop rates -----------------------------------------------------------------
#define CONTROL_HZ           50
#define TELEMETRY_HZ         20
#define ULTRASONIC_PERIOD_MS 40      // per ping; the two US-100 take turns, so each fires every 80 ms
