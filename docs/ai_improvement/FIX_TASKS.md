# Kế hoạch triển khai tám tác vụ cải thiện R1

Astra 6.3 (medium) viết ngày 2026-12-21, theo [FIX_PLAN](FIX_PLAN.md). Coordinator đổi cách chia đợt: T1 không chung file với T3, T4 nên chạy cùng đợt 1.

## 1. Quy ước chung

Mốc đối chiếu là snapshot `8ef0b0d`. Số dòng bên dưới tính theo snapshot này. Giữ nguyên tám tác vụ, tách phần đo và phần sửa thành hai bước trong từng tác vụ. T4 và T5 làm tuần tự vì cùng sửa đường điều khiển tiếp cận.

### Ký hiệu đường dẫn

| Ký hiệu | Thư mục |
|---|---|
| `V` | `voice/hb_voice/` |
| `A` | `assistant/runtime/r1_assistant/` |
| `R` | `assistant/app/experiments/r1_object_grounding/p6_robot_local/` |
| `N` | `assistant/app/ai_modules/navigation/` |
| `P` | `assistant/app/experiments/r1_target_control/` |
| `L` | `test/ai_lab/` |
| `M` | `test/ai_lab/mujoco_loop/` |

### Quy định thực hiện

- Mỗi agent dùng một git worktree riêng trên train server, tạo nhánh từ mốc tích hợp được giao. Không push, không sửa `develop`.
- Dùng venv đã chuẩn bị. Chạy baseline trước khi sửa, lưu tên và traceback của bốn lỗi integration đã biết. Không chấp nhận lỗi mới.
- Chỉ sửa các tệp được giao và tạo tệp kiểm thử riêng. `assistant/` là bản xuất, giữ diff tối thiểu. Coordinator quản lý `assistant/EXPORT.json` và danh sách cần đồng bộ về nguồn xuất.
- OpenAI thật được phép sử dụng. Điều phối tổng lưu lượng dưới 200.000 token/phút, đặt mục tiêu 160.000 để có dư địa, giảm tốc khi gặp 429. Không lưu khóa vào Git hoặc log.
- Voice dùng `--silent-tts`, không gọi ElevenLabs. MuJoCo chạy tối đa 14 trial đồng thời trên toàn máy, mỗi trial một lõi, khoảng 45 giây. Mỗi trial dùng namespace và thư mục kết quả riêng.
- Không robot thật, không DDS ngoài namespace cô lập, không thay policy, không thay hành vi lái tay.
- Mọi ngưỡng dưới đây là **tiêu chí nghiệm thu đề xuất**, chưa phải kết quả đạt được.

## 2. Phiếu giao việc

### T1 — Micro ngừng gửi trước khi server chốt lượt

**Agent: Sonnet high.** Lỗi đã tái hiện được, phạm vi nhỏ nhưng cần xử lý đúng vòng đời phiên âm thanh.

**Tệp và hàm**

- `V/input.py:109,220,233,260–293,547` — `__init__`, `set_conversation_mode`, `_reset_hands_free_gate`, `_hands_free_frames`, `_read_loop`.
- `V/app.py:120–145,215,378,539` — `ServerTurnRealtimeLLMService`, `run_bot`, `sync_conversation_mode`, `on_mic_source_changed`.
- `L/live_voice.py:472–508,551–590` — `feed_audio`, `run_live_turn`.

**Thực hiện**

1. Tái hiện bằng gate thật. Harness hiện gửi thẳng PCM và khoảng lặng nên bỏ qua lỗi.
2. Giữ ngưỡng peak, ba khối preroll và hangover 1,5 giây. Sau hangover, nếu lượt còn mở, gửi PCM16 toàn số 0 cùng kích thước, tần số và nhịp khung.
3. Giới hạn tổng thời gian sau tiếng đủ lớn cuối cùng ở 6 giây. Tiếng nói trở lại phải tiếp tục lượt, không phát lại preroll đã gửi.
4. Nối sự kiện server chốt lượt với reset gate. Kiểm tra handler thực tế trong Pipecat của venv. Phân biệt `speech_stopped` và `input_audio_buffer.committed`, tránh sự kiện muộn xóa lượt mới.
5. Reset khi mute, đổi mic, đổi chế độ, mất kết nối và hết hạn. Sau commit, nhiễu nhỏ phải tiếp tục bị chặn.

**Cấm sửa** `gate.py`, `tts.py`, `output.py`, tuning và đường PTT.

**Test mới** `L/tests/test_t1_gate.py`

- `test_zero_tail_until_commit` kiểm tra từng byte bằng 0 và giới hạn 6 giây.
- `test_commit_rearms_noise_gate` kiểm tra hai lượt liên tiếp, xen nhiễu servo không tạo lượt.
- `test_resume_and_mute` kiểm tra không mất âm đầu, không gửi khi mute, không lặp khung.

**Đo và dừng** Chạy cùng 24 câu trước/sau, hai vòng, đặc biệt 1772 và 1929. Ghi riêng chốt sớm, không chốt và không trả lời. Yêu cầu 24/24 được chốt mỗi vòng, không phát sinh trả lời giả trong 10 phút nhiễu dưới ngưỡng. Dừng nếu gửi liên tục khi chưa có lời hoặc sau commit.

**Báo cáo** Thời điểm mở/đóng gate, số giây PCM thật và PCM 0, token audio đầu vào và chi phí tăng thêm nếu có dữ liệu tính giá. PCM 0 vẫn có thể tiêu tốn token.

### T2 — Giảm chờ và cắt lời khi rảnh tay

**Agent: Opus medium.** Phải cân bằng độ trễ, độ trọn câu và quyền chốt lượt giữa client với server.

**Tệp và hàm**

- `V/app.py:63–101,378,539` — `_openai_session_properties`, `sync_conversation_mode`, `on_mic_source_changed`.
- `V/input.py:260,547` — `_hands_free_frames`, `_read_loop`.
- `V/config.py:316–331,465`, `voice/config/tuning.yaml:199–203` — cấu hình VAD, `vad_eagerness_for`.
- `L/live_voice.py:79,101,238,472,509,551` — `derive_metrics`, `summarize_turns`, `schedule`, `feed_audio`, `finish_turn`, `run_live_turn`.

**Thực hiện**

1. Lấy T1 làm baseline. Đo riêng từ tiếng cuối đến server chốt, chữ đầu và `first_tts_text`.
2. So sánh Semantic VAD low/medium/high. Thêm 12 câu Việt ngắn và 12 câu có khoảng nghỉ giữa câu 0,8–1,5 giây.
3. Thử bộ xác định cuối câu cục bộ trong tệp mới `V/endpoint.py`, phối hợp độ dài khoảng lặng với dấu hiệu câu chưa trọn ý nếu có transcript kịp thời.
4. Nếu thử client commit, tắt quyền tự chốt tương ứng của server trong biến thể đó. Kiểm tra chỉ tạo một phản hồi. Không dùng transcript cuối lượt để quyết định chính thời điểm kết thúc lượt ấy.
5. Chỉ bật mặc định phương án vượt đủ ngưỡng. Giữ cấu hình mic dự phòng riêng.

**Cấm sửa** PTT, TTS, khóa cử chỉ, quyền camera, logic gọi công cụ.

**Test mới** `L/tests/test_t2_endpoint.py` gồm `test_pause_is_not_end`, `test_one_commit_one_reply`, `test_fallback_mic_preserved`. Kiểm tra khoảng nghỉ nội câu, số commit và cấu hình khi đổi nguồn.

**Đo và dừng** Chạy A/B xen kẽ ba vòng cùng 48 câu. Trên 24 câu gốc, yêu cầu P50 ≤1,4 giây, P95 ≤3 giây tới TTS, cắt ≤1/24 mỗi vòng, không mất lượt hoặc trả lời giả. Bộ bổ sung không tăng tỷ lệ cắt. Dừng nếu nhanh hơn nhờ loại bỏ lượt lỗi.

**Báo cáo** Phân vị từng khâu, mẫu số hợp lệ, từng câu bị cắt, timeout và token. Không suy diễn độ trễ loa.

### T3 — Giữ hướng khi tiếp cận

**Agent: Sonnet xhigh.** Cần phân biệt sai số yaw, trượt ngang và chuyển quyền điều khiển C++.

**Tệp và hàm**

- `controller/src/app/ApplicationPolicy.cpp:58–89,199–226,339–377` — `ApplyHeadingHold`, `RunPolicy`, `UpdateBaseCommand`.
- `controller/src/app/Application.hpp:458` — trạng thái giữ hướng.
- `M/trial.py:90,188,323,349` — `main`, `yaw_of`, `measure`.

**Thực hiện**

1. Dùng giá trị trả về của `approach_receiver_.Apply()` tại dòng 365 để xác định APV thực sự nắm lệnh. Đối chiếu `controller/src/input/ApproachReceiver.hpp:83–118`.
2. Tạo trạng thái riêng cho tiếp cận. Reset hướng tham chiếu khi chuyển chủ lệnh, dừng, quay chủ động hoặc mất quyền.
3. Thử hold2 với ngưỡng gyro 3 rad/s, Kp 2, tốc độ tối thiểu 0,05 m/s. Chạy thêm ba biến thể chỉ thay từng tham số.
4. Giữ giới hạn yaw và bảo vệ IMU nhảy góc. Ghi quỹ đạo ngang, yaw, bearing, thời điểm và lý do chốt lại hướng.
5. Rebuild `run_r1` sau mỗi thay đổi C++. Ghi hash binary tương ứng.

**Cấm sửa** `controller/config/locomotion.yaml`, `ApproachReceiver.hpp`, model policy và mã navigation Python.

**Test mới** `controller/tests/approach_heading_test.cpp` kiểm tra `ManualUnchanged`, `RelatchOnOwnerChange`, `SteeringOverridesHold`, `ImuJumpResetsReference`.

**Đo và dừng** Ít nhất 30 cặp cùng khoảng cách, seed và mặt sàn, hướng xuất phát thẳng. Yêu cầu trung bình tuyệt đối bearing cuối ≤8°, yaw thay đổi ≤7°, RMS lệch ngang giảm. Số lần đảo dấu vận tốc quay và số lần ngã không tăng. Chạy thêm `stick`, `estop`, `cancel`. Dừng nếu chuyển sang lái tay gây giật hoặc chỉ cải thiện góc cuối.

**Báo cáo** Bảng từng biến thể, quỹ đạo và số lần reset trên mỗi mét.

### T4 — Kiểm tra dữ liệu trước khi nhận lệnh S04-G1

**Agent: Opus medium.** Hai đường API có cơ chế bất đồng bộ riêng, liên quan quyền sở hữu, hủy và chống nhận trùng.

**Tệp và hàm**

- `A/service.py:131,214,248` — `submit`, `_run`, `cancel`.
- `A/backends.py:92,113` — `_approach_round`, `_approach`.
- `A/voice.py:150–180` — `invoke`.
- `R/runtime.py:190–290,373–391,414–490` — `perception`, `Manager.submit`, `snapshot`, `run`.
- `V/approach_tools.py:32–50` — `start`, `progress`, `tools`.
- `L/drivers.py:745,922,979,1015` — `VisionRobotBackends.run`, `manager_run`, `base_call`, `route`.
- `L/tests/test_s04_cases.py:20,59,67,100`.

**Thực hiện**

1. Tách giữ chỗ `checking` khỏi `accepted` cho `approach` ở cả assistant và base. Trả mã theo dõi ngay, không giữ socket chờ camera.
2. Tạo bước kiểm tra chỉ đọc trước khi chạy backend chuyển động. Kiểm tra calibration tồn tại, kích thước ảnh khớp, mục tiêu hợp lệ, depth hữu hạn, còn mới, đủ mẫu và có phép chuyển sang hệ thân.
3. Không coi GPU ready, bbox hoặc `navigation_ready=False` trong dữ liệu chẩn đoán là chứng cứ duy nhất. Dùng điều kiện đo thực tế của chiến lược đang chạy.
4. Chuyển sang accepted đúng một lần sau kiểm tra lại cancel, teleop, quyền và độ mới. Không gọi `_face`, mở APV hoặc quay robot trước khi đủ điều kiện. Giữ shadow quan sát.
5. Cập nhật polling, duplicate, timeout, giải phóng camera. Driver ghi riêng kiểm tra và admission thực, không đổi bộ đếm để che lỗi.
6. Bỏ `known_gap` ở `L/cases/S04_NO_DATA_ADMISSION_{A,B}.json` sau khi đạt. Rà các fixture calibration/depth đang kỳ vọng nhận rồi thất bại, trình coordinator duyệt thay đổi kỳ vọng tương ứng.

**Cấm sửa** `visual_segments.py`, ngưỡng depth, điều kiện an toàn và dữ liệu đầu vào fixture.

**Test mới** `L/tests/test_t4_admission.py` gồm `test_missing_data_never_admitted`, `test_cancel_during_check`, `test_duplicate_check_once`, `test_shadow_no_apv`.

**Đo và dừng** Chạy toàn bộ S04 hai lần trước/sau. G1 A/B phải PASS với `admitted=[]`, `backend_runs=0`, `motion_permitted=0`. Ca hợp lệ nhận đúng một lần, trace xác định được thứ tự kiểm tra trước admission. Dừng nếu còn tác vụ mồ côi, deadlock hoặc hạ chuẩn kiểm tra.

**Báo cáo** Sơ đồ trạng thái, trace hai API và diff từng kỳ vọng fixture.

### T5 — Mất dấu thì dừng và tìm lại

**Agent: Sonnet xhigh.** Thay đổi hành vi đã được chủ robot duyệt, cần xử lý cả lúc đang đi mù và vòng tìm lại.

**Tệp và hàm**

- `N/visual_segments.py:86,114,141,167–265` — `collect_look`, `dead_reckon`, `observe`, `update`.
- `R/runtime.py:391,433–520` — `Manager.run`.
- `A/backends.py:75–82,113–177` — `LOST_TARGET`, `_face`, `_approach`.
- `M/sim_sensor.py:73–105`, `M/trial.py:90,349` — `perception`, `main`, `measure`.

**Thực hiện**

1. Loại đường tiếp tục bằng `dead_reckon` và kết quả `estimated_goal_dead_reckoned`.
2. Ngay cả khi `blind=True`, theo dõi mất dấu rõ ràng, đổi ID, lỗi cảm biến, worker chết và quá hạn quan sát. Phân biệt chưa có frame mới với mất dấu.
3. Ngừng phát lệnh tiến ngay khi xác nhận mất dấu, xóa kế hoạch cũ, kết thúc vòng với lý do rõ ràng. Xác nhận STOP và RELEASE trước khi tìm lại.
4. Dùng vòng tìm lại sẵn có trong `_approach`. Chỉ tiến khi grounding và depth mới vượt T4. Duy trì tổng ngân sách thời gian, quãng đường và số vòng.
5. Không tìm lại khi hủy, mất quyền, emergency hoặc chưa xác nhận dừng. Base không có bộ tìm lại thì dừng và báo mất mục tiêu.

**Cấm sửa** Tuning bước đi, khoảng dừng, controller và quyền teleop.

**Test mới** `L/tests/test_t5_loss.py` kiểm tra `test_loss_during_blind_advance`, `test_reacquire_requires_fresh_depth`, `test_no_retry_after_revocation`.

**Đo và dừng** Chạy `vision_lost` và mất dấu ở ALIGN/ADVANCE/RECHECK, mỗi loại 10 seed. Ghi thời điểm lỗi ngay tại sensor vì `trial.py:223` chưa đánh dấu lỗi này. Yêu cầu 0 lệnh tiến mới sau tick xử lý mất dấu, 0 lần tiếp tục trước đo lại, 0 lần báo tới giả. Dừng nếu tỷ lệ hoàn thành 30 ca bình thường giảm quá 5 điểm phần trăm.

**Báo cáo** Thời gian dừng, quãng trôi, số lần tìm lại và thứ tự ACK.

### T6 — Sai số chỉ tay

**Agent: Opus low.** Cần phân rã sai số hình học, nghiệm IK và bám khớp.

**Tệp và hàm** `P/vision_geometry.py:32,45,77–106` — `camera_pose`, `solve_head_point`, `combined_target`; `P/control.py:123` — `point_arm`; `P/pipeline.py:68,190` — `main`; `M/trial.py:264–322` — `point`.

**Thực hiện**

1. Chạy `M/cases_point.txt` với khoảng cách giả định 1,5 m, sau đó với khoảng cách Euclid thật từ camera trong mô phỏng.
2. Tính sai số tia chỉ bằng FK ở tư thế yêu cầu và tư thế thực đạt, cùng hệ tọa độ và điểm đầu ngón.
3. Thêm đầu vào khoảng cách tùy chọn có nguồn, độ mới và kiểm tra hợp lệ. Giữ mặc định hiện tại nếu thiếu số đo đáng tin cậy.
4. Nếu còn lệch, kiểm tra trục cổ tay, offset, seed IK và thời gian ổn định. Không đưa ground truth vào runtime.

**Cấm sửa** Gain, mô-men, policy, giới hạn khớp và `runtime.py`.

**Test mới** `L/tests/test_t6_point.py` gồm `test_range_is_ray_norm`, `test_invalid_range_fallback`, `test_unreachable_stays_rejected`.

**Đo và dừng** Cùng 10 tư thế, ba lần mỗi biến thể. Tám tư thế khả thi cần sai số thực trung bình ≤5°, tối đa ≤8°. Hai tư thế ngoài tầm vẫn bị từ chối. Dừng nếu chỉ đạt với khoảng cách lý tưởng hoặc vượt giới hạn khớp.

**Báo cáo** Sai số từng tư thế, từng khớp và nguồn khoảng cách. MuJoCo không có khớp đầu.

### T7 — Chọn nhầm khi vật được hỏi không tồn tại

**Agent: Sonnet xhigh.** Cần kiểm chứng nhận dạng độc lập và kiểm soát tỷ lệ từ chối nhầm.

**Tệp và hàm**

- `assistant/app/ai_modules/vision/openai_grounding.py:52,155–174,214,229,266` — `validate_proposal`, `label_contradicts`, `check_label`, `pixel_box`, `build_request`, `query_openai`, `extract_proposal`.
- `assistant/app/experiments/r1_object_grounding/p2_bbox_baseline/run.py:21,110–116` — `main`.
- `R/runtime.py:391,419–425` — `Manager.run`.
- `L/vla/cloud_p03.py:62`, `L/vla/analyse_p03.py:55,139` — `ask`, `classify`, `recognition_summary`.

**Thực hiện** Giữ bộ kiểm tra nhãn. Với `selected`, cắt bbox có lề từ ảnh gốc, kiểm tra độc lập loại vật, màu và thuộc tính phân biệt. Không cung cấp nhãn dự đoán cũ cho bước xác minh. Mâu thuẫn thì từ chối, thiếu bằng chứng thì hỏi lại. Dùng chung ở đường chỉ và tiếp cận. Giới hạn timeout, ghi riêng token từng lần gọi.

**Cấm sửa** Split P03, đáp án, ảnh chuẩn, IK và điều kiện admission.

**Test mới** `L/tests/test_t7_verify.py` kiểm tra `test_pink_is_not_red`, `test_uncertain_never_selected`, `test_positive_survives`, `test_verifier_timeout_blocks_action`.

**Đo và dừng** Chạy lại 150 cảnh P03, thêm 24 cảnh mới có vật thật. Yêu cầu 0/24 chọn sai khi vắng vật, recall cảnh có vật giảm ≤2 điểm phần trăm, đúng ≥23/24 cảnh mới, P95 tăng ≤2 giây. Dừng nếu đạt nhờ từ chối hàng loạt.

**Báo cáo** Ma trận nhầm lẫn, từng ca đổi quyết định, độ trễ và chi phí tăng.

### T8 — Thu hẹp khoảng dừng về 0,90–1,10 m

> **Bỏ theo D28 (2026-12-22).** Chủ robot chấp nhận 0,80–1,20 m. Phần kiểm tra dừng gộp vào W2 trong [WALK_VISION_PLAN](WALK_VISION_PLAN.md).

**Agent: Sonnet high.** Bài toán hiệu chỉnh có thước đo rõ, phụ thuộc đường đi sau T3 và T5.

**Tệp và hàm** `assistant/config/approach.json:30–31,246–251`; `N/visual_segments.py:54,74,98,123,167` — `__init__`, `accumulate`, `begin_look_once`, `plan_look_once`, `update`; `M/trial.py:90,349` — `main`, `measure`.

**Thực hiện**

1. Đo lại sau T3/T5. Ghi khoảng cách lúc bắt đầu phanh, lúc vận tốc về 0 và sau ổn định.
2. Phân nhóm theo tốc độ, chiều dài đoạn và quãng trôi. Thử bù trôi có giới hạn cho đoạn cuối, giữ dự phòng khi dữ liệu thiếu tin cậy.
3. Xử lý trường hợp kế hoạch dưới 0,02 m nhưng còn ngoài dung sai. Đo lại trước khi báo xong, giới hạn số lần hiệu chỉnh.
4. Không bỏ thẳng dự phòng 0,24 m. Không dùng khoảng cách mô phỏng thật làm đầu vào điều khiển.

**Cấm sửa** Controller, logic mất dấu, mô hình depth và bán kính vật.

**Test mới** `L/tests/test_t8_stop.py` gồm `test_short_plan_rechecks`, `test_already_close_no_advance`, `test_uncertain_depth_preserves_margin`.

**Đo và dừng** Chạy 14 ca chuẩn gồm 10 ca đầu và `rep25_1–4`, mỗi ca ba lần. Yêu cầu 42/42 khoảng `stop_pelvis_to_surface_m` trong 0,90–1,10 m. Chạy toàn bộ bias 0,8–1,4, noise, delay, slippery, motor delay và near. Dừng nếu `closest_body_gap_m` nhỏ nhất giảm ở bất kỳ nhóm depth sai nào, có tiếp xúc hoặc tiến thêm khi đã quá gần.

**Báo cáo** Min/max, P50/P95 sai số tuyệt đối so với 1 m, bảng quãng trôi và khoảng hở từng seed.

## 3. Các đợt triển khai và cổng duyệt

| Đợt | Agent chạy song song | Điều kiện tích hợp |
|---|---|---|
| 1 | T1, T3, T4 | Gate thật vượt kiểm thử, 1772/1929 được chốt. Binary C++ và kết quả giữ hướng. Hai đường G1 và toàn bộ S04 |
| 2 | T2, T5 | Duyệt độ trễ và cắt lời. Xác minh dừng, release, tìm lại, hủy và chuyển quyền |
| 3 | T6, T7, rồi T8 | Sai số tay, chọn nhầm vật. T8 chạy lại ma trận tiếp cận sau tích hợp |

### Quyền sửa tệp dùng chung

| Tệp | Thứ tự chủ sở hữu |
|---|---|
| `assistant/EXPORT.json` | Chỉ coordinator, cập nhật hash sau mỗi lần tích hợp |
| `visual_segments.py` | T5 → T8 |
| `runtime.py` | T4 → T5 → T7 |
| `trial.py` | T3 → T5 → T6 → T8 |
| `backends.py` | T4 → T5 |
| `input.py`, `app.py`, `live_voice.py` | T1 → T2 |

Mỗi đợt bắt đầu từ mốc coordinator đã duyệt. Agent không tự lấy thay đổi từ worktree khác. Nếu không đạt ngưỡng, giữ kết quả đo và bản thử riêng, không bật thay đổi mặc định.

### Hồ sơ bàn giao bắt buộc

Mỗi agent nộp commit cục bộ, danh sách tệp, lệnh tái chạy, seed, cấu hình, bảng trước/sau, đường dẫn log đã lọc bí mật, kết luận đạt hoặc chưa đạt và cách hoàn tác.

Coordinator kiểm tra diff ngoài phạm vi, hash export, bốn lỗi integration nền và chạy hồi quy cuối. Mọi kết luận về microphone thật, tiếng loa, camera, depth thật, IMU, độ trượt và tải Jetson đều để dành cho đợt xác nhận phần cứng.
