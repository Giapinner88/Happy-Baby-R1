#pragma once

// Dữ liệu điều khiển truyền vào controller mỗi policy step.
//
// Tách khỏi PolicyController.hpp để bộ dựng observation THUẦN
// (BaseObservation83.hpp) không phải kéo theo OnnxPolicy và cả ONNX runtime.
// Nhờ vậy golden regression của frame 83-D link được mà không cần
// onnxruntime, và "thuần" là thuộc tính có thật chứ không chỉ là lời nói.

#include <array>

#include "../config/RobotSpec.hpp"
#include "../estimation/StateEstimator.hpp"

// Dữ liệu điều khiển cung cấp cho controller tại mỗi bước
struct ControlContext {
    const RobotState& state;
    float cmd_vx = 0.0f;
    float cmd_vy = 0.0f;
    float cmd_yaw = 0.0f;
    std::array<float, 2> gait_phase{0.0f, 0.0f};

    // Overlay động tác tay (mặc định TẮT -> obs dựng y hệt khi không có gesture).
    // arm_mask_keep = (1 - weight): che q_rel/dq của tay (giữ last_action).
    // gravity_x_bias / cmd_vx_bias: feedforward bù thăng bằng, CHỈ chạm obs[3]/obs[6]
    // (KHÔNG đi qua cmd_vx thật để không nhiễu cmd_norm/gait).
    bool  arm_override_active = false;
    float arm_mask_keep       = 1.0f;
    float gravity_x_bias      = 0.0f;
    float cmd_vx_bias         = 0.0f;

    // Contract arm-residual (U10): tay mong muốn từ nguồn thân trên (teleop/gesture,
    // default khi không ai cầm tay), policy idx 14..23, TRƯỚC ArmReferenceFilter;
    // và trần quyền g in [0, 1] của residual tay. Contract khác bỏ qua.
    std::array<float, spec::kNumArmJoints> arm_desired{};
    bool  arm_desired_valid = false;
    float arm_authority     = 1.0f;

    // The search owns waist yaw (WaistYawReceiver): the policy sees it at its default and still.
    bool  waist_yaw_hidden  = false;

};
