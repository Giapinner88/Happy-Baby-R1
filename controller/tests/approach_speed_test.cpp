// APV1 receiver profiles: legacy (0.20 m/s, 0.20 m/s^2) against high speed (0.40 m/s, 0.30 m/s^2).
// Lease tests use synthetic timestamps and no sleep; only SocketWiring touches loopback UDP.
// No robot, DDS or network beyond 127.0.0.1.
#include <cstddef>  // RobotSpec.hpp does not include it
#include "config/RobotSpec.hpp"
#include "config/Tuning.hpp"
#include "input/ApproachReceiver.hpp"

#include <algorithm>
#include <cassert>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <limits>
#include <string>
#include <thread>
#include <vector>

using namespace approach_owner;

namespace {

// The receiver as it was before the profiles existed (verbatim, 0.20 m/s and 0.20 m/s^2).
class PreviousLease {
public:
    static constexpr float kMaxForwardMps = .20f;
    Ack Receive(const Packet& p, uint64_t now, bool eligible, bool manual, bool emergency, bool allow_nonzero) {
        Tick(now, eligible, manual, emergency);
        Ack a{kMagic, 1, Invalid, p.session, p.sequence, now, 0, 0};
        if (p.magic != kMagic || p.version != 1 || !p.session || !std::isfinite(p.vx) || !std::isfinite(p.wz) ||
            p.vx < 0 || p.vx > kMaxForwardMps || std::abs(p.wz) > .5f) return a;
        if (p.deadline_us <= now || p.deadline_us - now > 150000) { a.status = Expired; return a; }
        if (p.kind == Ping) { if (p.vx == 0 && p.wz == 0) a.status = Pong; return a; }
        if (p.kind == Stop) {
            if (p.vx || p.wz) return a;
            armed_ = false; vx_ = wz_ = 0; owned_ = true; a.status = Stopped; return a;
        }
        if (p.kind == Release) {
            if (p.vx || p.wz || armed_ || p.session != session_) { a.status = Session; return a; }
            if (p.sequence <= sequence_) { a.status = Sequence; return a; }
            sequence_ = p.sequence; owned_ = false; a.status = Released; return a;
        }
        if (!eligible || manual || emergency) { a.status = Gate; return a; }
        if (p.kind == Hello) {
            if (p.vx || p.wz) return a;
            if (armed_ || p.session == session_) { a.status = Session; return a; }
            session_ = p.session; sequence_ = p.sequence; deadline_ = p.deadline_us;
            velocity_time_ = now;
            armed_ = owned_ = true; vx_ = wz_ = 0; a.status = Ready; return a;
        }
        if (p.kind != Command) return a;
        if (!armed_ || p.session != session_) { a.status = Session; return a; }
        if (p.sequence <= sequence_) { a.status = Sequence; return a; }
        if (!allow_nonzero && (p.vx != 0 || p.wz != 0)) { a.status = ZeroOnly; return a; }
        const float dt = static_cast<float>(now - velocity_time_) * 1e-6f;
        if ((p.vx != 0 || p.wz != 0) && (p.vx > vx_ + .2f * dt + 1e-6f || std::abs(p.wz - wz_) > dt + 1e-6f)) {
            a.status = Slew; return a;
        }
        sequence_ = p.sequence; deadline_ = p.deadline_us; vx_ = p.vx; wz_ = p.wz;
        velocity_time_ = now;
        a.status = Stored; a.requested_vx = vx_; a.requested_wz = wz_; return a;
    }
    bool Tick(uint64_t now, bool eligible, bool manual, bool emergency) {
        if (armed_ && (now >= deadline_ || !eligible || manual || emergency)) { armed_ = false; vx_ = wz_ = 0; }
        return owned_ && eligible && !manual && !emergency;
    }
    float vx() const { return armed_ ? vx_ : 0.f; }
    float wz() const { return armed_ ? wz_ : 0.f; }
private:
    bool armed_ = false, owned_ = false;
    uint64_t session_ = 0, sequence_ = 0, deadline_ = 0, velocity_time_ = 0;
    float vx_ = 0, wz_ = 0;
};

struct Rng {
    uint64_t s;
    uint32_t Next() { s ^= s >> 12; s ^= s << 25; s ^= s >> 27; return static_cast<uint32_t>((s * 2685821657736338717ULL) >> 32); }
    uint32_t Below(uint32_t n) { return Next() % n; }
    float Uniform(float lo, float hi) { return lo + (hi - lo) * (static_cast<float>(Next()) * (1.0f / 4294967296.0f)); }
};

constexpr uint64_t kTick = 50000;  // sender tick, us

Packet Pkt(uint16_t kind, uint64_t sequence, uint64_t now, float vx = 0, float wz = 0, uint64_t session = 7,
           uint64_t window = 100000) {
    return Packet{kMagic, 1, kind, session, sequence, now + window, vx, wz};
}

Ack Rx(Lease& l, const Packet& p, uint64_t now, bool eligible = true, bool manual = false, bool emergency = false,
       bool allow = true) {
    return l.Receive(p, now, eligible, manual, emergency, allow);
}

const Limits& Profile(bool hs) { return hs ? kHighSpeedLimits : kLegacyLimits; }

// Sender at regular ticks asking 10% under the profile slew; returns the clock when `target` is held.
uint64_t Ramp(Lease& l, uint64_t now, uint64_t& seq, float target, float accel) {
    while (l.vx() < target) {
        now += kTick;
        const float next = std::min(target, l.vx() + accel * 0.045f);
        assert(Rx(l, Pkt(Command, ++seq, now, next), now).status == Stored);
    }
    return now;
}

Lease Armed(bool hs, uint64_t now, uint64_t& seq) {
    Lease l(hs);
    seq = 1;
    assert(Rx(l, Pkt(Hello, seq, now), now).status == Ready);
    return l;
}

// ---- 1. Profile limits -------------------------------------------------------------------------------------

void CapsAndSlewPerProfile() {
    static_assert(kLegacyLimits.max_forward_mps == .20f && kLegacyLimits.max_forward_accel_mps2 == .20f, "legacy");
    static_assert(kHighSpeedLimits.max_forward_mps == .40f && kHighSpeedLimits.max_forward_accel_mps2 == .30f, "high");
    static_assert(sizeof(Packet) == 40 && sizeof(Ack) == 40 && kMagic == 0x31565041, "APV1 wire layout");
    const float nan = std::numeric_limits<float>::quiet_NaN(), inf = std::numeric_limits<float>::infinity();
    for (bool hs : {false, true}) {
        const float cap = Profile(hs).max_forward_mps, accel = Profile(hs).max_forward_accel_mps2;
        {   // ramp to the cap, hold it, nothing above it
            uint64_t seq, now = 1000000;
            Lease l = Armed(hs, now, seq);
            now = Ramp(l, now, seq, cap, accel);
            assert(l.vx() == cap);
            now += kTick;
            for (float over : {std::nextafter(cap, 1.f), cap + .01f, cap * 1.5f, 1.f})
                assert(Rx(l, Pkt(Command, ++seq, now, over), now).status == Invalid && l.vx() == cap);
            assert(Rx(l, Pkt(Command, ++seq, now, cap), now).status == Stored && l.vx() == cap);
        }
        {   // the slew boundary at dt = 50 ms
            uint64_t seq, now = 1000000;
            Lease under = Armed(hs, now, seq), over = Armed(hs, now, seq);
            assert(Rx(under, Pkt(Command, 2, now + kTick, accel * 0.05f * 0.98f), now + kTick).status == Stored);
            assert(Rx(over, Pkt(Command, 2, now + kTick, accel * 0.05f * 1.05f), now + kTick).status == Slew);
            assert(over.vx() == 0);
        }
        {   // 0.0149 m/s in 50 ms: above the legacy slew (0.010), below the high-speed one (0.015)
            uint64_t seq, now = 1000000;
            Lease l = Armed(hs, now, seq);
            assert(Rx(l, Pkt(Command, 2, now + kTick, 0.0149f), now + kTick).status == (hs ? Stored : Slew));
        }
        {   // never negative, never non-finite, yaw caps and yaw slew unchanged
            uint64_t seq, now = 1000000;
            Lease l = Armed(hs, now, seq);
            now += kTick;
            for (float bad : {-1e-6f, -0.01f, -1.f, nan, inf, -inf})
                assert(Rx(l, Pkt(Command, 2, now, bad), now).status == Invalid);
            for (float bad : {nan, inf, -inf, 0.5001f, -0.5001f, 1.f})
                assert(Rx(l, Pkt(Command, 2, now, 0.f, bad), now).status == Invalid);
            assert(l.vx() == 0 && l.wz() == 0);
            float yaw = 0;
            while (yaw < 0.5f) {                              // yaw ramps at 1 rad/s^2, up to the 0.5 rad/s cap
                yaw = std::min(0.5f, yaw + 0.045f);
                assert(Rx(l, Pkt(Command, ++seq, now, 0.f, yaw), now).status == Stored);
                now += kTick;
            }
            assert(l.wz() == 0.5f);
            assert(Rx(l, Pkt(Command, ++seq, now, 0.f, 0.5f - 0.06f), now).status == Slew);
            assert(Rx(l, Pkt(Command, seq, now, 0.f, 0.5f - 0.045f), now).status == Stored);
        }
    }
}

// With the switch off the lease answers exactly as the code before this change; with it on it does not.
void LegacyMatchesPreviousLease() {
    for (bool hs : {false, true}) {
        Rng r{hs ? 0x9E3779B97F4A7C15ULL : 0xD1B54A32D192ED03ULL};
        Lease cur(hs);
        PreviousLease old;
        uint64_t now = 5000000, last_now = now, seq = 1, session = 7;
        int episode = 0, stage = 0;
        int count[17] = {};
        int differences = 0;
        float max_vx = 0;
        for (int i = 0; i < 400000; ++i) {
            // Episodes: Stop, Release and a Hello with a new nonce, then mostly ramping commands with rare faults and gates.
            now += r.Below(8) == 0 ? 0 : (r.Below(1500) == 0 ? 90000 + r.Below(60000) : r.Below(40000));
            const uint32_t pick = r.Below(10000);
            uint16_t kind = Command;
            if (stage == 0 && episode <= 0) { stage = 3; episode = 100 + r.Below(300); }
            const bool opening = stage > 0;
            if (opening) {
                kind = stage == 3 ? Stop : (stage == 2 ? Release : Hello);
                if (stage == 1) session = 1 + r.Below(1000);
                --stage;
            } else {
                --episode;
                if (pick < 20) kind = Hello; else if (pick < 40) kind = Stop; else if (pick < 200) kind = Ping;
                else if (pick < 220) kind = Release; else if (pick < 260) kind = 9;
            }
            uint64_t sess = !opening && r.Below(300) == 0 ? session + 1 : session;
            if (!opening && r.Below(2000) == 0) sess = 0;
            if (!opening && r.Below(400) == 0) seq = seq > 3 ? seq - r.Below(3) : seq; else ++seq;
            const float base = cur.vx();
            const float dt_s = static_cast<float>(now - last_now) * 1e-6f;
            float vx;
            switch (r.Below(100)) {
                case 0: case 1: vx = 0; break;
                case 2: case 3: case 4: vx = r.Uniform(0, 0.45f); break;
                case 5: vx = .2f; break;
                case 6: vx = std::nextafter(.2f, 1.f); break;
                case 7: vx = .4f; break;
                case 8: vx = r.Below(2) ? std::numeric_limits<float>::quiet_NaN() : -r.Uniform(0, .1f); break;
                case 9: case 10: case 11: case 12: case 13: vx = std::max(0.f, base + r.Uniform(-0.02f, 0.02f)); break;
                default: vx = std::min(0.45f, base + (r.Below(2) ? 0.3f : 0.2f) * dt_s * r.Uniform(0.7f, 1.1f)); break;   // pushing the slew
            }
            float wz = r.Below(50) == 0 ? r.Uniform(-0.6f, 0.6f) : (r.Below(30) == 0 ? cur.wz() + r.Uniform(-.05f, .05f) : 0.f);
            if (opening || ((kind == Hello || kind == Stop || kind == Ping || kind == Release) && r.Below(10))) vx = wz = 0;
            uint64_t deadline = now + 100000;
            const uint32_t d = r.Below(100);
            if (opening) {}
            else if (d < 1) deadline = now - std::min<uint64_t>(now, r.Below(1000)); else if (d < 2) deadline = now + 150001 + r.Below(100000);
            Packet p{kMagic, 1, kind, sess, seq, deadline, vx, wz};
            if (!opening && r.Below(1000) == 0) p.version = 2;
            if (!opening && r.Below(1000) == 0) p.magic ^= 1;
            const bool eligible = opening || r.Below(10000) >= 15, manual = !opening && r.Below(10000) < 15,
                       emergency = !opening && r.Below(10000) < 10;
            const bool allow = r.Below(100) >= 1;
            const Ack a = cur.Receive(p, now, eligible, manual, emergency, allow);
            const Ack b = old.Receive(p, now, eligible, manual, emergency, allow);
            last_now = now;
            if (!opening && a.status == Session && r.Below(4) == 0) episode = 0;   // the sender starts a new session
            ++count[a.status];
            max_vx = std::max(max_vx, cur.vx());
            if (!hs) {
                assert(std::memcmp(&a, &b, sizeof a) == 0);
                assert(cur.vx() == old.vx() && cur.wz() == old.wz());
                if (i % 7 == 0) {
                    const bool e = r.Below(1000) >= 1, m = r.Below(1000) < 1, x = r.Below(2000) < 1;
                    assert(cur.Tick(now, e, m, x) == old.Tick(now, e, m, x));
                    assert(cur.vx() == old.vx() && cur.wz() == old.wz());
                }
            } else if (std::memcmp(&a, &b, sizeof a) != 0) {
                ++differences;
            }
        }
        // The sequence exercises every status, so the comparison is not vacuous.
        for (int s : {Ready, Stored, Stopped, Pong, Released, Invalid, Gate, Session, Sequence, Expired, ZeroOnly, Slew})
            assert(count[s] > 100);
        if (!hs) assert(max_vx <= .2f && max_vx > .19f);
        else assert(differences > 1000 && max_vx > .35f && max_vx <= .4f);
    }
}

void TuningSwitch() {
    Tuning defaults;
    assert(!defaults.approach_high_speed_enabled);
    // The shipped config keeps it off (the line in locomotion.yaml is a comment).
    Tuning shipped;
    assert(shipped.LoadFromFile(HB_TUNING_CONFIG_PATH));
    assert(!shipped.approach_high_speed_enabled);
    const auto path = std::filesystem::temp_directory_path() / "hb_approach_speed_switch.yaml";
    for (bool value : {true, false}) {
        {
            std::ofstream out(path);
            out << "approach_high_speed_enabled: " << (value ? "true" : "false") << "\n";
        }
        Tuning t;
        assert(t.LoadFromFile(path.string()) && t.approach_high_speed_enabled == value);
    }
    {
        std::ofstream out(path);
        out << "approach_high_speed_enabled: maybe\n";
    }
    Tuning bad;
    assert(!bad.LoadFromFile(path.string()));
    std::filesystem::remove(path);
}

// Receiver::Apply picks the profile it is given, answers ACKs from the same drain and never moves sideways.
class Client {
public:
    explicit Client(int port) {
        fd_ = ::socket(AF_INET, SOCK_DGRAM, 0);
        sockaddr_in a{};
        a.sin_family = AF_INET; a.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
        const int bound = ::bind(fd_, reinterpret_cast<sockaddr*>(&a), sizeof a);
        assert(fd_ >= 0 && bound == 0);
        to_ = a; to_.sin_port = htons(port);
    }
    ~Client() { ::close(fd_); }
    void Send(const Packet& p) {
        const auto n = ::sendto(fd_, &p, sizeof p, 0, reinterpret_cast<const sockaddr*>(&to_), sizeof to_);
        assert(n == static_cast<ssize_t>(sizeof p));
    }
    bool Recv(Ack& a) { return ::recv(fd_, &a, sizeof a, MSG_DONTWAIT) == static_cast<ssize_t>(sizeof a); }
private:
    int fd_ = -1;
    sockaddr_in to_{};
};

int FreePort() {
    const int fd = ::socket(AF_INET, SOCK_DGRAM, 0);
    sockaddr_in a{};
    a.sin_family = AF_INET; a.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    const int bound = ::bind(fd, reinterpret_cast<sockaddr*>(&a), sizeof a);
    socklen_t size = sizeof a;
    const int named = ::getsockname(fd, reinterpret_cast<sockaddr*>(&a), &size);
    ::close(fd);
    assert(bound == 0 && named == 0);
    return ntohs(a.sin_port);
}

struct Rig {
    Receiver rx;
    Client sender, stranger;
    bool hs;
    float vx = 0, vy = 0, wz = 0;
    bool owned = false;
    uint64_t seq = 0, last_ack_us = 0;
    float last_ack_vx = 0;
    explicit Rig(bool high_speed, int port) : sender(port), stranger(port), hs(high_speed) { Step(); }
    bool Step() {
        vx = vy = wz = -1.f;
        owned = rx.Apply(vx, vy, wz, false, true, false, hs);
        assert(!owned || (vy == 0.f && vx >= 0.f));  // no lateral and no reverse motion, ever
        return owned;
    }
    Ack Exchange(const Packet& p) {
        sender.Send(p);
        Step();
        Ack a{};
        const bool got = sender.Recv(a);
        assert(got && a.session == p.session && a.sequence == p.sequence);
        last_ack_us = Now();
        if (a.status == Stored) last_ack_vx = a.requested_vx;
        return a;
    }
    Packet Make(uint16_t kind, float vx_ = 0) { return Pkt(kind, ++seq, Now(), vx_, 0, 7, 140000); }
};

void SocketWiring() {
    for (bool hs : {false, true}) {
        const int port = FreePort();
        setenv("R1_APPROACH_PORT", std::to_string(port).c_str(), 1);
        setenv("R1_APPROACH_ALLOW_NONZERO", "1", 1);
        const float cap = Profile(hs).max_forward_mps, accel = Profile(hs).max_forward_accel_mps2;
        Rig rig(hs, port);
        assert(!rig.Step());
        {   // Two packets in one drain: legacy gives both one receive time, high speed stamps each after its recvfrom.
            rig.sender.Send(rig.Make(Ping));
            rig.sender.Send(rig.Make(Ping));
            rig.Step();
            Ack first{}, second{};
            assert(rig.sender.Recv(first) && rig.sender.Recv(second) && first.status == Pong && second.status == Pong);
            assert(hs ? second.owner_us > first.owner_us : second.owner_us == first.owner_us);
        }
        assert(rig.Exchange(rig.Make(Hello)).status == Ready);
        assert(rig.Step() && rig.vx == 0.f);
        // A sender following the C6 margin with the profile's own slew reaches the cap without a rejection.
        int ticks = 0;
        while (rig.last_ack_vx < cap) {
            std::this_thread::sleep_for(std::chrono::milliseconds(50));
            const double elapsed = static_cast<double>(Now() - rig.last_ack_us) * 1e-6;
            const double safe = std::clamp(elapsed - 0.002, 0.0, 0.050);
            const float next = static_cast<float>(std::min<double>(cap, rig.last_ack_vx + accel * safe));
            assert(rig.Exchange(rig.Make(Command, next)).status == Stored);
            ++ticks;
            assert(ticks < 80);
        }
        assert(rig.owned && rig.vx == cap && rig.vy == 0.f && rig.wz == 0.f);
        // Above the cap is refused as Invalid and the held speed does not change.
        assert(rig.Exchange(rig.Make(Command, std::nextafter(cap, 1.f))).status == Invalid);
        assert(rig.Exchange(rig.Make(Command, 0.45f)).status == Invalid);
        assert(rig.Exchange(rig.Make(Command, cap)).status == Stored && rig.vx == cap);
        // A second peer cannot command (no answer, speed kept) but can stop.
        rig.stranger.Send(Pkt(Command, 9999, Now(), 0.f, 0, 7, 140000));
        rig.Step();
        Ack none{};
        assert(!rig.stranger.Recv(none) && rig.owned && rig.vx == cap);
        rig.stranger.Send(Pkt(Stop, 10000, Now(), 0.f, 0, 7, 140000));
        rig.Step();
        Ack stopped{};
        assert(rig.stranger.Recv(stopped) && stopped.status == Stopped);
        assert(rig.owned && rig.vx == 0.f);
        // Zero-latched until the pinned peer releases.
        assert(rig.Exchange(rig.Make(Command, 0.f)).status == Session);
        assert(rig.owned && rig.vx == 0.f);
        assert(rig.Exchange(rig.Make(Release)).status == Released);
        assert(!rig.owned);
        std::cout << "  socket " << (hs ? "high speed" : "legacy") << ": cap " << cap << " m/s reached in " << ticks << " ticks\n";
        unsetenv("R1_APPROACH_PORT");
        unsetenv("R1_APPROACH_ALLOW_NONZERO");
    }
}

// ---- 2. Randomized slew timing -----------------------------------------------------------------------------

enum class Sender { kC6Margin, kFullSlew };

struct SimStats {
    uint64_t trials = 0, packets = 0, stored = 0, slew = 0, expired_trials = 0, other = 0;
    uint64_t deliberate = 0, deliberate_rejected = 0, reached_cap = 0, slew_dt_ok = 0;
    double min_margin = 1e9;
};

constexpr uint64_t kLoopUs = static_cast<uint64_t>(spec::kLoopDt * 1e6f + 0.5f);  // receiver loop period

uint64_t SampleGap(Rng& r, bool jitter) {
    if (!jitter) return kTick;
    const uint32_t k = r.Below(100);
    if (k < 80) return 44000 + r.Below(16001);   // 44..60 ms around the 50 ms tick
    if (k < 98) return 5000 + r.Below(70001);    // compressed or irregular, 5..75 ms
    return 75000 + r.Below(75001);               // late, 75..150 ms
}

// One sender against Lease(high speed) with packets stamped after recvfrom, at the real 500 Hz receiver loop.
SimStats Simulate(Sender kind, uint64_t seed, int trials, bool jitter, int ack_us_min, int ack_us_max, int violate_percent) {
    Rng r{seed};
    SimStats st;
    const Limits& lim = kHighSpeedLimits;
    for (int t = 0; t < trials; ++t) {
        ++st.trials;
        Lease lease(true);
        const uint64_t phase = r.Below(kLoopUs);
        uint64_t send = 20000000 + r.Below(1000000), seq = 1, session = 100 + t;
        uint64_t prev_stamp = 0, last_ack_recv = 0, prev_deadline = 0;
        float last_ack_vx = 0;
        // Delivery: sender -> receiver loop tick -> stamp after recvfrom -> ACK back after `ack_us`.
        auto deliver = [&](const Packet& p, uint64_t at, Ack& ack, uint64_t& stamp) {
            const uint64_t arrival = at + 20 + r.Below(60);
            const uint64_t tick = phase + ((arrival - phase + kLoopUs - 1) / kLoopUs) * kLoopUs;
            stamp = tick + 1 + r.Below(30);
            ack = lease.Receive(p, stamp, true, false, false, true);
            last_ack_recv = stamp + ack_us_min + (ack_us_max > ack_us_min ? r.Below(ack_us_max - ack_us_min + 1) : 0);
        };
        Ack ack{};
        uint64_t stamp = 0;
        deliver(Pkt(Hello, seq, send, 0, 0, session), send, ack, stamp);
        assert(ack.status == Ready);
        prev_stamp = stamp; prev_deadline = send + 100000; last_ack_vx = 0;
        float target = 0.40f;
        uint64_t next_change = send + 400000 + r.Below(1500000);
        bool aborted = false;
        for (int tick = 0; tick < 400 && !aborted; ++tick) {
            const uint64_t planned = send + SampleGap(r, jitter);
            uint64_t at = std::max(planned, last_ack_recv);          // synchronous sender: waits for the ACK
            if (jitter && at >= next_change) {
                const uint32_t k = r.Below(4);
                target = k == 0 ? 0.f : (k == 1 ? r.Uniform(0, 0.4f) : 0.4f);
                next_change = at + 400000 + r.Below(1500000);
            }
            float vx;
            if (kind == Sender::kC6Margin) {
                const double elapsed = static_cast<double>(at - last_ack_recv) * 1e-6;
                const double safe = std::clamp(elapsed - 0.002, 0.0, 0.050);
                vx = static_cast<float>(std::min<double>(target, std::min<double>(lim.max_forward_mps, last_ack_vx + lim.max_forward_accel_mps2 * safe)));
            } else {
                vx = std::min(target, last_ack_vx + lim.max_forward_accel_mps2 * 0.050f);   // assumes every tick is 50 ms
            }
            // The receiver time of this packet is read ahead from a copy of the generator, so a deliberate
            // violation can be sized against the dt the receiver will really see.
            const bool want_violation = static_cast<int>(r.Below(100)) < violate_percent;
            const float excess = r.Uniform(2e-4f, 1e-2f);
            Rng probe = r;
            const uint64_t arrival = at + 20 + probe.Below(60);
            const uint64_t t2 = phase + ((arrival - phase + kLoopUs - 1) / kLoopUs) * kLoopUs;
            const double dt_exact = static_cast<double>(t2 + 1 + probe.Below(30) - prev_stamp) * 1e-6;
            bool deliberate = false;
            if (want_violation && at - send < 90000) {   // inside the lease, so a refusal can only be a slew
                const float over = last_ack_vx + static_cast<float>(lim.max_forward_accel_mps2 * dt_exact) + excess;
                if (over <= lim.max_forward_mps) { vx = over; deliberate = true; ++st.deliberate; }
            }
            ++seq;
            const Packet p = Pkt(Command, seq, at, vx, 0, session);
            const bool zero = vx == 0.f;
            deliver(p, at, ack, stamp);
            ++st.packets;
            const double dt_recv = static_cast<double>(stamp - prev_stamp) * 1e-6;
            if (ack.status == Stored) {
                assert(!deliberate);
                ++st.stored;
                if (!zero) st.min_margin = std::min(st.min_margin, static_cast<double>(last_ack_vx) + lim.max_forward_accel_mps2 * dt_recv - vx);
                last_ack_vx = ack.requested_vx; prev_stamp = stamp; prev_deadline = at + 100000;
                if (last_ack_vx >= lim.max_forward_mps) ++st.reached_cap;
            } else {
                aborted = true;                                            // the sender stops; it never retries
                if (ack.status == Slew) {
                    ++st.slew;
                    if (deliberate) ++st.deliberate_rejected;
                    if (dt_recv < 0.0500) ++st.slew_dt_ok;                 // a Slew needs a receiver dt below the assumed 50 ms
                } else if (ack.status == Session && stamp >= prev_deadline) {
                    ++st.expired_trials;                                   // a late tick outlived the 100 ms deadline: not a slew
                } else {
                    ++st.other;
                }
            }
            send = at;
        }
    }
    return st;
}

void RandomizedSlewTiming() {
    // Regular 50 ms ticks, 2 ms ACK latency: the figures quoted for C6 (0.0138 m/s per tick, about 0.276 m/s^2).
    {
        Lease l(true);
        uint64_t now = 1000000;
        assert(Rx(l, Pkt(Hello, 1, now), now).status == Ready);
        uint64_t ack_recv = now + 2100, send = now;
        float vx = 0, first_step = 0;
        int ticks = 0;
        while (vx < kHighSpeedLimits.max_forward_mps) {
            send += kTick;
            const double safe = std::clamp(static_cast<double>(send - ack_recv) * 1e-6 - 0.002, 0.0, 0.050);
            const float next = static_cast<float>(std::min<double>(kHighSpeedLimits.max_forward_mps, vx + 0.30 * safe));
            const uint64_t stamp = send + 60 + kLoopUs - (send + 60) % kLoopUs;   // next receiver loop tick
            const Ack a = Rx(l, Pkt(Command, 2 + ticks, send, next), stamp);
            assert(a.status == Stored);
            if (!ticks) first_step = next - vx;
            vx = a.requested_vx;
            ack_recv = stamp + 2000;
            ++ticks;
        }
        const double accel = first_step / 0.050;
        assert(first_step > 0.0136f && first_step < 0.0139f && accel > 0.270 && accel < 0.2801);
        assert(ticks * 0.05 > 1.3 && ticks * 0.05 < 1.7);
        std::cout << "  C6 on regular 50 ms ticks: step " << first_step << " m/s, effective " << accel << " m/s^2, 0.40 m/s after "
                  << ticks * 0.05 << " s\n";
        const SimStats st = Simulate(Sender::kC6Margin, 11, 200, false, 2000, 2000, 0);
        assert(st.slew == 0 && st.other == 0 && st.expired_trials == 0 && st.stored == st.packets && st.reached_cap > 0);
        assert(st.min_margin > 0.0005);
    }
    // Jittered sender following C6: no slew rejection, whatever the tick timing.
    for (int wide : {0, 1}) {
        const SimStats st = Simulate(Sender::kC6Margin, 0xC6C6 + wide, 10000, true, wide ? 0 : 2000, wide ? 20000 : 2000, 0);
        assert(st.slew == 0 && st.other == 0);
        assert(st.expired_trials > 0 && st.reached_cap > 1000 && st.packets > 500000);
        assert(st.min_margin > (wide ? 0.0 : 0.0005));
        std::cout << "  C6 sender, ACK " << (wide ? "0-20 ms" : "2 ms") << ": " << st.trials << " trials, " << st.packets
                  << " packets, 0 slew rejections, lease expired after a late tick in " << st.expired_trials
                  << " trials, min margin " << st.min_margin << " m/s\n";
    }
    // Deliberate excess over the receiver's own dt is always refused as Slew.
    {
        const SimStats st = Simulate(Sender::kC6Margin, 0xBAD, 10000, true, 2000, 2000, 3);
        assert(st.deliberate > 500 && st.deliberate_rejected == st.deliberate);
        assert(st.slew == st.deliberate && st.other == 0);
    }
    // A sender that adds 0.30 * 50 ms every tick regardless of timing: rejected whenever the receiver dt is shorter.
    {
        const SimStats st = Simulate(Sender::kFullSlew, 0xF011, 10000, true, 2000, 2000, 0);
        assert(st.slew > 1000 && st.slew == st.slew_dt_ok && st.other == 0);
        std::cout << "  full-slew sender, jittered ticks: " << st.slew << "/" << st.trials
                  << " trials stopped by Slew (each with a receiver dt below 50 ms), " << st.expired_trials << " by an expired lease\n";
        const SimStats regular = Simulate(Sender::kFullSlew, 0xF012, 2000, false, 2000, 2000, 0);
        assert(regular.slew > 0 && regular.slew == regular.slew_dt_ok);
        std::cout << "  full-slew sender, exact 50 ms ticks: " << regular.slew << "/" << regular.trials
                  << " trials stopped by Slew (the 2 ms receiver loop alone makes some dt shorter than 50 ms)\n";
    }
}

void SameReceiveTickCannotIncreaseVelocity() {
    for (bool hs : {false, true}) {
        uint64_t seq, now = 1000000;
        Lease l = Armed(hs, now, seq);
        now += kTick;
        assert(Rx(l, Pkt(Command, 2, now, 0.005f), now).status == Stored);
        // Two packets with one receive time (dt = 0): no increase beyond the 1 us tolerance, equal or lower is fine.
        assert(Rx(l, Pkt(Command, 3, now, 0.0051f), now).status == Slew);
        assert(Rx(l, Pkt(Command, 3, now, 0.005f), now).status == Stored);
        assert(Rx(l, Pkt(Command, 4, now, 0.004f), now).status == Stored);
        // A stamp earlier than the last accepted one is dt = 0, never an unsigned wrap that would allow a jump.
        assert(Rx(l, Pkt(Command, 5, now - 10, 0.1f), now - 10).status == Slew);
    }
}

void RepeatedSmallPacketsCannotExceedAccelerationCap() {
    // The 1e-6 m/s tolerance per packet is the only slack. Worst sender: the full slew at each 2 ms receiver tick,
    // then 15 more packets at the same stamp, each +1e-6. The drain takes at most 16 packets per tick.
    for (bool hs : {false, true}) {
        const float cap = Profile(hs).max_forward_mps, accel = Profile(hs).max_forward_accel_mps2;
        uint64_t seq, now = 1000000;
        Lease l = Armed(hs, now, seq);
        for (int tick = 0; tick < 500; ++tick) {
            now += kLoopUs;
            for (int k = 0; k < 16; ++k) {
                const float step = k == 0 ? accel * 0.002f * 0.99f : 1e-6f;
                const float next = std::min(cap, std::nextafter(l.vx() + step, 0.f));
                Rx(l, Pkt(Command, ++seq, now, next), now);
            }
        }
        const double bound = accel * 1.0 + 500 * 15 * 1e-6;   // 1 s at the cap plus the tolerance, 0.0075 m/s^2
        assert(l.vx() <= std::min<double>(cap, bound) + 1e-6);
        assert(l.vx() > std::min<double>(cap, accel) * 0.99);
        std::cout << "  worst-case packet burst over 1 s: " << l.vx() << " m/s against " << accel << " m/s^2 (" << (hs ? "high" : "legacy") << ")\n";
    }
}

void RejectedPacketDoesNotAdvanceVelocityClock() {
    for (bool hs : {false, true}) {
        const float accel = Profile(hs).max_forward_accel_mps2;
        uint64_t seq, now = 1000000;
        Lease l = Armed(hs, now, seq);
        // Slew, Invalid, Expired and Sequence refusals at +10..13 ms leave the reference time at the Hello.
        assert(Rx(l, Pkt(Command, 2, now + 10000, 0.15f), now + 10000).status == Slew);
        assert(Rx(l, Pkt(Command, 2, now + 11000, -1.f), now + 11000).status == Invalid);
        assert(Rx(l, Pkt(Command, 2, now + 12000, 0.01f, 0, 7, 0), now + 12000).status == Expired);
        assert(Rx(l, Pkt(Command, 1, now + 13000, 0.01f), now + 13000).status == Sequence);
        assert(l.vx() == 0);
        // dt counts from the Hello (50 ms), not from the refused packets (37 ms).
        assert(Rx(l, Pkt(Command, 2, now + kTick, accel * 0.05f * 0.99f), now + kTick).status == Stored);
    }
}

void ReceiverRejectsExcessOverTheEnvelope() {
    for (bool hs : {false, true}) {
        const float accel = Profile(hs).max_forward_accel_mps2;
        for (uint64_t dt_us : {1000ull, 5000ull, 20000ull, 50000ull, 75000ull, 95000ull}) {
            const float allowed = accel * static_cast<float>(dt_us) * 1e-6f;
            uint64_t seq, now = 1000000;
            Lease over = Armed(hs, now, seq), edge = Armed(hs, now, seq);
            assert(Rx(over, Pkt(Command, 2, now + dt_us, allowed + 1e-4f), now + dt_us).status == Slew);
            assert(Rx(over, Pkt(Command, 2, now + dt_us, allowed + 0.05f), now + dt_us).status == Slew);
            assert(Rx(edge, Pkt(Command, 2, now + dt_us, allowed), now + dt_us).status == Stored);
        }
    }
}

void FirstCommandMustRespectSlew() {
    for (bool hs : {false, true}) {
        uint64_t seq, now = 1000000;
        Lease l = Armed(hs, now, seq);
        assert(Rx(l, Pkt(Command, 2, now, 0.001f), now).status == Slew);               // no time has passed since the Hello
        assert(Rx(l, Pkt(Command, 2, now, 0.f), now).status == Stored);                // zero is never a slew
        now += 1000;
        assert(Rx(l, Pkt(Command, 3, now, 0.0003f), now).status == (hs ? Stored : Slew));  // 1 ms: 0.3 vs 0.2 mm/s
    }
}

// ---- 3. Lease and ownership --------------------------------------------------------------------------------

void LeaseOwnership() {
    for (bool hs : {false, true}) {
        const float cap = Profile(hs).max_forward_mps, accel = Profile(hs).max_forward_accel_mps2;
        {   // session nonce, sequence, deadline window
            uint64_t seq, now = 1000000;
            Lease l = Armed(hs, now, seq);
            assert(Rx(l, Pkt(Hello, 2, now), now).status == Session);                    // armed: a second Hello needs the lease gone
            assert(Rx(l, Pkt(Hello, 2, now, 0, 0, 8), now).status == Session);
            assert(Rx(l, Pkt(Hello, 2, now, 0.01f), now).status == Invalid);
            now += kTick;
            assert(Rx(l, Pkt(Command, 2, now, 0.f, 0.f, 8), now).status == Session);     // other nonce
            assert(Rx(l, Pkt(Command, 1, now, 0.f), now).status == Sequence);           // replay
            assert(Rx(l, Pkt(Command, 2, now, 0.f, 0.f, 7, 150001), now).status == Expired);   // deadline beyond 150 ms
            assert(Rx(l, Pkt(Command, 2, now, 0.f, 0.f, 7, 0), now).status == Expired);        // deadline now
            assert(Rx(l, Pkt(Command, 2, now, 0.f, 0.f, 7, 150000), now).status == Stored);
        }
        {   // nonzero command refused when the adapter is zero-only
            uint64_t seq, now = 1000000;
            Lease l = Armed(hs, now, seq);
            now += kTick;
            assert(Rx(l, Pkt(Command, 2, now, accel * 0.045f), now, true, false, false, false).status == ZeroOnly);
            assert(Rx(l, Pkt(Command, 2, now, 0.f), now, true, false, false, false).status == Stored);
        }
        {   // expiry latches zero; the old nonce cannot resume, a new Hello is needed
            uint64_t seq, now = 1000000;
            Lease l = Armed(hs, now, seq);
            now = Ramp(l, now, seq, cap, accel);
            assert(l.vx() == cap);
            assert(l.Tick(now + 99999, true, false, false) && l.vx() == cap);
            assert(l.Tick(now + 100000, true, false, false) && l.vx() == 0 && l.wz() == 0);
            assert(Rx(l, Pkt(Command, 90, now + 100001, 0.f), now + 100001).status == Session);
            assert(Rx(l, Pkt(Hello, 91, now + 100002), now + 100002).status == Session);
            assert(Rx(l, Pkt(Hello, 92, now + 100003, 0, 0, 8), now + 100003).status == Ready);
        }
        // Manual takeover, emergency and an ineligible state each disarm the walking command at once.
        for (int gate = 0; gate < 3; ++gate) {
            uint64_t seq, now = 1000000;
            Lease l = Armed(hs, now, seq);
            now = Ramp(l, now, seq, cap, accel);
            const bool eligible = gate != 2, manual = gate == 0, emergency = gate == 1;
            assert(!l.Tick(now + 1, eligible, manual, emergency) && l.vx() == 0 && l.wz() == 0);
            now += kTick;
            assert(Rx(l, Pkt(Command, ++seq, now, 0.f), now, eligible, manual, emergency).status == Gate);
            assert(Rx(l, Pkt(Hello, ++seq, now, 0, 0, 8), now, eligible, manual, emergency).status == Gate);
            // Control back to the app: still no resume on the old nonce; the same session cannot be armed again.
            assert(Rx(l, Pkt(Command, ++seq, now, 0.f), now).status == Session && l.vx() == 0);
            assert(Rx(l, Pkt(Hello, ++seq, now), now).status == Session);
            assert(Rx(l, Pkt(Hello, ++seq, now, 0, 0, 8), now).status == Ready);
        }
        {   // a packet that arrives with manual set zeroes the command even if the packet itself is a Ping
            uint64_t seq, now = 1000000;
            Lease l = Armed(hs, now, seq);
            now = Ramp(l, now, seq, cap, accel);
            assert(Rx(l, Pkt(Ping, ++seq, now), now, true, true).status == Pong);
            assert(l.vx() == 0);
            now += kTick;
            assert(Rx(l, Pkt(Command, ++seq, now, 0.f), now).status == Session);
        }
        {   // Hello and ownership of a release: Hello right after a Release is a fresh clock
            uint64_t seq, now = 1000000;
            Lease l = Armed(hs, now, seq);
            assert(Rx(l, Pkt(Stop, 2, now), now).status == Stopped);
            assert(Rx(l, Pkt(Release, 3, now), now).status == Released);
            assert(Rx(l, Pkt(Hello, 1, now + 5, 0, 0, 9), now + 5).status == Ready);
            assert(Rx(l, Pkt(Command, 2, now + 5, 0.001f, 0, 9), now + 5).status == Slew);
        }
    }
}

// ---- 4. Immediate zero and release -------------------------------------------------------------------------

void ImmediateZeroAndRelease() {
    for (bool hs : {false, true}) {
        const float cap = Profile(hs).max_forward_mps, accel = Profile(hs).max_forward_accel_mps2;
        {   // zero from the cap needs no ramp and holds; a zero restarts the velocity clock
            uint64_t seq, now = 1000000;
            Lease l = Armed(hs, now, seq);
            now = Ramp(l, now, seq, cap, accel);
            assert(Rx(l, Pkt(Command, ++seq, now + 1, 0.f), now + 1).status == Stored && l.vx() == 0 && l.wz() == 0);
            assert(Rx(l, Pkt(Command, ++seq, now + 1, 0.f), now + 1).status == Stored && l.vx() == 0);
            assert(Rx(l, Pkt(Command, ++seq, now + 10001, 0.0035f), now + 10001).status == Slew);
            assert(Rx(l, Pkt(Command, seq, now + 10001, accel * 0.01f * 0.95f), now + 10001).status == Stored);
        }
        {   // HelloThenZeroResetsVelocityClock
            uint64_t seq, now = 1000000;
            Lease l = Armed(hs, now, seq);
            assert(Rx(l, Pkt(Command, 2, now + 90000, 0.f), now + 90000).status == Stored);
            assert(Rx(l, Pkt(Command, 3, now + 100000, accel * 0.01f * 1.05f), now + 100000).status == Slew);
            assert(Rx(l, Pkt(Command, 3, now + 100000, accel * 0.01f * 0.95f), now + 100000).status == Stored);
        }
        {   // Stop: zero at once, even under manual or emergency; a Stop that carries motion is refused and changes nothing
            uint64_t seq, now = 1000000;
            Lease l = Armed(hs, now, seq);
            now = Ramp(l, now, seq, cap, accel);
            assert(Rx(l, Pkt(Stop, ++seq, now + 1, 0.01f), now + 1).status == Invalid && l.vx() == cap);
            assert(Rx(l, Pkt(Stop, ++seq, now + 1, 0.f, 0.1f), now + 1).status == Invalid && l.vx() == cap);
            assert(Rx(l, Pkt(Stop, ++seq, now + 2), now + 2, false, true, true).status == Stopped && l.vx() == 0 && l.wz() == 0);
            assert(Rx(l, Pkt(Command, ++seq, now + 3, 0.f), now + 3).status == Session);   // zero-latched until Release and a new Hello
        }
        {   // Release only after disarm, same session, zero payload, increasing sequence
            uint64_t seq, now = 1000000;
            Lease l = Armed(hs, now, seq);
            now = Ramp(l, now, seq, cap, accel);
            const uint64_t last_command = seq;
            assert(Rx(l, Pkt(Release, ++seq, now + 1), now + 1).status == Session && l.vx() == cap);   // still armed
            assert(Rx(l, Pkt(Stop, ++seq, now + 2), now + 2).status == Stopped);
            assert(Rx(l, Pkt(Release, ++seq, now + 3, 0, 0, 8), now + 3).status == Session);            // other nonce
            assert(Rx(l, Pkt(Release, ++seq, now + 3, 0.01f), now + 3).status == Session);             // motion payload
            assert(Rx(l, Pkt(Release, last_command, now + 3), now + 3).status == Sequence);              // replayed sequence
            assert(l.Tick(now + 3, true, false, false));                                                // still the owner
            assert(Rx(l, Pkt(Release, ++seq, now + 4), now + 4).status == Released);
            assert(!l.Tick(now + 4, true, false, false) && l.vx() == 0);
            assert(Rx(l, Pkt(Release, seq, now + 5), now + 5).status == Sequence);
            assert(Rx(l, Pkt(Command, ++seq, now + 6, 0.f), now + 6).status == Session);
        }
        {   // expiry alone does not release; an explicit Release after it does, with the output at zero throughout
            uint64_t seq, now = 1000000;
            Lease l = Armed(hs, now, seq);
            now = Ramp(l, now, seq, cap, accel);
            assert(l.Tick(now + 100000, true, false, false) && l.vx() == 0);
            assert(Rx(l, Pkt(Release, ++seq, now + 100001), now + 100001).status == Released);
            assert(!l.Tick(now + 100002, true, false, false) && l.vx() == 0);
        }
    }
}

// A speed granted under one profile does not survive a switch to the other.
void ProfileSwitchDropsTheSession() {
    uint64_t seq, now = 1000000;
    Lease l = Armed(true, now, seq);
    now = Ramp(l, now, seq, kHighSpeedLimits.max_forward_mps, kHighSpeedLimits.max_forward_accel_mps2);
    l.SetHighSpeed(true);
    assert(l.vx() == kHighSpeedLimits.max_forward_mps);
    l.SetHighSpeed(false);
    assert(l.vx() == 0);
    assert(Rx(l, Pkt(Command, ++seq, now + kTick, 0.f), now + kTick).status == Session);
    assert(Rx(l, Pkt(Hello, 1, now + kTick, 0, 0, 8), now + kTick).status == Ready);
    assert(Rx(l, Pkt(Command, 2, now + 2 * kTick, 0.21f, 0, 8), now + 2 * kTick).status == Invalid);   // legacy cap again
}

} // namespace

int main() {
    CapsAndSlewPerProfile();
    LegacyMatchesPreviousLease();
    TuningSwitch();
    SocketWiring();
    RandomizedSlewTiming();
    SameReceiveTickCannotIncreaseVelocity();
    RepeatedSmallPacketsCannotExceedAccelerationCap();
    RejectedPacketDoesNotAdvanceVelocityClock();
    ReceiverRejectsExcessOverTheEnvelope();
    FirstCommandMustRespectSlew();
    LeaseOwnership();
    ImmediateZeroAndRelease();
    ProfileSwitchDropsTheSession();
    std::cout << "APPROACH_SPEED_OK\n";
}
