#pragma once
// ============================================================================
//  Everything that depends on the actual wiring and the robot's body.
//  CHECK EVERY PIN against your wiring before the first power-on with motors.
//
//  ESP32-S3 N16R8 pins to avoid: 0, 3, 45, 46 (strapping), 19, 20 (USB),
//  26-32 (flash), 33-37 (octal PSRAM), 43, 44 (UART0 / boot log).
//  Set a pin to -1 when it is not wired.
// ============================================================================

// ---- I2C: VL53L0X (SDA/SCL shared, one XSHUT each; up to 3, -1 = not installed) ---
#define PIN_I2C_SDA        40
#define PIN_I2C_SCL        41
#define PIN_TOF_XSHUT_1    38   // VL53L0X #1
#define PIN_TOF_XSHUT_2    39   // VL53L0X #2
#define PIN_TOF_XSHUT_3    -1   // not installed

// ---- 2x US-100 ultrasonic in TRIG/ECHO mode (jumper on the back REMOVED) --------
// ECHO is 5V when the US-100 runs on 5V: keep the voltage divider (3.3k) on each ECHO.
#define PIN_US1_TRIG       5    // US-100 #1
#define PIN_US1_ECHO       6
#define PIN_US2_TRIG       7    // US-100 #2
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

// ---- Power / safety ----------------------------------------------------------
// Relay that switches the 12V motor bus. Firmware opens it on E-stop and while no
// host is talking to it. -1 if the relay is only driven by the button.
#define PIN_MOTOR_RELAY    4    // IN of the 12V relay module
#define RELAY_ACTIVE_LOW   0    // most blue relay modules switch on LOW: set 1 for those
// Optional input that reads the E-stop button (LOW = pressed). -1 = not wired.
#define PIN_ESTOP_SENSE    -1
// Optional battery voltage through a divider into an ADC pin. -1 = not wired.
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
#define MAX_LINEAR_MPS       0.35f   // indoor PR robot: walking pace or slower
#define MAX_ANGULAR_RPS      1.20f
#define MAX_ACCEL_MPS2       0.40f   // ramp so a tall robot doesn't rock or tip
#define PWM_FREQ_HZ          20000   // above hearing range
#define PWM_BITS             10
#define PWM_MIN_DUTY         0.12f   // below this the gear motors don't turn (deadband)

// ---- Safety distances (mm) ------------------------------------------------------
#define STOP_DISTANCE_MM     280     // forward motion is refused when anything is closer
#define SLOW_DISTANCE_MM     700     // forward speed scales down from here to STOP_DISTANCE_MM
#define HOST_TIMEOUT_MS      300     // no drive command for this long -> stop (host crashed/unplugged)

// ---- Speed controller (per wheel, on wheel speed in m/s) -------------------------
#define PID_KP               1.6f
#define PID_KI               4.0f
#define PID_FF               2.2f    // feed-forward: duty per m/s (tune so open-loop is close)

// ---- Loop rates -----------------------------------------------------------------
#define CONTROL_HZ           50
#define TELEMETRY_HZ         20
#define ULTRASONIC_PERIOD_MS 40      // per ping; the two US-100 take turns, so each fires every 80 ms
