# Phase 1 — Trạng thái và quan hệ

Dùng [schema v1 và ánh xạ nguồn](../../docs/ai_improvement/INTERFACES.md). Đây là mô hình kiểm thử, không thay schema runtime.

| Đối tượng | Khóa và quan hệ | Điều kiện hợp lệ |
|---|---|---|
| Turn | session_id, turn_id, generation → nhiều AudioChunk, Utterance | started_ns < deadline_ns. Ngắt tăng generation. Chunk đúng seq, format và số byte |
| VisionGrant | request_id → một Turn, một scope, tối đa một lần dùng | Chưa dùng → đã dùng hoặc hết hạn/hủy. Kiểm expires_ns trước khi cấp và kiểm lại lượt trước attach |
| Frame | frame_id, captured_ns, clock_domain, calibration_id, pose_ts | Không ghép đồng hồ khác miền. Depth tính theo m, thiếu căn cứ là unknown |
| Intent | name, args, evidence, valid_until | Chỉ nhận tên và đối số hợp lệ. Mơ hồ → hỏi lại |
| SkillRequest | request_id → Turn, owner, deadline và chuỗi SkillStatus theo task_id | Chờ → tiếp nhận → kết thúc. Timeout chưa rõ thì truy vấn, không gửi lại mù. Terminal bất biến |
| PolicyProposal | observation_id, contract_id, actions, dt_s, horizon | Chỉ trong lab, đủ frame, đơn vị và thứ tự khớp |
| TraceEvent | run, session, turn, attempt, mono_ns | Ghi loại sự kiện, trạng thái. Không ghi lời, media hay khóa |

## Ràng buộc theo trường từ INTERFACES v1

- Turn.session_id, Turn.turn_id, Turn.generation, Turn.mode, Turn.source, Turn.started_ns, Turn.deadline_ns — Khóa không tái sử dụng sau reconnect. Tăng generation khi ngắt.
- AudioChunk.turn, AudioChunk.seq, AudioChunk.sample_rate_hz, AudioChunk.channels, AudioChunk.format, AudioChunk.pcm, AudioChunk.final — Ranh giới rõ, không suy từ độ dài, kiểm số byte phù hợp format.
- Utterance.turn, Utterance.locale, Utterance.text, Utterance.is_final, Utterance.source — Chỉ final hoặc tín hiệu đủ điều kiện theo policy mới mở quyền.
- VisionGrant.request_id, VisionGrant.turn, VisionGrant.scope, VisionGrant.expires_ns, VisionGrant.used — Một lần theo phạm vi, không log token, không tái sử dụng.
- Frame.frame_id, Frame.captured_ns, Frame.clock_domain, Frame.rgb, Frame.depth_optional, Frame.calibration_id, Frame.pose_ts — RGB/BGR tường minh, depth m, thiếu → unknown. Không trộn clock.
- Intent.name, Intent.args, Intent.evidence, Intent.valid_until, Intent.clarification — Sơ đồ đối số allowlist. Không thực thi thẳng chuỗi từ model.
- SkillRequest.request_id, SkillRequest.turn, SkillRequest.skill, SkillRequest.args, SkillRequest.deadline, SkillRequest.owner — Retry đọc trạng thái, không lặp admission mù.
- SkillStatus.request_id, SkillStatus.task_id, SkillStatus.phase, SkillStatus.terminal, SkillStatus.reason_code, SkillStatus.observed_ns — ACK không phải thành công. Kết quả cũ không ghi đè terminal.
- PolicyProposal.observation_id, PolicyProposal.contract_id, PolicyProposal.actions, PolicyProposal.dt_s, PolicyProposal.horizon, PolicyProposal.confidence_optional — Chỉ xuất đề xuất trong nghiên cứu, thiếu frame/unit/order thì reject.
- TraceEvent.run, TraceEvent.session, TraceEvent.turn, TraceEvent.attempt, TraceEvent.kind, TraceEvent.event, TraceEvent.mono_ns, TraceEvent.status — Không chứa raw media, keys hoặc nội dung nói.
