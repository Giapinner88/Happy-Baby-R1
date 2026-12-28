#include <array>
#include <cmath>
#include <cstdlib>
#include <iostream>
#include <string>
#include <vector>

#include "motion/ArmGesturePlayer.hpp"
#include "motion/GazeHead.hpp"
#include "motion/VoiceMannerScheduler.hpp"

#define CHECK(cond)                                                              \
    do {                                                                         \
        if (!(cond)) {                                                           \
            std::cerr << "CHECK FAILED at " << __FILE__ << ":" << __LINE__       \
                      << ": " #cond "\n";                                        \
            std::abort();                                                        \
        }                                                                        \
    } while (0)

namespace {

constexpr float kDt = 0.02f;
constexpr std::array<float, 10> kDef = {0.35f, 0.18f, 0.0f, 0.87f, 0.0f,
                                        0.35f, -0.18f, 0.0f, 0.87f, 0.0f};

void AddDummyClip(ArmGesturePlayer& player, VoiceMannerScheduler& sched,
                  const std::string& name, float duration_s, bool moves_arms) {
    const int n = std::max(10, static_cast<int>(std::lround(duration_s / kDt)));
    std::vector<std::array<float, 10>> frames(n, kDef);
    std::vector<std::array<float, 2>> heads(n, {0.0f, 0.0f});
    for (int i = 0; i < n; ++i) {
        const float u = static_cast<float>(i) / static_cast<float>(n - 1);
        const float s = std::sin(3.14159265f * u);
        const float bell = s * s;
        heads[i][0] = 0.15f * bell;
        if (moves_arms) {
            frames[i][8] = kDef[8] - 0.55f * bell;
            frames[i][3] = kDef[3] - 0.45f * bell;
        }
    }
    player.AddManner(name, std::move(frames), 50.0f, std::move(heads));
    sched.RegisterClip(name);
}

void SetupLibrary(ArmGesturePlayer& player, VoiceMannerScheduler& sched) {
    player.Init(kDef, /*blend_in_s=*/0.25f, /*retract_s=*/1.0f,
                /*safety_retract_s=*/0.4f, /*safety_max_vel=*/4.0f);
    player.SetReturnLimits({0.35f, 2.5f, 10.0f});
    player.SetMannerReturnLimits({0.55f, 1.8f, 7.0f});
    player.SetMannerCalmLimits({1.05f, 1.15f, 5.0f});

    for (int i = 1; i <= 3; ++i) {
        const std::string s = std::to_string(i);
        AddDummyClip(player, sched, "listen_chu_y_" + s, 1.5f, false);
        AddDummyClip(player, sched, "think_nghi_nhin_len_" + s, 1.5f, false);
        AddDummyClip(player, sched, "agree_gat_nhe_" + s, 1.4f, false);
        AddDummyClip(player, sched, "agree_gat_tay_nhe_" + s, 1.8f, true);
        AddDummyClip(player, sched, "decline_lac_dau_nhe_" + s, 1.4f, false);
        AddDummyClip(player, sched, "decline_lac_xua_tay_nhe_" + s, 1.8f, true);
        AddDummyClip(player, sched, "talk_chu_y_" + s, 1.4f, false);
        AddDummyClip(player, sched, "talk_gat_nhe_" + s, 1.2f, false);
        AddDummyClip(player, sched, "talk_nhan_mot_tay_" + s, 1.8f, true);
        AddDummyClip(player, sched, "talk_mot_tay_chuyen_ben_" + s, 2.0f, true);
        AddDummyClip(player, sched, "talk_hai_tay_mo_" + s, 2.0f, true);
        AddDummyClip(player, sched, "talk_giai_thich_" + s, 2.0f, true);
        AddDummyClip(player, sched, "talk_luan_phien_" + s, 2.2f, true);
    }
}

std::string Tick(ArmGesturePlayer& player, VoiceMannerScheduler& sched,
                 const std::string& raw_manner, bool enabled, bool blocked) {
    const std::string trig = sched.Step(player, raw_manner, enabled, blocked, kDt);
    player.Update(kDt);
    std::array<float, ArmGesturePlayer::kNumJoints> q{};
    for (int j = 0; j < 10; ++j) q[14 + j] = kDef[j];
    player.BlendInto(q);
    if (player.HandoverPending()) player.ReleaseHandover();
    return trig;
}

void TestStoryRhythmCadence() {
    ArmGesturePlayer player;
    VoiceMannerScheduler sched;
    SetupLibrary(player, sched);
    sched.Seed(42);

    std::vector<std::string> sequence;
    for (int tick = 0; tick < 12000 && sequence.size() < 30; ++tick) {
        const std::string trig = Tick(player, sched, "story", true, false);
        if (!trig.empty()) sequence.push_back(trig);
    }
    CHECK(sequence.size() == 30);

    int two_arm_streak = 0, one_arm_count = 0, two_arm_count = 0;
    for (size_t i = 0; i < sequence.size(); ++i) {
        if (i > 0) {
            CHECK(VoiceMannerScheduler::BaseOf(sequence[i]) !=
                  VoiceMannerScheduler::BaseOf(sequence[i - 1]));
        }
        CHECK(player.MovesArms(sequence[i]));   // đầu đang nhìn người: không còn clip chỉ có đầu
        if (VoiceMannerScheduler::IsOneArm(sequence[i])) {
            two_arm_streak = 0;
            ++one_arm_count;
        } else {
            CHECK(++two_arm_streak <= 2);
            ++two_arm_count;
        }
    }
    CHECK(two_arm_count > 0 && one_arm_count > 0);
    std::cout << "[PASS] Story rhythm cadence (30 clips: 2-arm=" << two_arm_count
              << ", 1-arm=" << one_arm_count << ")\n";
}

void TestMidClipInterruptions() {
    // 1. Barge-in giữa chừng: đang story (có tay) -> listen head -> thu tay ngay và chuyển sang listen_chu_y
    {
        ArmGesturePlayer player;
        VoiceMannerScheduler sched;
        SetupLibrary(player, sched);
        sched.Seed(7);

        std::string started;
        for (int t = 0; t < 400; ++t) {
            const std::string c = Tick(player, sched, "story", true, false);
            if (!c.empty() && player.MovesArms(c)) {
                started = c;
                break;
            }
        }
        CHECK(!started.empty());
        for (int t = 0; t < 25; ++t) Tick(player, sched, "story", true, false);
        CHECK(player.MannerActive() && !player.ActiveClipFinished());

        int retract_ticks = 0;
        bool returned_idle = false;
        for (int t = 0; t < 160; ++t) {
            Tick(player, sched, "listen head", true, false);
            ++retract_ticks;
            if (player.Idle()) {
                returned_idle = true;
                break;
            }
        }
        CHECK(returned_idle);

        for (int t = 0; t < 500; ++t) CHECK(Tick(player, sched, "listen head", true, false).empty());
        std::cout << "[PASS] Mid-clip barge-in (" << started << " -> idle in "
                  << retract_ticks * kDt << "s, then only the gaze)\n";
    }

    // 2. Người bước lại gần giữa chừng: đang story có tay -> "story head" -> thu tay ngay, nói tiếp chỉ bằng đầu
    {
        ArmGesturePlayer player;
        VoiceMannerScheduler sched;
        SetupLibrary(player, sched);
        sched.Seed(11);

        std::string arm_clip;
        for (int t = 0; t < 500; ++t) {
            const std::string c = Tick(player, sched, "story", true, false);
            if (!c.empty() && player.MovesArms(c)) {
                arm_clip = c;
                break;
            }
        }
        CHECK(!arm_clip.empty());
        for (int t = 0; t < 20; ++t) Tick(player, sched, "story", true, false);
        CHECK(!player.ActiveClipFinished());

        int retract_ticks = 0;
        bool returned_idle = false;
        for (int t = 0; t < 160; ++t) {
            Tick(player, sched, "story head", true, false);
            ++retract_ticks;
            if (player.Idle()) {
                returned_idle = true;
                break;
            }
        }
        CHECK(returned_idle);

        for (int t = 0; t < 500; ++t) CHECK(Tick(player, sched, "story head", true, false).empty());
        std::cout << "[PASS] Mid-clip near-person (" << arm_clip << " -> idle in "
                  << retract_ticks * kDt << "s, then only the gaze)\n";
    }

    // 3. Lệnh dừng / blocked giữa chừng -> thu tay nhanh và đứng yên hoàn toàn
    {
        ArmGesturePlayer player;
        VoiceMannerScheduler sched;
        SetupLibrary(player, sched);
        sched.Seed(19);

        std::string arm_clip;
        for (int t = 0; t < 500; ++t) {
            const std::string c = Tick(player, sched, "story", true, false);
            if (!c.empty() && player.MovesArms(c)) {
                arm_clip = c;
                break;
            }
        }
        CHECK(!arm_clip.empty());
        for (int t = 0; t < 20; ++t) Tick(player, sched, "story", true, false);

        // Lệnh dừng (blocked=true): ngừng chạy tiếp ngay tick đầu, thu êm từ từ (~1.2-2.5s) rồi đứng yên.
        const std::string first_c = Tick(player, sched, "story", true, true);
        CHECK(first_c.empty());
        CHECK(!player.Idle());  // không cắt bụp; đang thu tay êm
        int retract_ticks = 1;
        bool returned_idle = false;
        for (int t = 0; t < 160; ++t) {
            const std::string c = Tick(player, sched, "story", true, true);
            CHECK(c.empty());
            ++retract_ticks;
            if (player.Idle()) {
                returned_idle = true;
                break;
            }
        }
        CHECK(returned_idle);
        CHECK(retract_ticks >= 50);  // thu êm từ từ (>= 1.0s), không giật thu nhanh
        // Tiếp tục giữ blocked: không được kích hoạt thêm clip nào
        for (int t = 0; t < 100; ++t) {
            CHECK(Tick(player, sched, "story", true, true).empty());
            CHECK(player.Idle());
        }
        std::cout << "[PASS] Mid-clip emergency stop (" << arm_clip << " -> idle in "
                  << retract_ticks * kDt << "s, stays idle)\n";
    }

    // 4. Chuỗi đồng ý -> kể chuyện: KHÔNG cắt ngang nhịp mở đầu khi phía trước trống,
    //    sau khi xong agree mới chuyển mượt sang story.
    {
        ArmGesturePlayer player;
        VoiceMannerScheduler sched;
        SetupLibrary(player, sched);
        sched.Seed(3);

        std::string agree_clip;
        for (int t = 0; t < 300; ++t) {
            const std::string c = Tick(player, sched, "agree", true, false);
            if (!c.empty() && player.MovesArms(c)) {
                agree_clip = c;
                break;
            }
        }
        CHECK(!agree_clip.empty());
        // Chuyển sang story ở giữa clip agree: phải giữ cho chạy hết agree (không thu sớm)
        for (int t = 0; t < 15; ++t) Tick(player, sched, "story", true, false);
        CHECK(player.MannerActive() && player.ActiveName() == agree_clip);
        // Sau khi chạy hết thì chuyển sang story
        std::string next_story;
        for (int t = 0; t < 250 && next_story.empty(); ++t) {
            next_story = Tick(player, sched, "story", true, false);
        }
        CHECK(next_story.rfind("talk_", 0) == 0);
        std::cout << "[PASS] Smooth opening chain (" << agree_clip << " -> " << next_story << ")\n";
    }
}

}  // namespace

void TestNaturalTransitionGap() {
    ArmGesturePlayer player;
    VoiceMannerScheduler sched;
    SetupLibrary(player, sched);
    sched.Seed(7);

    std::string first_clip;
    for (int t = 0; t < 200; ++t) {
        const std::string c = Tick(player, sched, "story", true, false);
        if (!c.empty() && player.MovesArms(c)) {
            first_clip = c;
            break;
        }
    }
    CHECK(!first_clip.empty());

    // Run until the first clip naturally finishes.
    bool finished = false;
    for (int t = 0; t < 200; ++t) {
        Tick(player, sched, "story", true, false);
        if (player.ActiveClipFinished()) {
            finished = true;
            break;
        }
    }
    CHECK(finished);

    // Next clip should start within 0.45s (<= 23 ticks @ 50Hz), targeting ~0.3s.
    int gap_ticks = 0;
    std::string second_clip;
    for (int t = 0; t < 60; ++t) {
        const std::string c = Tick(player, sched, "story", true, false);
        ++gap_ticks;
        if (!c.empty()) {
            second_clip = c;
            break;
        }
    }
    CHECK(!second_clip.empty());
    CHECK(gap_ticks <= 23);
    std::cout << "[PASS] Natural story transition gap (" << first_clip
              << " -> " << second_clip << " in " << gap_ticks * kDt << "s)\n";
}

void TestShortAnswersUseOneArm() {
    ArmGesturePlayer player;
    VoiceMannerScheduler sched;
    SetupLibrary(player, sched);
    sched.Seed(101);
    CHECK(sched.Count("short") == 6);
    int clips = 0;
    for (int tick = 0; tick < 8000 && clips < 20; ++tick) {
        const std::string c = Tick(player, sched, "short", true, false);
        if (c.empty()) continue;
        CHECK(VoiceMannerScheduler::IsOneArm(c));
        ++clips;
    }
    CHECK(clips == 20);
    std::cout << "[PASS] Short answers use one arm\n";
}

// Nghe và nghĩ: chỉ nhìn. Đồng ý, từ chối: một lần cho mỗi câu.
void TestOneNodForOneAnswer() {
    ArmGesturePlayer player;
    VoiceMannerScheduler sched;
    SetupLibrary(player, sched);
    CHECK(sched.Count("listen") == 0 && sched.Count("think") == 0);
    CHECK(!VoiceMannerScheduler::Uses("talk_chu_y_1") && !VoiceMannerScheduler::Uses("talk_gat_nhe_2"));
    CHECK(VoiceMannerScheduler::MovesHead("agree_gat_nhe_1") && !VoiceMannerScheduler::MovesHead("talk_giai_thich_1"));
    for (const std::string state : {"agree", "decline", "agree head", "decline head"}) {
        for (int answer = 0; answer < 3; ++answer) {
            int clips = 0;
            for (int t = 0; t < 600; ++t) clips += !Tick(player, sched, state, true, false).empty();
            CHECK(clips == 1);
            for (int t = 0; t < 200; ++t) CHECK(Tick(player, sched, "listen head", true, false).empty());
        }
    }
    std::cout << "[PASS] One nod or shake for one answer\n";
}

void TestGazeIsSmooth() {
    GazeHead gaze;
    CHECK(!gaze.Active());
    float yaw = 0.0f, pitch = 0.0f, speed = 0.0f, reached_s = -1.0f;
    constexpr float dt = 0.002f;
    const auto step = [&](bool wanted, float y, float p) {
        gaze.Update(wanted, y, p, dt);
        const float now = (gaze.Yaw() - yaw) / dt;
        CHECK(std::fabs(now) <= GazeHead::kMaxVelocity + 1e-3f);
        CHECK(std::fabs(now - speed) <= GazeHead::kMaxAcceleration * dt * 2.1f + 1e-3f);
        CHECK(std::fabs(gaze.Pitch() - pitch) <= GazeHead::kMaxVelocity * dt + 1e-5f);
        yaw = gaze.Yaw(); pitch = gaze.Pitch(); speed = now;
    };
    for (int i = 0; i < 1000; ++i) {
        step(true, 0.42f, -0.13f);
        CHECK(yaw <= 0.425f);   // không vọt quá
        if (reached_s < 0.0f && yaw > 0.41f) reached_s = i * dt;
    }
    CHECK(yaw == 0.42f && pitch == -0.13f && reached_s > 0.3f && reached_s < 0.9f);
    for (int i = 0; i < 100; ++i) step(true, -0.6f, 0.0f);   // người đổi chỗ khi đầu còn đang quay
    for (int i = 0; i < 1500; ++i) step(true, std::nanf(""), 0.0f);   // góc hỏng: về thẳng
    CHECK(yaw == 0.0f && !gaze.Active());
    std::cout << "[PASS] The gaze is smooth (0.42 rad in " << reached_s << "s)\n";
}

int main() {
    TestStoryRhythmCadence();
    TestShortAnswersUseOneArm();
    TestOneNodForOneAnswer();
    TestGazeIsSmooth();
    TestMidClipInterruptions();
    TestNaturalTransitionGap();
    std::cout << "voice_manner_scheduler_test OK\n";
    return 0;
}
