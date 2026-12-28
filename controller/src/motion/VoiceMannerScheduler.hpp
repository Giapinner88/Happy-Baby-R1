#pragma once

#include <algorithm>
#include <map>
#include <random>
#include <string>
#include <vector>

#include "ArmGesturePlayer.hpp"

// Điều phối cử chỉ nhỏ khi trò chuyện. Đầu nhìn theo người đối diện (GazeHead), nên khi nghe, nghĩ và nói
// thường không có clip nào động tới đầu: nói thì chỉ có tay. Đồng ý thì gật, từ chối hoặc không biết thì lắc,
// một lần ở đầu câu.
// Giữ luật nhịp kể chuyện (không vung 2 tay quá 2 nhịp liền) và xử lý ngắt giữa chừng (barge-in, người
// đứng gần " head", lệnh dừng/bị chặn) một cách tất định.
class VoiceMannerScheduler {
public:
    // Clip mà bộ điều phối dùng. Clip chỉ có đầu của nghe, nghĩ và nói thường thì không: đầu đang nhìn người.
    static bool Uses(const std::string& name) {
        const std::string state = GroupOf(name);
        return state == "agree" || state == "decline" ||
               (state == "talk" && name.rfind("talk_chu_y_", 0) != 0 &&
                name.rfind("talk_gat_nhe_", 0) != 0);
    }

    // Đầu của clip chỉ có nghĩa ở cái gật và cái lắc.
    static bool MovesHead(const std::string& name) {
        const std::string state = GroupOf(name);
        return state == "agree" || state == "decline";
    }

    void RegisterClip(const std::string& name) {
        if (!Uses(name)) return;
        const std::string state = GroupOf(name);
        clips_[state].push_back(name);
        if (state == "talk") {
            clips_["story"].push_back(name);
            // Câu trả lời ngắn: chỉ 1 tay nhẹ nhàng, không vung 2 tay.
            if (IsOneArm(name)) clips_["short"].push_back(name);
        }
    }

    size_t Count(const std::string& state) const {
        const auto it = clips_.find(state);
        return it == clips_.end() ? 0 : it->second.size();
    }

    void Seed(uint32_t seed) { rng_.seed(seed); }

    static bool IsTalkGroup(const std::string& s) {
        return s == "talk" || s == "agree" || s == "decline" || s == "short" || s == "story";
    }

    static std::string GroupOf(const std::string& clip) {
        const size_t pos = clip.find('_');
        return pos == std::string::npos ? clip : clip.substr(0, pos);
    }

    static std::string BaseOf(const std::string& clip) {
        const size_t pos = clip.rfind('_');
        return pos == std::string::npos ? clip : clip.substr(0, pos);
    }

    static bool IsOneArm(const std::string& clip) {
        return clip.rfind("talk_nhan_mot_tay_", 0) == 0 ||
               clip.rfind("talk_mot_tay_chuyen_ben_", 0) == 0;
    }

    // Trả về tên clip vừa kích hoạt (hoặc rỗng nếu không kích hoạt mới ở tick này).
    std::string Step(ArmGesturePlayer& player,
                     const std::string& raw_manner,
                     bool enabled,
                     bool blocked,
                     float dt) {
        std::string state;
        if (enabled && !blocked) state = raw_manner;
        const bool head_only =
            state.size() > 5 && state.compare(state.size() - 5, 5, " head") == 0;
        if (head_only) state.resize(state.size() - 5);

        const auto fits = [&](const std::string& clip) {
            const auto it = clips_.find(state);
            if (it == clips_.end()) return false;
            if (std::find(it->second.begin(), it->second.end(), clip) == it->second.end())
                return false;
            return !(head_only && player.MovesArms(clip));
        };

        const bool opening = state == "agree" || state == "decline";
        const auto pause = [&](bool first) {
            const auto between = [&](float low, float high) {
                return std::uniform_real_distribution<float>(low, high)(rng_);
            };
            if (opening) return between(0.05f, 0.15f);
            if (state == "story") return first ? between(0.08f, 0.20f) : between(0.08f, 0.15f);
            return first ? between(0.08f, 0.20f) : between(0.08f, 0.18f);
        };

        if (state != state_) {
            state_ = state;
            pause_s_ = pause(true);
            answered_ = false;
            if (state != "story") story_two_arm_streak_ = 0;
        }

        if (player.MannerActive()) {
            const std::string& active = player.ActiveName();
            // Khi nhịp mở đầu đồng ý/phủ nhận nối sang vế nói tiếp phía sau, cho chạy hết clip mở đầu
            // trừ khi người đứng gần (head_only) hoặc bị chặn/đổi sang nghe/nghĩ/rỗng.
            const bool smooth_chain = !head_only && MovesHead(active) &&
                (state == "short" || state == "story" || state == "talk");
            const bool keep_active = fits(active) || smooth_chain;
            if (player.PendingName().empty() &&
                (!keep_active || player.ActiveClipFinished())) {
                if (keep_active) pause_s_ = pause(false);
                // Ngừng phát tiếp ngay lập tức, nhưng luôn thu tay từ từ (calm) giống lúc nói xong.
                player.Retract(true);
            }
            return {};
        }

        if (state.empty() || !player.Idle()) return {};
        if (opening && answered_) return {};   // một câu chỉ gật hoặc lắc một lần
        if ((pause_s_ -= dt) > 0.0f) return {};

        const auto it = clips_.find(state);
        if (it == clips_.end()) return {};

        std::vector<std::string> choices;
        for (const std::string& clip : it->second)
            if (fits(clip) && clip != last_) choices.push_back(clip);
        if (choices.empty()) return {};

        // Ưu tiên đổi kiểu động tác (tránh hai biến thể cùng một kiểu nối liền nhau).
        std::vector<std::string> varied;
        const std::string last_base = BaseOf(last_);
        for (const std::string& clip : choices)
            if (BaseOf(clip) != last_base) varied.push_back(clip);
        std::vector<std::string> pool = varied.empty() ? choices : varied;

        // Kể chuyện: sau 2 nhịp 2 tay liên tiếp thì ép sang 1 tay (nghỉ tay).
        if (state == "story" && story_two_arm_streak_ >= 2) {
            std::vector<std::string> calmer;
            for (const std::string& clip : pool)
                if (IsOneArm(clip)) calmer.push_back(clip);
            if (!calmer.empty()) pool = std::move(calmer);
        }

        last_ = pool[std::uniform_int_distribution<size_t>(0, pool.size() - 1)(rng_)];
        answered_ = opening;
        if (state == "story") story_two_arm_streak_ = IsOneArm(last_) ? 0 : story_two_arm_streak_ + 1;
        player.Trigger(last_);
        return last_;
    }

    const std::string& LastClip() const { return last_; }

private:
    std::map<std::string, std::vector<std::string>> clips_;
    std::string state_;
    std::string last_;
    float pause_s_ = 0.0f;
    int story_two_arm_streak_ = 0;
    bool answered_ = false;
    std::minstd_rand rng_{std::random_device{}()};
};
