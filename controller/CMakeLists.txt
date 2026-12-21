cmake_minimum_required(VERSION 3.16)
project(hb_high_level CXX)
set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
if(NOT CMAKE_BUILD_TYPE)
    set(CMAKE_BUILD_TYPE Release)
endif()
set(CMAKE_EXPORT_COMPILE_COMMANDS ON) # cho clangd/IDE

# ─── Unitree SDK2 ─────────────────────────────────────────
list(APPEND CMAKE_PREFIX_PATH "/opt/unitree_robotics/lib/cmake")
find_package(unitree_sdk2 REQUIRED)


# ─── ZLIB (cnpy cần) ──────────────────────────────────────
find_package(ZLIB REQUIRED)

# ─── ONNX Runtime (tự chọn theo kiến trúc CPU) ────────────
if(CMAKE_SYSTEM_PROCESSOR MATCHES "aarch64|arm64")
    set(ONNXRUNTIME_DIR "${CMAKE_CURRENT_SOURCE_DIR}/thirdparty/onnxruntime_aarch64")
else()
    set(ONNXRUNTIME_DIR "${CMAKE_CURRENT_SOURCE_DIR}/thirdparty/onnxruntime")
endif()
include_directories(${ONNXRUNTIME_DIR}/include)
link_directories(${ONNXRUNTIME_DIR}/lib)
find_library(ONNXRUNTIME_LIB
    NAMES onnxruntime libonnxruntime.so.1.22.0 libonnxruntime.so.1.15.1
    PATHS ${ONNXRUNTIME_DIR}/lib
    NO_DEFAULT_PATH
)
if(NOT ONNXRUNTIME_LIB)
    message(FATAL_ERROR "Không tìm thấy ONNX Runtime trong ${ONNXRUNTIME_DIR}/lib")
endif()

# ─── cnpy (bundled) ───────────────────────────────────────
set(CNPY_DIR "${CMAKE_CURRENT_SOURCE_DIR}/thirdparty/cnpy")
include_directories(${CNPY_DIR})

# ─── Eigen3 ───────────────────────────────────────────────
find_package(Eigen3 QUIET)
if(Eigen3_FOUND)
    include_directories(${EIGEN3_INCLUDE_DIR})
else()
    include_directories(/usr/include/eigen3)
endif()

# ─── X11 ──────────────────────────────────────────────────
find_package(X11 REQUIRED)
include_directories(${X11_INCLUDE_DIR})

include_directories(${CMAKE_CURRENT_SOURCE_DIR}/src)

# Header Unitree AudioClient (a2/audio) nằm ở /usr/local/include trên robot —
# thêm tường minh phòng khi gói unitree_sdk2 (/opt) không kèm phần audio.
include_directories(/usr/local/include)

# ─── RPATH (để tìm .so lúc chạy trên robot) ───────────────
set(CMAKE_INSTALL_RPATH "${ONNXRUNTIME_DIR}/lib;/opt/unitree_robotics/lib")
set(CMAKE_BUILD_WITH_INSTALL_RPATH TRUE)

# ─── Build ────────────────────────────────────────────────
# Everything run_r1 links except main.cpp; Application tests reuse the list.
set(HB_APP_SOURCES
    src/app/Application.cpp
    src/app/ApplicationMotionSafety.cpp
    src/app/ApplicationArming.cpp
    src/app/ApplicationInit.cpp
    src/app/ApplicationPolicy.cpp
    src/app/ApplicationPostures.cpp
    src/app/ApplicationTelemetry.cpp
    src/app/ApplicationTransitions.cpp
    src/app/ApplicationUpperBody.cpp
    src/config/Tuning.cpp
    src/logging/MimicTelemetryLogger.cpp
    src/motion/MotionData.cpp
    src/motion/JointTrajectory.cpp
    src/policy/OnnxPolicy.cpp
    src/gait/LegFK.cpp
    src/input/KeyboardX11.cpp
    ${CNPY_DIR}/cnpy.cpp
)
add_executable(run_r1 src/main.cpp ${HB_APP_SOURCES})

target_link_libraries(run_r1
    unitree_sdk2
    ${ONNXRUNTIME_LIB}
    ZLIB::ZLIB
    ${X11_LIBRARIES}
    pthread
)

include(CTest)
if(BUILD_TESTING)
    add_executable(state_motion_guard_test tests/state_motion_guard_test.cpp)
    add_test(NAME state_motion_guard_test COMMAND state_motion_guard_test)
    add_executable(application_motion_safety_test
        tests/application_motion_safety_test.cpp ${HB_APP_SOURCES})
    target_compile_definitions(application_motion_safety_test PRIVATE
        HB_TEST_PACKET_SINK HB_PROJECT_PATH="${CMAKE_CURRENT_SOURCE_DIR}")
    target_link_libraries(application_motion_safety_test unitree_sdk2 ${ONNXRUNTIME_LIB}
        ZLIB::ZLIB ${X11_LIBRARIES} pthread)
    add_test(NAME application_motion_safety_test COMMAND application_motion_safety_test)
    add_executable(teleop_h4_policy_gate_test tests/teleop_h4_policy_gate_test.cpp)
    add_test(NAME teleop_h4_policy_gate_test COMMAND teleop_h4_policy_gate_test)
    add_executable(application_safety_test
        tests/application_safety_test.cpp ${HB_APP_SOURCES})
    target_compile_definitions(application_safety_test PRIVATE
        HB_TEST_PACKET_SINK HB_PROJECT_PATH="${CMAKE_CURRENT_SOURCE_DIR}")
    target_link_libraries(application_safety_test unitree_sdk2 ${ONNXRUNTIME_LIB}
        ZLIB::ZLIB ${X11_LIBRARIES} pthread)
    add_test(NAME application_safety_test COMMAND application_safety_test)

    # Golden replay of the full state machine; see the header of the test file.
    # Float/ONNX results are CPU specific, so the golden is pinned to the x86_64
    # dev machines (the robot build only compiles run_r1).
    if(NOT CMAKE_SYSTEM_PROCESSOR MATCHES "aarch64|arm64")
    add_executable(application_replay_test
        tests/application_replay_test.cpp ${HB_APP_SOURCES})
    target_compile_definitions(application_replay_test PRIVATE
        HB_TEST_PACKET_SINK
        HB_REPLAY_FIXTURE="${CMAKE_CURRENT_SOURCE_DIR}/tests/fixtures/replay"
        HB_REPLAY_GOLDEN="${CMAKE_CURRENT_SOURCE_DIR}/tests/golden/application_replay.txt")
    target_link_libraries(application_replay_test unitree_sdk2 ${ONNXRUNTIME_LIB}
        ZLIB::ZLIB ${X11_LIBRARIES} pthread)
    add_test(NAME application_replay_test COMMAND application_replay_test)
    add_test(NAME application_dance_no_audio_test
        COMMAND application_replay_test --without-dance-audio)
    endif()

    # Walk <-> teleop locomotion modes with two bundles (R2+A / R2+X, START gate).
    add_executable(application_loco_mode_test
        tests/application_loco_mode_test.cpp ${HB_APP_SOURCES})
    target_compile_definitions(application_loco_mode_test PRIVATE
        HB_TEST_PACKET_SINK HB_PROJECT_PATH="${CMAKE_CURRENT_SOURCE_DIR}")
    target_link_libraries(application_loco_mode_test unitree_sdk2 ${ONNXRUNTIME_LIB}
        ZLIB::ZLIB ${X11_LIBRARIES} pthread)
    add_test(NAME application_loco_mode_test COMMAND application_loco_mode_test)

    add_executable(input_sample_progress_test tests/input_sample_progress_test.cpp)
    target_link_libraries(input_sample_progress_test unitree_sdk2 pthread)
    add_test(NAME input_sample_progress_test COMMAND input_sample_progress_test)

    add_executable(motion_validation_test tests/motion_validation_test.cpp
        src/motion/JointTrajectory.cpp src/motion/MotionData.cpp ${CNPY_DIR}/cnpy.cpp)
    target_link_libraries(motion_validation_test ZLIB::ZLIB)
    add_test(NAME motion_validation_test COMMAND motion_validation_test)

    add_executable(mimic_transition_test tests/unit/mimic_transition_test.cpp)
    add_test(NAME mimic_transition_test COMMAND mimic_transition_test)

    add_executable(tensor_contract_test tests/tensor_contract_test.cpp)
    target_link_libraries(tensor_contract_test ${ONNXRUNTIME_LIB})
    add_test(NAME tensor_contract_test COMMAND tensor_contract_test)

    add_executable(onnx_file_contract_test tests/onnx_file_contract_test.cpp
        src/policy/OnnxPolicy.cpp)
    target_link_libraries(onnx_file_contract_test ${ONNXRUNTIME_LIB})
    set(HB_TEST_PYTHON "" CACHE FILEPATH "Optional host Python with onnx/numpy for generated model tests")
    if(HB_TEST_PYTHON)
        add_test(NAME onnx_file_contract_test COMMAND "${HB_TEST_PYTHON}"
            "${CMAKE_CURRENT_SOURCE_DIR}/tests/onnx_file_contract_test.py"
            $<TARGET_FILE:onnx_file_contract_test>)
        add_test(NAME armfree_native_bundle_contract_test COMMAND "${HB_TEST_PYTHON}"
            "${CMAKE_CURRENT_SOURCE_DIR}/tests/armfree_native_bundle_contract_test.py"
            ${CMAKE_CURRENT_SOURCE_DIR} $<TARGET_FILE:run_r1>)
        add_test(NAME t1_bundle_contract_test COMMAND "${HB_TEST_PYTHON}"
            "${CMAKE_CURRENT_SOURCE_DIR}/tests/t1_bundle_contract_test.py"
            ${CMAKE_CURRENT_SOURCE_DIR} $<TARGET_FILE:run_r1>)
        add_test(NAME multigait_v2_bundle_contract_test COMMAND "${HB_TEST_PYTHON}"
            "${CMAKE_CURRENT_SOURCE_DIR}/tests/multigait_v2_bundle_contract_test.py"
            ${CMAKE_CURRENT_SOURCE_DIR} $<TARGET_FILE:run_r1>)
        add_test(NAME multigait_v2573_bundle_contract_test COMMAND "${HB_TEST_PYTHON}"
            "${CMAKE_CURRENT_SOURCE_DIR}/tests/multigait_v2573_bundle_contract_test.py"
            ${CMAKE_CURRENT_SOURCE_DIR} $<TARGET_FILE:run_r1>)
    else()
        # 4 test duoi day la toan bo phan kiem cong metadata ONNX. Thieu chung
        # thi ctest van bao 100% passed, tuc mot suite xanh chua kiem mot cong
        # nao. Bao that to thay vi bo qua im lang.
        message(WARNING
            "HB_TEST_PYTHON khong dat: BO QUA 5 test hop dong ONNX "
            "(onnx_file_contract_test, armfree_native_bundle_contract_test, "
            "t1_bundle_contract_test, multigait_v2_bundle_contract_test, "
            "multigait_v2573_bundle_contract_test). "
            "Cau hinh lai voi -DHB_TEST_PYTHON=<python co goi onnx>.")
        # Canh bao luc configure de truot rat de. Dang ky mot test LUON THAT BAI
        # de ctest do thay vi bao "100% passed" tren mot suite thieu 4 cong.
        add_test(NAME onnx_contract_tests_missing COMMAND "${CMAKE_COMMAND}" -E false)
        set_tests_properties(onnx_contract_tests_missing PROPERTIES
            FAIL_REGULAR_EXPRESSION ""
            LABELS "configuration")
    endif()
    add_executable(integration_notifier_test tests/integration_notifier_test.cpp)
    target_link_libraries(integration_notifier_test pthread)
    add_test(NAME integration_notifier_test COMMAND integration_notifier_test)

    add_executable(remote_health_test tests/remote_health_test.cpp)
    target_link_libraries(remote_health_test unitree_sdk2 pthread)
    add_test(NAME remote_health_test COMMAND remote_health_test)

    add_executable(lowcmd_upper_body_zero_torque_test
        tests/lowcmd_upper_body_zero_torque_test.cpp)
    target_link_libraries(lowcmd_upper_body_zero_torque_test unitree_sdk2 pthread)
    add_test(NAME lowcmd_upper_body_zero_torque_test
             COMMAND lowcmd_upper_body_zero_torque_test)

    add_executable(lowcmd_safety_gate_test tests/lowcmd_safety_gate_test.cpp)
    target_link_libraries(lowcmd_safety_gate_test unitree_sdk2 pthread)
    add_test(NAME lowcmd_safety_gate_test COMMAND lowcmd_safety_gate_test)

    add_executable(state_estimator_test
        tests/state_estimator_test.cpp
        src/config/Tuning.cpp
    )
    target_link_libraries(state_estimator_test unitree_sdk2 pthread)
    add_test(NAME state_estimator_test COMMAND state_estimator_test)

    add_executable(arm_overlay_limiter_test tests/arm_overlay_limiter_test.cpp)
    add_test(NAME arm_overlay_limiter_test COMMAND arm_overlay_limiter_test)

    add_executable(input_quest_stick_test tests/input_quest_stick_test.cpp
        src/config/Tuning.cpp src/input/KeyboardX11.cpp)
    target_link_libraries(input_quest_stick_test unitree_sdk2 ${X11_LIBRARIES} pthread)
    add_test(NAME input_quest_stick_test COMMAND input_quest_stick_test)

    add_executable(teleop_receiver_test tests/teleop_receiver_test.cpp)
    target_link_libraries(teleop_receiver_test pthread)
    add_test(NAME teleop_receiver_test COMMAND teleop_receiver_test)

    add_executable(upper_body_streams_test tests/upper_body_streams_test.cpp)
    target_include_directories(upper_body_streams_test PRIVATE ${CMAKE_CURRENT_SOURCE_DIR}/src)
    target_compile_options(upper_body_streams_test PRIVATE -UNDEBUG)
    target_link_libraries(upper_body_streams_test pthread)
    add_test(NAME upper_body_streams_test COMMAND upper_body_streams_test)

    add_executable(fall_detector_test
        tests/fall_detector_test.cpp
        src/config/Tuning.cpp
    )
    target_compile_definitions(fall_detector_test PRIVATE
        HB_TUNING_CONFIG_PATH="${CMAKE_CURRENT_SOURCE_DIR}/config/tuning.yaml")
    add_test(NAME fall_detector_test COMMAND fall_detector_test)

    add_executable(arm_gesture_player_test tests/arm_gesture_player_test.cpp)
    add_test(NAME arm_gesture_player_test COMMAND arm_gesture_player_test)

    add_executable(voice_gesture_owner_test tests/voice_gesture_owner_test.cpp)
    add_test(NAME voice_gesture_owner_test COMMAND voice_gesture_owner_test)

    add_executable(home_dance_exit_test tests/home_dance_exit_test.cpp)
    add_test(NAME home_dance_exit_test COMMAND home_dance_exit_test)

    add_executable(gesture_handover_guard_test tests/gesture_handover_guard_test.cpp)
    add_test(NAME gesture_handover_guard_test COMMAND gesture_handover_guard_test)

    add_executable(joint_trajectory_head_test
        tests/joint_trajectory_head_test.cpp
        src/motion/JointTrajectory.cpp
        ${CNPY_DIR}/cnpy.cpp
    )
    target_link_libraries(joint_trajectory_head_test ZLIB::ZLIB)
    add_test(NAME joint_trajectory_head_test COMMAND joint_trajectory_head_test)

    add_executable(ankle_limits_test
        tests/ankle_limits_test.cpp
        src/motion/JointTrajectory.cpp
        ${CNPY_DIR}/cnpy.cpp
    )
    target_link_libraries(ankle_limits_test ZLIB::ZLIB)
    add_test(NAME ankle_limits_test COMMAND ankle_limits_test
             ${CMAKE_CURRENT_SOURCE_DIR}/motions/getup.npz
             ${CMAKE_CURRENT_SOURCE_DIR}/motions/liedown.npz)

    add_executable(flat_policy_profile_test tests/flat_policy_profile_test.cpp)
    add_test(NAME flat_policy_profile_test COMMAND flat_policy_profile_test)

    add_executable(flat_plus_history_test tests/flat_plus_history_test.cpp)
    add_test(NAME flat_plus_history_test COMMAND flat_plus_history_test)

    add_executable(gait_mode_scheduler_test tests/gait_mode_scheduler_test.cpp)
    add_test(NAME gait_mode_scheduler_test COMMAND gait_mode_scheduler_test)

    add_executable(command_gated_phase_test tests/command_gated_phase_test.cpp)
    add_test(NAME command_gated_phase_test COMMAND command_gated_phase_test
        ${CMAKE_CURRENT_SOURCE_DIR}/tests/data/command_gated_phase_trace.txt)

    add_executable(armfree_native_phase_inference_test
        tests/armfree_native_phase_inference_test.cpp src/policy/OnnxPolicy.cpp)
    target_link_libraries(armfree_native_phase_inference_test ${ONNXRUNTIME_LIB} unitree_sdk2 pthread)
    add_test(NAME armfree_native_phase_inference_test COMMAND armfree_native_phase_inference_test
        ${CMAKE_CURRENT_SOURCE_DIR} ${CMAKE_CURRENT_SOURCE_DIR}/tests/data/command_gated_phase_trace.txt)
    add_test(NAME t1_native_phase_inference_test COMMAND armfree_native_phase_inference_test
        ${CMAKE_CURRENT_SOURCE_DIR} ${CMAKE_CURRENT_SOURCE_DIR}/tests/data/t1_command_gated_phase_trace.txt
        t1_settle05_iter19999 1.0)
    add_test(NAME t1_policy_period_test COMMAND bash
        ${CMAKE_CURRENT_SOURCE_DIR}/tests/t1_policy_period_test.sh
        ${CMAKE_CURRENT_SOURCE_DIR} $<TARGET_FILE:run_r1>)

    # Multigait v2573/v2574: FSM parity with the Python training env, then the
    # HB controller on the shipped bundle (identity, obs layout, timing clock).
    add_executable(multigait_v2573_runtime_parity_test
        tests/multigait_v2573_runtime_parity_test.cpp src/gait/LegFK.cpp)
    add_test(NAME multigait_v2573_runtime_parity_test COMMAND multigait_v2573_runtime_parity_test
        ${CMAKE_CURRENT_SOURCE_DIR}/tests/data/multigait_v2573_push_runtime_trace.txt.gz)
    add_test(NAME multigait_v2572_runtime_parity_test COMMAND multigait_v2573_runtime_parity_test
        ${CMAKE_CURRENT_SOURCE_DIR}/tests/data/multigait_v2572_runtime_trace.txt.gz v2572)
    add_test(NAME multigait_v2573_turnabduct_runtime_parity_test COMMAND multigait_v2573_runtime_parity_test
        ${CMAKE_CURRENT_SOURCE_DIR}/tests/data/multigait_v2573_turnabduct_runtime_trace.txt.gz turnabduct)
    add_executable(multigait_v2573_controller_test tests/multigait_v2573_controller_test.cpp
        src/policy/OnnxPolicy.cpp src/gait/LegFK.cpp)
    target_link_libraries(multigait_v2573_controller_test ${ONNXRUNTIME_LIB} unitree_sdk2 pthread)
    add_test(NAME multigait_v2573_controller_test COMMAND multigait_v2573_controller_test
        ${CMAKE_CURRENT_SOURCE_DIR})

    add_executable(policy_bundle_test tests/policy_bundle_test.cpp)
    add_test(NAME policy_bundle_test COMMAND policy_bundle_test ${CMAKE_CURRENT_SOURCE_DIR})

    add_executable(gait_golden_trace_test tests/gait_golden_trace_test.cpp)
    add_test(
        NAME gait_golden_trace_test
        COMMAND gait_golden_trace_test
                ${CMAKE_CURRENT_SOURCE_DIR}/tests/data/gait_golden_trace.txt)

    add_test(
        NAME policy_artifact_manifest_test
        COMMAND bash ${CMAKE_CURRENT_SOURCE_DIR}/tests/policy_artifact_manifest_test.sh
                       ${CMAKE_CURRENT_SOURCE_DIR})

    add_test(
        NAME flat_plus_profiles_preflight_test
        COMMAND bash ${CMAKE_CURRENT_SOURCE_DIR}/tests/flat_plus_profiles_preflight_test.sh
                       ${CMAKE_CURRENT_SOURCE_DIR} $<TARGET_FILE:run_r1>)

    add_test(
        NAME flat_plus_v5_preflight_test
        COMMAND bash ${CMAKE_CURRENT_SOURCE_DIR}/tests/flat_plus_profiles_preflight_test.sh
                       ${CMAKE_CURRENT_SOURCE_DIR} $<TARGET_FILE:run_r1>
                       gait_0917_v5_a1 gait_0917_v5_a2a)

    add_test(
        NAME flat_plus_armfree_settle_config_test
        COMMAND bash ${CMAKE_CURRENT_SOURCE_DIR}/tests/flat_plus_profiles_preflight_test.sh
                       ${CMAKE_CURRENT_SOURCE_DIR} $<TARGET_FILE:run_r1>
                       gait_0917_armfree_settle_override)

    add_executable(flat_plus_base83_golden_test tests/flat_plus_base83_golden_test.cpp)
    target_link_libraries(flat_plus_base83_golden_test unitree_sdk2 pthread)
    add_test(
        NAME flat_plus_base83_golden_test
        COMMAND flat_plus_base83_golden_test
                ${CMAKE_CURRENT_SOURCE_DIR}/tests/data/flat_plus_golden_trace.txt)

    add_executable(flat_plus_golden_trace_test tests/flat_plus_golden_trace_test.cpp)
    add_test(
        NAME flat_plus_golden_trace_test
        COMMAND flat_plus_golden_trace_test
                ${CMAKE_CURRENT_SOURCE_DIR}/tests/data/flat_plus_golden_trace.txt)

    add_executable(onnx_input_contract_test
        tests/onnx_input_contract_test.cpp
        src/policy/OnnxPolicy.cpp
    )
    target_link_libraries(onnx_input_contract_test ${ONNXRUNTIME_LIB})
    target_compile_definitions(onnx_input_contract_test PRIVATE
        HB_DOREMON_MODEL="${CMAKE_CURRENT_SOURCE_DIR}/policies/dance/doremon_v8/policy.onnx")
    add_test(NAME onnx_input_contract_test COMMAND onnx_input_contract_test)

    # r1_wb_legs_v1_blind: obs/action/target parity with the Python golden
    # (scripts/make_wb_legs_golden.py). Tolerance covers onnxruntime versions.
    add_executable(wb_legs_golden_test tests/wb_legs_golden_test.cpp
        src/policy/OnnxPolicy.cpp)
    target_link_libraries(wb_legs_golden_test unitree_sdk2 ${ONNXRUNTIME_LIB})
    target_compile_definitions(wb_legs_golden_test PRIVATE
        HB_WB_LEGS_MODEL="${CMAKE_CURRENT_SOURCE_DIR}/policies/locomotion/u1_seed42/policy.onnx"
        HB_WB_LEGS_TRACE="${CMAKE_CURRENT_SOURCE_DIR}/tests/data/wb_legs_golden_trace.txt")
    add_test(NAME wb_legs_golden_test COMMAND wb_legs_golden_test)

    # r1_wb_legs_gait_h4_v1_blind (U4): FSM mode + 287-D obs/action/target parity
    # with the loco FSM and an Isaac Lab history (scripts/make_wb_legs_gait_golden.py).
    add_executable(wb_legs_gait_golden_test tests/wb_legs_gait_golden_test.cpp
        src/policy/OnnxPolicy.cpp)
    target_link_libraries(wb_legs_gait_golden_test unitree_sdk2 ${ONNXRUNTIME_LIB})
    target_compile_definitions(wb_legs_gait_golden_test PRIVATE
        HB_WB_LEGS_GAIT_MODEL="${CMAKE_CURRENT_SOURCE_DIR}/policies/locomotion/u4_seed42/policy.onnx"
        HB_WB_LEGS_GAIT_TRACE="${CMAKE_CURRENT_SOURCE_DIR}/tests/data/wb_legs_gait_golden_trace.txt"
        HB_WB_LEGS_GAIT_ACTION_DIM=12)
    add_test(NAME wb_legs_gait_golden_test COMMAND wb_legs_gait_golden_test)

    # U11: cùng contract U4 (one-hot raw trong ONNX).
    add_executable(wb_legs_gait_u11_golden_test tests/wb_legs_gait_golden_test.cpp
        src/policy/OnnxPolicy.cpp)
    target_link_libraries(wb_legs_gait_u11_golden_test unitree_sdk2 ${ONNXRUNTIME_LIB})
    target_compile_definitions(wb_legs_gait_u11_golden_test PRIVATE
        HB_WB_LEGS_GAIT_MODEL="${CMAKE_CURRENT_SOURCE_DIR}/policies/locomotion/u11_seed42/policy.onnx"
        HB_WB_LEGS_GAIT_TRACE="${CMAKE_CURRENT_SOURCE_DIR}/tests/data/wb_legs_gait_u11_golden_trace.txt"
        HB_WB_LEGS_GAIT_ACTION_DIM=12)
    add_test(NAME wb_legs_gait_u11_golden_test COMMAND wb_legs_gait_u11_golden_test)

    # U12: cùng contract U4 (push train mạnh hơn).
    add_executable(wb_legs_gait_u12_golden_test tests/wb_legs_gait_golden_test.cpp
        src/policy/OnnxPolicy.cpp)
    target_link_libraries(wb_legs_gait_u12_golden_test unitree_sdk2 ${ONNXRUNTIME_LIB})
    target_compile_definitions(wb_legs_gait_u12_golden_test PRIVATE
        HB_WB_LEGS_GAIT_MODEL="${CMAKE_CURRENT_SOURCE_DIR}/policies/locomotion/u12_seed42/policy.onnx"
        HB_WB_LEGS_GAIT_TRACE="${CMAKE_CURRENT_SOURCE_DIR}/tests/data/wb_legs_gait_u12_golden_trace.txt"
        HB_WB_LEGS_GAIT_ACTION_DIM=12)
    add_test(NAME wb_legs_gait_u12_golden_test COMMAND wb_legs_gait_u12_golden_test)

    # U13a: cùng contract U4 (U12 + settle dwell 0.5 s từ metadata).
    add_executable(wb_legs_gait_u13a_golden_test tests/wb_legs_gait_golden_test.cpp
        src/policy/OnnxPolicy.cpp)
    target_link_libraries(wb_legs_gait_u13a_golden_test unitree_sdk2 ${ONNXRUNTIME_LIB})
    target_compile_definitions(wb_legs_gait_u13a_golden_test PRIVATE
        HB_WB_LEGS_GAIT_MODEL="${CMAKE_CURRENT_SOURCE_DIR}/policies/locomotion/u13a_seed42/policy.onnx"
        HB_WB_LEGS_GAIT_TRACE="${CMAKE_CURRENT_SOURCE_DIR}/tests/data/wb_legs_gait_u13a_golden_trace.txt"
        HB_WB_LEGS_GAIT_ACTION_DIM=12)
    add_test(NAME wb_legs_gait_u13a_golden_test COMMAND wb_legs_gait_u13a_golden_test)

    # U14a: cùng contract U4 (U13a + actuator vendor_bm + mirror; gain/scale từ metadata).
    add_executable(wb_legs_gait_u14a_golden_test tests/wb_legs_gait_golden_test.cpp
        src/policy/OnnxPolicy.cpp)
    target_link_libraries(wb_legs_gait_u14a_golden_test unitree_sdk2 ${ONNXRUNTIME_LIB})
    target_compile_definitions(wb_legs_gait_u14a_golden_test PRIVATE
        HB_WB_LEGS_GAIT_MODEL="${CMAKE_CURRENT_SOURCE_DIR}/policies/locomotion/u14a_seed42/policy.onnx"
        HB_WB_LEGS_GAIT_TRACE="${CMAKE_CURRENT_SOURCE_DIR}/tests/data/wb_legs_gait_u14a_golden_trace.txt"
        HB_WB_LEGS_GAIT_ACTION_DIM=12)
    add_test(NAME wb_legs_gait_u14a_golden_test COMMAND wb_legs_gait_u14a_golden_test)

    # U14c: cùng contract U4 (fine-tune U14a: hãm theo ramp, lệnh slew, tay nhanh hơn; KHÔNG đạt tiêu chí mô phỏng, chỉ để thử robot).
    add_executable(wb_legs_gait_u14c_golden_test tests/wb_legs_gait_golden_test.cpp
        src/policy/OnnxPolicy.cpp)
    target_link_libraries(wb_legs_gait_u14c_golden_test unitree_sdk2 ${ONNXRUNTIME_LIB})
    target_compile_definitions(wb_legs_gait_u14c_golden_test PRIVATE
        HB_WB_LEGS_GAIT_MODEL="${CMAKE_CURRENT_SOURCE_DIR}/policies/locomotion/u14c_seed42/policy.onnx"
        HB_WB_LEGS_GAIT_TRACE="${CMAKE_CURRENT_SOURCE_DIR}/tests/data/wb_legs_gait_u14c_golden_trace.txt"
        HB_WB_LEGS_GAIT_ACTION_DIM=12)
    add_test(NAME wb_legs_gait_u14c_golden_test COMMAND wb_legs_gait_u14c_golden_test)

    # r1_wb_legs_armres_gait_h4_v1_ref (U10): 22 action (chân + residual tay), obs 408 với
    # tham chiếu tay qua ArmReferenceFilter, g và clamp soft limit.
    add_executable(wb_legs_armres_gait_golden_test tests/wb_legs_gait_golden_test.cpp
        src/policy/OnnxPolicy.cpp)
    target_link_libraries(wb_legs_armres_gait_golden_test unitree_sdk2 ${ONNXRUNTIME_LIB})
    target_compile_definitions(wb_legs_armres_gait_golden_test PRIVATE
        HB_WB_LEGS_GAIT_MODEL="${CMAKE_CURRENT_SOURCE_DIR}/policies/locomotion/u10_seed42/policy.onnx"
        HB_WB_LEGS_GAIT_TRACE="${CMAKE_CURRENT_SOURCE_DIR}/tests/data/wb_legs_armres_gait_golden_trace.txt"
        HB_WB_LEGS_GAIT_ACTION_DIM=22)
    add_test(NAME wb_legs_armres_gait_golden_test COMMAND wb_legs_armres_gait_golden_test)

    add_executable(tuning_include_test tests/tuning_include_test.cpp src/config/Tuning.cpp)
    target_include_directories(tuning_include_test PRIVATE ${CMAKE_CURRENT_SOURCE_DIR}/src)
    target_compile_definitions(tuning_include_test PRIVATE
        HB_TUNING_CONFIG_PATH="${CMAKE_CURRENT_SOURCE_DIR}/config/tuning.yaml")
    add_test(NAME tuning_include_test COMMAND tuning_include_test)
    # assert() is the check: keep it active in Release builds.
    add_executable(approach_release_test tests/approach_release_test.cpp)
    target_include_directories(approach_release_test PRIVATE ${CMAKE_CURRENT_SOURCE_DIR}/src)
    target_compile_options(approach_release_test PRIVATE -UNDEBUG)
    add_test(NAME approach_release_test COMMAND approach_release_test)

    add_executable(approach_heading_test tests/approach_heading_test.cpp src/config/Tuning.cpp)
    target_include_directories(approach_heading_test PRIVATE ${CMAKE_CURRENT_SOURCE_DIR}/src)
    target_compile_definitions(approach_heading_test PRIVATE
        HB_TUNING_CONFIG_PATH="${CMAKE_CURRENT_SOURCE_DIR}/config/tuning.yaml")
    target_compile_options(approach_heading_test PRIVATE -UNDEBUG)
    add_test(NAME approach_heading_test COMMAND approach_heading_test)

    add_executable(approach_speed_test tests/approach_speed_test.cpp src/config/Tuning.cpp)
    target_include_directories(approach_speed_test PRIVATE ${CMAKE_CURRENT_SOURCE_DIR}/src)
    target_compile_definitions(approach_speed_test PRIVATE
        HB_TUNING_CONFIG_PATH="${CMAKE_CURRENT_SOURCE_DIR}/config/tuning.yaml")
    target_compile_options(approach_speed_test PRIVATE -UNDEBUG)
    add_test(NAME approach_speed_test COMMAND approach_speed_test)

    add_executable(gait_scheduler_test tests/gait_scheduler_test.cpp src/config/Tuning.cpp)
    target_compile_definitions(gait_scheduler_test PRIVATE
        HB_TUNING_CONFIG_PATH="${CMAKE_CURRENT_SOURCE_DIR}/config/tuning.yaml")
    add_test(NAME gait_scheduler_test COMMAND gait_scheduler_test)

    add_test(NAME config_reader_test
        COMMAND bash "${CMAKE_CURRENT_SOURCE_DIR}/tests/config_reader_test.sh"
                     "${CMAKE_CURRENT_SOURCE_DIR}/../integration/scripts/config_reader.sh"
                     "${CMAKE_CURRENT_SOURCE_DIR}/config/tuning.yaml")

    # ./hb record: argv tới sensor_log trên robot (robot giả lập, không cần mạng/DDS).
    add_test(NAME hb_record_args_test
        COMMAND bash "${CMAKE_CURRENT_SOURCE_DIR}/tests/hb_record_args_test.sh")

    add_test(NAME preflight_test COMMAND run_r1 --preflight)
    set_tests_properties(preflight_test PROPERTIES
        ENVIRONMENT "HB_PROJECT_DIR=${CMAKE_CURRENT_SOURCE_DIR}")
endif()

# ─── dds_probe: công cụ đo sim2real (chỉ nghe DDS, không gửi gì) ───
# Chạy song song run_r1 lúc robot nhảy. Xem test/controller_lab/docs/PLAN_mimic_sim2real.md (C2, C3).
add_executable(dds_probe tools/dds_probe.cpp)
target_link_libraries(dds_probe unitree_sdk2 pthread)

# ─── record_motion: ghi quỹ đạo khớp từ built-in (chỉ nghe, không gửi gì) ───
# Dùng để tạo motions/getup.npz + motions/liedown.npz cho chức năng đứng lên/nằm
# xuống (L2+X). Xem docs/operation.md ở gốc repo.
add_executable(record_motion tools/record_motion.cpp ${CNPY_DIR}/cnpy.cpp)
target_link_libraries(record_motion unitree_sdk2 ZLIB::ZLIB pthread)

# ─── sensor_log: CSV mọi motor + IMU + tay cầm + lowcmd + pin (chỉ nghe, không gửi gì) ───
# Gọi qua ./hb record (build theo yêu cầu, không nằm trong build mặc định của robot).
add_executable(sensor_log tools/sensor_log.cpp)
target_link_libraries(sensor_log unitree_sdk2 pthread)
