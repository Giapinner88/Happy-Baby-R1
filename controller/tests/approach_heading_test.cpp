// Heading-hold per owner of the walking command (manual stick vs APV1). Pure logic: no robot, DDS or socket.
#include "config/Tuning.hpp"
#include "util/HeadingHold.hpp"

#include <cassert>
#include <cmath>
#include <cstdint>
#include <filesystem>
#include <fstream>
#include <iostream>

using heading_hold::Arbiter;
using heading_hold::Params;
using heading_hold::Reset;
using heading_hold::State;

namespace {

// Heading-hold as it was before the approach state existed (tuning defaults of locomotion.yaml).
struct Legacy {
    bool active = false;
    float ref = 0.0f;
    void Apply(const Params& t, float vx, float vy, float yaw_now, float gyro_z, float& cmd_yaw) {
        const float move = std::sqrt(vx * vx + vy * vy);
        const bool steering = std::abs(cmd_yaw) > 0.05f;
        if (move < t.move_min || steering) { active = false; return; }
        if (!active || std::abs(gyro_z) > t.relatch_gyro) { ref = yaw_now; active = true; return; }
        const float err = heading_hold::WrapPi(ref - yaw_now);
        if (std::abs(err) > 1.0f) { ref = yaw_now; return; }
        cmd_yaw = std::clamp(t.kp * err, -t.max_yaw, t.max_yaw);
    }
};

constexpr float kDt = 0.002f;

Params Manual() { return {0.9f, 0.5f, 0.15f, 0.3f, 0.0f}; }
Params Approach() { return {2.0f, 0.5f, 0.05f, 3.0f, 0.2f}; }

uint32_t Next(uint32_t& s) { return s = s * 1664525u + 1013904223u; }
float Uniform(uint32_t& s, float lo, float hi) {
    return lo + (hi - lo) * static_cast<float>(Next(s) >> 8) / 16777216.0f;
}

// One tick: walking at vx with the given yaw/gyro; returns the yaw command the hold leaves.
float Tick(State& h, const Params& p, float vx, float yaw, float gyro = 0.0f, float cmd_yaw = 0.0f) {
    h.Apply(p, vx, 0.0f, yaw, gyro, kDt, cmd_yaw);
    return cmd_yaw;
}

// Walk the yaw to `to` in steps below the jump threshold; returns the last command.
float Drift(State& h, const Params& p, float vx, float from, float to) {
    float cmd = 0.0f;
    for (int i = 1; i <= 20; ++i) cmd = Tick(h, p, vx, from + (to - from) * static_cast<float>(i) / 20.0f);
    return cmd;
}

void ManualUnchanged() {
    uint32_t seed = 7;
    State now;
    Legacy old;
    float yaw = 0.0f;
    for (int i = 0; i < 20000; ++i) {
        const uint32_t r = Next(seed) >> 24;
        const float vx = r < 40 ? 0.0f : r < 80 ? 0.1f : Uniform(seed, 0.15f, 0.6f);
        const float vy = r % 7 == 0 ? Uniform(seed, -0.2f, 0.2f) : 0.0f;
        float a = r % 11 == 0 ? Uniform(seed, -0.3f, 0.3f) : 0.0f;
        float b = a;
        yaw = heading_hold::WrapPi(yaw + Uniform(seed, -0.02f, 0.02f) + (r == 3 ? Uniform(seed, -2.0f, 2.0f) : 0.0f));
        const float gyro = Uniform(seed, -0.6f, 0.6f);
        now.Apply(Manual(), vx, vy, yaw, gyro, kDt, a);
        old.Apply(Manual(), vx, vy, yaw, gyro, b);
        assert(a == b);
    }
}

void PullsBackAndClamps() {
    State h;
    assert(Tick(h, Approach(), 0.1f, 0.0f) == 0.0f);                      // latch tick leaves the command alone
    assert(std::abs(Drift(h, Approach(), 0.1f, 0.0f, -0.1f) - 0.2f) < 1e-5f);   // drifted right -> turn left, kp 2
    assert(Drift(h, Approach(), 0.1f, -0.1f, 0.4f) == -0.5f);             // clamped to max_yaw
    assert(Drift(h, Approach(), 0.1f, 0.4f, -0.4f) == 0.5f);
}

void RelatchOnOwnerChange() {
    Arbiter hold;
    float cmd = 0.0f;
    // Switch on: the manual hold is pulling toward 0 when APV1 takes the command at yaw 0.2.
    assert(!hold.SetOwner(true, false));
    hold.current().Apply(Manual(), 0.3f, 0.0f, 0.0f, 0.0f, kDt, cmd);
    cmd = 0.0f;
    hold.current().Apply(Manual(), 0.3f, 0.0f, 0.2f, 0.0f, kDt, cmd);
    assert(cmd < 0.0f);
    assert(hold.SetOwner(true, true) && hold.approach_owns());
    // It latches where the robot is instead of pulling toward the manual heading.
    cmd = 0.0f;
    assert(hold.current().Apply(Approach(), 0.1f, 0.0f, 0.2f, 0.0f, kDt, cmd) == Reset::kLatch && cmd == 0.0f);
    assert(Tick(hold.current(), Approach(), 0.1f, 0.2f) == 0.0f);
    assert(Tick(hold.current(), Approach(), 0.1f, 0.15f) > 0.0f);
    // Back to manual: the approach reference is gone and the manual one latches afresh.
    assert(hold.SetOwner(true, false) && !hold.approach_owns());
    assert(Tick(hold.current(), Manual(), 0.3f, 0.15f) == 0.0f);
    assert(Tick(hold.current(), Manual(), 0.3f, 0.15f) == 0.0f);
    assert(!hold.SetOwner(true, false));
    assert(hold.approach().counts()[static_cast<int>(Reset::kLatch)] == 1);
}

// Switch off: APV1 never gets its own hold, and an owner change releases nothing, so the whole
// sequence matches the previous implementation bit for bit.
void SwitchOffIsUnchanged() {
    uint32_t seed = 11;
    Arbiter hold;
    Legacy old;
    float yaw = 0.0f;
    for (int i = 0; i < 20000; ++i) {
        const uint32_t r = Next(seed) >> 24;
        const bool apv1 = (r & 4) != 0;
        assert(!hold.SetOwner(false, apv1) && !hold.approach_owns());
        const float vx = r < 40 ? 0.0f : r < 80 ? 0.1f : Uniform(seed, 0.15f, 0.6f);
        float a = r % 13 == 0 ? Uniform(seed, -0.3f, 0.3f) : 0.0f;
        float b = a;
        yaw = heading_hold::WrapPi(yaw + Uniform(seed, -0.02f, 0.02f));
        const float gyro = Uniform(seed, -0.6f, 0.6f);
        hold.current().Apply(Manual(), vx, 0.0f, yaw, gyro, kDt, a);
        old.Apply(Manual(), vx, 0.0f, yaw, gyro, b);
        assert(a == b);
    }
}

void SwitchInTuning() {
    Tuning defaults;
    assert(!defaults.approach_heading_hold_enabled);
    // The shipped config keeps it off (the line in locomotion.yaml is a comment).
    Tuning shipped;
    assert(shipped.LoadFromFile(HB_TUNING_CONFIG_PATH));
    assert(shipped.heading_hold_enabled && !shipped.approach_heading_hold_enabled);
    const auto path = std::filesystem::temp_directory_path() / "hb_approach_heading_switch.yaml";
    {
        std::ofstream out(path);
        out << "approach_heading_hold_enabled: true\n";
    }
    Tuning on;
    assert(on.LoadFromFile(path.string()) && on.approach_heading_hold_enabled);
    std::filesystem::remove(path);
}

void SteeringOverridesHold() {
    State h;
    Tick(h, Approach(), 0.1f, 0.0f);
    assert(Tick(h, Approach(), 0.1f, -0.1f) > 0.0f);
    // The owner steers: its command passes through untouched and the reference is dropped.
    float steer = 0.2f;
    assert(h.Apply(Approach(), 0.1f, 0.0f, -0.3f, 0.0f, kDt, steer) == Reset::kSteer && steer == 0.2f);
    // Steering ended: latch where the robot points now, do not pull back to the old heading.
    assert(Tick(h, Approach(), 0.1f, -0.3f) == 0.0f);
    assert(Tick(h, Approach(), 0.1f, -0.3f) == 0.0f);
    // Stop: below move_min the hold lets go and the next walk latches again.
    float zero = 0.0f;
    assert(h.Apply(Approach(), 0.0f, 0.0f, -0.3f, 0.0f, kDt, zero) == Reset::kStop);
    assert(h.Apply(Approach(), 0.0f, 0.0f, -0.3f, 0.0f, kDt, zero) == Reset::kNone);
    assert(Tick(h, Approach(), 0.1f, 0.5f) == 0.0f);
    assert(Tick(h, Approach(), 0.1f, 0.5f) == 0.0f);
    // The manual move_min (0.15) would not have held at 0.1 m/s; the approach one (0.05) does.
    State m;
    Tick(m, Manual(), 0.1f, 0.0f);
    assert(Tick(m, Manual(), 0.1f, -0.1f) == 0.0f);
}

Params Trimmed() {
    Params p = Approach();
    p.trim_ki = 1.0f;
    p.trim_max = 0.4f;
    return p;
}

// A robot that drifts at `drift` rad/s at the walking speed, and answers a yaw command with `gain`.
// Returns the trim after `seconds`; *err gets the heading error left (reference 0).
float WalkWithDrift(State& h, const Params& p, float drift, float gain, float seconds, float* err = nullptr,
                    float vx = 0.16f) {
    float yaw = 0.0f, cmd = 0.0f;
    for (int i = 0; i < static_cast<int>(seconds / kDt); ++i) {
        cmd = 0.0f;
        h.Apply(p, vx, 0.0f, yaw, 0.0f, kDt, cmd);
        yaw += (drift + gain * cmd) * kDt;
    }
    if (err) *err = -yaw;
    return h.trim();
}

void TrimLearnsTheDrift() {
    State neg, pos;
    // Drifting clockwise (yaw falls): the trim turns the other way, about drift / (gain * vx).
    const float k = WalkWithDrift(neg, Trimmed(), -0.02f, 0.5f, 150.0f);
    assert(k > 0.0f && std::abs(k - 0.25f) < 0.03f);
    // Drift of the opposite sign gives a trim of the opposite sign.
    const float j = WalkWithDrift(pos, Trimmed(), 0.02f, 0.5f, 150.0f);
    assert(j < 0.0f && std::abs(j + 0.25f) < 0.03f);
    // The trim leaves no standing heading error; a P-only hold keeps drift / (gain * kp).
    float trimmed_err = 0.0f, p_only_err = 0.0f;
    State again, p_only;
    WalkWithDrift(again, Trimmed(), -0.02f, 0.5f, 150.0f, &trimmed_err);
    WalkWithDrift(p_only, Approach(), -0.02f, 0.5f, 150.0f, &p_only_err);
    assert(std::abs(trimmed_err) < 0.002f);
    assert(p_only.trim() == 0.0f && p_only_err > 0.015f);
}

void TrimClamps() {
    State h;
    // More drift than the trim may cancel: the trim stops at trim_max and the command at max_yaw.
    const float k = WalkWithDrift(h, Trimmed(), -0.4f, 0.5f, 200.0f);
    assert(k == 0.4f);
    float cmd = 0.0f;
    h.Apply(Trimmed(), 0.16f, 0.0f, -2.0f * 0.4f, 0.0f, kDt, cmd);
    assert(std::abs(cmd) <= 0.5f);
    // No learning while the command is saturated.
    State s;
    Tick(s, Trimmed(), 0.16f, 0.0f);
    float yaw = 0.0f;
    for (int i = 0; i < 400; ++i) {   // err grows slowly past max_yaw / kp = 0.25 rad
        yaw -= 0.001f;
        cmd = 0.0f;
        s.Apply(Trimmed(), 0.16f, 0.0f, yaw, 0.0f, kDt, cmd);
    }
    const float before = s.trim();
    for (int i = 0; i < 5000; ++i) { cmd = 0.0f; s.Apply(Trimmed(), 0.16f, 0.0f, -0.3f, 0.0f, kDt, cmd); }
    assert(cmd == 0.5f && s.trim() == before);
}

void TrimDoesNotWindUp() {
    State h;
    Tick(h, Trimmed(), 0.16f, 0.0f);
    // A fixed 3 deg offset while walking is integrated, but the trim stays within its clamp.
    for (int i = 0; i < 2500; ++i) Tick(h, Trimmed(), 0.16f, -0.05f);
    const float walked = h.trim();
    assert(walked > 0.0f && walked <= 0.4f);
    // Standing (below move_min), steering, a gyro relatch tick and an IMU jump tick learn nothing.
    float cmd = 0.0f;
    for (int i = 0; i < 20000; ++i) { cmd = 0.0f; h.Apply(Trimmed(), 0.0f, 0.0f, -0.05f, 0.0f, kDt, cmd); }
    assert(h.trim() == walked);
    Tick(h, Trimmed(), 0.16f, -0.05f);            // latches again after the stop
    Tick(h, Trimmed(), 0.16f, -0.05f);
    cmd = 0.2f;
    assert(h.Apply(Trimmed(), 0.16f, 0.0f, -0.05f, 0.0f, kDt, cmd) == Reset::kSteer);
    Tick(h, Trimmed(), 0.16f, -0.05f);            // latches again after the steering tick
    Tick(h, Trimmed(), 0.16f, -0.05f);
    cmd = 0.0f;
    assert(h.Apply(Trimmed(), 0.16f, 0.0f, -0.1f, 4.0f, kDt, cmd) == Reset::kGyro);
    cmd = 0.0f;
    assert(h.Apply(Trimmed(), 0.16f, 0.0f, 0.5f, 0.0f, kDt, cmd) == Reset::kJump);
    assert(h.trim() == walked);
    // The pause of keep_ref_s is a stop too.
    Params keep = Trimmed();
    keep.keep_ref_s = 5.0f;
    State k;
    Tick(k, keep, 0.16f, 0.0f);
    for (int i = 0; i < 2500; ++i) Tick(k, keep, 0.16f, -0.05f);
    const float before = k.trim();
    for (int i = 0; i < 2000; ++i) Tick(k, keep, 0.0f, -0.05f);
    assert(k.active() && k.trim() == before);
}

void TrimKeptAcrossStopsClearedOnOwnerChange() {
    Arbiter hold;
    assert(hold.SetOwner(true, true));
    State& a = hold.current();
    Tick(a, Trimmed(), 0.16f, 0.0f);
    for (int i = 0; i < 2500; ++i) Tick(a, Trimmed(), 0.16f, -0.05f);
    const float k = a.trim();
    assert(k > 0.0f);
    // A stop (and a steering turn) drops the reference but keeps what was learned.
    float cmd = 0.0f;
    assert(a.Apply(Trimmed(), 0.0f, 0.0f, -0.05f, 0.0f, kDt, cmd) == Reset::kStop);
    assert(a.trim() == k && !a.active());
    cmd = 0.3f;
    a.Apply(Trimmed(), 0.0f, 0.0f, -0.05f, 0.0f, kDt, cmd);
    assert(a.trim() == k);
    // The next walk starts with the learned trim, applied from the first corrected tick.
    Tick(a, Trimmed(), 0.16f, -0.05f);
    cmd = 0.0f;
    a.Apply(Trimmed(), 0.16f, 0.0f, -0.05f, 0.0f, kDt, cmd);
    assert(cmd > k * 0.16f * 0.9f);
    // Owner change, hold disabled or lost ticks: Clear().
    assert(hold.SetOwner(true, false));
    assert(hold.approach().trim() == 0.0f);
    assert(hold.SetOwner(true, true));
    Tick(hold.current(), Trimmed(), 0.16f, 0.0f);
    for (int i = 0; i < 500; ++i) Tick(hold.current(), Trimmed(), 0.16f, -0.05f);
    assert(hold.current().trim() > 0.0f);
    hold.Clear();
    assert(hold.approach().trim() == 0.0f);
}

void KeepRefAcrossAStop() {
    Params p = Approach();
    p.keep_ref_s = 2.5f;
    State h;
    Tick(h, p, 0.16f, 0.0f);
    Tick(h, p, 0.16f, 0.0f);
    float cmd = 0.0f;
    // The stop swings the body 3 deg while the command is zero: the hold pauses, it does not act or let go.
    for (int i = 0; i < 500; ++i) {
        cmd = 0.0f;
        assert(h.Apply(p, 0.0f, 0.0f, -0.05f * static_cast<float>(i) / 500.0f, 0.0f, kDt, cmd) == Reset::kNone && cmd == 0.0f);
    }
    assert(h.active());
    // Walking again pulls toward the heading held before the stop (no relatch).
    assert(Tick(h, p, 0.1f, -0.05f) > 0.09f);
    // A stop longer than keep_ref_s lets go; the next walk latches where it is.
    for (int i = 0; i < 1500; ++i) { cmd = 0.0f; h.Apply(p, 0.0f, 0.0f, -0.05f, 0.0f, kDt, cmd); }
    assert(!h.active());
    assert(Tick(h, p, 0.1f, -0.05f) == 0.0f && Tick(h, p, 0.1f, -0.05f) == 0.0f);
    // Steering during the pause lets go at once, and rotating the robot by hand during it relatches.
    State s, r;
    Tick(s, p, 0.16f, 0.0f);
    Tick(s, p, 0.16f, 0.0f);
    float steer = 0.2f;
    assert(s.Apply(p, 0.0f, 0.0f, 0.0f, 0.0f, kDt, steer) == Reset::kSteer && !s.active());
    Tick(r, p, 0.16f, 0.0f);
    Tick(r, p, 0.16f, 0.0f);
    cmd = 0.0f;
    r.Apply(p, 0.0f, 0.0f, 0.5f, 0.0f, kDt, cmd);
    assert(r.Apply(p, 0.16f, 0.0f, 0.5f, 0.0f, kDt, cmd) == Reset::kJump && cmd == 0.0f);
    // keep_ref_s 0 is the plain release (manual path).
    State m;
    Tick(m, Manual(), 0.3f, 0.0f);
    Tick(m, Manual(), 0.3f, 0.0f);
    cmd = 0.0f;
    assert(m.Apply(Manual(), 0.0f, 0.0f, 0.0f, 0.0f, kDt, cmd) == Reset::kStop && !m.active());
}

void GyroRelatch() {
    State h, m;
    Tick(h, Approach(), 0.1f, 0.0f);
    Tick(m, Manual(), 0.3f, 0.0f);
    // A 1 rad/s yaw rate is gait sway for APV1, but a swing for the manual hold.
    assert(Tick(h, Approach(), 0.1f, -0.1f, 1.0f) > 0.0f);
    assert(Tick(m, Manual(), 0.3f, -0.1f, 1.0f) == 0.0f);
    float cmd = 0.0f;
    assert(h.Apply(Approach(), 0.1f, 0.0f, -0.1f, 4.0f, kDt, cmd) == Reset::kGyro && cmd == 0.0f);
}

void ImuJumpResetsReference() {
    State h;
    Tick(h, Approach(), 0.1f, 0.0f);
    Tick(h, Approach(), 0.1f, 0.01f);
    float cmd = 0.0f;
    // 0.5 rad in one tick is not motion: the reference follows, no pull toward the old heading.
    assert(h.Apply(Approach(), 0.1f, 0.0f, 0.51f, 0.0f, kDt, cmd) == Reset::kJump && cmd == 0.0f);
    assert(Tick(h, Approach(), 0.1f, 0.51f) == 0.0f);
    assert(Tick(h, Approach(), 0.1f, 0.50f) > 0.0f);
    // A large error still resets (also for the manual hold), and the pi wrap is not a jump.
    State m, w;
    Tick(m, Manual(), 0.3f, 0.0f);
    assert(m.Apply(Manual(), 0.3f, 0.0f, 1.2f, 0.0f, kDt, cmd) == Reset::kJump && cmd == 0.0f);
    Tick(w, Approach(), 0.1f, 3.1f);
    assert(std::abs(Tick(w, Approach(), 0.1f, -3.1f) + 0.166f) < 0.01f);
    assert(w.counts()[static_cast<int>(Reset::kJump)] == 0);
    // jump_step 0 keeps the manual behaviour: a 0.5 rad step is corrected, not reset.
    State k;
    Tick(k, Manual(), 0.3f, 0.0f);
    assert(Tick(k, Manual(), 0.3f, 0.5f) < 0.0f);
}

// W4 only: steer_yaw 0 lets the tail of a yaw pulse through and latches afresh after it. Without the
// high-speed profile the params, and so every command, are the ones from before.
void HighSpeedPassesPulseTails() {
    const Params legacy = heading_hold::ApproachParams(0.5f, false), w4 = heading_hold::ApproachParams(0.5f, true);
    assert(legacy.kp == 2.0f && legacy.max_yaw == 0.5f && legacy.move_min == 0.05f && legacy.relatch_gyro == 3.0f);
    assert(legacy.jump_step == 0.2f && legacy.steer_yaw == 0.05f && legacy.keep_ref_s == 2.5f);
    assert(legacy.trim_ki == 0.0f && legacy.trim_max == 0.4f);
    assert(w4.steer_yaw == 0.0f && w4.kp == legacy.kp && w4.max_yaw == legacy.max_yaw && w4.move_min == legacy.move_min);
    assert(w4.relatch_gyro == legacy.relatch_gyro && w4.jump_step == legacy.jump_step && w4.keep_ref_s == legacy.keep_ref_s);
    State old, now;
    Tick(old, legacy, 0.2f, 0.0f);
    Tick(now, w4, 0.2f, 0.0f);
    float a = 0.03f, b = 0.03f;   // a pulse tail: below the old steering threshold the hold overwrites it
    old.Apply(legacy, 0.2f, 0.0f, 0.02f, 0.0f, kDt, a);
    assert(a < 0.0f);
    assert(now.Apply(w4, 0.2f, 0.0f, 0.02f, 0.0f, kDt, b) == Reset::kSteer && b == 0.03f && !now.active());
    // Pulse over: latch where the robot points, then hold that heading.
    assert(Tick(now, w4, 0.2f, 0.15f) == 0.0f);
    assert(now.active() && Tick(now, w4, 0.2f, 0.10f) > 0.0f);
}

} // namespace

int main() {
    HighSpeedPassesPulseTails();
    ManualUnchanged();
    PullsBackAndClamps();
    RelatchOnOwnerChange();
    SwitchOffIsUnchanged();
    SwitchInTuning();
    SteeringOverridesHold();
    TrimLearnsTheDrift();
    TrimClamps();
    TrimDoesNotWindUp();
    TrimKeptAcrossStopsClearedOnOwnerChange();
    KeepRefAcrossAStop();
    GyroRelatch();
    ImuJumpResetsReference();
    std::cout << "APPROACH_HEADING_OK\n";
}
