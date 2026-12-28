#pragma once

#include <vector>
#include <random>
#include <array>
#include <atomic>
#include <chrono>
#include <cstdint>
#include <memory>
#include <map>
#include <mutex>
#include <string>

#include <onnxruntime_cxx_api.h>
#include <unitree/idl/hg/LowCmd_.hpp>
#include <unitree/idl/hg/LowState_.hpp>
#include <unitree/robot/channel/channel_subscriber.hpp>

#include "../audio/MusicPlayer.hpp"
#include "../audio/IntegrationNotifier.hpp"
#include "../config/RobotSpec.hpp"
#include "../config/Tuning.hpp"
#include "../estimation/StateEstimator.hpp"
#include "../gait/GaitScheduler.hpp"
#include "../input/InputManager.hpp"
#include "../input/SearchYawReceiver.hpp"
#include "../input/WaistYawReceiver.hpp"
#include "../input/ApproachReceiver.hpp"
#include "../input/TeleopReceiver.hpp"
#include "UpperBodyArbitration.hpp"
#include "../input/VoiceGestureOwner.hpp"
#include "../logging/MimicTelemetryLogger.hpp"
#include "../motion/ArmGesturePlayer.hpp"
#include "../motion/VoiceMannerScheduler.hpp"
#include "../motion/GazeHead.hpp"
#include "../motion/ArmOverlayLimiter.hpp"
#include "../motion/GestureHandoverGuard.hpp"
#include "../motion/JointTrajectory.hpp"
#include "../motion/MotionData.hpp"
#include "../policy/LocomotionController.hpp"
#include "../policy/MimicController.hpp"
#include "../policy/FlatPolicyProfile.hpp"
#include "../policy/FlatPlusController.hpp"
#include "../policy/FlatPlusH5Controller.hpp"
#include "../policy/FlatPlusGaitController.hpp"
#include "../policy/WholeBodyLegsController.hpp"
#include "../policy/WholeBodyLegsGaitController.hpp"
#include "../policy/MultiGaitH4V2Controller.hpp"
#include "../policy/MultiGaitV2573Controller.hpp"
#include "../policy/PolicyBundle.hpp"
#include "../policy/TeleopH4PolicyGate.hpp"
#include "../robot/LowCmdSender.hpp"
#include "../safety/BatteryMonitor.hpp"
#include "../safety/FallDetector.hpp"
#include "../safety/SampleProgress.hpp"
#include "../safety/DisarmGate.hpp"
#include "../util/HeadingHold.hpp"

// Trạng thái chính của máy trạng thái điều khiển
enum class AppState {
    kDisarmed,          // cổng an toàn: KHÔNG publish gì tới khi built-in đã nhả (P0-1)
    kConflict,          // built-in quay lại lúc đang chạy: ngừng publish, latch (P0-1)
    kWaitingForState,
    kIdle,
    kZeroTorque,        // mode=1 kp=kd=tau=0: motor hoàn toàn thụ động (limp). Chỉ từ kIdle.
    kStandUp,
    kStandLock,
    kLocomotion,
    kReturningToDefault,
    kMimic,
    kSafeShutdown,
    kGetUp,     // L2+X từ tư thế nằm: phát lại getup.npz -> STAND LOCK
    kLieDown,   // L2+X từ STAND LOCK: phát lại liedown.npz, giữ vô hạn ở frame cuối
};

// Chế độ đi bộ = policy locomotion đang chạy. kWalk: walk_policy (R2+A).
// kTeleop: teleop_policy (R2+X). Cả hai nhận START/H4 khi bundle qua gate.
enum class LocoMode {
    kWalk,
    kTeleop,
};

// Hành động chờ sau khi robot dừng hẳn dưới chính sách
enum class PendingAction {
    kNone,
    kToStandLock,
    kToSit,
    kToLieDown,
};

// Ứng dụng điều khiển trung tâm (vòng lặp 500Hz)
//
// Định nghĩa chia theo nhóm chức năng:
//   Application.cpp             vòng lặp, Tick, callback DDS, EnterIdle/ZeroTorque, HUD
//   ApplicationArming.cpp       DISARMED/CONFLICT, bàn giao với built-in
//   ApplicationInit.cpp         nạp policy, dance, clip getup/liedown, Preflight
//   ApplicationTransitions.cpp  HandleTransitions + các hàm Begin*
//   ApplicationPostures.cpp     state kịch bản: stand up/lock, returning, sit, getup, liedown
//   ApplicationPolicy.cpp       LOCOMOTION/MIMIC: overlay thân trên, inference, handover dance
//   ApplicationUpperBody.cpp    gesture, voice gesture, teleop UDP (cả Mode Z)
//   ApplicationTelemetry.cpp    telemetry mimic
// Hành vi được khoá bởi tests/application_replay_test.cpp (golden).
class Application {
public:
    Application(std::string proj_dir, std::string interface_override);
    int Run();
    int Preflight();

    // Gọi từ signal handler (SIGTERM/SIGINT) — chỉ set cờ atomic, async-signal-safe.
    static void RequestStop(int sig);

private:
    friend struct ApplicationTestAccess;
    void InitDds();
    void InitControllers();
    void OnLowState(const void* msg);
    void OnLowCmdSeen(const void* msg);   // P0-1: nghe rt/lowcmd để phát hiện built-in
    bool Tick();
    // Các bước phụ của Tick (Application.cpp); phần đọc state/watchdog/disarm nằm ngay trong Tick.
    void ServiceVoiceGestureOwner();
    void HandleStopCommands(const InputCommand& cmd);
    void HandleTeleopToggle(const InputCommand& cmd);
    void AnnounceSpeedMode();
    void SyncUpperBodyOwnership();
    void RunActiveState(const InputCommand& cmd);
    void CheckOutputFaults();
    bool CheckMotionSensor(const unitree_hg::msg::dds_::LowState_& low);
    bool CheckMotionPose();
    bool TryRecoverMotion(const unitree_hg::msg::dds_::LowState_& low,
                          const InputCommand& cmd, bool state_ok);
    void StopForMotionFault(const char* reason);
    void MonitorLoopTiming(long state_age_ms);
    bool TickDisarmed(const InputCommand& cmd);   // P0-1: chờ arm, KHÔNG publish
    void EnterConflict();                          // P0-1: built-in quay lại -> nhả quyền
    bool TryDisarm(const InputCommand& cmd, const unitree_hg::msg::dds_::LowState_& low);
    void EnterDisarmed();

    void HandleTransitions(const InputCommand& cmd);
    // Các nhánh của HandleTransitions; bool = true khi đã chuyển state (dừng xử lý tick này).
    bool HandleStandLockRequest(const RobotState& rs);
    bool HandleSitRequest(const RobotState& rs);
    bool HandleGetUpDownRequest(const RobotState& rs);
    void AdvancePendingAction(const RobotState& rs);
    void StartDanceAnnounce(const InputCommand& cmd);
    void AdvanceDanceAnnounce(const RobotState& rs);
    // has_chair (chỉ dùng khi act==kToSit): true = L2+Trái (có ghế, nới sang tư thế CUỐI
    // sau khi ghế đỡ). false = tự động/pin cạn (không ghế/không ai đỡ) -> giữ tư thế hạ
    // tự cân bằng, không relax.
    void RequestFromPolicy(PendingAction act, bool has_chair = true);
    void BeginSoftStop(const char* why);
    void AbortDance();
    // warn_first = true: đã phát voice, giữ nguyên tư thế chờ người đỡ rồi mới ép cứng.
    // false: đã chờ sẵn dưới policy (đường từ đi bộ) -> ép cứng ngay.
    void BeginStandUp(const RobotState& rs, bool warn_first);
    // has_chair: xem RequestFromPolicy ở trên.
    void BeginSit(const RobotState& rs, bool has_chair = true);
    // Đứng lên (từ nằm, phát getup.npz) / Nằm xuống (từ đứng, phát liedown.npz).
    // Robot đang nằm? cờ lying_ HOẶC IMU (projected_gravity nghiêng quá lying_tilt_deg)
    // — bắt cả trường hợp nằm do built-in/bằng tay hoặc app khởi động lại lúc đang nằm.
    bool RobotLying(const RobotState& rs) const;
    void BeginGetUp(const RobotState& rs);
    void BeginLieDown(const RobotState& rs);
    void UpdateSafeStop(InputCommand& cmd);
    void CancelDanceEntryOnControlLost();
    void CancelReturningToLocomotion(const char* why);
    void CancelPendingStandLock(const char* why);
    void UpdateBattery();                 // P0-3: cảnh báo pin thấp / tự ngồi khi cạn
    void RunStandUp();
    void RunStandLock();
    void RunReturning();
    void RunPolicy(const InputCommand& cmd);
    // Các bước của RunPolicy (ApplicationPolicy.cpp), theo đúng thứ tự gọi.
    struct PolicyOverlayCaps {      // policy hiện tại hỗ trợ nguồn thân trên nào
        bool legacy_arm = false;    // legacy 83-D arm overlay
        bool h4 = false;            // H4 teleop đã qua artifact gate
        bool history_gesture = false;
        bool gesture = false;       // legacy, history-mask hoặc direct-arm gesture
    };
    struct UpperBodyCommand {       // kết quả overlay thân trên cho tick này
        bool  active = false;       // có override tay cho ctx/obs
        bool  use_teleop = false;   // nguồn active là teleop (ngược lại: gesture)
        float mask_keep = 1.0f, lean = 0.0f;
        float slot_grav = 0.0f, slot_vx = 0.0f;
        HeadTarget head{};
        bool  use_assist = false;   // stream đang dùng là trợ lý tìm vật (ngược lại: Quest)
    };
    PolicyOverlayCaps PolicyCaps() const;
    bool UpdateHistoryGestureDwell(const RobotState& rs, bool history_gesture_contract,
                                   bool history_gesture_move_requested);
    float UpdateBaseCommand(const InputCommand& cmd, const PolicyOverlayCaps& caps, bool holding);
    // HB_new search: waist yaw owned by waist_ (P4_WAIST_PORT); while owned there is no walking velocity.
    void UpdateWaist(const InputCommand& cmd, const RobotState& rs, bool holding);
    UpperBodyCommand UpdateUpperBody(const InputCommand& cmd, const RobotState& rs,
                                     const PolicyOverlayCaps& caps, bool holding,
                                     float move_intent, bool history_gesture_ready,
                                     bool history_gesture_move_requested,
                                     bool autonomous_base_requested);
    bool StepPolicy(const RobotState& rs, const PolicyOverlayCaps& caps,
                    const UpperBodyCommand& ub);
    void ShapeMimicTarget(MimicController* mimic,
                          std::array<float, spec::kNumJoints>& kp_eff,
                          std::array<float, spec::kNumJoints>& kd_eff);
    void UpdateGestureHandover(const RobotState& rs, bool gesture_overlay_supported,
                               bool use_teleop);
    void UpdateMimicLifecycle(MimicController* mimic, const RobotState& rs);
    // Giữ hướng khi đi thẳng (heading-hold): sửa cmd_yaw_ để kéo mặt về hướng đã chốt.
    // Không làm gì nếu tắt / đang đứng / người lái đang bẻ yaw. Xem tuning heading_hold_*.
    // Khi APV1 nắm lệnh đi bộ: trạng thái và hệ số riêng (hold mạnh hơn).
    void ApplyHeadingHold(const RobotState& rs);
    void OnWalkOwnerChange();
    void RunSafeShutdown();
    void RunGetUp();
    void RunLieDown();
    // Mode Z: trong ZERO TORQUE chỉ tay/đầu được cấp PD khi cả R3 và UDP
    // deadman còn hợp lệ; chân/waist luôn limp.
    void RunZeroTorqueTeleop();
    // Bù cổ chân theo IMU để lòng bàn chân bám sàn khi phát lại getup/liedown (dùng
    // torso_quat đã ghi làm tham chiếu). No-op nếu clip không có torso_quat hoặc gain=0.
    void ApplyAnkleFlat(std::array<float, spec::kNumJoints>& target,
                        const JointTrajectory& motion, float t_ref);

    void EnterIdle(const std::string& reason);
    void EnterZeroTorque(const std::string& reason);  // L2+Y: mode=1, kp=kd=0, chỉ từ kIdle
    void ActivatePolicy(PolicyController* ctrl);
    // Nạp một controller locomotion theo contract (route bundle hoặc flat_model cũ).
    // gait_period_s và settle_dwell_s đã được giải xong ở call-site (override của
    // locomotion.yaml, nếu không có thì lấy của bundle).
    std::unique_ptr<PolicyController> MakeLocomotionController(const std::string& contract,
                                                               const std::string& path,
                                                               float gait_period_s,
                                                               float settle_dwell_s,
                                                               const std::string& gait_phase_source);
    PolicyController* LocomotionFor(LocoMode mode) const;
    static const char* LocoModeName(LocoMode mode);
    // STAND LOCK -> LOCOMOTION ở chế độ chỉ định (R2+A / R2+X).
    void EnterLocomotion(LocoMode mode);
    // R2+A / R2+X khi đang LOCOMOTION: xin đổi chế độ; đổi thật ở AdvanceLocoModeSwap.
    void RequestLocoMode(LocoMode mode);
    void AdvanceLocoModeSwap(const RobotState& rs);
    void CancelLocoModeSwap(const char* why);
    void SyncSenderToLatestState();     // sender_.SyncToState(gói DDS mới nhất) dưới state_mutex_
    void ClearVoiceCommandGesture();    // bỏ quyền gesture do voice yêu cầu (không đụng player)
    void UpdateHud();
    void PrintStatus();
    void StartMimicTelemetry(int dance_key);
    void CaptureMimicTelemetry(const unitree_hg::msg::dds_::LowState_& low);
    void PublishIntegrationStatus(bool force = false);

    std::string StateName() const;

    // Cấu hình / hạ tầng
    std::string proj_dir_;
    Tuning tuning_;

    Ort::Env ort_env_{ORT_LOGGING_LEVEL_WARNING, "r1_policy"};
    Ort::SessionOptions ort_opts_;

    // Hạ tầng DDS subscriber
    std::unique_ptr<unitree::robot::ChannelSubscriber<unitree_hg::msg::dds_::LowState_>> low_state_sub_;
    unitree_hg::msg::dds_::LowState_ shared_low_state_;
    std::mutex state_mutex_;
    bool got_state_ = false;
    std::chrono::steady_clock::time_point last_state_time_;   // chỉ đọc/ghi trong state_mutex_
    std::chrono::steady_clock::time_point last_state_progress_time_; // state_mutex_
    std::chrono::steady_clock::time_point sampled_state_progress_time_; // Tick snapshot
    // Gói LowState của tick này còn mới hơn state_timeout_ms hay không.
    bool state_fresh_ = false;
    bool remote_state_fresh_ = false;
    bool new_state_sample_ = false;
    uint64_t state_sequence_ = 0; // protected by state_mutex_
    uint64_t consumed_state_sequence_ = 0;
    SampleProgress sample_progress_;
    double input_sample_dt_s_ = 0.0;
    DisarmGate disarm_gate_;
    bool arm_neutral_required_ = false;
    int state_fault_log_tick_ = 0;   // nhịp nhắc lại lỗi LowState (500 tick = 1s)
    // Đo nhịp vòng lặp để tách "DDS ngừng cập nhật" khỏi "vòng điều khiển trễ".
    // Chỉ ghi nhận và báo cáo; ngưỡng dừng vẫn do motion guard quyết định.
    std::chrono::steady_clock::time_point last_tick_time_;
    std::chrono::steady_clock::time_point last_loop_gap_log_;
    bool have_tick_time_ = false;
    uint64_t loop_gap_count_ = 0;        // tổng số lần tràn nhịp kể từ khi chạy
    uint64_t loop_gap_since_log_ = 0;
    double loop_gap_max_ms_ = 0;         // tệ nhất kể từ khi chạy
    double loop_gap_window_max_ms_ = 0;

    // Các module chức năng
    StateEstimator estimator_;
    GaitScheduler gait_;
    FallDetector fall_detector_;
    motion_safety::Guard motion_guard_;
    motion_safety::Guard motion_recovery_guard_;
    bool motion_guard_monitoring_ = false;
    bool motion_recovery_sample_seen_ = false;
    bool motion_recovery_released_ = false;
    InputManager input_;
    SearchYawReceiver search_yaw_;
    WaistYawReceiver waist_;
    approach_owner::Receiver approach_receiver_;
    LowCmdSender sender_;

    // Hai policy locomotion nạp sẵn lúc khởi động. teleop_ctrl_ rỗng khi
    // teleop_policy trùng walk_policy (khi đó hai chế độ dùng chung một controller).
    // locomotion_ trỏ tới controller của loco_mode_ hiện tại; chỉ đổi ở
    // AdvanceLocoModeSwap (robot đứng yên) hoặc lúc vào LOCOMOTION từ STAND LOCK.
    std::unique_ptr<PolicyController> walk_ctrl_;
    std::unique_ptr<PolicyController> teleop_ctrl_;
    PolicyController* locomotion_ = nullptr;
    LocoMode loco_mode_ = LocoMode::kWalk;
    // Tìm/chỉ/đi tới được cầm thân và eo ở chế độ này không. R2+X: cần cờ và START tắt.
    bool AssistModeAllowed() const {
        return loco_mode_ == LocoMode::kWalk ||
               (tuning_.assist_teleop_mode_enabled && !teleop_runtime_on_);
    }
    std::string walk_policy_label_;
    std::string teleop_policy_label_;
    // Chu kỳ gait đã giải cho từng route (override YAML hoặc bundle). Không đọc
    // lại tuning_ lúc chạy: ở route bundle tuning_ có thể không có khoá nào.
    float walk_gait_period_s_ = 0.0f;
    float teleop_gait_period_s_ = 0.0f;
    bool loco_swap_pending_ = false;
    LocoMode loco_swap_target_ = LocoMode::kWalk;
    float loco_swap_timer_s_ = 0.0f;
    float loco_swap_still_s_ = 0.0f;

    // Gesture source cho legacy 83-D và H4/gait opt-in. H4/gait chỉ cho
    // gesture khi đứng ổn định; teleop H4 có grant và artifact gate riêng.
    // slot 1..8 -> tên gesture.
    ArmGesturePlayer arm_gesture_;
    GestureHandoverGuard gesture_handover_guard_;
    float gesture_handover_log_s_ = 0.0f;
    std::array<std::string, 9> gesture_slot_{};   // idx 1..8; [0] không dùng
    float voice_gesture_poll_accum_s_ = 0.1f;
    // Cử chỉ nhỏ khi trò chuyện: trạng thái do hb_voice ghi (listen, think, agree, decline, short, story; thêm " head" khi gần vật).
    std::string voice_manner_;
    bool voice_gaze_ = false;          // hb_voice thấy người đang nói chuyện
    float voice_gaze_yaw_ = 0.0f, voice_gaze_pitch_ = 0.0f;
    GazeHead gaze_head_;
    VoiceMannerScheduler voice_manner_scheduler_;
    static constexpr float kMannerLongAgoS = 1e3f;
    float manner_ended_s_ = kMannerLongAgoS;   // từ lần cuối một manner còn chạy; robot bước thì coi như đã rất lâu
    bool voice_gesture_auto_enabled_ = false;
    bool voice_gesture_movement_blocked_ = false;
    float voice_gesture_still_s_ = 0.0f;
    float gesture_history_still_s_ = 0.0f;
    float gesture_history_release_s_ = 0.0f;
    VoiceGestureOwner voice_gesture_owner_;
    bool voice_command_gesture_active_ = false;
    bool voice_command_retract_requested_ = false;
    std::string voice_command_gesture_id_;
    void InitGestures();
    void HandleGestureTrigger(const InputCommand& cmd);
    void InitManners();
    void PollVoiceManner();
    void HandleVoiceGesture(bool blocked);
    void ProcessVoiceGestureOwnerRequest(bool gesture_can_overlay, bool guard_bad,
                                         bool history_ready, bool movement_requested,
                                         bool teleop_owns_upper_body);

    // Teleop thân trên (tay + đầu) qua UDP — nguồn override ưu tiên hơn gesture.
    TeleopReceiver teleop_;     // Quest (teleop_udp_port), START + cò deadman
    TeleopReceiver assist_;     // trợ lý tìm vật (assist_udp_port), không cần START
    // Weight tay lớn nhất của hai stream: chờ cả hai thu xong trước khi chuyển trạng thái.
    float StreamWeight() const { return std::max(teleop_.Weight(), assist_.Weight()); }
    ArmOverlayLimiter arm_overlay_limiter_;   // trần vận tốc/gia tốc tay khi có overlay
    // Artifact gate của cả walk_policy và teleop_policy đã qua lúc khởi động
    // (dùng cho cả Mode Z và hai mode LOCOMOTION).
    bool h4_teleop_approved_ = false;
    bool h4_session_in_locomotion_ = false;
    float h4_history_release_s_ = 0.0f;
    float h4_head_release_s_ = 0.0f;
    bool teleop_runtime_on_ = false;   // Chỉ toggle legacy START; H4 dùng deadman Quest.
    std::chrono::steady_clock::time_point teleop_armed_at_{};
    bool teleop_no_source_warned_ = false;
    static constexpr float kTeleopNoSourceWarnS = 2.0f;
    void InitTeleop();
    void SetTeleopArmed(bool on, const char* reason);

    std::map<int, std::unique_ptr<MotionData>> motions_;
    std::map<int, std::unique_ptr<MimicController>> mimics_;
    std::map<int, std::string> music_files_;
    // Dance có trong config nhưng bị từ chối lúc preflight (asset/ONNX contract sai).
    // Giữ lý do để nút trigger báo đúng nguyên nhân thay vì im lặng hoặc crash process.
    std::map<int, std::string> disabled_dance_reasons_;
    MimicTelemetryLogger telemetry_;
    int pending_dance_key_ = 0;
    PolicyController* active_ = nullptr;

    // Trạng thái điều khiển
    AppState state_ = AppState::kWaitingForState;
    bool running_ = true;
    long tick_ = 0;

    std::array<float, spec::kNumJoints> ai_target_q_{};
    // Policy ArmsFromReference (U10): tay mong muốn của nguồn thân trên (teleop/gesture
    // trộn trên default tay của policy), vào ctx.arm_desired ở policy step kế.
    std::array<float, spec::kNumJoints> arm_desired_q_{};
    std::array<float, spec::kNumJoints> stand_gains_kp_{};
    std::array<float, spec::kNumJoints> stand_gains_kd_{};
    // Bản sao stand_gains_kp_ nhưng cổ chân dùng tuning_.return_kp_ankle. CHỈ đường vào
    // dance (RunReturning + điểm xuất phát ramp warmup mimic); stand-up/lock giữ bản gốc.
    std::array<float, spec::kNumJoints> return_gains_kp_{};
    std::array<float, spec::kNumJoints> sit_gains_kp_{};
    std::array<float, spec::kNumJoints> sit_gains_kd_{};

    // Đứng dậy
    std::array<float, spec::kNumJoints> stand_start_q_{};
    float stand_timer_ = 0.0f;
    float stand_warn_timer_ = 0.0f;   // chờ sau voice cảnh báo, trước khi ép cứng

    // Chặn "khóa cứng" một lúc sau khi vừa huỷ điệu nhảy (tránh bấm 0 hai lần quá nhanh)
    float lock_block_timer_ = 0.0f;

    // Đồng hồ kReturningToDefault; hết return_timeout_s thì huỷ dance về STAND LOCK.
    float return_timer_ = 0.0f;

    // Chặn "ngồi" một lúc sau khi VỪA vào STAND LOCK (chống bấm dội/kẹt phím/nhiễu tay
    // cầm khiến robot vừa đứng xong lại ngồi luôn, không kịp phản ứng)
    float sit_block_timer_ = 0.0f;

    // Đang soft-stop: mimic policy đang tự đưa robot về đứng thẳng, chưa giao cho locomotion
    bool dance_stopping_ = false;
    bool mimic_handover_block_logged_ = false;
    float mimic_entry_quiet_s_ = 0.0f;
    bool mimic_entry_wait_logged_ = false;

    // Logger mỗi điệu: accumulator sample-rate không chia hết 500Hz + cửa sổ hậu
    // handover để bắt transient mimic -> locomotion.
    int telemetry_rate_accum_ = 0;
    bool telemetry_seen_mimic_ = false;
    int telemetry_post_ticks_ = -1;

    // Ngồi ghế (0=thu chân, 1=hạ người, 2=nới sang tư thế cuối [chỉ khi có ghế], 3=giữ)
    std::array<float, spec::kNumJoints> sit_start_q_{};
    float sit_timer_ = 0.0f;
    int   sit_phase_ = 0;
    // true = L2+Trái (có ghế). false = tự động/pin cạn (không ghế, không ai đỡ) -> giữ nguyên
    // tư thế hạ tự cân bằng, KHÔNG relax sang tư thế ngồi-trên-ghế nông hơn.
    bool  sit_has_chair_ = true;
    bool  pending_sit_has_chair_ = true;   // giữ has_chair xuyên qua giai đoạn settle (RequestFromPolicy)

    // Đứng lên / Nằm xuống (L2+X): phát lại quỹ đạo ghi từ built-in (tools/record_motion.cpp).
    // nullptr nếu chưa nạp được file (chưa ghi) — không fatal, chỉ chặn trigger + log.
    std::unique_ptr<JointTrajectory> getup_motion_;
    std::unique_ptr<JointTrajectory> liedown_motion_;
    std::array<float, spec::kNumJoints> getup_gains_kp_{};
    std::array<float, spec::kNumJoints> getup_gains_kd_{};
    std::array<float, spec::kNumJoints> traj_start_q_{};   // tư thế lúc Begin* (điểm đầu blend-in)
    float traj_timer_ = 0.0f;
    // kGetUp:  0=blend về tư thế nằm-chuẩn, 1=GIỮ chờ L2+X, 2=đang phát getup.npz
    // kLieDown: 0=blend về frame đầu clip, 1=đang phát liedown.npz
    int   traj_phase_ = 0;
    float getup_liedown_block_timer_ = 0.0f;   // chặn bấm dội sau khi vừa xong 1 chiều
    bool  lying_ = false;   // robot đang nằm (sau khi nằm xuống + damping) -> L2+Lên = chuẩn bị đứng dậy

    // Blend tư thế khi bật policy
    float home_exit_quiet_s_ = 0.0f;
    float blend_duration_s_ = 0.5f;
    float blend_alpha_ = 1.0f;
    std::array<float, spec::kNumJoints> blend_start_q_{};

    // Quản lý việc đọc tên điệu nhảy trước khi thực hiện
    bool  announcing_ = false;
    float announce_timer_ = 0.0f;
    bool  announce_saw_busy_ = false;   // đã thấy voice bắt đầu phát (latch)
    bool  announce_has_voice_ = false;  // lần announce này có voice để chờ hay không

    // Nhạc chỉ bật khi mimic soft-start xong (lúc clip thật sự bắt đầu chạy)
    bool  music_started_ = false;

    // Chờ robot dừng vững
    PendingAction pending_action_ = PendingAction::kNone;
    float settle_timer_ = 0.0f;

    // Watchdog cho mất tín hiệu điều khiển (safe-stop)
    bool input_lost_ = false;
    int  input_lost_count_ = 0;

    float cmd_vx_ = 0.0f, cmd_vy_ = 0.0f, cmd_yaw_ = 0.0f;

    // Heading-hold: hướng đã chốt riêng cho tay lái và cho APV1 (approach_receiver_.Apply() trả true).
    heading_hold::Arbiter heading_hold_;
    float approach_hold_s_ = 0.0f;
    long  heading_hold_tick_ = -1;

    // ── P0-2: dừng êm khi nhận SIGTERM/SIGINT ──
    static std::atomic<bool> s_stop_requested_;

    // ── P0-1: cổng chống xung đột built-in ──
    std::unique_ptr<unitree::robot::ChannelSubscriber<unitree_hg::msg::dds_::LowCmd_>> low_cmd_sub_;
    // atomic: ghi ở thread chính (arm/EnterConflict), đọc ở thread DDS (OnLowCmdSeen).
    std::atomic<bool> armed_{true};     // true = được phép publish. Cổng bật -> khởi đầu false.
    float arm_hold_timer_ = 0.0f;       // giữ R1+R2 liên tục bao lâu (lớp 1)
    bool  arm_intent_latched_ = false;  // đã giữ đủ -> chốt vĩnh viễn
    std::atomic<int64_t> last_foreign_ms_{0};   // mốc thời gian gói lowcmd LẠ gần nhất
    std::atomic<long>    foreign_count_{0};     // tổng số gói lowcmd của built-in đã thấy
    std::atomic<bool>    conflict_flag_{false}; // built-in quay lại lúc đang armed
    // Cửa sổ trượt đếm gói lạ (chống 1 gói lạc gây nhả quyền oan). first/last đọc chéo thread.
    std::atomic<int64_t> conflict_first_ms_{0};
    std::atomic<int64_t> conflict_last_ms_{0};
    std::atomic<int> conflict_run_{0};           // tăng ở thread DDS, reset ở thread chính
    std::atomic<uint32_t> last_foreign_crc_{0};  // chẩn đoán: CRC gói vừa bị coi là "lạ"
    bool conflict_diag_logged_ = false;          // chỉ log chẩn đoán conflict 1 lần
    std::chrono::steady_clock::time_point disarmed_start_time_;  // để tính uptime kDisarmed

    // ── Voice tăng/giảm tốc (edge) ──
    bool prev_fast_ = false;
    bool speed_voice_inited_ = false;

    // ── Voice khởi động phát TRỄ: built-in tự phát "Development Mode" khi vào dev mode;
    // phát voice_startup ngay lúc arm sẽ đè tiếng. Hoãn startup_voice_delay_s giây. ──
    bool startup_voice_pending_ = false;
    std::chrono::steady_clock::time_point startup_voice_at_;

    // ── P0-3: giám sát pin ──
    BatteryMonitor battery_;
    float battery_warn_timer_ = 0.0f;   // throttle voice cảnh báo
    bool  battery_active_ = false;      // đang ở trạng thái cần giám sát pin (edge)
    bool  battery_critical_done_ = false;

    // Khai báo cuối để MusicPlayer bị hủy trước notifier/atomic mà callback của nó sử dụng.
    IntegrationNotifier integration_notifier_;
    std::atomic<bool> audio_busy_{false};
    long integration_last_tick_ = -1000;
    MusicPlayer music_;
};
