// Teleop firmware for the air hockey gantry (ESP32, Arduino framework).
//
// Takes velocity commands over USB serial, limits speed, acceleration and travel,
// drives two brushed DC motors through PWM + DIR drivers, counts the two
// quadrature encoders, and reports its state at a fixed rate.
// Protocol: docs/serial-protocol.md. Constants: include/config.h.

#include <Arduino.h>
#include <esp_timer.h>
#include <math.h>

#include "config.h"
#include "motion_limiter.h"

// ------------------------------------------------------------------ encoders
// Quadrature decoding with interrupts on every edge of A and B ("4x" decoding).
// The table maps (previous AB, new AB) to -1, 0 or +1 count; impossible jumps
// (both lines changed at once, i.e. a missed edge) count as 0.
static const int8_t QUAD_TABLE[16] = {0, -1, 1, 0, 1, 0, 0, -1, -1, 0, 0, 1, 0, 1, -1, 0};

struct Encoder {
    uint8_t pin_a, pin_b;
    volatile int32_t count;
    volatile uint8_t last_ab;
};

static Encoder enc1 = {PIN_ENC1_A, PIN_ENC1_B, 0, 0};
static Encoder enc2 = {PIN_ENC2_A, PIN_ENC2_B, 0, 0};

static inline void IRAM_ATTR encoder_update(Encoder &e) {
    uint8_t ab = (digitalRead(e.pin_a) << 1) | digitalRead(e.pin_b);
    e.count += QUAD_TABLE[(e.last_ab << 2) | ab];
    e.last_ab = ab;
}
static void IRAM_ATTR enc1_isr() { encoder_update(enc1); }
static void IRAM_ATTR enc2_isr() { encoder_update(enc2); }

static portMUX_TYPE encoder_mux = portMUX_INITIALIZER_UNLOCKED;

static void read_counts(int32_t &c1, int32_t &c2) {
    portENTER_CRITICAL(&encoder_mux);
    c1 = enc1.count;
    c2 = enc2.count;
    portEXIT_CRITICAL(&encoder_mux);
}

static void setup_encoder(Encoder &e, void (*isr)()) {
    pinMode(e.pin_a, INPUT);  // IO34-39 have no internal pull-ups; the PCB has 4.7 k
    pinMode(e.pin_b, INPUT);
    e.last_ab = (digitalRead(e.pin_a) << 1) | digitalRead(e.pin_b);
    attachInterrupt(digitalPinToInterrupt(e.pin_a), isr, CHANGE);
    attachInterrupt(digitalPinToInterrupt(e.pin_b), isr, CHANGE);
}

// ------------------------------------------------------------------ motors
static const uint32_t PWM_MAX = (1u << PWM_BITS) - 1;

#if defined(ESP_ARDUINO_VERSION_MAJOR) && ESP_ARDUINO_VERSION_MAJOR >= 3
// Arduino-ESP32 3.x: channels are picked automatically, writes go by pin
static void setup_pwm(uint8_t pin, uint8_t) { ledcAttach(pin, PWM_FREQ_HZ, PWM_BITS); }
static void write_pwm(uint8_t pin, uint8_t, uint32_t value) { ledcWrite(pin, value); }
#else
// Arduino-ESP32 2.x: explicit channels
static void setup_pwm(uint8_t pin, uint8_t channel) {
    ledcSetup(channel, PWM_FREQ_HZ, PWM_BITS);
    ledcAttachPin(pin, channel);
}
static void write_pwm(uint8_t, uint8_t channel, uint32_t value) { ledcWrite(channel, value); }
#endif

// duty in [-1, 1]; the sign picks the DIR pin level
static void drive_motor(uint8_t pwm_pin, uint8_t dir_pin, uint8_t channel, float duty, bool invert) {
    if (invert) duty = -duty;
    digitalWrite(dir_pin, duty < 0.0f ? HIGH : LOW);
    write_pwm(pwm_pin, channel, (uint32_t)(fabsf(duty) * PWM_MAX + 0.5f));
}

// ------------------------------------------------------------------ state
static const LimiterConfig LIMITS = {MAX_SPEED, MAX_ACCEL, BRAKE_FRACTION, X_MIN, X_MAX, Y_MIN, Y_MAX};
static MotionLimiter limiter(LIMITS);

static const uint8_t LIMIT_PINS[4] = {PIN_LIM1, PIN_LIM2, PIN_LIM3, PIN_LIM4};

static Vec2 requested = {0.0f, 0.0f};    // last V or A command
static bool accel_mode = false;          // true if that command was an A
static uint32_t ack_seq = 0;
static uint32_t last_command_ms = 0;
static bool have_command = false;
static bool stop_requested = true;       // S command (cleared by the next V)
static bool estop_latched = false;
static bool homed = false;
static Vec2 position_offset = {0.0f, 0.0f};  // added to encoder position, set by Z

static int32_t prev_c1 = 0, prev_c2 = 0;
static float motor_vel[2] = {0.0f, 0.0f};    // filtered belt speeds, m/s
static float integral[2] = {0.0f, 0.0f};
static float duty[2] = {0.0f, 0.0f};
static Vec2 position = {0.0f, 0.0f};
static Vec2 velocity = {0.0f, 0.0f};
static uint16_t status_flags = 0;
static uint32_t dropped_lines = 0;

enum StatusBits : uint16_t {
    F_HOMED = 1 << 0, F_WATCHDOG = 1 << 1, F_ESTOP_LATCHED = 1 << 2, F_ESTOP_INPUT = 1 << 3,
    F_LIM1 = 1 << 4,  // LIM2..LIM4 follow
    F_X_LIMITED = 1 << 8, F_Y_LIMITED = 1 << 9, F_SPEED_LIMITED = 1 << 10, F_BENCH = 1 << 11,
};

// ------------------------------------------------------------------ kinematics
// Motor belt travel (m1, m2) <-> table (x, y)
static Vec2 motors_to_xy(float m1, float m2) {
#if KINEMATICS_COREXY
    return Vec2{(m1 + m2) * 0.5f, (m1 - m2) * 0.5f};
#else
    return Vec2{m1, m2};
#endif
}
static void xy_to_motors(Vec2 v, float &m1, float &m2) {
#if KINEMATICS_COREXY
    m1 = v.x + v.y;
    m2 = v.x - v.y;
#else
    m1 = v.x;
    m2 = v.y;
#endif
}

static inline bool input_open(uint8_t pin) { return !BENCH_MODE && digitalRead(pin) == HIGH; }

// ------------------------------------------------------------------ control tick
static void control_tick(float dt) {
    // Measure
    int32_t c1, c2;
    read_counts(c1, c2);
    if (ENCODER1_INVERT) c1 = -c1;
    if (ENCODER2_INVERT) c2 = -c2;
    float m1 = c1 * METERS_PER_COUNT, m2 = c2 * METERS_PER_COUNT;
    float raw_v1 = (c1 - prev_c1) * METERS_PER_COUNT / dt;
    float raw_v2 = (c2 - prev_c2) * METERS_PER_COUNT / dt;
    prev_c1 = c1;
    prev_c2 = c2;
    motor_vel[0] += VEL_FILTER_ALPHA * (raw_v1 - motor_vel[0]);
    motor_vel[1] += VEL_FILTER_ALPHA * (raw_v2 - motor_vel[1]);

    Vec2 raw = motors_to_xy(m1, m2);
    position = Vec2{raw.x + position_offset.x, raw.y + position_offset.y};
    velocity = motors_to_xy(motor_vel[0], motor_vel[1]);

    // Safety inputs
    bool lim[4];
    for (int i = 0; i < 4; i++) lim[i] = input_open(LIMIT_PINS[i]);
    bool estop_input = input_open(PIN_ESTOP);
    if (estop_input) estop_latched = true;

    bool watchdog = !have_command || (millis() - last_command_ms) > WATCHDOG_MS;

    // Limit
    LimiterInputs in;
    in.requested = requested;
    in.accel_mode = accel_mode;
    in.stop = watchdog || stop_requested || estop_latched;
    in.homed = homed;
    in.position = position;
    in.switch_x_min = lim[LIM_X_MIN];
    in.switch_x_max = lim[LIM_X_MAX];
    in.switch_y_min = lim[LIM_Y_MIN];
    in.switch_y_max = lim[LIM_Y_MAX];
    Vec2 ref = limiter.step(in, dt);

    // Velocity control per motor: feedforward + optional PI on the belt speed
    float target_m[2];
    xy_to_motors(ref, target_m[0], target_m[1]);
    for (int i = 0; i < 2; i++) {
        float error = target_m[i] - motor_vel[i];
        float u = target_m[i] / V_AT_FULL_DUTY + VEL_KP * error + VEL_KI * integral[i];
        if (fabsf(u) < MAX_DUTY) integral[i] += error * dt;  // anti-windup: no integrating while saturated
        duty[i] = fmaxf(-MAX_DUTY, fminf(MAX_DUTY, u));
    }

    if (estop_latched) {
        // Outputs off at once (the hardware e-stop should also cut the 24 V)
        limiter.reset();
        duty[0] = duty[1] = 0.0f;
        integral[0] = integral[1] = 0.0f;
    } else if (in.stop && fabsf(ref.x) < 1e-4f && fabsf(ref.y) < 1e-4f) {
        integral[0] = integral[1] = 0.0f;  // stopped: forget accumulated error
    }

    drive_motor(PIN_MOTOR1_PWM, PIN_MOTOR1_DIR, 0, duty[0], MOTOR1_INVERT);
    drive_motor(PIN_MOTOR2_PWM, PIN_MOTOR2_DIR, 1, duty[1], MOTOR2_INVERT);

    // Status
    uint16_t f = 0;
    if (homed) f |= F_HOMED;
    if (watchdog) f |= F_WATCHDOG;
    if (estop_latched) f |= F_ESTOP_LATCHED;
    if (estop_input) f |= F_ESTOP_INPUT;
    for (int i = 0; i < 4; i++) if (lim[i]) f |= (F_LIM1 << i);
    uint16_t lf = limiter.flags();
    if (lf & LIMITED_X) f |= F_X_LIMITED;
    if (lf & LIMITED_Y) f |= F_Y_LIMITED;
    if (lf & LIMITED_SPEED) f |= F_SPEED_LIMITED;
    if (BENCH_MODE) f |= F_BENCH;
    status_flags = f;
}

// ------------------------------------------------------------------ serial
static void send_info() {
    Serial.printf("I fw=%s vmax=%.3f amax=%.3f wd_ms=%d rate_hz=%d xmin=%.3f xmax=%.3f ymin=%.3f ymax=%.3f kin=%s bench=%d\n",
                  FIRMWARE_VERSION, MAX_SPEED, MAX_ACCEL, WATCHDOG_MS, STATE_RATE_HZ,
                  X_MIN, X_MAX, Y_MIN, Y_MAX, KINEMATICS_COREXY ? "corexy" : "cartesian", BENCH_MODE);
}

static void send_state() {
    char line[200];
    Vec2 ref = limiter.reference();
    Vec2 tgt = limiter.target();
    int n = snprintf(line, sizeof(line),
                     "T %llu %lu %.5f %.5f %.4f %.4f %.4f %.4f %.4f %.4f %.3f %.3f %x\n",
                     (unsigned long long)esp_timer_get_time(), (unsigned long)ack_seq,
                     position.x, position.y, velocity.x, velocity.y, ref.x, ref.y, tgt.x, tgt.y,
                     duty[0], duty[1], status_flags);
    // Never block the control loop on a full TX buffer: drop the line instead
    if (n > 0 && Serial.availableForWrite() >= n) Serial.write((const uint8_t *)line, n);
    else dropped_lines++;
}

static void handle_line(char *line) {
    switch (line[0]) {
        case 'V':
        case 'A': {
            unsigned long seq;
            float vx, vy;
            if (sscanf(line + 1, "%lu %f %f", &seq, &vx, &vy) != 3 || !isfinite(vx) || !isfinite(vy)) {
                Serial.printf("E bad_%c\n", line[0]);
                return;
            }
            requested = Vec2{vx, vy};
            accel_mode = line[0] == 'A';
            ack_seq = (uint32_t)seq;
            stop_requested = false;
            have_command = true;
            last_command_ms = millis();
            return;
        }
        case 'S':
            requested = Vec2{0.0f, 0.0f};
            stop_requested = true;
            have_command = true;
            last_command_ms = millis();
            Serial.println("K S");
            return;
        case 'Z': {
            float x, y;
            if (sscanf(line, "Z %f %f", &x, &y) != 2 || !isfinite(x) || !isfinite(y)) {
                Serial.println("E bad_Z");
                return;
            }
            // offset = wanted position - what the encoders say now
            int32_t c1, c2;
            read_counts(c1, c2);
            if (ENCODER1_INVERT) c1 = -c1;
            if (ENCODER2_INVERT) c2 = -c2;
            Vec2 raw = motors_to_xy(c1 * METERS_PER_COUNT, c2 * METERS_PER_COUNT);
            position_offset = Vec2{x - raw.x, y - raw.y};
            homed = true;
            Serial.println("K Z");
            return;
        }
        case 'C':
            if (input_open(PIN_ESTOP)) {
                Serial.println("E estop_input_open");
            } else {
                estop_latched = false;
                stop_requested = true;  // do not jump back to an old command
                Serial.println("K C");
            }
            return;
        case 'P':
            send_info();
            return;
        default:
            Serial.println("E bad_command");
    }
}

static void poll_serial() {
    static char buf[96];
    static size_t len = 0;
    static bool overflow = false;
    while (Serial.available()) {
        char c = (char)Serial.read();
        if (c == '\r') continue;
        if (c == '\n') {
            buf[len] = '\0';
            if (overflow) Serial.println("E line_too_long");
            else if (len > 0) handle_line(buf);
            len = 0;
            overflow = false;
        } else if (len < sizeof(buf) - 1) {
            buf[len++] = c;
        } else {
            overflow = true;
        }
    }
}

// ------------------------------------------------------------------ Arduino entry points
void setup() {
    // Motor pins first, so the drivers see 0 duty as early as possible
    pinMode(PIN_MOTOR1_DIR, OUTPUT);
    pinMode(PIN_MOTOR2_DIR, OUTPUT);
    setup_pwm(PIN_MOTOR1_PWM, 0);
    setup_pwm(PIN_MOTOR2_PWM, 1);
    drive_motor(PIN_MOTOR1_PWM, PIN_MOTOR1_DIR, 0, 0.0f, false);
    drive_motor(PIN_MOTOR2_PWM, PIN_MOTOR2_DIR, 1, 0.0f, false);

    pinMode(PIN_STATUS_LED, OUTPUT);
    for (uint8_t pin : LIMIT_PINS) pinMode(pin, INPUT_PULLUP);  // the PCB has 10 k pull-ups too
    pinMode(PIN_ESTOP, INPUT_PULLUP);

    setup_encoder(enc1, enc1_isr);
    setup_encoder(enc2, enc2_isr);

    Serial.setTxBufferSize(2048);
    Serial.begin(SERIAL_BAUD);
    Serial.println();
    Serial.println("# air hockey teleop firmware, protocol in docs/serial-protocol.md");
    send_info();
}

void loop() {
    static uint32_t last_control_us = micros();
    static uint32_t last_state_us = micros();
    const uint32_t control_period = 1000000UL / CONTROL_RATE_HZ;
    const uint32_t state_period = 1000000UL / STATE_RATE_HZ;

    poll_serial();

    uint32_t now = micros();
    if (now - last_control_us >= control_period) {
        float dt = (now - last_control_us) * 1e-6f;
        if (dt > 0.01f) dt = 0.01f;  // after a long stall, do not take one giant step
        last_control_us = now;
        control_tick(dt);

        if (now - last_state_us >= state_period) {
            last_state_us += state_period;
            if (now - last_state_us > state_period) last_state_us = now;  // fell behind: resync
            send_state();
        }
    }

    // LED: fast blink = e-stop latched, on = receiving commands, off = idle/watchdog
    bool led;
    if (status_flags & F_ESTOP_LATCHED) led = (millis() / 100) % 2;
    else led = !(status_flags & F_WATCHDOG);
    digitalWrite(PIN_STATUS_LED, led);
}
