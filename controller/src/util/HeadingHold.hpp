#pragma once

#include <algorithm>
#include <array>
#include <cmath>

// Heading-hold for straight walking: nudges cmd_yaw back to a latched heading.
// One State per owner of the walking command (manual stick, APV1), so a heading
// latched for one owner is never pulled on for the other.
namespace heading_hold {

struct Params {
    float kp = 0.0f;
    float max_yaw = 0.0f;
    float move_min = 0.0f;
    float relatch_gyro = 0.0f;
    float jump_step = 0.0f;   // > 0: yaw moving more than this between two ticks is an IMU jump
    float steer_yaw = 0.05f;  // a larger yaw command means the owner is steering
};

enum class Reset { kNone, kLatch, kStop, kSteer, kGyro, kJump, kCount };

inline float WrapPi(float a) {
    constexpr float kPi = static_cast<float>(M_PI);
    while (a >  kPi) a -= 2.0f * kPi;
    while (a < -kPi) a += 2.0f * kPi;
    return a;
}

class State {
public:
    bool active() const { return active_; }

    // Forget the reference (owner change, hold disabled, lost control).
    void Release() { active_ = false; last_ = Reset::kNone; }

    // Why the reference was released or latched; kNone while pulling toward it.
    // A latch tick leaves cmd_yaw alone. Events are counted once per run of the same reason.
    Reset Apply(const Params& p, float vx, float vy, float yaw_now, float gyro_z, float& cmd_yaw) {
        const Reset reason = Step(p, vx, vy, yaw_now, gyro_z, cmd_yaw);
        if (reason != Reset::kNone && reason != last_) ++counts_[static_cast<int>(reason)];
        last_ = reason;
        return reason;
    }

    const std::array<int, static_cast<int>(Reset::kCount)>& counts() const { return counts_; }
    void ClearCounts() { counts_.fill(0); }

private:
    Reset Step(const Params& p, float vx, float vy, float yaw_now, float gyro_z, float& cmd_yaw) {
        const float move = std::sqrt(vx * vx + vy * vy);
        const bool steering = std::abs(cmd_yaw) > p.steer_yaw;
        if (move < p.move_min || steering) {
            const bool was_active = active_;
            active_ = false;
            return !was_active ? Reset::kNone : steering ? Reset::kSteer : Reset::kStop;
        }
        const float step = std::abs(WrapPi(yaw_now - last_yaw_));
        last_yaw_ = yaw_now;
        if (!active_) {
            ref_ = yaw_now;
            active_ = true;
            return Reset::kLatch;
        }
        if (std::abs(gyro_z) > p.relatch_gyro) {
            ref_ = yaw_now;
            return Reset::kGyro;
        }
        const float err = WrapPi(ref_ - yaw_now);
        if (std::abs(err) > 1.0f || (p.jump_step > 0.0f && step > p.jump_step)) {
            ref_ = yaw_now;
            return Reset::kJump;
        }
        cmd_yaw = std::clamp(p.kp * err, -p.max_yaw, p.max_yaw);
        return Reset::kNone;
    }

    bool active_ = false;
    float ref_ = 0.0f;
    float last_yaw_ = 0.0f;
    Reset last_ = Reset::kNone;
    std::array<int, static_cast<int>(Reset::kCount)> counts_{};
};

} // namespace heading_hold
