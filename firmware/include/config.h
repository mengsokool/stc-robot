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
// Looking DOWN at the floor, one ahead of the wheels and one behind them (CLIFF_SIDE_*),
// angled out so the spot lands >= 10 cm from the wheel (~4 cm to stop from 0.25 m/s).
// A reading much longer than the floor (or no reading at all) = edge / step down.
#define PIN_I2C_SDA        40
#define PIN_I2C_SCL        41
#define PIN_TOF_XSHUT_1    38   // cliff sensor 1: REAR (see CLIFF_SIDE_*)
#define PIN_TOF_XSHUT_2    39   // cliff sensor 2: FRONT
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
#define ENCODER_TICKS_PER_REV 5700   // encoder counts per WHEEL turn. Was 1320: the LiDAR showed the robot moving
                                     // ~1/4.3 of what the wheels counted (2026-12-16, scan matching)

// ---- Limits -------------------------------------------------------------------
#define MAX_LINEAR_MPS       1.20f   // the Pi plans the speed (LiDAR); this is only the ceiling.
                                     // IBT-2 + these motors: ~2.0 m/s at full duty, no load (2026-12-15)
#define MAX_ANGULAR_RPS      3.00f   // wheels at the body centre: spins on the spot
// Speed changes follow an S-curve (limited jerk), so a tall robot starts and stops gently.
// Soft for everything ordinary (starting, a visitor, a mode change); hard only when it
// matters: something at the stop distance, an edge, E-stop, or the host gone silent.
#define MAX_ACCEL_MPS2       0.30f   // speeding up (2026-12-15: 0.40 felt like a jolt)
#define SOFT_DECEL_MPS2      0.35f   // ordinary slowing down and stopping
#define SOFT_JERK_MPS3       0.60f
#define HARD_DECEL_MPS2      1.20f   // something is close, "brake", or the host went silent
#define HARD_JERK_MPS3       8.00f
// Motor power may change by at most this much per second (1.0 = 0 to full in 1 s) in
// ordinary driving, so the speed loop can't kick the motors or pull current spikes.
// Hard stops skip it.
#define DUTY_SLEW_PER_S      1.50f
#define MAX_ANG_ACCEL        4.00f   // rad/s^2
#define MAX_ANG_JERK         20.0f   // rad/s^3
#define PWM_FREQ_HZ          20000   // above hearing range
#define PWM_BITS             10
#define PWM_MIN_DUTY         0.13f   // below this the gear motors don't start (IBT-2: 0.11-0.13, 2026-12-15, wheels lifted)

// ---- Safety distances (mm) ------------------------------------------------------
// Front ultrasonic (upper body): forward motion is refused closer than STOP, slowed below SLOW.
#define STOP_DISTANCE_MM     200
#define SLOW_DISTANCE_MM     700
// Rear ultrasonic: the same for reversing.
#define REAR_STOP_DISTANCE_MM 250
#define REAR_SLOW_DISTANCE_MM 600
// Cliff sensors: distance from the sensor to flat floor along its beam. MEASURE IT on
// your robot (telemetry "tof") and set it here. The floor counts as missing when it is
// further or closer than the limits below, as a height (mm up/down from the floor), or
// when there is no valid reading for CLIFF_MISSING_MS: that is a cliff and the robot stops
// driving that way.
// Per sensor (1, 2, 3): they are not mounted at the same height or angle.
// Measured 2026-12-15 on flat floor, new frame, 50 readings each (sd ~2 mm):
//   sensor 1 (rear)  183.6 mm; a 20 mm block -> 163.6 mm: the beam is vertical (cos 1.00)
//   sensor 2 (front) 108.6 mm; a 20 mm block ->  84.3 mm: tilted ~35 deg forward (cos 0.82)
#define CLIFF_FLOOR_1_MM     184
#define CLIFF_FLOOR_2_MM     109
#define CLIFF_FLOOR_3_MM     80
// cos(beam angle from vertical) x 100: turns a change along the beam into a height.
// Measure with a flat block of known height (>= 20 mm, wide enough to fill the beam):
// height / (floor reading - reading on the block) x 100.
#define CLIFF_COS_1          100
#define CLIFF_COS_2          82
#define CLIFF_COS_3          100
// Which way each sensor looks: 1 = ahead of the wheels (an edge there stops driving forward,
// reversing is still allowed), -1 = behind them (an edge there stops reversing).
#define CLIFF_SIDE_1         -1
#define CLIFF_SIDE_2         1
#define CLIFF_SIDE_3         1
// 0 = the sensor is read and reported but never stops the robot (don't trust it yet).
// THERE IS NO EDGE PROTECTION ON A SIDE THAT IS 0: no stairs or steps.
#define CLIFF_USE_1          1
#define CLIFF_USE_2          1
#define CLIFF_USE_3          1
// Limits as a HEIGHT from the floor, the same for every sensor whatever its angle.
// Readings wobble +-2 mm (up to ~5 mm once in a while), so stay well above that.
#define CLIFF_DROP_MM        15      // the floor this much LOWER = an edge / step down
#define CLIFF_STEP_UP_MM     15      // the floor this much HIGHER = a step up or a low obstacle
// Hysteresis: after a cliff, the floor must be back within this height before driving on
// that way again, so a step right at the limit doesn't make the robot stop-start.
#define CLIFF_RELEASE_MM     10
#define CLIFF_MISSING_MS     60      // two bad readings in a row
// A wheel with at least this much power and no encoder count for this long: stop both motors
// (2026-12-15: a dead left encoder made the speed loop drive that wheel at full power).
#define STUCK_DUTY           0.30f
#define STUCK_SECONDS        0.5f
#define FAULT_PAUSE_S        1.0f    // motors off this long after one, then it may drive again
#define FAULT_LATCH_COUNT    4       // this many within FAULT_WINDOW_S: off until restart
#define FAULT_WINDOW_S       30.0f
#define HOST_TIMEOUT_MS      300     // no drive command for this long -> stop (host crashed/unplugged)

// ---- Speed controller (per wheel, on wheel speed in m/s) -------------------------
#define PID_KP               6.9f   // x4.3 with the tick fix (same loop as before)
#define PID_KI               17.0f
#define PID_I_LIMIT          0.06f  // m/s*s
// Open-loop duty = PWM_STATIC_DUTY + PID_FF * speed. Measured 2026-11-30 with the wheels lifted,
// both wheels alike; the loop adds what the load on the floor needs.
#define PID_FF               2.03f  // duty per real m/s (full duty ~0.46 m/s on the floor)  // IBT-2, re-measured 2026-12-15 (duty 0.2 -> 0.36 m/s, 1.0 -> 1.99 m/s)
#define PWM_STATIC_DUTY      0.05f   // friction: the duty that only just keeps a wheel turning

// ---- Loop rates -----------------------------------------------------------------
#define CONTROL_HZ           50
#define TELEMETRY_HZ         20
#define ULTRASONIC_PERIOD_MS 40      // per ping; the two US-100 take turns, so each fires every 80 ms
