#pragma once

#include <algorithm>
#include <chrono>
#include <cmath>

#include "../config/Tuning.hpp"
#include "GamepadR3.hpp"
#include "InputCommand.hpp"
#include "KeyboardX11.hpp"

// Bộ trộn và làm mượt lệnh điều khiển từ Gamepad và Bàn phím
class InputManager {
public:
    void Configure(const Tuning& tuning) {
        tuning_ = &tuning;
        gamepad_.Configure(tuning);
        keyboard_.Configure(tuning);
        last_update_ = std::chrono::steady_clock::now();
    }

    void Start() { keyboard_.Start(); }
    void Stop() { keyboard_.Stop(); }
    KeyboardX11& keyboard() { return keyboard_; }
    GamepadR3& gamepad() { return gamepad_; }

    // state_fresh=false -> gamepad coi như KHÔNG có gói (xem GamepadR3::Update).
    void Update(const unitree_hg::msg::dds_::LowState_& low, bool state_fresh = true,
                bool new_sample = true, double sample_dt_s = -1.0) {
        gamepad_.Update(low, state_fresh, new_sample, sample_dt_s);
    }

    // Trộn lệnh và giới hạn gia/giảm tốc
    InputCommand GetMergedCommand() {
        InputCommand g = gamepad_.GetCommand();
        InputCommand k = keyboard_.GetCommand();
        const Tuning& t = *tuning_;

        InputCommand m;
        m.want_emergency_stop = g.want_emergency_stop || k.want_emergency_stop;
        m.want_zero_torque    = g.want_zero_torque    || k.want_zero_torque;
        if (!m.want_emergency_stop) {
            m.want_stand_lock = g.want_stand_lock || k.want_stand_lock;
            m.want_locomotion = g.want_locomotion || k.want_locomotion;
            m.want_teleop_locomotion = g.want_teleop_locomotion || k.want_teleop_locomotion;
            m.want_mimic_key  = g.want_mimic_key ? g.want_mimic_key : k.want_mimic_key;
            m.want_reset      = g.want_reset || k.want_reset;
            m.want_safe_shutdown      = g.want_safe_shutdown || k.want_safe_shutdown;
            m.want_get_up_down        = g.want_get_up_down || k.want_get_up_down;
            m.want_gesture            = g.want_gesture ? g.want_gesture : k.want_gesture;
            m.want_teleop_toggle      = g.want_teleop_toggle || k.want_teleop_toggle;
        }
        m.is_active = g.is_active || k.is_active;

        if (g.want_fast_speed) is_fast_ = true;
        if (g.want_slow_speed) is_fast_ = false;
        if (k.want_speed_toggle) is_fast_ = !is_fast_;

        float lim_vx   = is_fast_ ? t.fast_vx : t.slow_vx;
        float lim_back = is_fast_ ? t.fast_vx_back : t.slow_vx_back;
        float lim_vy   = is_fast_ ? t.fast_vy : t.slow_vy;
        float lim_yaw  = is_fast_ ? t.fast_yaw : t.slow_yaw;

        auto scale_vx = [&](float in) { return in * (in < 0.0f ? lim_back : lim_vx); };

        // Cần Quest chỉ được dùng cho tick này (Application đặt lại mỗi tick).
        const bool quest_valid = quest_valid_;
        const float qvx = quest_vx_, qvy = quest_vy_, qyaw = quest_yaw_;
        quest_valid_ = false;
        quest_vx_ = quest_vy_ = quest_yaw_ = 0.0f;

        float raw_vx, raw_vy, raw_yaw;
        if (std::abs(g.vx) > 0.05f || std::abs(g.vy) > 0.05f || std::abs(g.yaw) > 0.05f) {
            raw_vx = scale_vx(g.vx);
            raw_vy = g.vy * lim_vy;
            raw_yaw = g.yaw * lim_yaw;
        } else if (quest_valid && (qvx != 0.0f || qvy != 0.0f || qyaw != 0.0f)) {
            raw_vx = scale_vx(qvx);
            raw_vy = qvy * lim_vy;
            raw_yaw = qyaw * lim_yaw;
        } else {
            raw_vx = scale_vx(k.vx);
            raw_vy = k.vy * lim_vy;
            raw_yaw = k.yaw * lim_yaw;
        }

        auto now = std::chrono::steady_clock::now();
        float dt = std::chrono::duration_cast<std::chrono::microseconds>(now - last_update_).count() / 1e6f;
        if (dt <= 0.0f || dt > 0.1f) dt = 0.02f;
        last_update_ = now;

        // Áp dụng giới hạn tăng/giảm tốc độ lệnh.
        auto slew = [](float cur, float target, float accel, float decel, float dt) {
            float rate = (std::abs(target) < std::abs(cur)) ? decel : accel;
            float max_step = rate * dt;
            float diff = target - cur;
            if (diff > max_step) return cur + max_step;
            if (diff < -max_step) return cur - max_step;
            return target;
        };
        vx_ = slew(vx_, raw_vx, t.cmd_accel_vx, t.cmd_decel_vx, dt);
        vy_ = slew(vy_, raw_vy, t.cmd_accel_vy, t.cmd_decel_vy, dt);
        yaw_ = slew(yaw_, raw_yaw, t.cmd_accel_yaw, t.cmd_decel_yaw, dt);

        m.vx = vx_;
        m.vy = vy_;
        m.yaw = yaw_;
        m.target_vx = raw_vx;
        m.target_vy = raw_vy;
        m.target_yaw = raw_yaw;
        return m;
    }

    void ZeroVelocity() { vx_ = vy_ = yaw_ = 0.0f; }

    // Cần Quest (chuẩn hóa [-1, 1], quy ước như cần R3) cho lần GetMergedCommand
    // kế tiếp. Không gọi = không có. Áp deadzone có rescale; giá trị lỗi -> 0.
    void SetQuestStick(bool valid, float vx, float vy, float yaw, float deadzone) {
        auto shape = [deadzone](float v) {
            if (!std::isfinite(v)) return 0.0f;
            v = std::max(-1.0f, std::min(1.0f, v));
            const float a = std::abs(v);
            if (a <= deadzone || deadzone >= 1.0f) return 0.0f;
            return std::copysign((a - deadzone) / (1.0f - deadzone), v);
        };
        quest_valid_ = valid;
        quest_vx_  = valid ? shape(vx)  : 0.0f;
        quest_vy_  = valid ? shape(vy)  : 0.0f;
        quest_yaw_ = valid ? shape(yaw) : 0.0f;
    }

    bool IsFastMode() const { return is_fast_; }

private:
    const Tuning* tuning_ = nullptr;
    GamepadR3 gamepad_;
    KeyboardX11 keyboard_;
    bool is_fast_ = false;
    float vx_ = 0.0f, vy_ = 0.0f, yaw_ = 0.0f;
    bool  quest_valid_ = false;
    float quest_vx_ = 0.0f, quest_vy_ = 0.0f, quest_yaw_ = 0.0f;
    std::chrono::steady_clock::time_point last_update_;
};
