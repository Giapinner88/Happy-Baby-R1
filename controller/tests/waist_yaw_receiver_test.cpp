// WaistYawReceiver: packet checks and the ownership logic, over a real loopback socket with a stepped clock.
#include <cassert>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <limits>
#include <string>
#include <unistd.h>

#include "../src/input/WaistYawReceiver.hpp"

namespace {
constexpr float kDt = 0.002f, kDeg = 0.0174532925f;

struct Rig {
    WaistYawReceiver r;
    int fd = ::socket(AF_INET, SOCK_DGRAM, 0);
    sockaddr_in to{};
    uint32_t seq = 0;
    float measured = 0.f, speed = 0.f, accel = 0.f;   // measured follows the command; speed/accel: largest seen
    explicit Rig(int port) {
        to.sin_family = AF_INET;
        to.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
        to.sin_port = htons(static_cast<uint16_t>(port));
        r.Drop();   // binds
        Run(1.f, false);   // the silence that lifts the latch of Drop()
    }
    ~Rig() { ::close(fd); }
    void Raw(const void* data, size_t size) {
        assert(::sendto(fd, data, size, 0, reinterpret_cast<sockaddr*>(&to), sizeof(to)) == static_cast<ssize_t>(size));
    }
    void Send(float deg, uint32_t enable = 1, uint32_t magic = WaistYawReceiver::kMagic) {
        const WaistYawReceiver::Packet p{magic, ++seq, deg * kDeg, enable};
        Raw(&p, sizeof(p));
    }
    bool Tick(bool may_start = true, bool abort = false) {
        const float before = r.Target();
        const bool was = r.Owned(), owned = r.Update(measured, may_start, abort, kDt);
        if (!was && owned) speed = WaistYawReceiver::kMaxAccelRadS2 * kDt;   // the first step, from rest
        if (was && owned) {
            const float v = (r.Target() - before) / kDt;
            accel = std::max(accel, std::abs(v - speed) / kDt);
            speed = v;
            max_speed = std::max(max_speed, std::abs(v));
        }
        if (owned) measured = r.Target();
        return owned;
    }
    float max_speed = 0.f;
    // Sends at 20 Hz (every 25 ticks) when enable >= 0; returns the ownership after the run.
    bool Run(float seconds, bool stream, float deg = 0.f, uint32_t enable = 1, bool abort = false) {
        bool owned = r.Owned();
        for (int i = 0; i < static_cast<int>(seconds / kDt); ++i) {
            if (stream && i % 25 == 0) Send(deg, enable);
            owned = Tick(true, abort);
        }
        return owned;
    }
};
bool Near(float a, float deg) { return std::abs(a - deg * kDeg) < 0.05f * kDeg; }
}  // namespace

int main() {
    const int port = 20000 + (::getpid() % 20000);

    {   // Variable unset: nothing is opened and nothing is ever owned.
        ::unsetenv("P4_WAIST_PORT");
        WaistYawReceiver off;
        off.Drop();
        assert(!off.Update(0.f, true, false, kDt) && !off.Owned());
    }
    {   // An unusable value turns the feature off; it must not throw into the control loop.
        ::setenv("P4_WAIST_PORT", "80x", 1);
        WaistYawReceiver bad;
        assert(!bad.Update(0.f, true, false, kDt));
    }
    ::setenv("P4_WAIST_PORT", std::to_string(port).c_str(), 1);

    Rig t(port);
    // Rejected: wrong length, wrong magic, non-finite, enable 2, old sequence.
    const WaistYawReceiver::Packet good{WaistYawReceiver::kMagic, 5, 1.f, 1};
    unsigned char longer[20]{};
    std::memcpy(longer, &good, sizeof(good));
    t.Raw(longer, sizeof(longer));
    t.Raw(&good, 12);
    t.Send(30.f, 1, 0x31593450);
    WaistYawReceiver::Packet p{WaistYawReceiver::kMagic, ++t.seq, std::numeric_limits<float>::quiet_NaN(), 1};
    t.Raw(&p, sizeof(p));
    p.seq = ++t.seq; p.yaw = std::numeric_limits<float>::infinity();
    t.Raw(&p, sizeof(p));
    p.seq = ++t.seq; p.yaw = 1.f; p.enable = 2;
    t.Raw(&p, sizeof(p));
    assert(!t.Tick());

    // Standing is required to start, not to go on.
    t.Send(95.f);
    assert(!t.Tick(false));
    assert(t.r.Wanted() && !t.r.Owned());
    assert(t.Tick(true) && t.Tick(false));
    assert(t.r.Wanted() && t.r.Owned());
    // Full travel: limited speed and acceleration, never past the target.
    assert(t.Run(2.0f, true, 95.f) && Near(t.r.Target(), 95.f));
    assert(t.Run(3.0f, true, -85.f) && Near(t.r.Target(), -85.f));
    assert(t.max_speed <= WaistYawReceiver::kMaxSpeedRadS * 1.01f);
    assert(t.accel <= WaistYawReceiver::kMaxAccelRadS2 * 1.5f);
    std::printf("max speed %.3f rad/s, max accel %.2f rad/s2\n", t.max_speed, t.accel);
    // An old sequence number is ignored; a large command is clamped.
    p = {WaistYawReceiver::kMagic, t.seq - 1, 1.f, 1};
    t.Raw(&p, sizeof(p));
    t.Tick();
    assert(Near(t.r.Target(), -85.f));
    assert(t.Run(3.0f, true, 170.f) && Near(t.r.Target(), 95.f));
    // Target 0 with enable 1 stays owned; enable 0 ramps home and releases.
    assert(t.Run(3.0f, true, 0.f) && Near(t.r.Target(), 0.f));
    assert(!t.Run(0.2f, true, 0.f, 0));

    // Lost packets at 95: held for under 0.3 s, then home by itself; a returning stream is accepted again.
    assert(t.Run(2.0f, true, 95.f) && Near(t.r.Target(), 95.f));
    assert(t.Run(0.25f, false) && Near(t.r.Target(), 95.f));
    assert(t.Run(0.5f, false) && t.r.Target() < 90.f * kDeg);
    assert(!t.Run(2.0f, false));
    assert(t.Run(0.1f, true, 40.f));
    // A restarted sender (sequence from 1) is heard after the timeout.
    assert(!t.Run(3.0f, false));
    t.seq = 0;
    assert(t.Run(2.0f, true, 40.f) && Near(t.r.Target(), 40.f));

    // Stick / mode change: ramps home although the sender goes on, and stays latched.
    t.Tick(true, true);
    assert(t.Run(2.0f, true, 40.f) == false);
    assert(!t.Run(1.0f, true, 40.f));
    // enable=0 lifts the latch.
    t.Send(0.f, 0);
    t.Tick();
    assert(t.Run(1.0f, true, 40.f));
    // The abort while owned ramps with the same limits and ends released.
    for (int i = 0; i < 5; ++i) t.Tick(true, true);
    assert(t.r.Owned() && t.r.Target() > 30.f * kDeg);
    assert(!t.Run(2.0f, true, 40.f, 1, true));

    // Drop (E-stop, DISARMED): at once, queued packets forgotten, a streaming sender is not taken over again.
    t.Send(0.f, 0);
    t.Tick();
    assert(t.Run(2.0f, true, 95.f));
    t.Send(95.f);
    t.r.Drop();
    assert(!t.r.Owned() && t.r.Target() == 0.f);
    assert(!t.Run(1.0f, true, 95.f));
    assert(!t.Run(1.0f, false));
    assert(t.Run(0.5f, true, 10.f));

    // A waist that does not come home is not handed back at a large angle; near home it is, after 2 s.
    t.Send(0.f, 0);
    t.Tick();
    for (int i = 0; i < 5000; ++i) t.r.Update(30.f * kDeg, true, false, kDt);
    assert(t.r.Owned() && t.r.Target() == 0.f);
    assert(!t.r.Update(8.f * kDeg, true, false, kDt));
    std::puts("waist_yaw_receiver_test OK");
    return 0;
}
