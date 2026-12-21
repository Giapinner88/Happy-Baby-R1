# Hợp đồng logic v1 • đề xuất, chưa thay wire protocol

Coordinator duyệt schema trước khi worker song song. Dùng kiểu dữ liệu hiện hữu nếu tương đương. Những trường bổ sung nằm trong adapter hoặc telemetry. Không sửa ABI controller/DDS, tên tool, tên service hay path runtime tùy tiện.

| Bản ghi | Trường cần có | Bất biến |
|---|---|---|
| Turn | session_id, turn_id, generation, mode, source, started_ns, deadline_ns | Khóa không tái sử dụng sau reconnect. Tăng generation khi ngắt |
| AudioChunk | turn, seq, sample_rate_hz, channels, format, pcm, final | Ranh giới rõ, không suy từ độ dài; kiểm số byte phù hợp format |
| Utterance | turn, locale, text, is_final, source | Chỉ final hoặc tín hiệu đủ điều kiện theo policy mới mở quyền |
| VisionGrant | request_id, turn, scope, expires_ns, used | Một lần theo phạm vi, không log token, không tái sử dụng |
| Frame | frame_id, captured_ns, clock_domain, rgb, depth_optional, calibration_id, pose_ts | RGB/BGR tường minh, depth m, thiếu → unknown. Không trộn clock |
| Intent | name, args, evidence, valid_until, clarification | Sơ đồ đối số allowlist. Không thực thi thẳng chuỗi từ model |
| SkillRequest | request_id, turn, skill, args, deadline, owner | Retry đọc trạng thái, không lặp admission mù |
| SkillStatus | request_id, task_id, phase, terminal, reason_code, observed_ns | ACK không phải thành công. Kết quả cũ không ghi đè terminal |
| PolicyProposal | observation_id, contract_id, actions, dt_s, horizon, confidence_optional | Chỉ xuất đề xuất trong nghiên cứu; thiếu frame/unit/order thì reject |
| TraceEvent | run, session, turn, attempt, kind, event, mono_ns, status | Không chứa raw media, keys hoặc nội dung nói |

### Quy tắc đồng thời

1. Giới hạn lượt, deadline và generation ngay ở ingress. Kiểm tra lại tại tool callback và sink sau mỗi await có nguy cơ trả kết quả trễ.
2. Gate đóng → ngừng nhận đầu vào theo hợp đồng, vô hiệu hóa audio cũ và xả hàng đợi phù hợp. Hủy speech độc lập với hủy nhiệm vụ vật lý. Lệnh hủy task đi qua coordinator.
3. Trước khi có task_id dùng request_id hiện hữu. Với ACK thất lạc, hỏi trạng thái hoặc báo chưa biết. Không giả định không chạy.
4. Camera lease giữ đến khi worker thật sự kết thúc, kể cả khi await đã bị cancel. Release trong finally. Định nghĩa rõ lock order, không chờ TTS khi giữ camera.
5. Mọi backend qua cùng validation. Fallback chỉ trước side effect và trước khi phát đoạn giọng đầu, không replay motion.
6. Ví dụ vòng đời: s1/t7/g0 nhận hai delta, user ngắt → g1. Packet g0 bị loại. Nếu task t7 đang chạy, chỉ một cancel hợp lệ mới thay đổi trạng thái task. Tạo t8 không làm t7 tự thành công.

## Ánh xạ v1 vào code (A03)

Chốt để viết test, không đổi wire protocol. "Không có" nghĩa là code hiện tại chưa giữ trường đó.

| Khái niệm | Code hiện tại | Khoảng trống |
|---|---|---|
| Turn | `TurnLatencyTracker._sequence`, về 1 ở mỗi phiên | Không có session_id hay generation. Bộ phân tích tách phiên khi số lượt không tăng |
| Hủy lời nói | `GestureResponseGuard._handle_interruption`, `ResilientElevenLabsTTSService._retire_context` | Context ID thay cho generation, nhớ 64 ID gần nhất |
| VisionGrant | `r1_assistant.voice.CONSENT`, TTL 60 s, chờ transcript 3 s, dùng một lần | Không gắn turn hay phạm vi. Không có ở chế độ thường |
| Camera lease | `Coordinator.reserve_camera` + flock trong `capture` | Chủ sở hữu là Coordinator, chế độ thường chỉ có `_capture_lock` |
| SkillRequest | `Coordinator.submit`, `request_id` = tool_call_id | Hủy trước khi nhận được ghi ở `cancelled_requests` |
| SkillStatus | `Coordinator.snapshot` | ACK hủy là `cancel_requested`, terminal chỉ có sau khi backend xác nhận dừng |
| Chọn overlay | `integration/scripts/run_voice.sh` theo `/etc/hb/assistant_enabled` | Chế độ thật trên robot chưa biết (D11) |
| Giọng | `VoiceConfig.load`, và `install_tts_fallback` của overlay | Hai nơi cùng có thể đổi sang OpenAI (D12) |

## Ma trận tool (S01)

| Tool | Có ở | Tham số bắt buộc | Điều kiện chạy | Kết quả chưa phải là xong |
|---|---|---|---|---|
| inspect_camera | cả hai mode | không | Lời nói của lượt này là yêu cầu nhìn | — |
| find_and_point | assistant | query 1–180 ký tự | Yêu cầu tìm/chỉ, teleop tắt, không có tác vụ khác | needs_clarification |
| approach_object | assistant, hoặc marker approach | query | Như trên | accepted, shadow |
| cancel_task, task_status | assistant | không | Không cần đồng ý | cancel_requested, stop_unconfirmed |
| cancel_approach, approach_status | marker approach | không | Không cần đồng ý | như trên |
| perform_gesture | khi Dev sẵn sàng | gesture_id trong 6 giá trị | Owner nhận | accepted |
| cancel_gesture, get_gesture_status | khi Dev sẵn sàng | không | — | — |

Gắp, cầm, mang vật: unsupported. Khoảng cách tiếp cận theo D04 vẫn chưa chốt.
Cổng đồng ý thêm ba status: `not_requested`, `declined`, `needs_confirmation`.
