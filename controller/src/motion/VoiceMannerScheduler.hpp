#pragma once

#include <algorithm>
#include <map>
#include <random>
#include <string>
#include <vector>

#include "ArmGesturePlayer.hpp"

// Điều phối cử chỉ nhỏ khi trò chuyện (listen, think, agree, decline, short, story, talk).
// Giữ luật nhịp kể chuyện (không vung 2 tay quá 2 nhịp liền, không nghỉ đầu 2 nhịp liền khi đủ chỗ)
// và xử lý ngắt giữa chừng (barge-in, người đứng gần " head", lệnh dừng/bị chặn) một cách tất định.
class VoiceMannerScheduler {
public:
    enum class StoryStyle { kHeadOnly, kOneArm, kTwoArm };

    void RegisterClip(const std::string& name) {
        const std::string state = GroupOf(name);
        if (state != "listen" && state != "think" && state != "agree" &&
            state != "decline" && state != "talk") {
            return;
        }
        clips_[state].push_back(name);
        if (state == "talk") {
            clips_["story"].push_back(name);
            // Câu trả lời ngắn: chỉ dùng đầu hoặc 1 tay nhẹ nhàng (6 đầu / 6 một tay), không vung 2 tay.
            if (name.rfind("talk_chu_y_", 0) == 0 ||
                name.rfind("talk_gat_nhe_", 0) == 0 ||
                name.rfind("talk_nhan_mot_tay_", 0) == 0 ||
                name.rfind("talk_mot_tay_chuyen_ben_", 0) == 0) {
                clips_["short"].push_back(name);
            }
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

    static StoryStyle StyleOf(const std::string& clip, bool moves_arms) {
        if (!moves_arms) return StoryStyle::kHeadOnly;
        if (clip.rfind("talk_nhan_mot_tay_", 0) == 0 ||
            clip.rfind("talk_mot_tay_chuyen_ben_", 0) == 0) {
            return StoryStyle::kOneArm;
        }
        return StoryStyle::kTwoArm;
    }

    // Trả về tên clip vừa kích hoạt (hoặc rỗng nếu không kích hoạt mới ở tick này).
    std::string Step(ArmGesturePlayer& player,
                     const std::string& raw_manner,
                     bool enabled,
                     bool blocked,
                     float dt) {
        std::string state;
        if (enabled && !blocked) state = raw_manner;
        const bool marked_head =
            state.size() > 5 && state.compare(state.size() - 5, 5, " head") == 0;
        if (marked_head) state.resize(state.size() - 5);
        const bool head_only = marked_head || !IsTalkGroup(state);

        const auto fits = [&](const std::string& clip) {
            const auto it = clips_.find(state);
            if (it == clips_.end()) return false;
            if (std::find(it->second.begin(), it->second.end(), clip) == it->second.end())
                return false;
            return !(head_only && player.MovesArms(clip));
        };

        const auto pause = [&](bool first) {
            const auto between = [&](float low, float high) {
                return std::uniform_real_distribution<float>(low, high)(rng_);
            };
            if (state == "listen") return first ? between(0.8f, 2.0f) : between(2.0f, 5.0f);
            if (state == "think") return first ? between(0.1f, 0.4f) : between(0.3f, 1.2f);
            if (state == "agree" || state == "decline")
                return first ? between(0.05f, 0.15f) : between(0.10f, 0.20f);
            if (state == "story") return first ? between(0.08f, 0.20f) : between(0.08f, 0.15f);
            return first ? between(0.08f, 0.20f) : between(0.08f, 0.18f);
        };

        if (state != state_) {
            state_ = state;
            pause_s_ = pause(true);
            if (state != "story") {
                story_two_arm_streak_ = 0;
            }
            if (!IsTalkGroup(state)) {
                talk_head_streak_ = 0;
            }
        }

        if (player.MannerActive()) {
            const std::string& active = player.ActiveName();
            const std::string active_group = GroupOf(active);
            // Khi nhịp mở đầu đồng ý/phủ nhận nối sang vế nói tiếp phía sau, cho chạy hết clip mở đầu
            // trừ khi người đứng gần (head_only) hoặc bị chặn/đổi sang nghe/nghĩ/rỗng.
            const bool smooth_chain = !head_only && IsTalkGroup(state) &&
                (active_group == "agree" || active_group == "decline") &&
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

        // Luật nhịp cho các nhóm nói chuyện khi đủ khoảng trống phía trước:
        // - Kể chuyện: sau 2 nhịp 2 tay liên tiếp thì ép sang 1 tay hoặc chỉ đầu (nghỉ tay).
        // - Mọi nhóm nói (short, story, agree, decline, talk): sau 1 nhịp chỉ đầu thì ưu tiên
        //   quay lại clip có tay để tránh chỉ gật/nghiêng đầu nhiều lượt liên tiếp.
        if (IsTalkGroup(state) && !head_only) {
            std::vector<std::string> rhythmic;
            if (state == "story" && story_two_arm_streak_ >= 2) {
                for (const std::string& clip : pool) {
                    if (StyleOf(clip, player.MovesArms(clip)) != StoryStyle::kTwoArm)
                        rhythmic.push_back(clip);
                }
            } else if (talk_head_streak_ >= 1) {
                for (const std::string& clip : pool) {
                    if (player.MovesArms(clip))
                        rhythmic.push_back(clip);
                }
            }
            if (!rhythmic.empty()) pool = std::move(rhythmic);
        }

        last_ = pool[std::uniform_int_distribution<size_t>(0, pool.size() - 1)(rng_)];
        if (IsTalkGroup(state) && !head_only) {
            const bool moves_arms = player.MovesArms(last_);
            const StoryStyle style = StyleOf(last_, moves_arms);
            if (!moves_arms) {
                ++talk_head_streak_;
                story_two_arm_streak_ = 0;
            } else if (state == "story" && style == StoryStyle::kTwoArm) {
                ++story_two_arm_streak_;
                talk_head_streak_ = 0;
            } else {
                story_two_arm_streak_ = 0;
                talk_head_streak_ = 0;
            }
        }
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
    int talk_head_streak_ = 0;
    std::minstd_rand rng_{std::random_device{}()};
};
