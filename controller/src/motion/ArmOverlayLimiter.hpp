#pragma once

// Giới hạn vận tốc/gia tốc của target tay (policy 14..23) khi teleop hoặc gesture đang cầm
// tay, áp ở bước cuối trước LowCmdSender. Teleop blind chỉ có lọc 8 Hz: bản ghi Quest vượt
// 14 rad/s^2 trong 11 % thời gian, gesture vẫy tới 20-36 rad/s^2, trong khi policy chân
// (U1..U14) train với tay tối đa 4 rad/s, 14 rad/s^2 (loco experiments/r1_loco/u14c).
// Dùng lại ArmReferenceFilter (cùng công thức với tham chiếu tay lúc train).
//
// Không có overlay: NO-OP, chỉ nhớ target tay vừa gửi. Overlay bắt đầu: lọc từ target đó.
// Overlay nhả: còn lọc cho tới khi đã đuổi kịp target của policy rồi mới trả quyền, để
// không có bước nhảy. Gián đoạn lời gọi (đổi state, damping) xoá trạng thái.

#include <algorithm>
#include <array>
#include <cmath>

#include "../config/RobotSpec.hpp"
#include "../policy/ArmReferenceFilter.hpp"

class ArmOverlayLimiter {
public:
    static constexpr int kArmBegin = 14;
    static constexpr float kReleaseTolRad = 0.02f;

    // <= 0 ở một trong hai = tắt. Trần của ArmReferenceFilter: 4 rad/s, 14 rad/s^2.
    void Init(float max_vel_rad_s, float max_acc_rad_s2) {
        max_vel_ = max_vel_rad_s;
        max_acc_ = max_acc_rad_s2;
        Reset();
    }
    void Reset() { has_last_ = engaged_ = false; }
    bool enabled() const { return max_vel_ > 0.0f && max_acc_ > 0.0f; }
    bool engaged() const { return engaged_; }

    // Gọi mỗi tick LOCOMOTION trên bản sao target sắp gửi. tick: bộ đếm vòng lặp.
    void Process(std::array<float, spec::kNumJoints>& target_q, bool overlay_active,
                 long tick, float dt) {
        if (!enabled()) return;
        if (has_last_ && tick - last_tick_ != 1) Reset();
        last_tick_ = tick;
        ArmReferenceFilter::Arm arm;
        std::copy_n(target_q.begin() + kArmBegin, arm.size(), arm.begin());
        if (!std::all_of(arm.begin(), arm.end(), [](float x) { return std::isfinite(x); })) {
            Reset();  // để LowCmdSender/motion guard xử lý giá trị hỏng như cũ
            return;
        }
        if (!engaged_ && overlay_active) {
            filter_.Init(has_last_ ? last_ : arm, max_vel_, max_acc_);
            engaged_ = true;
        }
        if (engaged_) {
            filter_.Update(arm, dt);
            if (!overlay_active) {
                bool caught_up = true;
                for (size_t j = 0; j < arm.size(); ++j)
                    caught_up = caught_up && std::fabs(arm[j] - filter_.q()[j]) <= kReleaseTolRad;
                engaged_ = !caught_up;
            }
            arm = filter_.q();
            std::copy(arm.begin(), arm.end(), target_q.begin() + kArmBegin);
        }
        last_ = arm;
        has_last_ = true;
    }

private:
    ArmReferenceFilter filter_;
    ArmReferenceFilter::Arm last_{};
    float max_vel_ = 0.0f, max_acc_ = 0.0f;
    long last_tick_ = 0;
    bool has_last_ = false, engaged_ = false;
};
