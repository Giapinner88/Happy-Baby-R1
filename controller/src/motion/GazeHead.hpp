#pragma once

#include <algorithm>
#include <array>
#include <cmath>

// Góc đầu nhìn theo người đối diện. Góc muốn tới đổi vài lần mỗi giây; ở đây nó thành một đường đi êm,
// có giới hạn vận tốc và gia tốc. Không còn góc nào thì đầu tự về thẳng, cũng êm như vậy.
class GazeHead {
public:
    static constexpr float kMaxVelocity = 1.2f;      // rad/s
    static constexpr float kMaxAcceleration = 4.0f;  // rad/s^2

    void Update(bool wanted, float yaw, float pitch, float dt) {
        wanted_ = wanted && std::isfinite(yaw) && std::isfinite(pitch);
        Follow(0, wanted_ ? yaw : 0.0f, dt);
        Follow(1, wanted_ ? pitch : 0.0f, dt);
    }

    // Một nguồn khác đã giữ đầu: lần sau bắt đầu lại từ thẳng, LowCmdSender giới hạn tốc độ của bước nối.
    void Reset() { *this = GazeHead{}; }

    bool Active() const { return wanted_ || at_[0] != 0.0f || at_[1] != 0.0f; }
    float Yaw() const { return at_[0]; }
    float Pitch() const { return at_[1]; }

private:
    void Follow(int i, float goal, float dt) {
        const float left = goal - at_[i];
        if (std::fabs(left) < 1e-3f && std::fabs(speed_[i]) < 2.0f * kMaxAcceleration * dt) {
            at_[i] = goal;
            speed_[i] = 0.0f;
            return;
        }
        // Nhanh nhất mà vẫn dừng kịp ở đích; 0.7: chừa phần rời rạc của từng nhịp.
        const float stop = std::sqrt(2.0f * 0.7f * kMaxAcceleration * std::fabs(left));
        const float want = std::copysign(std::min(kMaxVelocity, stop), left);
        speed_[i] += std::clamp(want - speed_[i], -kMaxAcceleration * dt, kMaxAcceleration * dt);
        at_[i] += speed_[i] * dt;
    }

    std::array<float, 2> at_{};      // yaw, pitch
    std::array<float, 2> speed_{};
    bool wanted_ = false;
};
