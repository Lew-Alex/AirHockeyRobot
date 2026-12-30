// PC-side test of include/motion_limiter.h (no ESP32 needed).
// Build and run from src/firmware/teleop_esp32:
//   g++ -std=c++17 -Iinclude test/host/test_limiter.cpp -o test_limiter && ./test_limiter
#include <cmath>
#include <cstdio>

#include "config.h"
#include "motion_limiter.h"

static int failures = 0;
#define CHECK(cond, msg)                                   \
    do {                                                   \
        if (!(cond)) { std::printf("FAIL: %s\n", msg); failures++; } \
        else std::printf("ok:   %s\n", msg);               \
    } while (0)

static const LimiterConfig CFG = {MAX_SPEED, MAX_ACCEL, BRAKE_FRACTION, X_MIN, X_MAX, Y_MIN, Y_MAX};
static const float DT = 1.0f / CONTROL_RATE_HZ;

static LimiterInputs free_inputs(float vx, float vy) {
    LimiterInputs in = {};
    in.requested = {vx, vy};
    in.position = {(X_MIN + X_MAX) / 2, (Y_MIN + Y_MAX) / 2};
    return in;
}

int main() {
    {   // Acceleration: a step to 1 m/s takes 1 / MAX_ACCEL seconds, never faster
        MotionLimiter lim(CFG);
        LimiterInputs in = free_inputs(1.0f, 0.0f);
        float max_jump = 0, prev = 0;
        int ticks = 0;
        while (lim.reference().x < 0.999f && ticks < 100000) {
            lim.step(in, DT);
            max_jump = std::fmax(max_jump, lim.reference().x - prev);
            prev = lim.reference().x;
            ticks++;
        }
        float expected = 1.0f / MAX_ACCEL / DT;
        CHECK(std::fabs(ticks - expected) <= 1, "0 -> 1 m/s takes 1/MAX_ACCEL seconds");
        CHECK(max_jump <= MAX_ACCEL * DT * 1.0001f, "no single tick changes velocity by more than MAX_ACCEL*dt");
    }
    {   // Speed limit is on the vector length
        MotionLimiter lim(CFG);
        LimiterInputs in = free_inputs(5.0f, 5.0f);
        for (int i = 0; i < 5000; i++) lim.step(in, DT);
        Vec2 r = lim.reference();
        CHECK(std::fabs(std::hypot(r.x, r.y) - MAX_SPEED) < 1e-3f, "diagonal request is capped at MAX_SPEED total");
        CHECK(lim.flags() & LIMITED_SPEED, "speed-limited flag set");
    }
    {   // Stop (watchdog): ramps down, does not jump
        MotionLimiter lim(CFG);
        LimiterInputs in = free_inputs(2.0f, 0.0f);
        for (int i = 0; i < 1000; i++) lim.step(in, DT);
        in.stop = true;
        lim.step(in, DT);
        CHECK(std::fabs(lim.reference().x - (2.0f - MAX_ACCEL * DT)) < 1e-4f, "stop ramps down at MAX_ACCEL");
        for (int i = 0; i < 1000; i++) lim.step(in, DT);
        CHECK(std::fabs(lim.reference().x) < 1e-6f, "stop reaches zero");
    }
    {   // Soft travel limit: integrate position at full speed toward +x, must stop before X_MAX
        MotionLimiter lim(CFG);
        LimiterInputs in = free_inputs(2.0f, 0.0f);
        in.homed = true;
        in.position = {X_MIN, Y_MIN + 0.1f};
        float max_x = 0;
        for (int i = 0; i < 5000; i++) {
            Vec2 r = lim.step(in, DT);
            in.position.x += r.x * DT;
            max_x = std::fmax(max_x, in.position.x);
        }
        std::printf("      max x reached %.4f m, X_MAX %.4f m\n", max_x, X_MAX);
        CHECK(max_x <= X_MAX + 1e-3f, "full-speed run stops at the soft limit (within 1 mm)");
        CHECK(max_x > X_MAX - 0.01f, "and gets within 1 cm of it");
    }
    {   // Not homed: soft limits off
        MotionLimiter lim(CFG);
        LimiterInputs in = free_inputs(1.0f, 0.0f);
        in.position = {X_MAX + 1.0f, 0.0f};
        for (int i = 0; i < 500; i++) lim.step(in, DT);
        CHECK(lim.reference().x > 0.99f, "soft limits ignored until homed");
    }
    {   // Limit switch: hard stop toward it, motion away still allowed
        MotionLimiter lim(CFG);
        LimiterInputs in = free_inputs(1.0f, 0.0f);
        for (int i = 0; i < 500; i++) lim.step(in, DT);
        in.switch_x_max = true;
        lim.step(in, DT);
        CHECK(lim.reference().x == 0.0f, "pressed switch stops motion toward it at once");
        in.requested = {-1.0f, 0.0f};
        lim.step(in, DT);
        CHECK(lim.reference().x < 0.0f, "can still move away from a pressed switch");
    }
    {   // Acceleration command: velocity builds up at that rate, capped, and zero holds it
        MotionLimiter lim(CFG);
        LimiterInputs in = free_inputs(2.0f, 0.0f);   // 2 m/s^2
        in.accel_mode = true;
        for (int i = 0; i < 500; i++) lim.step(in, DT);
        CHECK(std::fabs(lim.reference().x - 1.0f) < 1e-3f, "2 m/s^2 for 0.5 s gives 1 m/s");
        in.requested = {0.0f, 0.0f};
        for (int i = 0; i < 500; i++) lim.step(in, DT);
        CHECK(std::fabs(lim.reference().x - 1.0f) < 1e-3f, "zero acceleration keeps the velocity");
        in.requested = {-100.0f, 0.0f};
        lim.step(in, DT);
        CHECK(std::fabs(lim.reference().x - (1.0f - MAX_ACCEL * DT)) < 1e-4f, "acceleration is capped at MAX_ACCEL");
        in.requested = {100.0f, 0.0f};
        for (int i = 0; i < 1000; i++) lim.step(in, DT);
        CHECK(std::fabs(lim.reference().x - MAX_SPEED) < 1e-3f, "velocity stops building at MAX_SPEED");
        in.stop = true;
        for (int i = 0; i < 1000; i++) lim.step(in, DT);
        CHECK(std::fabs(lim.reference().x) < 1e-6f, "watchdog stop still brings it to zero");
    }
    {   // Acceleration command into a soft limit: still stops before the wall
        MotionLimiter lim(CFG);
        LimiterInputs in = free_inputs(MAX_ACCEL, 0.0f);
        in.accel_mode = true;
        in.homed = true;
        in.position = {X_MIN, Y_MIN + 0.1f};
        float max_x = 0;
        for (int i = 0; i < 5000; i++) {
            in.position.x += lim.step(in, DT).x * DT;
            max_x = std::fmax(max_x, in.position.x);
        }
        CHECK(max_x <= X_MAX + 1e-3f && max_x > X_MAX - 0.01f, "stops at the soft limit in acceleration mode");
    }
    std::printf(failures ? "\n%d FAILED\n" : "\nall passed\n", failures);
    return failures ? 1 : 0;
}
