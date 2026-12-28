// Policy states (LOCOMOTION, MIMIC): upper-body overlay, inference, dance handover.
// Application is split across src/app/Application*.cpp; see Application.hpp.
#include "Application.hpp"
#include "ApplicationInternal.hpp"
#include "motion/HomeDanceExit.hpp"

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdlib>
#include <fstream>
#include <iostream>
#include <limits>
#include <thread>
#include <vector>

using unitree_hg::msg::dds_::LowState_;
using unitree_hg::msg::dds_::LowCmd_;
using namespace app_internal;

namespace {

// FSM STAND/WALK/W2S của controller đang chạy, nếu contract có FSM.
const GaitModeScheduler* GaitFsmOf(const PolicyController* ctrl) {
    if (const auto* g = dynamic_cast<const FlatPlusGaitController*>(ctrl)) return &g->gait();
    if (const auto* g = dynamic_cast<const WholeBodyLegsGaitController*>(ctrl)) return &g->gait();
    return nullptr;
}

float JointVelocityRms(const RobotState& state) {
    float sum_sq = 0.0f;
    for (const float value : state.dq) sum_sq += value * value;
    return std::sqrt(sum_sq / static_cast<float>(spec::kNumJoints));
}

/**
 * Tính góc Yaw (quay quanh trục Z) từ quaternion của phần hông (pelvis - wxyz).
 * Do robot di chuyển trong trạng thái gần thẳng đứng, giá trị này có thể dùng để 
 * xấp xỉ hướng mặt của robot so với mặt sàn.
 */
float YawFromQuat(const Eigen::Quaternionf& q) {
    const float w = q.w(), x = q.x(), y = q.y(), z = q.z();
    return std::atan2(2.0f * (w * z + x * y), 1.0f - 2.0f * (y * y + z * z));
}

} // namespace

void Application::ApplyHeadingHold(const RobotState& rs) {
    const Tuning& t = tuning_;
    // Đang đi bộ thì tick nào cũng qua đây; hụt tick (IDLE, E-stop...) -> APV1 bắt đầu lại từ đầu.
    if (tick_ != heading_hold_tick_ + 1) heading_hold_.approach().Clear();
    heading_hold_tick_ = tick_;
    // Tắt hẳn / không ở locomotion -> không đụng lệnh, reset cờ.
    if (!t.heading_hold_enabled || state_ != AppState::kLocomotion) {
        heading_hold_.Clear();
        return;
    }
    // Chỉ giữ hướng khi ĐANG DI CHUYỂN và chủ lệnh KHÔNG bẻ yaw; chốt hướng khi mới vào hoặc
    // thân còn xoay nhanh (tick chốt chưa sửa lệnh). Mỗi chủ lệnh đi bộ có trạng thái riêng.
    heading_hold::Params p;
    p.kp = t.heading_hold_kp;
    p.max_yaw = t.heading_hold_max_yaw;
    p.move_min = t.heading_hold_move_min;
    p.relatch_gyro = t.heading_hold_relatch_gyro;
    if (heading_hold_.approach_owns()) {
        // Giữ từ 0.05 m/s, chỉ chốt lại khi bị xô mạnh hoặc IMU nhảy; dừng < 2.5 s chỉ tạm dừng hold.
        p = heading_hold::ApproachParams(t.heading_hold_max_yaw);
        approach_hold_s_ += spec::kLoopDt;
    }
    heading_hold_.current().Apply(p, cmd_vx_, cmd_vy_, YawFromQuat(rs.quat), rs.gyro.z(), spec::kLoopDt, cmd_yaw_);
}

PolicyController* Application::LocomotionFor(LocoMode mode) const {
    if (mode == LocoMode::kTeleop && teleop_ctrl_) return teleop_ctrl_.get();
    return walk_ctrl_.get();
}

const char* Application::LocoModeName(LocoMode mode) {
    return mode == LocoMode::kTeleop ? "DI BO X" : "DI BO A";
}

void Application::EnterLocomotion(LocoMode mode) {
    loco_swap_pending_ = false;
    loco_mode_ = mode;
    locomotion_ = LocomotionFor(mode);
    std::cout << "[Application] Activating LOCOMOTION (" << LocoModeName(mode) << ", policy '"
              << (mode == LocoMode::kTeleop ? teleop_policy_label_ : walk_policy_label_)
              << "').\n";
    ActivatePolicy(locomotion_);
    state_ = AppState::kLocomotion;
    const std::string& voice = mode == LocoMode::kTeleop && !tuning_.voice_locomotion_teleop.empty()
        ? tuning_.voice_locomotion_teleop : tuning_.voice_locomotion;
    music_.Say(voice, tuning_.voice_volume, tuning_.voice_speaker_id);
}

void Application::RequestLocoMode(LocoMode mode) {
    if (loco_swap_pending_) {
        if (mode == loco_mode_) CancelLocoModeSwap("nguoi lai giu che do hien tai");
        return;
    }
    if (mode == loco_mode_) {
        std::cout << "[Application] Da o che do " << LocoModeName(mode) << ".\n";
        return;
    }
    if (announcing_ || pending_action_ != PendingAction::kNone) {
        std::cout << "[Application] Doi che do bi chan: dang cho dance/tu the.\n";
        return;
    }
    loco_swap_pending_ = true;
    loco_swap_target_ = mode;
    loco_swap_timer_s_ = 0.0f;
    loco_swap_still_s_ = 0.0f;
    input_.ZeroVelocity();
    // Đổi policy: nhả quyền ngay để tay thu về theo đường handover H4 sẵn có.
    if (teleop_runtime_on_)
        SetTeleopArmed(false, "doi policy locomotion");
    std::cout << "[Application] Doi che do " << LocoModeName(loco_mode_) << " -> "
              << LocoModeName(mode) << ": dung yen, cho tay thu va gait STAND on dinh...\n";
}

void Application::CancelLocoModeSwap(const char* why) {
    if (!loco_swap_pending_) return;
    loco_swap_pending_ = false;
    loco_swap_still_s_ = 0.0f;
    std::cout << "[Application] Huy doi che do (" << why << "), giu "
              << LocoModeName(loco_mode_) << ".\n";
}

// Đổi nóng chỉ khi: thân trên đã nhả hết (gesture/teleop/history H4), và — nếu hai
// chế độ dùng hai policy khác nhau — robot đứng yên ổn định liên tục
// policy_swap_dwell_s (gait STAND + stable với armfree gait-H4; chỉ stable với U4/U5). Policy mới được Reset
// (history sạch) và blend từ target vừa gửi như mọi lần ActivatePolicy.
void Application::AdvanceLocoModeSwap(const RobotState& rs) {
    loco_swap_timer_s_ += spec::kLoopDt;
    if (loco_swap_timer_s_ > tuning_.policy_swap_timeout_s) {
        CancelLocoModeSwap("qua policy_swap_timeout_s, robot chua dung yen");
        return;
    }
    if (teleop_runtime_on_)
        SetTeleopArmed(false, "doi policy locomotion");

    PolicyController* next = LocomotionFor(loco_swap_target_);
    const bool same_ctrl = next == locomotion_;
    const bool upper_idle = arm_gesture_.Idle() && gesture_history_release_s_ <= 0.0f &&
                            StreamWeight() <= 0.0f && h4_history_release_s_ <= 0.0f &&
                            h4_head_release_s_ <= 0.0f && !waist_.Owned();
    bool stable = rs.gyro.norm() <= tuning_.gait_stability_gyro_norm &&
                  JointVelocityRms(rs) <= tuning_.gait_stability_joint_velocity_rms;
    if (const GaitModeScheduler* fsm = GaitFsmOf(locomotion_)) {
        // Flat-Plus gait (armfree) swaps from STAND as designed. A WB-legs gait policy
        // (U4/U5) only needs its stability filter: its STAND also requires tilt <= 5 deg
        // (training contract of the one-hot), and U5 stood still at 6-10 deg pitch on
        // hardware (2026-10-29), so the way back to the walk policy never opened.
        const bool needs_stand = dynamic_cast<const FlatPlusGaitController*>(locomotion_) != nullptr;
        stable = stable && fsm->stable() && (!needs_stand || fsm->mode() == GaitMode::Stand);
    }
    // Multigait swaps only from a quiet two-foot STAND without pending recovery.
    if (const auto* multigait = dynamic_cast<const MultiGaitV2573Controller*>(locomotion_))
        stable = stable && multigait->StandReady();
    const bool ready = upper_idle && (same_ctrl || stable);
    loco_swap_still_s_ = ready ? loco_swap_still_s_ + spec::kLoopDt : 0.0f;
    const float dwell = same_ctrl ? 0.0f : tuning_.policy_swap_dwell_s;
    if (!ready || loco_swap_still_s_ < dwell) return;

    const LocoMode from = loco_mode_;
    loco_swap_pending_ = false;
    loco_mode_ = loco_swap_target_;
    if (!same_ctrl) {
        locomotion_ = next;
        ActivatePolicy(next);
    }
    std::cout << "[Application] Da doi che do " << LocoModeName(from) << " -> "
              << LocoModeName(loco_mode_) << " sau " << loco_swap_timer_s_ << "s"
              << (same_ctrl ? " (chung policy)" : " (policy moi, history reset)") << ".\n";
    const std::string& voice = loco_mode_ == LocoMode::kTeleop && !tuning_.voice_locomotion_teleop.empty()
        ? tuning_.voice_locomotion_teleop : tuning_.voice_locomotion;
    music_.Say(voice, tuning_.voice_volume, tuning_.voice_speaker_id);
}

void Application::RunPolicy(const InputCommand& cmd) {
    const RobotState& rs = estimator_.state();

    int worst_j = -1;
    float max_dq = MaxJointSpeed(rs, worst_j);
    std::vector<std::string> reasons;
    if (!CheckMotionPose()) return;
    if (!tuning_.state_motion_guard && fall_detector_.Check(rs.projected_gravity, rs.gyro, max_dq, worst_j, reasons,
                             state_ != AppState::kMimic || tuning_.DanceTiltGuard(pending_dance_key_))) {
        std::cout << "\n[Application] Fall detected!\n";
        for (const auto& r : reasons) std::cout << "  - " << r << "\n";
        EnterIdle("Fall detected - triggering damping");
        return;
    }

    const bool holding = announcing_ || pending_action_ != PendingAction::kNone ||
                         loco_swap_pending_;
    const PolicyOverlayCaps caps = PolicyCaps();
    const float move_intent = std::sqrt(cmd.vx * cmd.vx + cmd.vy * cmd.vy +
                                        cmd.yaw * cmd.yaw);
    const bool history_gesture_move_requested = caps.history_gesture &&
        move_intent > tuning_.gesture_history_move_threshold;
    const bool history_gesture_ready =
        UpdateHistoryGestureDwell(rs, caps.history_gesture, history_gesture_move_requested);
    const float search_move_intent = UpdateBaseCommand(cmd, caps, holding);
    const bool autonomous_base_requested =
        search_move_intent > tuning_.gesture_history_move_threshold;

    // Giữ hướng khi đi thẳng: có thể ghi đè cmd_yaw_ bằng lệnh sửa (no-op nếu tắt).
    ApplyHeadingHold(rs);
    UpdateWaist(cmd, rs, holding);

    const UpperBodyCommand ub = UpdateUpperBody(
        cmd, rs, caps, holding, move_intent,
        history_gesture_ready, history_gesture_move_requested,
        autonomous_base_requested);

    if (tick_ % spec::kPolicyDecimation == 0 && !StepPolicy(rs, caps, ub)) return;

    // Ramp gain khi bàn giao vào MIMIC: ngay lúc soft-start giữ CHÂN cứng như tư thế
    // đứng (hip/knee stand_kp=200, ankle return_kp_ankle=120) rồi nhả dần về gain policy
    // (ankle 40, hip/knee 100) theo tiến độ warmup. Tránh cổ chân quá mềm đúng lúc
    // reference vừa kéo ankle vừa dạng chân ra => hết bập bênh ở bài đứng dạng/nhón (xexe).
    // Xuất phát từ return_gains_kp_ (KHÔNG phải stand_gains_kp_) để nối liền với
    // kReturningToDefault ngay trước đó -> cổ chân không có bậc nhảy ở ranh giới 2 state.
    // Tra cứu MỘT lần bằng find(): map::operator[] sẽ chèn unique_ptr rỗng nếu key
    // biến mất rồi deref null ngay trong vòng 500Hz.
    MimicController* mimic = nullptr;
    if (state_ == AppState::kMimic) {
        auto mit = mimics_.find(pending_dance_key_);
        if (mit == mimics_.end() || !mit->second) {
            EnterIdle("Dance " + std::to_string(pending_dance_key_) +
                      " biến mất giữa chừng");
            return;
        }
        mimic = mit->second.get();
    }
    std::array<float, spec::kNumJoints> kp_eff = active_->kp();
    std::array<float, spec::kNumJoints> kd_eff = active_->kd();
    ShapeMimicTarget(mimic, kp_eff, kd_eff);

    UpdateGestureHandover(rs, caps.gesture, ub.use_teleop);

    std::array<float, spec::kNumJoints> send_q = ai_target_q_;
    // H4 teleop and gestures both mask each 83-D history frame before packing.
    // ArmsFromReference (U10): nguồn thân trên chỉ cấp tham chiếu tay (trộn trên default
    // tay) cho policy step kế; target tay gửi đi là của policy, không bị ghi đè.
    const bool arms_from_reference = active_->ArmsFromReference();
    if (arms_from_reference) arm_desired_q_ = active_->default_q();
    std::array<float, spec::kNumJoints>& overlay_q = arms_from_reference ? arm_desired_q_ : send_q;
    if (ub.active && (caps.gesture || caps.h4)) {
        if (ub.use_teleop) (ub.use_assist ? assist_ : teleop_).BlendInto(overlay_q);
        else               arm_gesture_.BlendInto(overlay_q);
    }
    if (waist_.Owned()) send_q[spec::kWaistYawPolicyIdx] = waist_.Target();
    if (tuning_.state_motion_guard) {
        const auto finite = [](const auto& values) {
            return std::all_of(values.begin(), values.end(), [](float x) { return std::isfinite(x); });
        };
        if (!finite(send_q) || !finite(kp_eff) || !finite(kd_eff) ||
            (ub.head.valid && (!std::isfinite(ub.head.yaw) || !std::isfinite(ub.head.pitch) ||
                               !std::isfinite(ub.head.max_rate_rad_s)))) {
            StopForMotionFault("invalid_command"); return;
        }
    }
    // Trần vận tốc/gia tốc tay khi teleop/gesture cầm tay (U10 đã lọc trong policy).
    if (state_ == AppState::kLocomotion && !arms_from_reference)
        arm_overlay_limiter_.Process(send_q, ub.active && (caps.gesture || caps.h4), tick_,
                                     spec::kLoopDt);
    sender_.Send(send_q, kp_eff, kd_eff,
                 tuning_.policy_rate_limit, rs.mode_machine, ub.head);

    UpdateMimicLifecycle(mimic, rs);
}

Application::PolicyOverlayCaps Application::PolicyCaps() const {
    const bool legacy_arm_overlay_supported = locomotion_->SupportsArmOverlay();
    // Cả R2+A và R2+X đều nhận H4 khi bundle đang chạy qua artifact gate.
    const bool h4_overlay_supported = h4_teleop_approved_ &&
        locomotion_->SupportsH4TeleopOverlay();
    const bool history_gesture_contract = tuning_.gesture_history_enabled &&
        locomotion_->SupportsHistoryGestureOverlay();
    const bool direct_arm_gesture_supported =
        locomotion_->SupportsDirectArmGestureOverlay();
    const bool gesture_overlay_supported = legacy_arm_overlay_supported ||
        history_gesture_contract || direct_arm_gesture_supported;
    return {legacy_arm_overlay_supported, h4_overlay_supported,
            history_gesture_contract, gesture_overlay_supported};
}

// H4/gait: đếm thời gian đứng yên ổn định trước khi cho gesture bắt đầu.
bool Application::UpdateHistoryGestureDwell(const RobotState& rs,
                                            bool history_gesture_contract,
                                            bool history_gesture_move_requested) {
    bool history_gesture_ready = !history_gesture_contract;
    if (history_gesture_contract) {
        bool stable = rs.gyro.norm() <= tuning_.gait_stability_gyro_norm &&
                      JointVelocityRms(rs) <= tuning_.gait_stability_joint_velocity_rms;
        // Tay lái, tìm vật và đi tới đều qua cmd_*; robot còn bước thêm một lúc sau khi lệnh hết.
        bool stepping = history_gesture_move_requested || cmd_vx_ != 0.0f || cmd_vy_ != 0.0f || cmd_yaw_ != 0.0f;
        if (const GaitModeScheduler* fsm = GaitFsmOf(locomotion_)) {
            stable = stable && fsm->mode() == GaitMode::Stand && fsm->stable();
            stepping = stepping || fsm->mode() != GaitMode::Stand;
        }
        manner_ended_s_ = stepping ? kMannerLongAgoS
            : arm_gesture_.MannerActive() ? 0.0f : manner_ended_s_ + spec::kLoopDt;
        const bool still = !history_gesture_move_requested && stable;
        gesture_history_still_s_ = still
            ? std::min(tuning_.gesture_history_stand_dwell_s,
                       gesture_history_still_s_ + spec::kLoopDt)
            : 0.0f;
        history_gesture_ready = gesture_history_still_s_ >=
            tuning_.gesture_history_stand_dwell_s;

        // H4 có bốn frame. Sau khi tay thu xong, giữ base 80 ms để history
        // chỉ còn các frame không mask trước khi nhận lệnh di chuyển trở lại.
        if (!arm_gesture_.Idle()) {
            gesture_history_release_s_ = 4.0f * spec::kPolicyDt;
        } else if (gesture_history_release_s_ > 0.0f) {
            gesture_history_release_s_ = std::max(
                0.0f, gesture_history_release_s_ - spec::kLoopDt);
        }
    } else {
        gesture_history_still_s_ = 0.0f;
        gesture_history_release_s_ = 0.0f;
    }
    return history_gesture_ready;
}

// Đổi chủ lệnh đi bộ (tay lái <-> APV1): không mang hướng đã chốt của chủ cũ sang chủ mới.
void Application::OnWalkOwnerChange() {
    auto& hold = heading_hold_.approach();
    if (heading_hold_.approach_owns()) {
        approach_hold_s_ = 0.0f;
        hold.ClearCounts();
        return;
    }
    const auto& n = hold.counts();
    using heading_hold::Reset;
    std::cout << "[Application] Approach heading hold: owned_s=" << approach_hold_s_
              << " latch=" << n[static_cast<int>(Reset::kLatch)]
              << " gyro=" << n[static_cast<int>(Reset::kGyro)]
              << " jump=" << n[static_cast<int>(Reset::kJump)]
              << " steer=" << n[static_cast<int>(Reset::kSteer)]
              << " stop=" << n[static_cast<int>(Reset::kStop)] << std::endl;
}

// Lệnh vận tốc cho chân: chỉ theo cần analog khi locomotion không bị giữ.
float Application::UpdateBaseCommand(const InputCommand& cmd, const PolicyOverlayCaps& caps,
                                     bool holding) {
    const bool legacy_arm_overlay_supported = caps.legacy_arm;
    const bool h4_overlay_supported = caps.h4;
    const bool history_gesture_contract = caps.history_gesture;
    // Manual walking has priority over search yaw while START is active.
    const bool history_gesture_holds_base = history_gesture_contract &&
        (!arm_gesture_.Idle() || gesture_history_release_s_ > 0.0f);
    // Policy có FSM tự ramp (multigait) nhận lệnh cần thô, đúng như lúc train.
    const bool unshaped = locomotion_ && locomotion_->WantsUnshapedCommand();
    float requested_vx = unshaped ? cmd.target_vx : cmd.vx;
    float requested_vy = unshaped ? cmd.target_vy : cmd.vy;
    float requested_yaw = unshaped ? cmd.target_yaw : cmd.yaw;
    const bool manual_motion = std::abs(requested_vx) > .05f || std::abs(requested_vy) > .05f ||
                               std::abs(requested_yaw) > .05f;
    // Drain the search socket even while the mode refuses it (AssistModeAllowed), so a
    // queued packet cannot be replayed later.
    const bool search_yaw_applied = search_yaw_.Apply(
        requested_vx, requested_vy, requested_yaw, manual_motion,
        cmd.is_active && state_ == AppState::kLocomotion &&
            AssistModeAllowed() && !holding,
        cmd.want_emergency_stop);
    const float search_move_intent = search_yaw_applied ? std::abs(requested_yaw) : 0.0f;
    const bool teleop_locks_base = tuning_.teleop_lock_base && teleop_runtime_on_ &&
        (legacy_arm_overlay_supported || h4_overlay_supported);
    // APV1 is opt-in, zero-only by default. Preserve manual/START/history/
    // emergency gates; never create another LowCmd publisher.
    const bool approach_walking = approach_receiver_.Apply(requested_vx, requested_vy, requested_yaw,
        manual_motion,
        state_fresh_ && armed_.load() && cmd.is_active &&
            state_ == AppState::kLocomotion && AssistModeAllowed() &&
            !holding && !teleop_locks_base && !history_gesture_holds_base,
        cmd.want_emergency_stop);
    if (heading_hold_.SetOwner(approach_walking))
        OnWalkOwnerChange();
    if (state_ == AppState::kLocomotion && !holding && !teleop_locks_base &&
        !history_gesture_holds_base) {
        cmd_vx_ = requested_vx;
        cmd_vy_ = requested_vy;
        cmd_yaw_ = requested_yaw;
    } else {
        cmd_vx_ = cmd_vy_ = cmd_yaw_ = 0.0f;
    }
    return search_move_intent;
}

void Application::UpdateWaist(const InputCommand& cmd, const RobotState& rs, bool holding) {
    if (state_ != AppState::kLocomotion) {
        waist_.Drop();
        return;
    }
    // target_*: the raw stick, which stays visible while the velocity ramp is held at zero below.
    const bool stick = std::abs(cmd.vx) > .05f || std::abs(cmd.vy) > .05f || std::abs(cmd.yaw) > .05f ||
                       std::abs(cmd.target_vx) > 1e-3f || std::abs(cmd.target_vy) > 1e-3f ||
                       std::abs(cmd.target_yaw) > 1e-3f;
    const bool abort = stick || holding || teleop_runtime_on_ || cmd.want_teleop_toggle ||
                       !AssistModeAllowed() || !cmd.is_active ||
                       !input_.gamepad().InputActive() || !input_.gamepad().packet_valid();
    // Checked in simulation with the Flat-Plus gait contract only; legs-only policies (R2+X) are not.
    // Never twist the waist while an arm gesture/manner is still out or handing over.
    const bool may_start = active_ && active_->SupportsWaistYawOverlay() &&
        blend_alpha_ >= 1.0f && cmd_vx_ == 0.0f && cmd_vy_ == 0.0f && cmd_yaw_ == 0.0f &&
        arm_gesture_.Idle() && gesture_history_release_s_ <= 0.0f &&
        rs.gyro.norm() <= tuning_.gait_stability_gyro_norm &&
        JointVelocityRms(rs) <= tuning_.gait_stability_joint_velocity_rms;
    if (waist_.Update(rs.q[spec::kWaistYawPolicyIdx], may_start, abort, spec::kLoopDt)) {
        cmd_vx_ = cmd_vy_ = cmd_yaw_ = 0.0f;
        input_.ZeroVelocity();
    }
}

// Thân trên trong LOCOMOTION/MIMIC: chọn nguồn (teleop > gesture), cập nhật quyền,
// và trả mask/lean/head cho bước inference + gửi lệnh.
Application::UpperBodyCommand Application::UpdateUpperBody(
        const InputCommand& cmd, const RobotState& rs, const PolicyOverlayCaps& caps,
        bool holding, float move_intent, bool history_gesture_ready,
        bool history_gesture_move_requested, bool autonomous_base_requested) {
    const bool legacy_arm_overlay_supported = caps.legacy_arm;
    const bool h4_overlay_supported = caps.h4;
    const bool history_gesture_contract = caps.history_gesture;
    const bool gesture_overlay_supported = caps.gesture;
    // --- Thân trên: legacy 83-D dùng overlay; FlatPlus từ chối bằng capability. ---
    bool  ub_active = false;      // có override tay cho ctx/obs không
    bool  use_teleop = false;     // nguồn active là một stream H4/UDP (Quest hoặc trợ lý)?
    bool  use_assist = false;     // ... và stream đó là trợ lý tìm vật
    float ub_mask_keep = 1.0f, ub_lean = 0.0f;
    float ub_slot_grav = 0.0f, ub_slot_vx = 0.0f;   // bù riêng của slot đang phát
    HeadTarget head_tgt{};
    if (h4_overlay_supported)
        head_tgt.max_rate_rad_s = tuning_.teleop_head_rate_limit_rad_s;
    if (tuning_.gesture_enabled || tuning_.teleop_enabled) {
        // !holding: đang announce dance hoặc đang chờ settle để đổi trạng thái thì tay
        // phải thu về. Vung tay đúng cửa sổ HandleTransitions đo settle_gyro_max sẽ dịch
        // CoM ngay lúc đang quyết định có chuyển hay không.
        bool loco = (state_ == AppState::kLocomotion) && !holding;
        float gx = rs.projected_gravity.x(), gy = rs.projected_gravity.y();
        float tilt = std::sqrt(gx * gx + gy * gy);
        bool guard_bad = tilt > tuning_.gesture_guard_tilt ||
                         rs.gyro.norm() > tuning_.gesture_guard_gyro;

        const bool h4_operator_ready = state_fresh_ &&
            input_.gamepad().InputActive() && input_.gamepad().packet_valid();
        bool quest_authorized = h4_overlay_supported && teleop_runtime_on_ &&
            teleop_.H4Authorized();
        // Trợ lý tìm vật: cổng riêng, không cần START (xem UpperBodyArbitration.hpp).
        bool assist_authorized = h4_overlay_supported && tuning_.assist_enabled &&
            assist_.H4Authorized();
        if (h4_overlay_supported && (!loco || guard_bad || !h4_operator_ready)) {
            teleop_.BeginH4Session();
            assist_.BeginH4Session();
            quest_authorized = false;
            assist_authorized = false;
        }
        const UpperBodyStreamGrant stream_grant = ArbitrateUpperBodyStreams(
            {quest_authorized, assist_authorized, loco && !guard_bad && h4_operator_ready,
             arm_gesture_.Idle(), teleop_.Weight(), assist_.Weight()});
        // Bất kỳ stream nào đã bắt tay H4 đều lấy tay khỏi gesture (gesture thu trước).
        const bool h4_packet_authorized = quest_authorized || assist_authorized;
        if (h4_packet_authorized && !arm_gesture_.Idle())
            arm_gesture_.RetractSafety();

        // Truyền cả điều kiện mất quyền vào Update: weight của teleop tự ramp về 0 theo
        // teleop_retract_s. Nếu chỉ tắt use_teleop mà vẫn báo armed=true thì weight đứng
        // nguyên ~1 và BlendInto ngừng đột ngột -> tay GIẬT về tư thế policy.
        if (tuning_.teleop_enabled && (legacy_arm_overlay_supported || h4_overlay_supported)) {
            const bool legacy_grant = legacy_arm_overlay_supported && teleop_runtime_on_;
            teleop_.Update(spec::kLoopDt,
                           (legacy_grant || stream_grant.quest) && loco && !guard_bad,
                           h4_overlay_supported);
        }
        // Mất quyền (Quest chen vào, rời LOCOMOTION, nghiêng...) -> weight tự ramp về 0.
        if (tuning_.assist_enabled)
            assist_.Update(spec::kLoopDt, h4_overlay_supported && stream_grant.assist,
                           /*require_explicit_deadman=*/true);
        if (h4_overlay_supported) {
            if (StreamWeight() > 0.0f)
                h4_history_release_s_ = 4.0f * spec::kPolicyDt;
            else if (h4_history_release_s_ > 0.0f)
                h4_history_release_s_ = std::max(0.0f,
                    h4_history_release_s_ - spec::kLoopDt);
            if (teleop_.HeadValid() || assist_.HeadValid())
                h4_head_release_s_ =
                    std::max(tuning_.teleop_head_yaw_max,
                             tuning_.teleop_head_pitch_max) /
                    tuning_.teleop_head_rate_limit_rad_s + 0.1f;
            else if (h4_head_release_s_ > 0.0f)
                h4_head_release_s_ = std::max(0.0f,
                    h4_head_release_s_ - spec::kLoopDt);
        }
        // ARMED mà không có nguồn UDP -> cảnh báo MỘT lần, tránh hiểu nhầm là hỏng nút.
        if (teleop_runtime_on_ && !teleop_no_source_warned_ && !teleop_.Active()) {
            const float armed_s = std::chrono::duration<float>(
                std::chrono::steady_clock::now() - teleop_armed_at_).count();
            if (armed_s > kTeleopNoSourceWarnS) {
                teleop_no_source_warned_ = true;
                std::cout << "[Teleop] ĐANG BẬT nhưng chưa nhận gói UDP nào ở cổng "
                          << tuning_.teleop_udp_port << " sau " << kTeleopNoSourceWarnS
                          << "s — kiểm tra bộ phát (scripts/teleop_send_test.py).\n";
            }
        }
        const bool use_quest = tuning_.teleop_enabled && teleop_.Active() &&
            ((legacy_arm_overlay_supported && teleop_runtime_on_ && loco && !guard_bad) ||
             (h4_overlay_supported && teleop_runtime_on_ && state_ == AppState::kLocomotion));
        use_assist = !use_quest && tuning_.assist_enabled && h4_overlay_supported &&
            state_ == AppState::kLocomotion && assist_.Active();
        use_teleop = use_quest || use_assist;
        const float block_at = std::max(0.0f, tuning_.gesture_voice_move_threshold);
        const float resume_below = std::clamp(
            tuning_.gesture_voice_resume_threshold, 0.0f, block_at);
        if (move_intent > block_at) {
            voice_gesture_movement_blocked_ = true;
            voice_gesture_still_s_ = 0.0f;
        } else if (voice_gesture_movement_blocked_) {
            if (move_intent < resume_below) {
                voice_gesture_still_s_ += spec::kLoopDt;
                if (voice_gesture_still_s_ >=
                    std::max(0.0f, tuning_.gesture_voice_resume_delay_s)) {
                    voice_gesture_movement_blocked_ = false;
                    voice_gesture_still_s_ = 0.0f;
                }
            } else {
                voice_gesture_still_s_ = 0.0f;
            }
        }

        // Gesture chỉ còn quyền overlay khi đang ở locomotion, policy hỗ trợ tay,
        // và teleop chưa chiếm quyền. Các state không gọi BlendInto thì phải xóa
        // gesture, nếu không nó sẽ giữ pose cũ và tái xuất hiện sau khi đổi mode.
        // Khi an toàn, nút tay cầm và voice-auto dùng chung player; nút tay cầm có thể
        // thay gesture trong lúc voice đang nói mà không trigger lại mỗi tick.
        const bool gesture_can_overlay = loco && gesture_overlay_supported &&
            !use_teleop && !h4_packet_authorized;
        PollVoiceManner();   // mỗi tick, để sau khi đi không còn trạng thái cũ
        const bool battery_low = tuning_.battery_monitor_enabled &&
            battery_.Fresh(tuning_.battery_stale_s) && battery_.Soc() <= tuning_.battery_warn_pct;
        const bool voice_motion_blocked = voice_gesture_movement_blocked_ || autonomous_base_requested ||
            waist_.Owned() || waist_.Wanted() || battery_low;
        ProcessVoiceGestureOwnerRequest(
            gesture_can_overlay, guard_bad,
            !history_gesture_contract || history_gesture_ready,
            history_gesture_move_requested,
            use_teleop || h4_packet_authorized);
        if (!gesture_can_overlay) {
            // Báo có tiếng khi nuốt một cú double-click, tránh bị hiểu là hỏng nút.
            if (cmd.want_gesture)
                std::cout << "[Gesture] bỏ qua slot " << cmd.want_gesture << " — "
                          << (guard_bad      ? "robot đang nghiêng/lắc"
                              : (use_teleop || h4_packet_authorized) ? "teleop đang giữ tay"
                              : !loco        ? "không ở LOCOMOTION (hoặc đang chuyển trạng thái)"
                              : history_gesture_move_requested ? "có lệnh di chuyển, đang thu tay"
                                             : "nguồn thân trên chưa sẵn sàng")
                          << ".\n";
            if (loco && gesture_overlay_supported && h4_packet_authorized) {
                // H4 waits for Idle() above. Keep rendering the bounded return
                // and measured handover before granting the incoming stream.
                // Cancel() here would drop the arm target straight to policy.
                arm_gesture_.RetractSafety();
            } else {
                arm_gesture_.Cancel();
            }
        } else if (guard_bad || h4_history_release_s_ > 0.0f ||
                   h4_head_release_s_ > 0.0f || history_gesture_move_requested ||
                   autonomous_base_requested || waist_.Wanted()) {
            // Guard, lệnh di chuyển, yêu cầu xoay thân/eo hoặc H4 handover yêu cầu thu an toàn.
            // Lệnh lặp mỗi tick phải idempotent để không reset tiến độ quỹ đạo return.
            arm_gesture_.RetractSafety();
        // Sau khi gesture đã bắt đầu, vẫn cho phép nút/voice yêu cầu thu hoặc
        // đổi gesture. Cửa đứng-yên chỉ chặn lần BẮT ĐẦU từ trạng thái idle.
        } else if (!history_gesture_contract || history_gesture_ready || !arm_gesture_.Idle()) {
            HandleVoiceGesture(voice_motion_blocked);
            HandleGestureTrigger(cmd);
        } else if (cmd.want_gesture) {
            std::cout << "[Gesture] bỏ qua slot " << cmd.want_gesture
                      << " — H4/gait chưa đứng ổn định đủ "
                      << tuning_.gesture_history_stand_dwell_s << "s.\n";
        }
        // Nếu thân còn đang bị kích thích thì giữ target thu hiện tại. Đây chỉ
        // điều tiết overlay tay; chân vẫn hoàn toàn do policy locomotion quyết định.
        arm_gesture_.SetReturnPaused(
            rs.gyro.norm() > tuning_.gesture_return_pause_gyro_norm);
        arm_gesture_.Update(spec::kLoopDt);

        // Nhìn theo người chỉ khi đứng nói chuyện. Đi, tìm, chỉ, xoay eo, Quest, nghiêng: đầu về thẳng hoặc theo nguồn kia.
        if (use_teleop) {
            gaze_head_.Reset();
        } else {
            gaze_head_.Update(voice_gaze_ && voice_gesture_auto_enabled_ && gesture_can_overlay && !guard_bad &&
                                  !voice_motion_blocked && !history_gesture_move_requested &&
                                  h4_history_release_s_ <= 0.0f && h4_head_release_s_ <= 0.0f,
                              std::clamp(voice_gaze_yaw_, spec::kHeadYawMin, spec::kHeadYawMax),
                              std::clamp(voice_gaze_pitch_, spec::kHeadPitchMin, spec::kHeadPitchMax),
                              spec::kLoopDt);
        }

        if (use_teleop) {
            TeleopReceiver& stream = use_assist ? assist_ : teleop_;
            // Head-only packets may own the head but must not mask/override arms.
            if (stream.ArmValid()) {
                ub_active = true;
                ub_mask_keep = 1.0f - stream.Weight();
                ub_lean = stream.LeanPitchProxy();
            }
            if (stream.HeadValid())
                head_tgt = {true, stream.HeadYaw(), stream.HeadPitch(),
                            tuning_.teleop_head_rate_limit_rad_s};
        } else if (loco && gesture_overlay_supported && arm_gesture_.Active()) {
            ub_active = true;
            ub_mask_keep = 1.0f - arm_gesture_.ArmWeight();
            ub_lean = arm_gesture_.LeanPitchProxy();
            // Bù riêng của slot: nhân weight -> lên/xuống cùng nhịp blend-in và
            // retract, không nhảy bậc lúc vừa bấm. Weight=0 -> bias=0 tuyệt đối.
            if (legacy_arm_overlay_supported) {
                const int slot = tuning_.GestureSlotIndex(arm_gesture_.ActiveName());
                if (slot >= 0) {
                    const float w = arm_gesture_.Weight();
                    const float trim_deg = std::clamp(tuning_.gesture_slot_trim_deg[slot],
                                                      -Tuning::kGestureTrimDegMax,
                                                      Tuning::kGestureTrimDegMax);
                    const float vx_bias = std::clamp(tuning_.gesture_slot_vx_bias[slot],
                                                     -Tuning::kGestureVxBiasMax,
                                                     Tuning::kGestureVxBiasMax);
                    ub_slot_grav = std::sin(trim_deg * static_cast<float>(M_PI) / 180.0f) * w;
                    ub_slot_vx   = vx_bias * w;
                }
            }
        }
        // Cái gật, cái lắc hoặc động tác được ra lệnh cộng thêm vào hướng đang nhìn. Đầu của các clip nói chuyện
        // thường thì bỏ: chúng quay đầu đi khỏi người đối diện.
        const bool clip_head = !use_teleop && loco && gesture_overlay_supported && arm_gesture_.HeadActive() &&
            (!arm_gesture_.MannerActive() || VoiceMannerScheduler::MovesHead(arm_gesture_.ActiveName()));
        if (!use_teleop && (clip_head || gaze_head_.Active())) {
            // Các NPZ gesture hiện hữu được record theo thứ tự IDL vật lý
            // [pitch(29), yaw(30)]. Đổi sang HeadTarget ngữ nghĩa
            // [yaw, pitch] tại đúng một biên để giữ nguyên chuyển động cũ.
            const auto head = clip_head ? arm_gesture_.ReferenceHead()
                                        : std::array<float, ArmGesturePlayer::kNumHead>{};
            head_tgt = {
                true,
                std::clamp(gaze_head_.Yaw() + head[1], -tuning_.gesture_head_yaw_max,
                           tuning_.gesture_head_yaw_max),
                std::clamp(gaze_head_.Pitch() + head[0], -tuning_.gesture_head_pitch_max,
                           tuning_.gesture_head_pitch_max),
                tuning_.gesture_head_rate_limit_rad_s,
            };
        }
    }
    return {ub_active, use_teleop, ub_mask_keep, ub_lean, ub_slot_grav, ub_slot_vx, head_tgt,
            use_assist};
}

// Một bước policy (mỗi kPolicyDecimation tick). false = đã EnterIdle vì ONNX lỗi.
bool Application::StepPolicy(const RobotState& rs, const PolicyOverlayCaps& caps,
                             const UpperBodyCommand& ub) {
    const bool legacy_arm_overlay_supported = caps.legacy_arm;
    const bool h4_overlay_supported = caps.h4;
    const bool gesture_overlay_supported = caps.gesture;
    const bool  ub_active = ub.active;
    const float ub_mask_keep = ub.mask_keep, ub_lean = ub.lean;
    const float ub_slot_grav = ub.slot_grav, ub_slot_vx = ub.slot_vx;
    float cmd_norm = std::sqrt(cmd_vx_ * cmd_vx_ + cmd_vy_ * cmd_vy_ +
                               cmd_yaw_ * cmd_yaw_);
    ControlContext ctx{rs, cmd_vx_, cmd_vy_, cmd_yaw_, gait_.PhaseObs(cmd_norm)};
    if (active_->ArmsFromReference()) {
        std::copy(arm_desired_q_.begin() + 14, arm_desired_q_.end(), ctx.arm_desired.begin());
        ctx.arm_desired_valid = true;
        ctx.arm_authority = ub_active ? tuning_.armres_authority_overlay
                                      : tuning_.armres_authority_idle;
    }
    ctx.waist_yaw_hidden = waist_.Owned();
    if (ub_active && (gesture_overlay_supported || h4_overlay_supported)) {
        // H4/gait mask frame 83-D before history. Feedforward balance stays
        // legacy-only until it has its own acceptance evidence.
        ctx.arm_override_active = true;
        ctx.arm_mask_keep = ub_mask_keep;
        if (legacy_arm_overlay_supported) {
            ctx.gravity_x_bias = tuning_.gesture_balance_kg * ub_lean + ub_slot_grav;
            ctx.cmd_vx_bias    = tuning_.gesture_balance_kv * ub_lean + ub_slot_vx;
        }
    }
    try {
        ai_target_q_ = active_->Step(ctx);
    } catch (const std::exception& e) {
        std::cerr << "\n[FATAL] ONNX inference failed in " << active_->Name() << ": "
                  << e.what() << "\n";
        if (tuning_.state_motion_guard) StopForMotionFault("inference_failure");
        else EnterIdle("ONNX inference failure - triggering damping");
        return false;
    } catch (...) {
        std::cerr << "\n[FATAL] Unknown ONNX inference failure in " << active_->Name()
                  << "\n";
        if (tuning_.state_motion_guard) StopForMotionFault("inference_failure");
        else EnterIdle("Unknown ONNX inference failure - triggering damping");
        return false;
    }

    if (tuning_.state_motion_guard) {
        if (active_->infer_fault()) { StopForMotionFault("invalid_action"); return false; }
        if (!std::all_of(ai_target_q_.begin(), ai_target_q_.end(), [](float x) { return std::isfinite(x); })) {
            StopForMotionFault("invalid_command"); return false;
        }
        // Reference validity must be checked before publishing, but orientation
        // debounce uses the previous commanded reference, as in the simulator.
        if (const auto* mimic = dynamic_cast<const MimicController*>(active_)) {
            if (!motion_safety::ValidQuat(mimic->TelemetryReferenceTorsoWorld())) {
                StopForMotionFault("invalid_reference"); return false;
            }
        }
    }
    if (blend_alpha_ < 1.0f) {
        blend_alpha_ = std::min(1.0f, blend_alpha_ + spec::kPolicyDt / blend_duration_s_);
        for (int i = 0; i < spec::kNumJoints; ++i) {
            ai_target_q_[i] = (1.0f - blend_alpha_) * blend_start_q_[i] +
                               blend_alpha_ * ai_target_q_[i];
        }
    }
    return true;
}

// MIMIC: ramp gain từ return gains, transition v2 và recovery cooldown trên ai_target_q_.
void Application::ShapeMimicTarget(MimicController* mimic,
                                   std::array<float, spec::kNumJoints>& kp_eff,
                                   std::array<float, spec::kNumJoints>& kd_eff) {
    if (mimic) {
        float wp = mimic->WarmupProgress();
        float g  = wp * wp * (3.0f - 2.0f * wp);   // smoothstep 0->1 theo warmup
        // Ankle (khớp yếu nhất) tụt gain CHẬM hơn: giữ ~return_kp_ankle gần hết warmup,
        // chỉ nhả về 40 ở đoạn cuối => hết bập bênh trong lúc soft-start.
        float g_ank = g * g * g;
        for (int i = 0; i < spec::kNumJoints; ++i) {
            bool is_ankle = (i == 4 || i == 5 || i == 10 || i == 11);
            float gi = is_ankle ? g_ank : g;
            kp_eff[i] = (1.0f - gi) * return_gains_kp_[i] + gi * kp_eff[i];
            kd_eff[i] = (1.0f - gi) * stand_gains_kd_[i] + gi * kd_eff[i];
        }
    }
    if (mimic && !dance_stopping_ && mimic->TransitionV2Enabled()) {
        // Keep the joint-space reference trajectory as the command during soft-start.
        // The actor is mixed in only as the reference reaches the selected
        // entry frame, so ONNX output cannot create a first-frame target jump.
        const float u = mimic->WarmupProgress();
        const float actor_w = u * u * (3.0f - 2.0f * u);
        if (actor_w < 1.0f) {
            const auto& entry_ref = mimic->TelemetryReferenceQ();
            for (int i = 0; i < spec::kNumJoints; ++i) {
                ai_target_q_[i] = (1.0f - actor_w) * entry_ref[i]
                    + actor_w * ai_target_q_[i];
            }
        }
    }
    if (mimic && dance_stopping_) {
        // Keep the actor's stabilizing target during the normal cooldown. If
        // it remains outside the q/dq gate after max_s, blend it gradually
        // toward the measured-to-stand reference instead of locking or making
        // a target step.
        const float recovery_s = std::max(0.5f, tuning_.mimic_cooldown_s);
        const float recovery_u = std::clamp(
            (mimic->CooldownElapsedS() - tuning_.mimic_handover_max_s)
                / recovery_s,
            0.0f, 1.0f);
        const float recovery_w = recovery_u * recovery_u
            * (3.0f - 2.0f * recovery_u);
        if (recovery_w > 0.0f) {
            const auto& stand_ref = mimic->CooldownReferencePosition();
            for (int i = 0; i < spec::kNumJoints; ++i) {
                ai_target_q_[i] = (1.0f - recovery_w) * ai_target_q_[i]
                    + recovery_w * stand_ref[i];
            }
        }
    }
}

void Application::UpdateGestureHandover(const RobotState& rs, bool gesture_overlay_supported,
                                        bool use_teleop) {
    // Ghi đè góc khớp tay từ nguồn active (teleop/gesture) trên BẢN SAO mỗi tick
    // (tránh trộn chồng tích luỹ); ai_target_q_ thô giữ nguyên cho lần blend kế.
    // Head teleop ưu tiên; nếu không có teleop, gesture head_pos truyền xuống sender.
    // invalid -> giữ 0. NO-OP với NPZ không có head_pos.
    // Sau pha return, tiếp tục giữ overlay ở weight=0 cho tới khi target policy,
    // tay đo thực và IMU cùng ổn định đủ dwell. Nhờ vậy việc mở lại history/H4
    // không tạo một bước target_q ở frame nhả quyền.
    if (gesture_overlay_supported && !use_teleop && arm_gesture_.HandoverPending()) {
        float arm_dq_sq = 0.0f;
        float max_arm_target_error = 0.0f;
        for (int joint = ArmGesturePlayer::kArmBegin;
             joint < ArmGesturePlayer::kArmBegin + ArmGesturePlayer::kNumArm; ++joint) {
            const float measured_q = rs.q[joint];
            const float measured_dq = rs.dq[joint];
            arm_dq_sq += measured_dq * measured_dq;
            max_arm_target_error = std::max(max_arm_target_error,
                                            std::fabs(measured_q - ai_target_q_[joint]));
        }
        const float gx = rs.projected_gravity.x(), gy = rs.projected_gravity.y();
        const float tilt = std::sqrt(gx * gx + gy * gy);
        const float gyro_norm = rs.gyro.norm();
        const float arm_dq_rms = std::sqrt(
            arm_dq_sq / static_cast<float>(ArmGesturePlayer::kNumArm));
        // ArmsFromReference: gesture thu về tham chiếu default; target policy có thêm
        // residual (<= g x arm_residual_rad) nên không phải đích để so.
        const bool policy_target_matches = arm_gesture_.HandoverMatches(
            active_->ArmsFromReference() ? active_->default_q() : ai_target_q_,
            tuning_.gesture_handover_position_tol_rad,
            tuning_.gesture_handover_arm_dq_rms);
        const bool measured_position_matches =
            max_arm_target_error <= tuning_.gesture_handover_measured_position_tol_rad;
        gesture_handover_log_s_ += spec::kLoopDt;
        if (gesture_handover_log_s_ >= 1.0f) {
            gesture_handover_log_s_ = 0.0f;
            std::cout << "[Gesture] handover wait policy=" << (policy_target_matches ? 1 : 0)
                      << " measured=" << (measured_position_matches ? 1 : 0)
                      << " q_err=" << max_arm_target_error
                      << " arm_dq_rms=" << arm_dq_rms
                      << " tilt=" << tilt << " gyro=" << gyro_norm << "\n";
        }
        const bool steady = gesture_handover_guard_.Advance(
            policy_target_matches && measured_position_matches, arm_dq_rms, tilt, gyro_norm,
            tuning_.gesture_handover_arm_dq_rms, tuning_.gesture_handover_tilt_rad,
            tuning_.gesture_handover_gyro_norm, spec::kLoopDt);
        if (arm_gesture_.MannerActive()) {
            if (steady || gesture_handover_guard_.StableForS() >= tuning_.gesture_manner_handover_dwell_s)
                arm_gesture_.ReleaseHandover();
        } else if (steady) {
            arm_gesture_.ReleaseHandover();
            std::cout << "[Gesture] Handover an toan sau "
                      << tuning_.gesture_handover_dwell_s << "s on dinh.\n";
        }
    } else {
        gesture_handover_guard_.Reset();
        gesture_handover_log_s_ = 0.0f;
    }
}

// MIMIC: bật nhạc sau soft-start, soft-stop khi hết bài, bàn giao về LOCOMOTION.
void Application::UpdateMimicLifecycle(MimicController* mimic, const RobotState& rs) {
    // Bật nhạc khi soft-start hoàn thành.
    // !dance_stopping_: không bật nhạc khi đang soft-stop (điệu đã kết thúc / bị huỷ).
    if (mimic && !music_started_ && !dance_stopping_ && mimic->WarmupDone()) {
        music_started_ = true;
        auto it = music_files_.find(pending_dance_key_);
        if (it != music_files_.end())
            music_.Play(it->second, tuning_.dance_volume[pending_dance_key_ - 1]);
        std::cout << "[Application] Soft-start done - DANCE " << pending_dance_key_ << " running.\n";
    }

    // A natural terminal HOME hold already does the return. Keep the legacy
    // cooldown for aborts, non-HOME references and any failed measured-state gate.
    if (mimic && !dance_stopping_ && tuning_.DanceHomeExit(pending_dance_key_)) {
        float reference_gap = 0.0f, measured_gap = 0.0f, max_dq = 0.0f;
        const auto& home = locomotion_->default_q();
        const auto& reference = mimic->TelemetryReferenceQ();
        for (int i = 0; i < spec::kNumJoints; ++i) {
            if (!std::isfinite(reference[i]) || !std::isfinite(rs.q[i]) ||
                !std::isfinite(rs.dq[i])) {
                measured_gap = std::numeric_limits<float>::infinity();
                break;
            }
            reference_gap = std::max(reference_gap, std::fabs(reference[i] - home[i]));
            measured_gap = std::max(measured_gap, std::fabs(rs.q[i] - home[i]));
            max_dq = std::max(max_dq, std::fabs(rs.dq[i]));
        }
        const float tilt_rad = std::acos(std::clamp(-rs.projected_gravity.z(), -1.0f, 1.0f));
        const bool quiet = HomeDanceExitReady(mimic->RemainingFrames(), reference_gap,
                                             measured_gap, tilt_rad, rs.gyro.norm(), max_dq);
        home_exit_quiet_s_ = quiet ? home_exit_quiet_s_ + spec::kLoopDt : 0.0f;
        if (mimic->IsFinished() && home_exit_quiet_s_ >= 0.15f) {
            std::cout << "[HomeExit] dance=" << pending_dance_key_
                      << " phase=" << mimic->TelemetryPhase()
                      << " quiet_s=" << home_exit_quiet_s_
                      << " ref_gap=" << reference_gap << " measured_gap=" << measured_gap
                      << " blend_s=" << tuning_.mimic_home_exit_blend_s
                      << "; handing over to LOCOMOTION.\n";
            music_.Stop();
            announcing_ = false;
            ActivatePolicy(locomotion_); // reset history and blend from the last sent target
            blend_duration_s_ = tuning_.mimic_home_exit_blend_s;
            state_ = AppState::kLocomotion;
            lock_block_timer_ = std::max(0.0f, tuning_.dance_abort_lock_block_s);
            return;
        }
    } else {
        home_exit_quiet_s_ = 0.0f;
    }

    // Soft-stop khi kết thúc điệu nhảy.
    if (mimic && mimic->IsFinished())
        BeginSoftStop("Dance finished");

    // Bàn giao cho locomotion khi robot ổn định sau cooldown.
    if (mimic && dance_stopping_) {
        float gx = rs.projected_gravity.x(), gy = rs.projected_gravity.y();
        float tilt = std::sqrt(gx * gx + gy * gy);
        float gyro_n = rs.gyro.norm();
        bool settled = tilt < tuning_.mimic_handover_tilt && gyro_n < tuning_.mimic_handover_gyro;
        const bool pose_ready = mimic->CooldownPoseReady(
            rs, tuning_.mimic_transition_exit_pos_tol,
            tuning_.mimic_transition_exit_dq_tol);
        const float cooldown_pos_err = mimic->CooldownMaxPositionError(rs);
        const float cooldown_max_dq = mimic->CooldownMaxJointSpeed(rs);
        const float cooldown_recovery_s = std::max(0.5f, tuning_.mimic_cooldown_s);
        const float cooldown_recovery_deadline =
            tuning_.mimic_handover_max_s + cooldown_recovery_s;
        const bool bounded_fallback =
            mimic->TransitionV2Enabled() && !pose_ready && settled && mimic->CooldownDone() &&
            mimic->CooldownReady(tuning_.mimic_handover_max_s) &&
            cooldown_pos_err <= tuning_.mimic_transition_fallback_pos_tol &&
            cooldown_max_dq <= tuning_.mimic_transition_fallback_dq_tol;
        // Legacy keeps its historical max-time fallback. Transition v2 is
        // fail-closed: a quiet torso is not enough if q/dq still show a squat
        // or a moving leg. A bounded fallback is allowed only after max_s and
        // is explicitly logged as degraded handover.
        const bool handover_ready =
            (settled && mimic->CooldownDone() &&
             mimic->CooldownReady(tuning_.mimic_handover_min_s) && pose_ready) ||
            (!mimic->TransitionV2Enabled() &&
             mimic->CooldownReady(tuning_.mimic_handover_max_s)) ||
            bounded_fallback;
        if (handover_ready) {
            std::cout << "[Application] Robot standing (tilt=" << tilt << ", gyro=" << gyro_n
                      << (settled ? ") settled" : ") CAP max_s reached");
            if (bounded_fallback) {
                std::cout << " [bounded fallback max_pos_err=" << cooldown_pos_err
                          << ", max_dq=" << cooldown_max_dq << "]";
            }
            std::cout << " - handing over to LOCOMOTION.\n";
            dance_stopping_ = false;
            ActivatePolicy(locomotion_);   // ActivatePolicy trả trim locomotion
            state_ = AppState::kLocomotion;
            lock_block_timer_ = std::max(0.0f, tuning_.dance_abort_lock_block_s);
        } else if (mimic->TransitionV2Enabled() &&
                   mimic->CooldownReady(cooldown_recovery_deadline) &&
                   settled && !pose_ready && !bounded_fallback &&
                   !mimic_handover_block_logged_) {
            std::cerr << "[Application] Transition v2 holds mimic cooldown past recovery window: "
                      << "pose gate not ready (tilt=" << tilt << ", gyro=" << gyro_n
                      << ", max_pos_err=" << cooldown_pos_err
                      << ", max_dq=" << cooldown_max_dq
                      << "). Entering STAND LOCK recovery instead of dumping to locomotion.\n";
            mimic_handover_block_logged_ = true;
            BeginStandUp(rs, /*warn_first=*/false);
            return;
        }
    }
}
