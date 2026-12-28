// Walk <-> teleop locomotion modes (R2+A / R2+X) with two distinct bundles.
//
// Drives the real Application through an ideal plant (as application_replay_test)
// in a temporary project whose policies/locomotion holds two bundles: walk_a
// (the armfree flat_plus_gait_h4_v1 artifact) and teleop_b (the U1
// r1_wb_legs_v1_blind artifact, 12 leg actions, leg default differs by 0.048 rad),
// as in the live config. Checks:
//   * START is refused in R2+A unless teleop_walk_mode_enabled; when enabled,
//     START follows teleop_lock_base the same way in R2+A and R2+X (false:
//     accepted while moving, base keeps velocity; true: needs zero sticks, then
//     locks base);
//   * a bundle carrying a legacy `teleop_h4: false` line still gets H4;
//   * losing the remote lets a running dance finish (motion guard still
//     applies) but never starts one: an announced dance is cancelled and a
//     RETURNING entry goes back to LOCOMOTION;
//   * a pending STAND LOCK is cancelled by L2+Up again, R2+A or R2+X (no swap);
//   * L2+Up during RETURNING cancels the dance into LOCOMOTION (no blend) and a
//     held L2+Up is not taken as a STAND LOCK request.
//   * a mode request while walking stops the base and only swaps after the gait
//     is STAND-stable for policy_swap_dwell_s;
//   * a bundle whose policy.yaml hash differs refuses startup;
//   * IDLE always returns to walk mode.
//   * with a gait-FSM teleop bundle (U5, r1_wb_legs_gait_h4_v1_blind) standing
//     still but tilted 9 deg — its FSM never reaches STAND (entry <= 5 deg) — R2+A
//     still swaps back to walk (hardware 2026-10-29: swap timed out every time).
//   * R2+X supports physical/voice gestures, including a second request after
//     handover, and retracts a gesture before granting H4 ownership.
#include <chrono>
#include <cmath>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <string>
#include <thread>

#include "app/Application.hpp"

namespace fs = std::filesystem;
using LowState = unitree_hg::msg::dds_::LowState_;
using LowCmd = unitree_hg::msg::dds_::LowCmd_;

namespace {

void Require(bool ok, int line) {
    if (!ok) { std::cerr << "application_loco_mode_test failed at line " << line << '\n'; std::abort(); }
}
#define CHECK(x) Require((x), __LINE__)

enum Btn : uint16_t {
    kR1 = 0x0001, kStart = 0x0004, kR2 = 0x0010, kL2 = 0x0020,
    kA = 0x0100, kB = 0x0200, kX = 0x0400, kUp = 0x1000,
};

const char* kU14cSha = "7a8816b80b2ceaadbd78a357a25f3fdb5db2e8256789e5e7d932e65a7efaedb5";
const char* kWalkSha = "7daeea2a351abda42e2e361836637b85bb8122c7d1c5d09339b909ecad815ccb";
const char* kU4Sha = "23021a5fd4e636e6d5f0b17f900cd74c6bbbbe5fdd2523b6df4ccffbe1382cb9";
const char* kU10Sha = "9ee0448002d9c4d0fc722c1a38f004078fd8b84ec000631b6d4deedbacfb9d19";

void WriteBundle(const fs::path& loco, const std::string& name, const std::string& source,
                 const std::string& contract, const std::string& sha,
                 const std::string& extra = "") {
    fs::create_directories(loco / name);
    fs::create_symlink(fs::path(HB_PROJECT_PATH) / "policies/locomotion" / source / "policy.onnx",
                       loco / name / "policy.onnx");
    // Contract gait doi bundle khai nguon term phase; fixture lay tu bundle
    // nguon that de khong phai ghim chuoi o day.
    std::string phase_source;
    if (contract == "flat_plus_gait_h4_v1") {
        std::ifstream src(fs::path(HB_PROJECT_PATH) / "policies/locomotion" / source /
                          "policy.yaml");
        for (std::string line; std::getline(src, line);) {
            const std::string key = "gait_phase_source:";
            if (line.rfind(key, 0) != 0) continue;
            std::string value = line.substr(key.size());
            value.erase(0, value.find_first_not_of(" \t"));
            value.erase(value.find_last_not_of(" \t\r\n") + 1);
            phase_source = "gait_phase_source: " + value + "\n";
            break;
        }
    }
    std::ofstream(loco / name / "policy.yaml")
        << "contract: " << contract << "\nsha256: " << sha << "\n"
        << phase_source << extra;
}

// Temporary project: frozen replay config + two bundles selected as walk/teleop.
fs::path MakeProject(const std::string& teleop_sha, const std::string& teleop_source = "u4_seed42",
                     const std::string& teleop_contract = "r1_wb_legs_gait_h4_v1_blind",
                     const std::string& teleop_extra = "",
                     const std::string& walk_source = "flat_plus_gait_0917_armfree",
                     const std::string& walk_sha = kWalkSha, float walk_period = .6f) {
    char tmpl[] = "/tmp/hb-loco-mode-test.XXXXXX";
    const char* dir = mkdtemp(tmpl);
    if (!dir) std::abort();
    const fs::path root(dir);
    const fs::path src(HB_PROJECT_PATH);
    fs::copy(src / "tests/fixtures/replay/config", root / "config");
    fs::create_symlink(src / "motions", root / "motions");
    fs::create_directories(root / "policies/locomotion");
    for (const char* sub : {"dance", "gestures", "flat"})
        fs::create_symlink(src / "policies" / sub, root / "policies" / sub);
    WriteBundle(root / "policies/locomotion", "walk_a", walk_source,
                "flat_plus_gait_h4_v1", walk_sha);
    WriteBundle(root / "policies/locomotion", "teleop_b", teleop_source,
                teleop_contract, teleop_sha, teleop_extra);
    std::ofstream(root / "config/locomotion.yaml", std::ios::app)
        << "\nwalk_policy: walk_a\nteleop_policy: teleop_b\n"
           "policy_swap_dwell_s: 0.5\npolicy_swap_timeout_s: 6.0\n"
        << "walk_gait_period_s: " << walk_period << "\nteleop_gait_period_s: 0.6\n";
    return root;
}

std::vector<LowCmd> g_packets;

}  // namespace

struct LowCmdSenderTestAccess {
    static void Configure(LowCmdSender& sender, const Tuning& tuning) {
        sender.tuning_ = &tuning;
        sender.test_packet_sink_ = [](const LowCmd& p) { g_packets.push_back(p); };
    }
};

struct ApplicationTestAccess {
    Application& a;
    std::chrono::steady_clock::time_point t0 = std::chrono::steady_clock::now();
    std::array<float, spec::kNumMotorsIdl> measured_q{};
    uint16_t buttons = 0;
    float ly = 0;
    bool remote_off = false;   // all-zero wireless_remote, as when the remote is lost
    float joint_dq = 0;        // measured speed of every joint
    float pitch_rad = 0;  // IMU pitch of the ideal plant (still, upright by default)
    std::array<float, spec::kNumMotorsIdl> sent_kp{}, sent_kd{};  // last LowCmd gains
    long tick = 0;

    void Configure() {
        Tuning& t = a.tuning_;
        t.state_timeout_ms = 1e9f;
        t.remote_state_timeout_ms = 1e9f;
        t.remote_recover_ms = 0;
        t.cmd_accel_vx = t.cmd_accel_vy = t.cmd_accel_yaw = 1e9f;
        t.cmd_decel_vx = t.cmd_decel_vy = t.cmd_decel_yaw = 1e9f;
        t.teleop_enabled = true;      // receiver not started: no socket, weight stays 0
        t.teleop_lock_base = false;   // production default
        t.safe_stop_enabled = false;
        t.battery_monitor_enabled = false;
        t.mimic_telemetry_enabled = false;
        t.voice_enabled = false;
        t.gesture_voice_marker.clear();
        t.startup_voice_delay_s = 0.0f;
        a.InitControllers();
        a.estimator_.Configure(t, spec::kLoopDt);
        a.fall_detector_.Configure(t, spec::kLoopDt);
        a.input_.Configure(t);
        LowCmdSenderTestAccess::Configure(a.sender_, t);
        a.armed_ = true;
        a.state_ = AppState::kWaitingForState;
    }

    LowState Packet() const {
        LowState low;
        std::array<uint8_t, 40> remote{};
        remote[0] = 0x55; remote[1] = 0x51;
        remote[2] = buttons & 0xff; remote[3] = buttons >> 8;
        std::memcpy(&remote[20], &ly, 4);
        if (remote_off) remote.fill(0);
        low.wireless_remote(remote);
        low.imu_state().quaternion({std::cos(0.5f * pitch_rad), 0, std::sin(0.5f * pitch_rad), 0});
        low.imu_state().gyroscope({0, 0, 0});
        low.imu_state().accelerometer({0, 0, -9.81f});
        for (int m = 0; m < spec::kNumMotorsIdl; ++m) {
            low.motor_state()[m].q(measured_q[m]);
            low.motor_state()[m].dq(joint_dq);
        }
        low.mode_machine(5);
        low.tick(static_cast<uint32_t>(tick));
        return low;
    }

    void Step() {
        {
            std::lock_guard<std::mutex> lock(a.state_mutex_);
            a.shared_low_state_ = Packet();
            a.got_state_ = true;
            ++a.state_sequence_;
            a.last_state_time_ = t0 + std::chrono::microseconds(2000 * tick);
        }
        CHECK(a.Tick());
        ++a.tick_;
        if (!g_packets.empty()) {
            const auto& cmd = g_packets.back().motor_cmd();
            for (int m = 0; m < spec::kNumMotorsIdl; ++m) {
                if (cmd[m].kp() > 0.0f) measured_q[m] = cmd[m].q();
                sent_kp[m] = cmd[m].kp();
                sent_kd[m] = cmd[m].kd();
            }
        }
        g_packets.clear();
        ++tick;
    }
    void Wait(int n) { for (int i = 0; i < n; ++i) Step(); }
    void WaitFor(AppState s, int max_ticks) {
        for (int i = 0; i < max_ticks && a.state_ != s; ++i) Step();
        CHECK(a.state_ == s);
    }
    void Press(uint16_t b) { buttons = b; Wait(5); buttons = 0; Wait(5); }
    void DoubleClick(uint16_t b) { Press(b); Press(b); }

    float ArmOffset() const {
        float gap = 0.0f;
        for (int j = 14; j < 24; ++j)
            gap = std::max(gap, std::fabs(
                measured_q[spec::MotorIdl(j)] - a.locomotion_->default_q()[j]));
        return gap;
    }

    void WaitForGestureIdle() {
        for (int i = 0; i < 15000 && !a.arm_gesture_.Idle(); ++i) Step();
        CHECK(a.arm_gesture_.Idle());
        CHECK(a.state_ == AppState::kLocomotion);
        CHECK(ArmOffset() < a.tuning_.gesture_handover_measured_position_tol_rad);
        Wait(5);  // allow the voice owner to clear a completed command
    }

    std::string VoiceRequest(const std::string& id, const std::string& gesture) {
        const int fd = ::socket(AF_UNIX, SOCK_STREAM, 0);
        CHECK(fd >= 0);
        timeval timeout{2, 0};
        CHECK(::setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &timeout, sizeof(timeout)) == 0);
        sockaddr_un address{};
        address.sun_family = AF_UNIX;
        const std::string path = a.proj_dir_ + "/gesture.sock";
        std::strncpy(address.sun_path, path.c_str(), sizeof(address.sun_path) - 1);
        CHECK(::connect(fd, reinterpret_cast<sockaddr*>(&address), sizeof(address)) == 0);
        const std::string request = "{\"request_id\":\"" + id +
            "\",\"command\":\"play\",\"gesture_id\":\"" + gesture + "\"}\n";
        CHECK(::write(fd, request.data(), request.size()) == static_cast<ssize_t>(request.size()));
        Wait(5);
        char reply[2048]{};
        const ssize_t size = ::read(fd, reply, sizeof(reply));
        CHECK(size > 0);
        ::close(fd);
        return std::string(reply, static_cast<size_t>(size));
    }

    void CheckR2XGestures() {
        CHECK(a.PolicyCaps().gesture && !a.PolicyCaps().legacy_arm);
        CHECK(!a.PolicyCaps().history_gesture);
        CHECK(a.voice_gesture_owner_.Init(a.proj_dir_ + "/gesture.sock"));
        Wait(600);

        // Real gamepad double-click and emitted LowCmd arm targets.
        DoubleClick(kUp); Wait(200);
        CHECK(a.arm_gesture_.ActiveName() == a.gesture_slot_[1]);
        CHECK(ArmOffset() > 0.02f);
        DoubleClick(kUp);
        WaitForGestureIdle();

        // Voice play goes through the real IPC owner, completes and accepts a
        // second gesture. Movement still rejects the voice request.
        for (const std::string& gesture : {std::string("wave"), std::string("heart")}) {
            const std::string reply = VoiceRequest(gesture, gesture);
            CHECK(reply.find("\"status\":\"accepted\"") != std::string::npos);
            Wait(200);
            CHECK(a.voice_command_gesture_active_);
            CHECK(ArmOffset() > 0.02f);
            WaitForGestureIdle();
            CHECK(!a.voice_command_gesture_active_);
        }
        ly = 0.8f; Wait(100);
        CHECK(VoiceRequest("moving", "wave").find("movement_requested") != std::string::npos);
        ly = 0.0f; Wait(600);

        // The small motions of a conversation follow the word of the voice.
        a.tuning_.gesture_voice_marker = a.proj_dir_ + "/voice_manner";
        a.tuning_.gesture_voice_stale_s = 3600.0f;
        const auto manner = [&](const std::string& word) { std::ofstream(a.tuning_.gesture_voice_marker) << word << "\n"; };
        const auto active = [&](const std::string& state) {
            return a.arm_gesture_.MannerActive() && a.arm_gesture_.ActiveName().rfind(state + "_", 0) == 0;
        };
        CHECK(a.voice_gesture_auto_enabled_);
        const auto head = [&](int idl) { return measured_q[idl]; };
        // Listening, thinking, and talking with something near: the arms stay with the policy and the head looks at the person.
        for (const std::string word : {"listen", "think", "talk head"}) {
            manner(word + "\n0.300 -0.100");
            for (int i = 0; i < 3000; ++i) { Step(); CHECK(a.arm_gesture_.Idle()); }
            CHECK(std::fabs(head(spec::kHeadYawIdl) - 0.3f) < 0.01f && std::fabs(head(spec::kHeadPitchIdl) + 0.1f) < 0.01f);
        }
        manner("listen");   // nobody is seen: straight ahead
        for (int i = 0; i < 3000; ++i) { Step(); CHECK(a.arm_gesture_.Idle()); }
        CHECK(head(spec::kHeadYawIdl) == 0.0f && head(spec::kHeadPitchIdl) == 0.0f);
        manner("\n9 -9");   // after the last sound; never beyond the limits of the head
        Wait(3000);
        CHECK(std::fabs(head(spec::kHeadYawIdl) - spec::kHeadYawMax) < 0.01f && std::fabs(head(spec::kHeadPitchIdl) - spec::kHeadPitchMin) < 0.01f);
        // One nod on top of the look, then the look alone.
        manner("agree\n0.300 0.000");
        float low = 0.0f, high = 0.0f, side = 0.0f;
        for (int i = 0; i < 9000; ++i) {
            Step();
            if (i > 1000) { side = std::max(side, std::fabs(head(spec::kHeadYawIdl) - 0.3f)); }
            low = std::min(low, head(spec::kHeadPitchIdl)); high = std::max(high, head(spec::kHeadPitchIdl));
        }
        CHECK(high > 0.1f && side < 0.12f);
        CHECK(a.arm_gesture_.Idle() && std::fabs(head(spec::kHeadPitchIdl)) < 0.01f && std::fabs(head(spec::kHeadYawIdl) - 0.3f) < 0.01f);
        // Talking: the arms move and the head stays on the person.
        manner("talk\n0.300 -0.100");
        for (int i = 0; i < 20000 && !(active("talk") && ArmOffset() > 0.05f); ++i) {
            Step();
            CHECK(std::fabs(head(spec::kHeadYawIdl) - 0.3f) < 0.01f);
        }
        CHECK(active("talk") && ArmOffset() > 0.05f);
        ly = 0.8f; Wait(1500);   // it walks: the head is straight
        CHECK(std::fabs(head(spec::kHeadYawIdl)) < 0.01f);
        ly = 0.0f; manner(""); Wait(600);
        WaitForGestureIdle();
        manner("talk");
        for (int i = 0; i < 20000 && !(active("talk") && ArmOffset() > 0.05f); ++i) Step();
        CHECK(active("talk") && ArmOffset() > 0.05f);
        // An order is taken in the middle of it, and starts when the arms are back.
        CHECK(VoiceRequest("while_talking", "wave").find("\"status\":\"accepted\"") != std::string::npos);
        int waited = 0;
        while (a.arm_gesture_.MannerActive() && waited < 4000) { Step(); ++waited; }
        CHECK(waited < 1000 && a.arm_gesture_.ActiveName() == a.gesture_slot_[1]);
        CHECK(a.voice_command_gesture_active_);
        fs::remove(a.tuning_.gesture_voice_marker);
        WaitForGestureIdle();
        // Movement ends a motion, and none starts while it lasts.
        manner("talk");
        for (int i = 0; i < 20000 && !(active("talk") && ArmOffset() > 0.05f); ++i) Step();
        ly = 0.8f; Wait(1500);
        CHECK(a.arm_gesture_.Idle());
        ly = 0.0f; Wait(600);
        DoubleClick(kA);
        CHECK(!a.voice_gesture_auto_enabled_);
        WaitForGestureIdle(); Wait(2000);
        CHECK(a.arm_gesture_.Idle());

        // H4 must wait for bounded return/handover instead of cancelling the
        // active gesture. Packets stay loopback and LowCmd stays in the sink.
        DoubleClick(kUp); Wait(200);
        CHECK(ArmOffset() > 0.02f);
        Press(kStart);
        CHECK(a.teleop_runtime_on_);
        const int tx = ::socket(AF_INET, SOCK_DGRAM, 0);
        CHECK(tx >= 0);
        sockaddr_in dst{};
        dst.sin_family = AF_INET;
        dst.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
        CHECK(::bind(tx, reinterpret_cast<sockaddr*>(&dst), sizeof(dst)) == 0);
        socklen_t size = sizeof(dst);
        CHECK(::getsockname(tx, reinterpret_cast<sockaddr*>(&dst), &size) == 0);
        const int port = ntohs(dst.sin_port);
        ::close(tx);
        std::array<float, 10> def_arm{};
        for (int j = 0; j < 10; ++j) def_arm[j] = a.locomotion_->default_q()[14 + j];
        a.teleop_.Init(def_arm, true, port, 1e9f, 0.4f, 0.5f, 8.0f, 1.0f, 0.6f);
        const int out = ::socket(AF_INET, SOCK_DGRAM, 0);
        CHECK(out >= 0);
        TeleopReceiver::Packet packet{};
        packet.magic = TeleopReceiver::kMagic;
        packet.pad = 1;
        packet.arm_valid = 1;
        std::copy(def_arm.begin(), def_arm.end(), packet.arm_q);
        for (int seq = 1; seq <= 2; ++seq) {
            packet.seq = seq;
            packet.enable = seq == 2;
            CHECK(::sendto(out, &packet, sizeof(packet), 0,
                  reinterpret_cast<sockaddr*>(&dst), sizeof(dst)) == sizeof(packet));
            std::this_thread::sleep_for(std::chrono::milliseconds(20));
        }
        CHECK(a.teleop_.H4Authorized());
        Step();
        CHECK(!a.arm_gesture_.Idle());
        CHECK(!a.teleop_.Active());
        CHECK(ArmOffset() > 0.02f);
        WaitForGestureIdle();
        CHECK(a.teleop_.Active());
        CHECK(VoiceRequest("h4_busy", "wave").find("teleop_owns_upper_body") != std::string::npos);
        DoubleClick(kUp);
        CHECK(a.arm_gesture_.Idle());
        Press(kStart);
        a.teleop_.Stop();
        ::close(out);
        Wait(1000);
        a.voice_gesture_owner_.Close();
    }

    // Same START/base rules whichever policy key is active.
    void CheckStartRules() {
        a.tuning_.teleop_lock_base = false;
        ly = 0.8f; Wait(100);
        Press(kStart);
        CHECK(a.teleop_runtime_on_);
        CHECK(std::fabs(a.cmd_vx_) > 1e-4f);
        ly = 0.0f; Wait(1000);
        Press(kStart);
        CHECK(!a.teleop_runtime_on_);

        a.tuning_.teleop_lock_base = true;
        ly = 0.8f; Wait(100);
        Press(kStart);
        CHECK(!a.teleop_runtime_on_);
        ly = 0.0f; Wait(1000);
        Press(kStart);
        CHECK(a.teleop_runtime_on_);
        ly = 0.8f; Wait(100);
        CHECK(a.cmd_vx_ == 0.0f);
        ly = 0.0f; Wait(100);
        Press(kStart);
        CHECK(!a.teleop_runtime_on_);
        a.tuning_.teleop_lock_base = false;
        Wait(1000);
    }

    void RemoteOff(bool off) { remote_off = off; buttons = 0; ly = 0.0f; }

    // No remote means no L2+B: a running dance finishes, a new one never starts.
    void CheckControlLostDance() {
        a.tuning_.safe_stop_enabled = true;
        // GamepadR3 declares LOST on the wall clock (remote_timeout_ms), so the
        // remote-off phase runs at the real 500 Hz pace, as on the robot.
        const int lost_ticks = static_cast<int>(
            (a.tuning_.remote_timeout_ms + a.tuning_.safe_stop_debounce_ms) /
            (1000.0f * spec::kLoopDt)) + 500;
        const auto paced_until = [&](auto done) {
            auto next = std::chrono::steady_clock::now();
            for (int i = 0; i < lost_ticks && !done(); ++i) {
                Step();
                next += std::chrono::microseconds(static_cast<int>(spec::kLoopDt * 1e6f));
                std::this_thread::sleep_until(next);
            }
        };

        // Running dance keeps running to its natural end, then LOCOMOTION.
        Press(kR1 | kUp);
        WaitFor(AppState::kMimic, 6000);
        Wait(500);
        CHECK(a.state_ == AppState::kMimic && !a.dance_stopping_);
        RemoteOff(true);
        paced_until([&] { return a.input_lost_; });
        CHECK(a.input_lost_);
        CHECK(a.state_ == AppState::kMimic && !a.dance_stopping_);
        for (int i = 0; i < 60000 && a.state_ == AppState::kMimic; ++i) {
            const bool was_stopping = a.dance_stopping_;
            Step();
            // Soft-stop may only start from the clip's natural end.
            if (!was_stopping && a.dance_stopping_)
                CHECK(a.mimics_.at(1)->RemainingFrames() <= 1.0f);
        }
        CHECK(a.state_ == AppState::kLocomotion);
        Wait(500);
        CHECK(a.state_ == AppState::kLocomotion && a.cmd_vx_ == 0.0f);
        RemoteOff(false);
        Wait(1000);

        // RETURNING held (unreachable tolerance) -> back to LOCOMOTION.
        const float tol = a.tuning_.return_pos_tol, timeout = a.tuning_.return_timeout_s;
        a.tuning_.return_pos_tol = -1.0f;   // ideal plant reaches default exactly
        a.tuning_.return_timeout_s = 60.0f;
        Press(kR1 | kUp);
        WaitFor(AppState::kReturningToDefault, 3000);
        RemoteOff(true);
        paced_until([&] { return a.state_ != AppState::kReturningToDefault; });
        CHECK(a.state_ == AppState::kLocomotion && a.active_ == a.locomotion_);
        CHECK(a.blend_alpha_ >= 1.0f);
        Wait(1000);
        CHECK(a.state_ == AppState::kLocomotion);
        RemoteOff(false);
        Wait(1000);
        a.tuning_.return_pos_tol = tol;
        a.tuning_.return_timeout_s = timeout;

        // Announcing dance (long announce) -> cancelled, never reaches RETURNING.
        a.tuning_.mimic_announce_delay_s = 10.0f;
        Press(kR1 | kUp);
        CHECK(a.announcing_);
        RemoteOff(true);
        paced_until([&] { return !a.announcing_; });
        CHECK(!a.announcing_);
        Wait(5000);
        CHECK(a.state_ == AppState::kLocomotion);
        RemoteOff(false);
        Wait(1000);
        a.tuning_.mimic_announce_delay_s = 2.0f;
        a.tuning_.safe_stop_enabled = false;
    }

    // Pending STAND LOCK can be taken back; L2+Up in RETURNING returns to walking.
    void CheckStandLockCancelAndReturning() {
        CHECK(a.state_ == AppState::kLocomotion && a.loco_mode_ == LocoMode::kWalk);
        // Without a cancel the request still completes (baseline).
        Press(kL2 | kUp);
        CHECK(a.pending_action_ == PendingAction::kToStandLock);
        WaitFor(AppState::kStandLock, 4000);
        Press(kR2 | kA);
        CHECK(a.state_ == AppState::kLocomotion);
        Wait(600);

        for (uint16_t cancel : {uint16_t(kL2 | kUp), uint16_t(kR2 | kA), uint16_t(kR2 | kX)}) {
            Press(kL2 | kUp);
            CHECK(a.pending_action_ == PendingAction::kToStandLock);
            Press(cancel);
            CHECK(a.pending_action_ == PendingAction::kNone);
            CHECK(!a.loco_swap_pending_ && a.loco_mode_ == LocoMode::kWalk);
            Wait(1500);
            CHECK(a.state_ == AppState::kLocomotion);
            CHECK(a.pending_action_ == PendingAction::kNone);
            ly = 0.8f; Wait(100);
            CHECK(std::fabs(a.cmd_vx_) > 1e-4f);      // sticks work again
            ly = 0.0f; Wait(600);
        }

        // L2+Up while RETURNING -> LOCOMOTION, held button ignored.
        const float tol = a.tuning_.return_pos_tol;
        a.tuning_.return_pos_tol = -1.0f;   // ideal plant reaches default exactly
        Press(kR1 | kUp);
        WaitFor(AppState::kReturningToDefault, 3000);
        Wait(50);
        buttons = kL2 | kUp; Wait(5);
        CHECK(a.state_ == AppState::kLocomotion && a.active_ == a.locomotion_);
        CHECK(a.blend_alpha_ >= 1.0f);
        Wait(300); buttons = 0; Wait(5);
        CHECK(a.pending_action_ == PendingAction::kNone);
        Wait(1500);
        CHECK(a.state_ == AppState::kLocomotion);
        a.tuning_.return_pos_tol = tol;
        Wait(600);
    }

    void ScriptPeriodSwap() {
        CHECK(std::abs(a.gait_.period_s() - 1.0f) < 1e-6f);
        WaitFor(AppState::kIdle, 10); Wait(50);
        Press(kL2 | kUp);
        WaitFor(AppState::kStandLock, 5000); Wait(200);
        Press(kR2 | kA); Wait(700);
        CHECK(std::abs(a.gait_.period_s() - 1.0f) < 1e-6f);
        Press(kR2 | kX);
        for (int i = 0; i < 4000 && a.loco_swap_pending_; ++i) Step();
        CHECK(a.loco_mode_ == LocoMode::kTeleop);
        CHECK(std::abs(a.gait_.period_s() - .6f) < 1e-6f);
        a.gait_.Reset(); a.gait_.Update(.15f);
        CHECK(std::abs(a.gait_.PhaseObs(1.f)[0] - 1.f) < 1e-5f);
        Wait(700); Press(kR2 | kA);
        for (int i = 0; i < 4000 && a.loco_swap_pending_; ++i) Step();
        CHECK(a.loco_mode_ == LocoMode::kWalk);
        CHECK(std::abs(a.gait_.period_s() - 1.0f) < 1e-6f);
        a.gait_.Reset(); a.gait_.Update(.25f);
        CHECK(std::abs(a.gait_.PhaseObs(1.f)[0] - 1.f) < 1e-5f);
    }

    void Script() {
        CHECK(a.walk_ctrl_ && a.teleop_ctrl_ && a.walk_ctrl_ != a.teleop_ctrl_);
        CHECK(a.teleop_ctrl_->ActionSize() == 12 && a.walk_ctrl_->ActionSize() == 24);
        CHECK(a.h4_teleop_approved_);

        WaitFor(AppState::kIdle, 10); Wait(50);
        Press(kL2 | kUp);
        WaitFor(AppState::kStandLock, 5000); Wait(200);

        // R2+A: walk mode, walk controller; H4 START also works after the
        // operator velocity command has settled to zero.
        Press(kR2 | kA);
        CHECK(a.state_ == AppState::kLocomotion);
        CHECK(a.loco_mode_ == LocoMode::kWalk && a.locomotion_ == a.walk_ctrl_.get());
        CHECK(a.active_ == a.walk_ctrl_.get());
        CHECK(a.PolicyCaps().h4);
        Wait(600);
        // Default: teleop only in R2+X. START in R2+A is refused so voice
        // find/point/approach (R2+A only) never meets teleop.
        CHECK(!a.tuning_.teleop_walk_mode_enabled);
        Press(kStart);
        CHECK(!a.teleop_runtime_on_);
        Wait(100);
        a.tuning_.teleop_walk_mode_enabled = true;   // opt-in: previous behaviour
        CheckStartRules();
        a.tuning_.teleop_walk_mode_enabled = false;

        // Request teleop while walking: base stops, swap waits for a stable STAND.
        ly = 0.8f; Wait(800);
        buttons = kR2 | kX; Wait(5);
        CHECK(a.loco_swap_pending_ && a.loco_mode_ == LocoMode::kWalk);
        Wait(5); buttons = 0;
        CHECK(a.cmd_vx_ == 0.0f);                       // holding while pending
        const long requested = tick;
        for (int i = 0; i < 4000 && a.loco_swap_pending_; ++i) {
            Step();
            if (a.loco_swap_pending_) CHECK(a.locomotion_ == a.walk_ctrl_.get());
        }
        ly = 0.0f;
        CHECK(!a.loco_swap_pending_);
        CHECK(a.loco_mode_ == LocoMode::kTeleop);
        CHECK(a.locomotion_ == a.teleop_ctrl_.get() && a.active_ == a.teleop_ctrl_.get());
        // Never sooner than the configured dwell after the request.
        CHECK((tick - requested) * spec::kLoopDt >= a.tuning_.policy_swap_dwell_s);
        CHECK(a.state_ == AppState::kLocomotion);
        CHECK(a.PolicyCaps().h4);

        CheckR2XGestures();

        // R2+X: identical START/base rules with the other policy.
        Wait(100);
        CheckStartRules();

        // Teleop -> walk (armed teleop is released first).
        Press(kStart);
        CHECK(a.teleop_runtime_on_);
        Press(kR2 | kA);
        CHECK(!a.teleop_runtime_on_);
        for (int i = 0; i < 4000 && a.loco_swap_pending_; ++i) Step();
        CHECK(a.loco_mode_ == LocoMode::kWalk && a.locomotion_ == a.walk_ctrl_.get());
        CHECK(a.state_ == AppState::kLocomotion);

        Wait(500);
        CheckStandLockCancelAndReturning();
        CheckControlLostDance();

        // IDLE resets to walk mode even if teleop was selected.
        Wait(200);
        Press(kR2 | kX);
        for (int i = 0; i < 4000 && a.loco_swap_pending_; ++i) Step();
        CHECK(a.loco_mode_ == LocoMode::kTeleop);
        Press(kL2 | kB);
        CHECK(a.state_ == AppState::kIdle);
        CHECK(a.loco_mode_ == LocoMode::kWalk && a.locomotion_ == a.walk_ctrl_.get());
    }

    // R2+X on a gait-FSM leg policy standing still but tilted beyond its STAND entry
    // limit: the operator must still be able to return to the walk policy.
    void ScriptTiltedSwapBack() {
        const auto* gait = dynamic_cast<const WholeBodyLegsGaitController*>(a.teleop_ctrl_.get());
        CHECK(gait != nullptr);
        WaitFor(AppState::kIdle, 10); Wait(50);
        Press(kL2 | kUp);
        WaitFor(AppState::kStandLock, 5000); Wait(200);
        Press(kR2 | kA);
        CHECK(a.loco_mode_ == LocoMode::kWalk);
        Wait(600);
        Press(kR2 | kX);
        for (int i = 0; i < 4000 && a.loco_swap_pending_; ++i) Step();
        CHECK(a.loco_mode_ == LocoMode::kTeleop && a.locomotion_ == a.teleop_ctrl_.get());

        pitch_rad = 9.0f * 3.14159265f / 180.0f;
        Wait(1500);
        CHECK(a.state_ == AppState::kLocomotion);
        CHECK(gait->gait().mode() != GaitMode::Stand && gait->gait().stable());

        const long requested = tick;  // the request is taken on the first tick of Press
        Press(kR2 | kA);
        for (int i = 0; i < 4000 && a.loco_swap_pending_; ++i) Step();
        CHECK(a.loco_mode_ == LocoMode::kWalk && a.locomotion_ == a.walk_ctrl_.get());
        CHECK((tick - requested) * spec::kLoopDt >= a.tuning_.policy_swap_dwell_s);
        CHECK(a.state_ == AppState::kLocomotion);
        pitch_rad = 0.0f;
    }

    // R2+X on the arm-residual policy (U10): the arm target sent to the motors is the
    // policy's (filtered reference + g x 0.2 x clip(a)), never the gesture overlay;
    // a gesture only moves the reference, and g follows the upper-body owner.
    void ScriptArmResidual() {
        const auto* ctrl = dynamic_cast<const WholeBodyLegsGaitController*>(a.teleop_ctrl_.get());
        CHECK(ctrl && ctrl->arm_residual() && ctrl->ArmsFromReference());
        CHECK(a.PolicyCaps().gesture);
        WaitFor(AppState::kIdle, 10); Wait(50);
        Press(kL2 | kUp);
        WaitFor(AppState::kStandLock, 5000); Wait(200);
        Press(kR2 | kA);
        Wait(600);
        Press(kR2 | kX);
        for (int i = 0; i < 4000 && a.loco_swap_pending_; ++i) Step();
        CHECK(a.loco_mode_ == LocoMode::kTeleop && a.active_ == a.teleop_ctrl_.get());
        Wait(600);
        const float res = ctrl->arm_residual_rad();
        // Sent arm = policy arm target, within g x residual of the filtered reference.
        auto check_arms = [&](float g) {
            CHECK(ctrl->arm_authority() == g && ctrl->last_obs().back() == g);
            for (int k = 0; k < spec::kNumArmJoints; ++k) {
                const int j = 14 + k;
                CHECK(measured_q[spec::MotorIdl(j)] == a.ai_target_q_[j]);
                CHECK(std::fabs(a.ai_target_q_[j] - ctrl->arm_reference().q()[k]) <= g * res + 1e-5f);
            }
        };
        check_arms(a.tuning_.armres_authority_idle);
        float idle_gap = 0.0f;
        for (int k = 0; k < spec::kNumArmJoints; ++k)
            idle_gap = std::max(idle_gap, std::fabs(ctrl->arm_reference().q()[k] -
                                                    ctrl->default_q()[14 + k]));
        CHECK(idle_gap < 1e-6f);  // nobody holds the arms: reference stays at default

        CHECK(a.voice_gesture_owner_.Init(a.proj_dir_ + "/gesture.sock"));
        DoubleClick(kUp); Wait(200);
        CHECK(a.arm_gesture_.ActiveName() == a.gesture_slot_[1]);
        check_arms(a.tuning_.armres_authority_overlay);
        float ref_gap = 0.0f;
        for (int k = 0; k < spec::kNumArmJoints; ++k)
            ref_gap = std::max(ref_gap, std::fabs(ctrl->arm_reference().q()[k] -
                                                  ctrl->default_q()[14 + k]));
        CHECK(ref_gap > 0.02f);  // the gesture moved the reference
        DoubleClick(kUp);
        for (int i = 0; i < 15000 && !a.arm_gesture_.Idle(); ++i) Step();
        CHECK(a.arm_gesture_.Idle() && a.state_ == AppState::kLocomotion);
        Wait(200);
        check_arms(a.tuning_.armres_authority_idle);
    }

    // Object search in R2+X: with START off and assist_teleop_mode_enabled the search may turn
    // the waist and the base; the policy sees the waist at its default. START or the flag ends it.
    void ScriptAssistInTeleopMode() {
        const auto* ctrl = dynamic_cast<const WholeBodyLegsGaitController*>(a.teleop_ctrl_.get());
        CHECK(ctrl && ctrl->SupportsWaistYawOverlay());
        CHECK(!WholeBodyLegsGaitController(14).SupportsWaistYawOverlay());
        const int fd = ::socket(AF_INET, SOCK_DGRAM, 0);
        CHECK(fd >= 0);
        uint32_t seq = 0;
        auto send = [&](const char* port, uint32_t magic, float yaw) {
            const WaistYawReceiver::Packet p{magic, ++seq, yaw, 1};
            sockaddr_in to{};
            to.sin_family = AF_INET;
            to.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
            to.sin_port = htons(static_cast<uint16_t>(std::atoi(std::getenv(port))));
            CHECK(::sendto(fd, &p, sizeof(p), 0, reinterpret_cast<sockaddr*>(&to), sizeof(to)) ==
                  static_cast<ssize_t>(sizeof(p)));
        };
        auto stream_waist = [&](int ticks, float yaw) {
            for (int i = 0; i < ticks; ++i) {
                if (i % 25 == 0) send("P4_WAIST_PORT", WaistYawReceiver::kMagic, yaw);
                Step();
            }
        };
        auto base_yaw = [&] { send("P4_YAW_PORT", 0x31593450, 0.3f); Step(); return a.cmd_yaw_; };
        const int waist = spec::MotorIdl(spec::kWaistYawPolicyIdx);

        a.tuning_.assist_teleop_mode_enabled = true;
        WaitFor(AppState::kIdle, 10); Wait(50);
        Press(kL2 | kUp);
        WaitFor(AppState::kStandLock, 5000); Wait(200);
        Press(kR2 | kA); Wait(600);
        Press(kR2 | kX);
        for (int i = 0; i < 4000 && a.loco_swap_pending_; ++i) Step();
        CHECK(a.loco_mode_ == LocoMode::kTeleop && a.active_ == ctrl);
        Wait(1000);
        const float rest = measured_q[waist];

        stream_waist(2000, 1.0f);
        CHECK(a.waist_.Owned() && std::fabs(measured_q[waist] - 1.0f) < 0.01f);
        CHECK(a.cmd_vx_ == 0.0f && a.cmd_yaw_ == 0.0f);
        // Term-major: 4 x (3+3+3+2), then joint_pos[24] and joint_vel[24], 4 steps each.
        for (int k = 0; k < 4; ++k) {
            CHECK(ctrl->last_obs()[44 + 24 * k + spec::kWaistYawPolicyIdx] == 0.0f);
            CHECK(ctrl->last_obs()[140 + 24 * k + spec::kWaistYawPolicyIdx] == 0.0f);
        }

        // START on: the waist comes back although the search keeps sending; the base refuses too.
        a.teleop_runtime_on_ = true;
        CHECK(base_yaw() == 0.0f);
        stream_waist(3000, 1.0f);
        CHECK(!a.waist_.Owned() && std::fabs(measured_q[waist] - rest) < 0.1f);
        a.teleop_runtime_on_ = false;
        Wait(500);
        CHECK(std::fabs(base_yaw() - 0.3f) < 1e-6f);

        // Flag off: the legacy rule, search only in R2+A.
        a.tuning_.assist_teleop_mode_enabled = false;
        Wait(1000);
        CHECK(base_yaw() == 0.0f);
        stream_waist(500, 1.0f);
        CHECK(!a.waist_.Owned());
        CHECK(a.state_ == AppState::kLocomotion);
        ::close(fd);
    }

    // R2+A: a small talking motion excuses the missing stand dwell only while the robot has not
    // stepped since. A wave right after a walk needs the full dwell, whoever steered the walk.
    void ScriptWaveAfterManner() {
        const int fd = ::socket(AF_INET, SOCK_DGRAM, 0);
        CHECK(fd >= 0);
        uint32_t seq = 0;
        auto turn = [&](int ticks) {   // the search turns the body: the stick stays at zero
            for (int i = 0; i < ticks; ++i) {
                if (i % 25 == 0) {
                    const WaistYawReceiver::Packet p{0x31593450, ++seq, 0.3f, 1};
                    sockaddr_in to{};
                    to.sin_family = AF_INET;
                    to.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
                    to.sin_port = htons(static_cast<uint16_t>(std::atoi(std::getenv("P4_YAW_PORT"))));
                    CHECK(::sendto(fd, &p, sizeof(p), 0, reinterpret_cast<sockaddr*>(&to), sizeof(to)) ==
                          static_cast<ssize_t>(sizeof(p)));
                }
                Step();
            }
        };
        const auto manner = [&](const std::string& word) { std::ofstream(a.tuning_.gesture_voice_marker) << word << "\n"; };
        const auto start_manner = [&] {
            manner("talk");
            for (int i = 0; i < 20000 && !a.arm_gesture_.MannerActive(); ++i) Step();
            Wait(100);
            CHECK(a.arm_gesture_.MannerActive());
        };
        const auto wave = [&](const std::string& id) { return VoiceRequest(id, "wave"); };
        const auto accepted = [](const std::string& reply) { return reply.find("\"status\":\"accepted\"") != std::string::npos; };
        const auto too_early = [](const std::string& reply) { return reply.find("stand_dwell_incomplete") != std::string::npos; };

        a.tuning_.gesture_voice_marker = a.proj_dir_ + "/voice_manner";
        a.tuning_.gesture_voice_stale_s = 3600.0f;
        // The ideal plant has no balance to keep, so the arms of the walk policy never come to rest there.
        a.tuning_.gesture_handover_position_tol_rad =
            a.tuning_.gesture_handover_measured_position_tol_rad = a.tuning_.gesture_handover_arm_dq_rms = 10.0f;
        CHECK(a.voice_gesture_owner_.Init(a.proj_dir_ + "/gesture.sock"));
        WaitFor(AppState::kIdle, 10); Wait(50);
        Press(kL2 | kUp);
        WaitFor(AppState::kStandLock, 5000); Wait(200);
        Press(kR2 | kA); Wait(2000);
        CHECK(a.loco_mode_ == LocoMode::kWalk && a.PolicyCaps().history_gesture);

        // Walked away with the stick in the middle of a motion.
        start_manner();
        ly = 0.8f;
        for (int i = 0; i < 15000 && !a.arm_gesture_.Idle(); ++i) Step();
        Wait(200);   // the base may step only when the arms are back
        CHECK(a.arm_gesture_.Idle() && std::fabs(a.cmd_vx_) > 1e-4f);
        manner(""); Wait(100);
        ly = 0.0f; Wait(200);   // the 0.3 s after a movement are over, the dwell is not
        CHECK(!a.voice_gesture_movement_blocked_);
        CHECK(too_early(wave("after_walk")));
        for (int i = 0; i < 2000; ++i) { Step(); CHECK(a.arm_gesture_.Idle()); }   // "talk" was taken back during the walk
        CHECK(accepted(wave("after_dwell")));
        WaitForGestureIdle(); Wait(500);

        // Turned by the search: during the turn and right after it.
        start_manner();
        manner("");
        while (!a.arm_gesture_.Idle()) Step();
        turn(200);
        CHECK(std::fabs(a.cmd_yaw_) > 1e-4f);
        CHECK(too_early(wave("in_turn")));
        std::this_thread::sleep_for(std::chrono::milliseconds(600));   // the search goes silent, real time
        Wait(200);
        CHECK(a.cmd_yaw_ == 0.0f);
        CHECK(too_early(wave("after_turn")));
        Wait(2000);

        // Nobody steps: a wave while the arms go back, and right after, is still taken.
        start_manner();
        manner(""); Wait(60);
        CHECK(a.arm_gesture_.MannerActive());
        CHECK(accepted(wave("going_back")));
        while (a.arm_gesture_.MannerActive()) Step();
        CHECK(a.arm_gesture_.ActiveName() == a.gesture_slot_[1]);
        WaitForGestureIdle(); Wait(500);
        start_manner();
        manner("");
        while (!a.arm_gesture_.Idle()) Step();
        joint_dq = 1.0f; Step(); joint_dq = 0.0f;   // the arms still swing out: the dwell starts again
        CHECK(accepted(wave("just_back")));
        WaitForGestureIdle(); Wait(500);

        // Waist turn requested while talk manner is active must retract arms first and never twist early.
        start_manner();
        uint32_t waist_seq = 0;
        auto send_waist = [&](float rad, uint32_t enable) {
            const WaistYawReceiver::Packet wp{WaistYawReceiver::kMagic, ++waist_seq, rad, enable};
            sockaddr_in to{};
            to.sin_family = AF_INET;
            to.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
            to.sin_port = htons(static_cast<uint16_t>(std::atoi(std::getenv("P4_WAIST_PORT"))));
            CHECK(::sendto(fd, &wp, sizeof(wp), 0, reinterpret_cast<sockaddr*>(&to), sizeof(to)) ==
                  static_cast<ssize_t>(sizeof(wp)));
        };
        send_waist(0.5f, 1);
        for (int i = 0; i < 5; ++i) Step();
        CHECK(a.waist_.Wanted() && !a.waist_.Owned());
        int waist_wait = 0;
        while (!a.waist_.Owned() && waist_wait < 1200) {
            if (waist_wait % 25 == 0) send_waist(0.5f, 1);
            Step();
            if (!a.arm_gesture_.Idle()) CHECK(!a.waist_.Owned());
            ++waist_wait;
        }
        CHECK(waist_wait < 1000 && a.arm_gesture_.Idle() && a.waist_.Owned());
        for (int i = 0; i < 2000 && a.waist_.Owned(); ++i) {
            if (i % 25 == 0) send_waist(0.0f, 0);
            Step();
        }
        CHECK(!a.waist_.Owned());
        manner(""); Wait(500);

        // Search yaw (circle/body turn) requested while talk manner is still marked active must retract fast.
        start_manner();
        int yaw_wait = 0;
        while (std::fabs(a.cmd_yaw_) <= 1e-4f && yaw_wait < 1200) {
            if (yaw_wait % 25 == 0) {
                const WaistYawReceiver::Packet p{0x31593450, ++seq, 0.3f, 1};
                sockaddr_in to{};
                to.sin_family = AF_INET;
                to.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
                to.sin_port = htons(static_cast<uint16_t>(std::atoi(std::getenv("P4_YAW_PORT"))));
                CHECK(::sendto(fd, &p, sizeof(p), 0, reinterpret_cast<sockaddr*>(&to), sizeof(to)) ==
                      static_cast<ssize_t>(sizeof(p)));
            }
            Step();
            if (!a.arm_gesture_.Idle()) CHECK(a.cmd_yaw_ == 0.0f);
            ++yaw_wait;
        }
        CHECK(yaw_wait < 1000 && a.arm_gesture_.Idle() && std::fabs(a.cmd_yaw_) > 1e-4f);
        manner("");
        a.voice_gesture_owner_.Close();
        ::close(fd);
    }

    // waist_kp/waist_kd of the teleop bundle (U4 holds the waist by PD) reach rt/lowcmd
    // only while R2+X drives; R2+A keeps the walk policy's metadata gains.
    void ScriptWaistGainOverride(float kp, float kd) {
        const int roll = spec::MotorIdl(spec::kWaistRollPolicyIdx);
        const int yaw = spec::MotorIdl(spec::kWaistYawPolicyIdx);
        CHECK(a.teleop_ctrl_->kp()[0] == a.walk_ctrl_->kp()[0]);
        WaitFor(AppState::kIdle, 10); Wait(50);
        Press(kL2 | kUp);
        WaitFor(AppState::kStandLock, 5000); Wait(200);
        Press(kR2 | kA);
        Wait(100);
        CHECK(a.state_ == AppState::kLocomotion && a.loco_mode_ == LocoMode::kWalk);
        CHECK(sent_kp[roll] == a.walk_ctrl_->kp()[spec::kWaistRollPolicyIdx] && sent_kp[roll] != kp);
        Press(kR2 | kX);
        for (int i = 0; i < 4000 && a.loco_swap_pending_; ++i) Step();
        CHECK(a.loco_mode_ == LocoMode::kTeleop && a.locomotion_ == a.teleop_ctrl_.get());
        Wait(100);
        for (const int m : {roll, yaw}) CHECK(sent_kp[m] == kp && sent_kd[m] == kd);
        CHECK(sent_kp[spec::MotorIdl(0)] == a.teleop_ctrl_->kp()[0]);
    }
};

int main() {
    setenv("HB_INTEGRATION_SOCKET", "/tmp/hb-loco-mode-test-no-listener/socket", 1);

    // A teleop bundle whose recorded hash differs must stop startup.
    {
        const fs::path bad = MakeProject(std::string(64, '0'));
        Application app(bad.string(), "lo");
        ApplicationTestAccess r{app};
        bool threw = false;
        try { r.Configure(); } catch (const std::exception& e) {
            threw = std::string(e.what()).find("teleop_b") != std::string::npos;
        }
        fs::remove_all(bad);
        CHECK(threw);
    }

    const fs::path root = MakeProject(kU4Sha);
    {
        Application app(root.string(), "lo");
        ApplicationTestAccess r{app};
        r.Configure();
        r.Script();
    }
    fs::remove_all(root);

    const fs::path tilted = MakeProject(kU4Sha);
    {
        Application app(tilted.string(), "lo");
        ApplicationTestAccess r{app};
        r.Configure();
        r.ScriptTiltedSwapBack();
    }
    fs::remove_all(tilted);

    const fs::path stiff = MakeProject(kU4Sha, "u4_seed42", "r1_wb_legs_gait_h4_v1_blind",
                                       "waist_kp: 200\nwaist_kd: 4\n");
    {
        Application app(stiff.string(), "lo");
        ApplicationTestAccess r{app};
        r.Configure();
        r.ScriptWaistGainOverride(200.0f, 4.0f);
    }
    fs::remove_all(stiff);

    // waist_kp without waist_kd must stop startup.
    {
        const fs::path bad = MakeProject(kU4Sha, "u4_seed42", "r1_wb_legs_gait_h4_v1_blind",
                                         "waist_kp: 200\n");
        Application app(bad.string(), "lo");
        ApplicationTestAccess r{app};
        std::string what;
        try { r.Configure(); } catch (const std::exception& e) { what = e.what(); }
        fs::remove_all(bad);
        CHECK(what.find("waist_kp and waist_kd go together") != std::string::npos);
    }

    const fs::path assist = MakeProject(kU14cSha, "u14c_seed42");
    setenv("P4_YAW_PORT", "45571", 1);
    setenv("P4_WAIST_PORT", "45572", 1);
    {
        Application app(assist.string(), "lo");
        ApplicationTestAccess r{app};
        r.Configure();
        r.ScriptAssistInTeleopMode();
    }
    {
        Application app(assist.string(), "lo");
        ApplicationTestAccess r{app};
        r.Configure();
        r.ScriptWaveAfterManner();
    }
    unsetenv("P4_YAW_PORT");
    unsetenv("P4_WAIST_PORT");
    fs::remove_all(assist);

    const fs::path armres = MakeProject(kU10Sha, "u10_seed42", "r1_wb_legs_armres_gait_h4_v1_ref");
    {
        Application app(armres.string(), "lo");
        ApplicationTestAccess r{app};
        r.Configure();
        r.ScriptArmResidual();
    }
    fs::remove_all(armres);

    const fs::path split = MakeProject(
        "23021a5fd4e636e6d5f0b17f900cd74c6bbbbe5fdd2523b6df4ccffbe1382cb9",
        "u4_seed42", "r1_wb_legs_gait_h4_v1_blind", "",
        "t1_settle05_iter19999",
        "1d1ec267af9d2f3c41ab06584346ad9ee6368a15247ce572fec3c7bb7bd06d27", 1.0f);
    {
        Application app(split.string(), "lo");
        ApplicationTestAccess r{app};
        r.Configure();
        r.ScriptPeriodSwap();
    }
    fs::remove_all(split);
    std::cout << "APPLICATION_LOCO_MODE_OK\n";
}
