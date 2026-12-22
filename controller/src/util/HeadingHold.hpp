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
    float keep_ref_s = 0.0f;  // > 0: a stop pauses the hold for this long instead of releasing it
    float trim_ki = 0.0f;     // > 0: learn a turn per metre walked, trim += ki * err * dt (1/(m s))
    float trim_max = 0.0f;    // clamp of the learned trim, rad/m
};

// Params of the hold while APV1 owns the walking command (measured in MuJoCo). With the high-speed
// approach profile any yaw command is steering, so the small tail of a yaw pulse passes untouched.
inline Params ApproachParams(float max_yaw, bool high_speed) {
    Params p;
    p.kp = 2.0f;
    p.max_yaw = max_yaw;
    p.move_min = 0.05f;
    p.relatch_gyro = 3.0f;
    p.jump_step = 0.2f;
    if (high_speed) p.steer_yaw = 0.0f;
    p.keep_ref_s = 2.5f;
    p.trim_ki = 0.0f;
    p.trim_max = 0.4f;
    return p;
}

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

    // Drop the reference; the learned trim stays (stop, steering).
    void Release() { active_ = false; last_ = Reset::kNone; }
    // Drop everything (owner change, hold disabled, lost control).
    void Clear() { Release(); trim_ = 0.0f; quiet_s_ = 0.0f; }
    float trim() const { return trim_; }

    // Why the reference was released or latched; kNone while pulling toward it.
    // A latch tick leaves cmd_yaw alone. Events are counted once per run of the same reason.
    Reset Apply(const Params& p, float vx, float vy, float yaw_now, float gyro_z, float dt, float& cmd_yaw) {
        const Reset reason = Step(p, vx, vy, yaw_now, gyro_z, dt, cmd_yaw);
        if (reason != Reset::kNone && reason != last_) ++counts_[static_cast<int>(reason)];
        last_ = reason;
        return reason;
    }

    const std::array<int, static_cast<int>(Reset::kCount)>& counts() const { return counts_; }
    void ClearCounts() { counts_.fill(0); }

private:
    Reset Step(const Params& p, float vx, float vy, float yaw_now, float gyro_z, float dt, float& cmd_yaw) {
        const float move = std::sqrt(vx * vx + vy * vy);
        const bool steering = std::abs(cmd_yaw) > p.steer_yaw;
        const bool slow = move < p.move_min;
        if (!slow) quiet_s_ = 0.0f;
        if (slow && !steering && active_ && p.keep_ref_s > 0.0f && (quiet_s_ += dt) <= p.keep_ref_s) {
            return Reset::kNone;
        }
        if (slow || steering) {
            const bool was_active = active_;
            active_ = false;
            quiet_s_ = 0.0f;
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
        float total = p.kp * err;
        if (trim_ != 0.0f) total += trim_ * vx;
        // The trim learns only from ticks that were free to correct: not while the command is clamped.
        if (p.trim_ki > 0.0f && std::abs(total) < p.max_yaw) {
            trim_ = std::clamp(trim_ + p.trim_ki * err * dt, -p.trim_max, p.trim_max);
        }
        cmd_yaw = std::clamp(total, -p.max_yaw, p.max_yaw);
        return Reset::kNone;
    }

    bool active_ = false;
    float ref_ = 0.0f;
    float last_yaw_ = 0.0f;
    float quiet_s_ = 0.0f;
    float trim_ = 0.0f;
    Reset last_ = Reset::kNone;
    std::array<int, static_cast<int>(Reset::kCount)> counts_{};
};

// The two holds of Application, one per owner of the walking command. With the approach hold
// disabled the owner is always manual: APV1 keeps the manual hold and nothing is released on an
// owner change, exactly as before the approach hold existed.
class Arbiter {
public:
    State& current() { return approach_owns_ ? approach_ : manual_; }
    State& approach() { return approach_; }
    bool approach_owns() const { return approach_owns_; }

    // Returns true when the owner changed; both holds are cleared.
    bool SetOwner(bool approach_enabled, bool approach_walking) {
        const bool owns = approach_enabled && approach_walking;
        if (owns == approach_owns_) return false;
        Clear();
        approach_owns_ = owns;
        return true;
    }
    void Release() { manual_.Release(); approach_.Release(); }
    void Clear() { manual_.Clear(); approach_.Clear(); }

private:
    State manual_, approach_;
    bool approach_owns_ = false;
};

} // namespace heading_hold
