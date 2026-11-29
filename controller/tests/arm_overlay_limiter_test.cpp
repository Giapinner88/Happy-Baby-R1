#include <cmath>
#include <cstdlib>
#include <iostream>
#include <limits>

#include "../src/motion/ArmOverlayLimiter.hpp"

namespace {
#define REQUIRE(c) do { if (!(c)) { std::cerr << "FAIL line " << __LINE__ << ": " #c "\n"; std::exit(1); } } while (0)
using Q = std::array<float, spec::kNumJoints>;
constexpr float kDt = spec::kLoopDt;
constexpr int kB = ArmOverlayLimiter::kArmBegin;
Q Base() { Q q{}; for (int i = 0; i < spec::kNumJoints; ++i) q[i] = 0.01f * i; return q; }
}  // namespace

int main() {
    long tick = 0;
    {   // Tắt: không đổi gì.
        ArmOverlayLimiter l;
        l.Init(0.0f, 14.0f);
        Q q = Base(); q[kB] = 3.0f; const Q in = q;
        l.Process(q, true, ++tick, kDt);
        REQUIRE(q == in && !l.enabled());
    }
    ArmOverlayLimiter l;
    l.Init(4.0f, 14.0f);
    for (int k = 0; k < 10; ++k) {   // không overlay: NO-OP kể cả khi tay policy nhảy
        Q q = Base(); q[kB] = 0.3f * k; const Q in = q;
        l.Process(q, false, ++tick, kDt);
        REQUIRE(q == in);
    }
    // Bước nhảy + sin nhanh 2.5 rad, 1.5 Hz (gia tốc 222 rad/s^2): vận tốc và gia tốc bị chặn,
    // xuất phát đúng target cuối, chân/eo không bị đụng.
    float q_prev = 2.7f, v_prev = 0.0f, v_max = 0.0f, a_max = 0.0f;
    for (int k = 0; k < 2000; ++k) {
        Q q = Base(); q[kB] = 2.5f * std::sin(2.0f * 3.14159265f * 1.5f * k * kDt);
        const Q in = q;
        l.Process(q, true, ++tick, kDt);
        for (int i = 0; i < kB; ++i) REQUIRE(q[i] == in[i]);
        const float v = (q[kB] - q_prev) / kDt;
        v_max = std::max(v_max, std::fabs(v));
        a_max = std::max(a_max, std::fabs(v - v_prev) / kDt);
        q_prev = q[kB]; v_prev = v;
    }
    std::cout << "v_max " << v_max << " a_max " << a_max << "\n";
    REQUIRE(v_max <= 4.0f * 1.01f);
    REQUIRE(a_max <= 14.0f * 1.10f);  // sai phân kép float32 ở 500 Hz
    // Tín hiệu chậm (0.5 rad, 0.3 Hz, gia tốc 1.8 rad/s^2) được bám với sai số nhỏ.
    float err = 0.0f;
    for (int k = 0; k < 4000; ++k) {
        Q q = Base(); const float want = 0.5f * std::sin(2.0f * 3.14159265f * 0.3f * k * kDt);
        q[kB] = want;
        l.Process(q, true, ++tick, kDt);
        if (k > 1500) err = std::max(err, std::fabs(q[kB] - want));
    }
    std::cout << "slow tracking error " << err << "\n";
    REQUIRE(err < 0.06f);
    // Nhả overlay: không có bước nhảy, rồi trả quyền và trở lại NO-OP.
    Q last = Base();
    { Q q = Base(); q[kB] = 1.0f; l.Process(q, true, ++tick, kDt); last = q; }
    bool released = false;
    for (int k = 0; k < 2000 && !released; ++k) {
        Q q = Base(); l.Process(q, false, ++tick, kDt);
        REQUIRE(std::fabs(q[kB] - last[kB]) <= 4.0f * kDt * 1.01f + 1e-6f);
        last = q; released = !l.engaged();
    }
    REQUIRE(released);
    { Q q = Base(); q[kB] = last[kB] + 0.5f; const Q in = q; l.Process(q, false, ++tick, kDt); REQUIRE(q == in); }
    // Gián đoạn tick xoá trạng thái: không đuổi từ target cũ.
    { Q q = Base(); q[kB] = -1.0f; l.Process(q, true, tick += 500, kDt); REQUIRE(std::fabs(q[kB] + 1.0f) < 1e-5f); }
    // NaN: không nhiễm vào bộ lọc.
    { Q q = Base(); q[kB] = std::numeric_limits<float>::quiet_NaN(); l.Process(q, true, ++tick, kDt);
      REQUIRE(std::isnan(q[kB]) && !l.engaged()); }
    { Q q = Base(); l.Process(q, true, ++tick, kDt); REQUIRE(std::isfinite(q[kB])); }
    std::cout << "arm_overlay_limiter_test: PASS\n";
    return 0;
}
