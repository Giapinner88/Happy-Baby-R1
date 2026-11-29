// Quest base stick merge in InputManager: deadzone shaping, one-tick lifetime,
// fail-closed on invalid input and slow-mode scaling. No DDS, no motor output.
#include <cmath>
#include <cstdlib>
#include <iostream>
#include <limits>

#include "config/Tuning.hpp"
#include "input/InputManager.hpp"

namespace {
void Require(bool ok, const char* expr, int line) {
    if (!ok) {
        std::cerr << "Requirement failed at line " << line << ": " << expr << "\n";
        std::abort();
    }
}
bool Near(float a, float b) { return std::fabs(a - b) < 1e-5f; }
}  // namespace
#define REQUIRE(c) Require(static_cast<bool>(c), #c, __LINE__)

int main() {
    Tuning t;
    InputManager input;
    input.Configure(t);

    // No stick set -> zero target.
    InputCommand c = input.GetMergedCommand();
    REQUIRE(c.target_vx == 0.0f && c.target_vy == 0.0f && c.target_yaw == 0.0f);

    // Full forward / left / turn-left, slow limits (default mode is SLOW).
    input.SetQuestStick(true, 1.0f, 1.0f, 1.0f, 0.15f);
    c = input.GetMergedCommand();
    REQUIRE(Near(c.target_vx, t.slow_vx));
    REQUIRE(Near(c.target_vy, t.slow_vy));
    REQUIRE(Near(c.target_yaw, t.slow_yaw));

    // Backward uses the back limit.
    input.SetQuestStick(true, -1.0f, 0.0f, 0.0f, 0.15f);
    c = input.GetMergedCommand();
    REQUIRE(Near(c.target_vx, -t.slow_vx_back));

    // Inside the deadzone -> zero; just outside rescales from zero.
    input.SetQuestStick(true, 0.14f, -0.1f, 0.15f, 0.15f);
    c = input.GetMergedCommand();
    REQUIRE(c.target_vx == 0.0f && c.target_vy == 0.0f && c.target_yaw == 0.0f);
    input.SetQuestStick(true, 0.575f, 0.0f, 0.0f, 0.15f);
    c = input.GetMergedCommand();
    REQUIRE(Near(c.target_vx, 0.5f * t.slow_vx));

    // One-tick lifetime: not re-set -> zero on the next merge.
    input.SetQuestStick(true, 1.0f, 0.0f, 0.0f, 0.15f);
    (void)input.GetMergedCommand();
    c = input.GetMergedCommand();
    REQUIRE(c.target_vx == 0.0f);

    // Invalid stream or non-finite values -> zero.
    input.SetQuestStick(false, 1.0f, 1.0f, 1.0f, 0.15f);
    c = input.GetMergedCommand();
    REQUIRE(c.target_vx == 0.0f && c.target_vy == 0.0f && c.target_yaw == 0.0f);
    input.SetQuestStick(true, std::numeric_limits<float>::quiet_NaN(), 0.0f, 0.0f, 0.15f);
    c = input.GetMergedCommand();
    REQUIRE(c.target_vx == 0.0f);

    // Out-of-range values are clamped to the stick envelope.
    input.SetQuestStick(true, 7.0f, 0.0f, 0.0f, 0.15f);
    c = input.GetMergedCommand();
    REQUIRE(Near(c.target_vx, t.slow_vx));

    // Smoothed command never jumps beyond the accel limit in one tick.
    input.ZeroVelocity();
    input.SetQuestStick(true, 1.0f, 0.0f, 0.0f, 0.15f);
    c = input.GetMergedCommand();
    REQUIRE(c.vx <= t.cmd_accel_vx * 0.1f + 1e-5f);

    std::cout << "input_quest_stick_test OK\n";
    return 0;
}
