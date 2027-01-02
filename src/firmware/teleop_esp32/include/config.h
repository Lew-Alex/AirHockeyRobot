// All the numbers you are likely to change live here.
// Values marked UNMEASURED are guesses; measure them on the real gantry.
#pragma once

#define FIRMWARE_VERSION "teleop-0.1"

// ---------------------------------------------------------------- serial link
#define SERIAL_BAUD        921600
#define STATE_RATE_HZ      100      // T lines per second
#define CONTROL_RATE_HZ    1000     // control loop ticks per second
#define WATCHDOG_MS        150      // no V/S command for this long -> target velocity 0

// ---------------------------------------------------------------- motion limits
// Start near the simulator (MALLET_SPEED = 2 m/s, MALLET_ACCELERATION = 10 m/s^2).
// MAX_ACCEL is an assumed value in the sim too, not measured on the real gantry.
#define MAX_SPEED          2.0f     // m/s, limit on the length of the (vx, vy) vector
#define MAX_ACCEL          10.0f    // m/s^2, limit on how fast the velocity vector may change
#define BRAKE_FRACTION     0.8f     // soft travel limits plan their braking with this fraction of MAX_ACCEL,
                                    // so there is some margin before the wall

// ---------------------------------------------------------------- table and travel (metres)
// Table length 54 in. The width is estimated from the simulator's aspect ratio
// (610 x 810 px), UNMEASURED.
#define TABLE_LENGTH       1.3716f
#define TABLE_WIDTH        1.0329f
#define MALLET_RADIUS      0.0508f  // sim: 30 px, a 4 in mallet
#define WALL_CLEARANCE     0.030f   // gap kept between the mallet edge and a wall. Covers the soft-limit
                                    // overshoot from tracking lag (see README), re-check after measuring

#define X_MIN              (MALLET_RADIUS + WALL_CLEARANCE)
#define X_MAX              (TABLE_WIDTH - MALLET_RADIUS - WALL_CLEARANCE)
#define Y_MIN              (0.10f * TABLE_LENGTH)                   // keep 10% of the length from our back wall
#define Y_MAX              (TABLE_LENGTH / 2.0f - MALLET_RADIUS)    // stay on our half

// ---------------------------------------------------------------- mechanics
// 0 = Cartesian (motor 1 moves x, motor 2 moves y).
// 1 = CoreXY / H-bot (motor 1 = x + y, motor 2 = x - y in belt travel).
// The CAD's belt and pulley layout is CoreXY (both motors fixed at our end). Motor directions are not tested yet.
#define KINEMATICS_COREXY  1

// Belt travel per encoder count, in metres. UNMEASURED.
// Example: 20-tooth GT2 pulley (40 mm per pulley turn), encoder 11 pulses per
// motor turn read 4x (44 counts), gearbox 1:1 -> 0.040 / 44.
#define METERS_PER_COUNT   (0.040f / 44.0f)

// Flip these if a motor runs the wrong way or an encoder counts backwards.
#define MOTOR1_INVERT      0
#define MOTOR2_INVERT      0
#define ENCODER1_INVERT    0
#define ENCODER2_INVERT    0

// ---------------------------------------------------------------- motor output
#define PWM_FREQ_HZ        20000    // 20 kHz: inside the range of every driver candidate in docs/hardware.md
#define PWM_BITS           10       // duty resolution, 0..1023
#define MAX_DUTY           0.50f    // cap on |duty| for first tests; raise once things behave

// duty = v_motor / V_AT_FULL_DUTY  (feedforward)  +  KP * error + KI * integral(error)
#define V_AT_FULL_DUTY     3.0f     // belt speed (m/s) at 100% duty, UNMEASURED
#define VEL_KP             0.0f     // duty per (m/s) of error. 0 = feedforward only.
#define VEL_KI             0.0f     // duty per (m/s * s). Turn on only after the encoder signs are checked,
                                    // a backwards encoder with feedback on makes the motor run away.
#define VEL_FILTER_ALPHA   0.05f    // low-pass on measured velocity per control tick (~20 ms at 1 kHz)

// ---------------------------------------------------------------- safety inputs
// 1 = ignore limit switches and the e-stop input. Only for a bare ESP32 on the desk
// with no motors connected. Never with the drivers powered.
#define BENCH_MODE         0

// Which switch is at which end. UNDECIDED wiring, change to match the build.
#define LIM_X_MIN          0        // index into LIMIT_PINS: LIM1
#define LIM_X_MAX          1        // LIM2
#define LIM_Y_MIN          2        // LIM3
#define LIM_Y_MAX          3        // LIM4

// ---------------------------------------------------------------- pins (docs/pcb.md)
#define PIN_MOTOR1_PWM     25       // J5
#define PIN_MOTOR1_DIR     26
#define PIN_MOTOR2_PWM     27       // J6
#define PIN_MOTOR2_DIR     33
#define PIN_ENC1_A         34       // J3, input-only pins, pull-ups are on the PCB
#define PIN_ENC1_B         35
#define PIN_ENC2_A         36       // J4
#define PIN_ENC2_B         39
#define PIN_LIM1           23       // J7..J10: NC switch to GND, open reads HIGH
#define PIN_LIM2           13
#define PIN_LIM3           19
#define PIN_LIM4           18
#define PIN_ESTOP          4        // J11: same wiring, open reads HIGH. See docs/pcb.md open item 4 (RGB LED).
#define PIN_STATUS_LED     22       // D1
