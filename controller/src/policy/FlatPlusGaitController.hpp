#pragma once

#include <array>
#include <cmath>
#include <iostream>
#include <string>

#include "FlatHistoryController.hpp"
#include "../gait/GaitModeScheduler.hpp"
#include "../gait/GaitScheduler.hpp"
#include "../gait/CommandGatedPhase.hpp"

// H4 history plus current STAND/WALK/W2S one-hot: 332 + 3 = 335D.
class FlatPlusGaitController final : public FlatHistoryController {
public:
    static constexpr int kObsSize = r1::history::kH4ActorDim + 3;

    FlatPlusGaitController()
        : FlatHistoryController(r1::history::kH4Steps,
                                "flat_plus_gait_h4_v1") {}
    ~FlatPlusGaitController() override = default;

    std::string Name() const override { return "FlatPlusGaitH4"; }
    bool SupportsHistoryGestureOverlay() const override { return true; }
    bool SupportsH4TeleopOverlay() const override { return true; }
    bool SupportsWaistYawOverlay() const override { return true; }

    void ConfigureGait(const GaitModeConfig& config,
                       float gait_period_s = spec::kGaitPeriodS,
                       const std::string& phase_source = "") {
        // Call-site dùng 0 làm "contract này không có chu kỳ cố định" rồi mới
        // ném ở Init. Chốt ngay đây để contract thêm về sau không phải tự khám
        // phá lại: controller này chia cho chu kỳ nên 0 là chia cho 0.
        if (!(gait_period_s > 0.0f) || !std::isfinite(gait_period_s))
            throw std::runtime_error(
                "FlatPlusGaitH4: gait_period_s phai duong va huu han, nhan duoc " +
                std::to_string(gait_period_s));
        gait_config_ = config;
        configured_period_s_ = gait_period_s;
        expected_phase_source_ = phase_source;
        gait_.Configure(config);
        gait_phase_.Configure(gait_period_s);
        command_phase_.Configure(gait_period_s);
    }

    const GaitModeScheduler& gait() const { return gait_; }
    bool stand_recovery_enabled() const { return stand_recovery_enabled_; }

protected:
    int ActorExtraDim() const override { return 3; }

    void ResetVariant() override {
        gait_.Reset();
        gait_phase_.Reset();
        command_phase_.Reset();
    }

    void PrepareObservationContext(ControlContext& ctx) override {
        const float command_linear_norm =
            std::hypot(ctx.cmd_vx, ctx.cmd_vy);
        const float command_yaw_abs = std::abs(ctx.cmd_yaw);
        const std::array<float, 3> gyro = {
            ctx.state.gyro_raw.x(), ctx.state.gyro_raw.y(), ctx.state.gyro_raw.z()};
        // Feed raw sensors to this contract's own signed-vector stability filter;
        // actor observation still uses the existing HB filtered state in obs83.
        const GaitMode previous_mode = gait_.mode();
        if (stand_recovery_enabled_) {
            const std::array<float, 3> projected_gravity = {
                ctx.state.projected_gravity.x(), ctx.state.projected_gravity.y(),
                ctx.state.projected_gravity.z()};
            gait_.Update(command_linear_norm, command_yaw_abs, gyro,
                         ctx.state.dq_raw, projected_gravity, spec::kPolicyDt);
            const bool previous_stand = previous_mode == GaitMode::Stand;
            const bool current_stand = gait_.mode() == GaitMode::Stand;
            if (command_phase_enabled_) {
                ctx.gait_phase = command_phase_.Next(
                    ctx.cmd_vx, ctx.cmd_vy, ctx.cmd_yaw);
            } else {
                gait_phase_.UpdateStandRecovery(
                    previous_stand, current_stand, spec::kPolicyDt);
                ctx.gait_phase = gait_phase_.PhaseObsStandRecovery(current_stand);
            }
        } else {
            gait_.Update(command_linear_norm, command_yaw_abs, gyro,
                         ctx.state.dq_raw, spec::kPolicyDt);
        }
    }

    void AppendActorExtras(const ControlContext& /*ctx*/,
                           std::vector<float>& obs) override {
        const auto one_hot = gait_.OneHot();
        obs.insert(obs.end(), one_hot.begin(), one_hot.end());
    }

    void ValidateVariantMetadata() override {
        // Metadata, not the shared 335-D profile name, opts into recovery.
        stand_recovery_enabled_ = false;
        command_phase_enabled_ = false;
        gait_config_.stability_legs12_only = false;
        gait_config_.stand_upright_enabled = false;
        gait_config_.stand_push_exit_enabled = false;
        RequireMetadata(model_path_, "actor_obs_groups", "actor,gait");
        RequireMetadata(model_path_, "actor_obs_group_dims", "332,3");
        RequireMetadata(model_path_, "actor_normalized_prefix_dim", "332");
        RequireMetadata(model_path_, "gait_dim", "3");
        RequireMetadata(model_path_, "gait_encoding", "one_hot_exactly_one");
        RequireMetadata(model_path_, "gait_modes", "STAND,WALK,W2S");
        RequireMetadata(model_path_, "gait_normalization", "none_raw_onehot");
        RequireMetadata(model_path_, "normalizer_contract",
                        "prefix_only_then_raw_gait_v1");
        RequireMetadata(model_path_, "onnx_preprocess_contract",
                        "normalize_prefix_then_append_raw_gait_v1");
        // Bắt buộc, không phải "nếu model có khoá này": chu kỳ nay đến từ bundle,
        // và bundle chỉ là bản sao. Thiếu đối chiếu thì một policy.yaml sai sẽ
        // chạy sai chu kỳ mà không ai biết.
        RequireMetadataFloat(model_path_, "gait_period_s", configured_period_s_);
        // Nhánh kiểm tra chọn theo HỢP ĐỒNG FSM, không theo chuỗi biến thể.
        // Keep the FSM check exact: mỗi giá trị dưới đây ứng với một bộ assert
        // riêng ở phía dưới.
        std::string gait_fsm;
        if (!policy_.ReadMetadataString("gait_fsm_contract", gait_fsm) ||
            (gait_fsm != "flat_plus_gait_fsm_v1" &&
             gait_fsm != "flat_plus_gait_fsm_v1_stand_recovery_v1" &&
             gait_fsm != "flat_plus_gait_fsm_legs12_stand_recovery_v1")) {
            throw std::runtime_error(
                "ONNX metadata mismatch: gait_fsm_contract expected one of "
                "'flat_plus_gait_fsm_v1', "
                "'flat_plus_gait_fsm_v1_stand_recovery_v1', model has '" +
                (gait_fsm.empty() ? std::string("<missing>") : gait_fsm) +
                "' in " + model_path_);
        }
        const bool legs12 = gait_fsm == "flat_plus_gait_fsm_legs12_stand_recovery_v1";
        // gait_task_variant chỉ còn là provenance: in ra để truy vết bản train,
        // KHÔNG dùng làm cổng chặn. Policy train lại với tên biến thể mới nạp
        // được, miễn là mọi hợp đồng quan sát dưới đây vẫn khớp.
        std::string task_variant;
        policy_.ReadMetadataString("gait_task_variant", task_variant);
        std::cout << "[" << Name() << "] gait_task_variant="
                  << (task_variant.empty() ? std::string("<missing>") : task_variant)
                  << " gait_fsm_contract=" << gait_fsm << "\n";

        // Thứ tự khớp là hợp đồng, không phải provenance: sai thứ tự thì robot
        // cử động nhầm chi. Mọi bundle trên contract 335-D này đều lái đúng 24
        // khớp theo thứ tự dưới đây, nên kiểm vô điều kiện, kể cả nhánh 0917
        // trước đây chưa hề kiểm.
        const std::string kLegJoints12 =
            "left_hip_pitch_joint,left_hip_roll_joint,left_hip_yaw_joint,"
            "left_knee_joint,left_ankle_pitch_joint,left_ankle_roll_joint,"
            "right_hip_pitch_joint,right_hip_roll_joint,right_hip_yaw_joint,"
            "right_knee_joint,right_ankle_pitch_joint,right_ankle_roll_joint";
        const std::string kActuatedJoints24 = kLegJoints12 +
            ",waist_roll_joint,waist_yaw_joint,left_shoulder_pitch_joint,"
            "left_shoulder_roll_joint,left_shoulder_yaw_joint,left_elbow_joint,"
            "left_wrist_roll_joint,right_shoulder_pitch_joint,right_shoulder_roll_joint,"
            "right_shoulder_yaw_joint,right_elbow_joint,right_wrist_roll_joint";
        RequireMetadata(model_path_, "joint_names", kActuatedJoints24);
        // Tập khớp của vị ngữ ổn định đi theo FSM: legs12 dùng 12 khớp chân,
        // còn lại dùng cả 24. Bundle legs12 BẮT BUỘC khai; bundle khác khai thì
        // phải đúng (bundle 0917 cũ không có khoá này).
        std::string exported_stability_joints;
        const bool has_stability_joints = policy_.ReadMetadataString(
            "gait_stability_joint_names", exported_stability_joints);
        if (legs12 || has_stability_joints) {
            RequireMetadata(model_path_, "gait_stability_joint_names",
                            legs12 ? kLegJoints12 : kActuatedJoints24);
        }
        std::string exported_stability_count;
        if (policy_.ReadMetadataString("gait_stability_joint_count",
                                       exported_stability_count)) {
            RequireMetadata(model_path_, "gait_stability_joint_count",
                            legs12 ? "12" : "24");
        }

        // Nguồn phase do BUNDLE khai, không suy từ sự có mặt của khoá metadata:
        // khuyết khoá và "train bằng episode clock" là hai chuyện khác nhau, mà
        // hai bundle cùng gait_fsm_contract đang nằm ở hai phía (t1 =
        // command_gated, flat_plus_gait_0917_armfree = episode_clock). Suy từ
        // sự có mặt thì một ONNX rụng khoá sẽ lặng lẽ chạy sai term phase.
        std::string phase_contract;
        const bool has_phase_contract =
            policy_.ReadMetadataString("gait_phase_contract", phase_contract);
        if (expected_phase_source_.empty()) {
            throw std::runtime_error(
                "bundle khong khai gait_phase_source cho " + model_path_ +
                "; them 'gait_phase_source: command_gated' hoac 'episode_clock' vao policy.yaml");
        }
        // Route cũ flat_model không có bundle để khai; giữ nguyên hành vi suy
        // từ metadata như trước, vì đó là đường rollback đã ghim bằng tên file
        // trong config, không phải đường nạp policy mới.
        if (expected_phase_source_ != "from_metadata" &&
            (expected_phase_source_ == "command_gated") != has_phase_contract) {
            throw std::runtime_error(
                "ONNX metadata mismatch: bundle khai gait_phase_source=" +
                expected_phase_source_ + " nhung ONNX " +
                (has_phase_contract ? "CO" : "KHONG CO") + " gait_phase_contract, in " +
                model_path_);
        }
        if (has_phase_contract) {
            if (phase_contract != "episode_clock_command_gated_v1")
                throw std::runtime_error("ONNX metadata mismatch: unsupported gait_phase_contract in " + model_path_);
            // Phase clock chỉ được tiêu thụ trên nhánh stand recovery
            // (PrepareObservationContext). FSM phẳng mà vẫn khai phase contract
            // thì obs phase bị bỏ qua lúc chạy: từ chối thay vì chạy sai obs.
            if (gait_fsm == "flat_plus_gait_fsm_v1")
                throw std::runtime_error(
                    "ONNX metadata mismatch: gait_phase_contract can hop dong FSM "
                    "stand recovery, model has gait_fsm_contract='" + gait_fsm +
                    "' in " + model_path_);
            RequireMetadata(model_path_, "training_phase_clock",
                            "episode_time_continuous_legacy_0909");
            RequireMetadata(model_path_, "training_phase_zero_mask",
                            "command_3norm_lt_0.1");
            RequireMetadata(model_path_, "gait_phase_tick_alignment",
                            "reset_zero_then_increment_after_observation");
            // Với các bundle chạy phase clock, dwell là một phần hợp đồng
            // one-hot (STAND xuất hiện sau đúng bấy nhiêu giây lúc train).
            RequireMetadataFloat(model_path_, "gait_t_settle_s", gait_config_.settle_dwell_s);
            command_phase_enabled_ = true;
        }
        if (gait_fsm == "flat_plus_gait_fsm_v1_stand_recovery_v1" || legs12) {
            if (task_variant == "0917V5A1" || task_variant == "0917V5A2A") {
                RequireMetadata(model_path_, "gait_v5_ablation", task_variant);
                RequireMetadata(model_path_, "gait_reward_overlay",
                                "0917_v5_versioned_ablation");
                RequireMetadata(model_path_, "gait_walk_push_matrix",
                                "direction_x_phase8_x_intensity3");
                RequireMetadata(model_path_, "gait_recovery_metrics",
                                "touchdown_displacement,time_to_touchdown,cp_margin");
            }
            RequireMetadata(model_path_, "gait_command_overlay",
                            "legacy_0909_v2_stand_recovery_v1");
            RequireMetadataFloat(model_path_, "gait_stand_upright_enabled", 1.0f);
            RequireMetadataFloat(model_path_, "gait_stand_entry_tilt_max_rad",
                                 gait_config_.stand_entry_tilt_max_rad);
            RequireMetadataFloat(model_path_, "gait_stand_push_exit_enabled", 1.0f);
            RequireMetadataFloat(model_path_, "gait_push_exit_tilt_immediate_rad",
                                 gait_config_.push_exit_tilt_immediate_rad);
            RequireMetadataFloat(model_path_, "gait_push_exit_tilt_sustained_rad",
                                 gait_config_.push_exit_tilt_sustained_rad);
            RequireMetadataFloat(model_path_, "gait_push_exit_gyro_immediate",
                                 gait_config_.push_exit_gyro_immediate);
            RequireMetadataFloat(model_path_, "gait_push_exit_gyro_sustained",
                                 gait_config_.push_exit_gyro_sustained);
            RequireMetadataFloat(model_path_, "gait_push_exit_sustain_s",
                                 gait_config_.push_exit_sustain_s);
            gait_config_.stand_upright_enabled = true;
            gait_config_.stand_push_exit_enabled = true;
            stand_recovery_enabled_ = true;
        } else {
            // FSM phẳng: bản train không có stand recovery. ONNX vẫn khai cờ
            // recovery nghĩa là gait_fsm_contract lệch với bản train.
            std::string exported;
            for (const char* key : {"gait_stand_upright_enabled",
                                    "gait_stand_push_exit_enabled"}) {
                if (policy_.ReadMetadataString(key, exported))
                    RequireMetadataFloat(model_path_, key, 0.0f);
            }
            if (policy_.ReadMetadataString("gait_command_overlay", exported) &&
                exported == "legacy_0909_v2_stand_recovery_v1") {
                throw std::runtime_error(
                    "ONNX metadata mismatch: gait_command_overlay khai stand "
                    "recovery nhung gait_fsm_contract='" + gait_fsm +
                    "' khong co recovery, in " + model_path_);
            }
        }
        if (legs12) {
            RequireMetadata(model_path_, "gait_stability_predicate",
                            "filtered_imu_and_legs12_joint_rms_v1");
            RequireMetadataFloat(model_path_, "gait_t_settle_s", gait_config_.settle_dwell_s);
            gait_config_.stability_legs12_only = true;
        } else {
            RequireMetadata(model_path_, "gait_stability_predicate",
                            "filtered_imu_ang_vel_norm_and_joint_vel_rms_v2");
        }

        RequireMetadataFloat(model_path_, "gait_stop_request_lin",
                             gait_config_.stop_request_lin);
        RequireMetadataFloat(model_path_, "gait_stop_request_ang",
                             gait_config_.stop_request_ang);
        RequireMetadataFloat(model_path_, "gait_move_request_lin",
                             gait_config_.move_request_lin);
        RequireMetadataFloat(model_path_, "gait_move_request_ang",
                             gait_config_.move_request_ang);
        // gait_t_settle_s đã được đối chiếu ở trên cho các bundle chạy phase
        // clock và cho legs12. Với bundle cũ không có hai thứ đó, dwell vẫn là
        // tuning runtime (gait_settle_dwell_s), không phải hợp đồng quan sát.
        RequireMetadataFloat(model_path_, "gait_w2s_timeout_s",
                             gait_config_.w2s_timeout_s);
        RequireMetadataFloat(model_path_, "gait_stability_ang_vel_max",
                             gait_config_.settle_gyro_norm);
        RequireMetadataFloat(model_path_, "gait_stability_joint_vel_rms_max",
                             gait_config_.settle_joint_velocity_rms);

        if (std::abs(gait_config_.stability_filter_tau_s - 0.20f) > 1.0e-6f) {
            throw std::runtime_error(
                "gait stability filter tau must remain 0.20 s for "
                "flat_plus_gait_h4_v1");
        }
        gait_.Configure(gait_config_);
    }

private:
    GaitModeConfig gait_config_{};
    float configured_period_s_ = spec::kGaitPeriodS;
    std::string expected_phase_source_;  // bundle khai; rỗng = từ chối
    GaitModeScheduler gait_{};
    GaitScheduler gait_phase_{};
    CommandGatedPhase command_phase_{};
    bool command_phase_enabled_ = false;
    bool stand_recovery_enabled_ = false;
};
