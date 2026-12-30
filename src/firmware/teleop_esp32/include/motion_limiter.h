// Speed, acceleration and travel limiting for the two gantry axes.
//
// Plain C++ with no Arduino calls, so the same file is compiled into the
// firmware and into the PC test in test/host/test_limiter.cpp.
// src/teleop/fake_device.py has a Python copy of this logic: keep them in step.
#pragma once

#include <math.h>
#include <stdint.h>

struct Vec2 {
    float x;
    float y;
};

struct LimiterConfig {
    float max_speed;       // m/s
    float max_accel;       // m/s^2
    float brake_fraction;  // fraction of max_accel used to plan stopping before a soft limit
    float x_min, x_max, y_min, y_max;  // soft travel limits, m
};

struct LimiterInputs {
    Vec2 requested;        // last command from the PC: velocity in m/s, or acceleration in m/s^2
    bool stop;             // watchdog fired, S command, or e-stop: target 0
    bool homed;            // position is known, so soft limits apply
    Vec2 position;         // m
    bool switch_x_min, switch_x_max, switch_y_min, switch_y_max;  // true = switch open (pressed)
    bool accel_mode;       // requested is an acceleration (A command), not a velocity
};

enum LimiterFlags : uint16_t {
    LIMITED_X     = 1 << 0,
    LIMITED_Y     = 1 << 1,
    LIMITED_SPEED = 1 << 2,
};

// Highest speed toward a wall that still lets us stop before it with deceleration a:
// v^2 = 2 * a * distance  ->  v = sqrt(2 * a * distance)
static inline float stopping_speed(float distance, float accel) {
    return distance > 0.0f ? sqrtf(2.0f * accel * distance) : 0.0f;
}

// Clamp one axis of the target so it can still stop before its soft limits / switches.
// Returns true if the value was reduced.
static inline bool limit_axis(float &target, float pos, float lo, float hi, bool homed,
                              bool switch_lo, bool switch_hi, float brake_accel) {
    float before = target;
    if (homed) {
        if (target > 0.0f) target = fminf(target, stopping_speed(hi - pos, brake_accel));
        if (target < 0.0f) target = fmaxf(target, -stopping_speed(pos - lo, brake_accel));
    }
    if (switch_hi && target > 0.0f) target = 0.0f;
    if (switch_lo && target < 0.0f) target = 0.0f;
    return target != before;
}

class MotionLimiter {
public:
    explicit MotionLimiter(const LimiterConfig &config) : cfg_(config) {}

    // One control tick of length dt seconds. Updates and returns the ramped
    // velocity reference the motors should follow.
    Vec2 step(const LimiterInputs &in, float dt) {
        flags_ = 0;

        // 1. Target: the request, or zero if we must stop.
        Vec2 t = in.stop ? Vec2{0.0f, 0.0f} : in.requested;

        //    Acceleration command: cap it at max_accel, and the target is where it
        //    takes the reference this tick. The limits below still apply to that.
        if (in.accel_mode && !in.stop) {
            float a = sqrtf(t.x * t.x + t.y * t.y);
            float k = a > cfg_.max_accel ? cfg_.max_accel / a : 1.0f;
            t = Vec2{ref_.x + t.x * k * dt, ref_.y + t.y * k * dt};
        }

        // 2. Speed limit on the vector length, so diagonal moves are not faster
        //    than straight ones (same as apply_robot_velocity in the simulator).
        float speed = sqrtf(t.x * t.x + t.y * t.y);
        if (speed > cfg_.max_speed) {
            float k = cfg_.max_speed / speed;
            t.x *= k;
            t.y *= k;
            flags_ |= LIMITED_SPEED;
        }

        // 3. Travel limits: slow the target near a wall so the ramp can stop in time.
        float brake = cfg_.max_accel * cfg_.brake_fraction;
        if (limit_axis(t.x, in.position.x, cfg_.x_min, cfg_.x_max, in.homed,
                       in.switch_x_min, in.switch_x_max, brake)) flags_ |= LIMITED_X;
        if (limit_axis(t.y, in.position.y, cfg_.y_min, cfg_.y_max, in.homed,
                       in.switch_y_min, in.switch_y_max, brake)) flags_ |= LIMITED_Y;
        target_ = t;

        // 4. Acceleration limit: move the reference toward the target by at most
        //    max_accel * dt (again on the vector, so turning is limited too).
        float dx = t.x - ref_.x;
        float dy = t.y - ref_.y;
        float change = sqrtf(dx * dx + dy * dy);
        float max_change = cfg_.max_accel * dt;
        if (change > max_change) {
            float k = max_change / change;
            dx *= k;
            dy *= k;
        }
        ref_.x += dx;
        ref_.y += dy;

        // 5. A pressed switch is a hard stop in that direction, no ramp.
        if (in.switch_x_max && ref_.x > 0.0f) ref_.x = 0.0f;
        if (in.switch_x_min && ref_.x < 0.0f) ref_.x = 0.0f;
        if (in.switch_y_max && ref_.y > 0.0f) ref_.y = 0.0f;
        if (in.switch_y_min && ref_.y < 0.0f) ref_.y = 0.0f;
        return ref_;
    }

    void reset() { ref_ = Vec2{0.0f, 0.0f}; target_ = ref_; }
    Vec2 reference() const { return ref_; }
    Vec2 target() const { return target_; }
    uint16_t flags() const { return flags_; }

private:
    LimiterConfig cfg_;
    Vec2 ref_{0.0f, 0.0f};
    Vec2 target_{0.0f, 0.0f};
    uint16_t flags_ = 0;
};
