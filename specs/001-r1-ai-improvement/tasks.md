# Tasks — Happy Baby R1 · 001-r1-ai-improvement

Mốc 71f9d1c ngày 21/12/2026. [PROGRESS](../../docs/ai_improvement/PROGRESS.md) mới nhất quyết định trạng thái. [TASK_BOARD](../../docs/ai_improvement/TASK_BOARD.md) quyết định phụ thuộc. Txxx là bí danh, tiếp tục dùng ID gốc cho worktree và bằng chứng. Mở đúng hàng ID tại đường dẫn phase để lấy đầu ra và phép nghiệm thu. Chỉ đánh dấu PASS theo phạm vi. Ô trống không cấp quyền thực thi. DROP không chạy lại.

**Tiếp tục** Các nhóm dưới đây dùng để tra cứu, không áp đặt thứ tự toàn dự án. Không chạy speckit-implement toàn bộ danh sách. Kiểm tra [quickstart](quickstart.md) trước. Ưu tiên L04 đối chiếu Q53 từ kết quả cũ. S04 và P01 độc lập nếu lease và phạm vi cho phép. Không bắt đầu lại A01.


## Nhóm 1 — Setup — Kiểm kê

- [X] T001 A01 · Đọc bản đồ nguồn, AGENTS, hb, deploy_stack và entry point voice. [Nghiệm thu](../../docs/ai_improvement/PHASE_00_AUDIT.md) · R01 R10 R11 · Không phụ thuộc · PASS
- [X] T002 A02 · Theo train setup kiểm tra host, quyền, toolchain, GPU, disk, môi trường, giấy phép và phạm vi mạng. [Nghiệm thu](../../docs/ai_improvement/PHASE_00_AUDIT.md) · R01 R10 R11 · Không phụ thuộc · PASS

## Nhóm 2 — Foundational — Baseline

- [X] T003 A03 · Đối chiếu adapter và schema với code. [Nghiệm thu](../../docs/ai_improvement/PHASE_00_AUDIT.md) · R07 R11 · Cần A01 A02 · PASS
- [X] T004 A04 · Dựng replay tối thiểu theo standalone. Áp dụng [TraceEvent.run, TraceEvent.session, TraceEvent.turn, TraceEvent.attempt, TraceEvent.kind, TraceEvent.event, TraceEvent.mono_ns, TraceEvent.status](data-model.md). [Nghiệm thu](../../docs/ai_improvement/PHASE_00_AUDIT.md) · R04 R11 · Cần A03 · PASS
- [X] T005 A05 · Kiểm tra unit test gốc, chạy replay qua phần code thật có thể import, lập baseline theo giao thức. [Nghiệm thu](../../docs/ai_improvement/PHASE_00_AUDIT.md) · R04 R11 · Cần A04 · PASS

## Nhóm 3 — US1 · P1 · MVP hội thoại

- [X] T006 [US1] V01 · Đối chiếu voice/hb_voice/latency.py, app.py và voice/tools/analyze_latency.py. Áp dụng [Turn.session_id, Turn.turn_id, Turn.generation, Turn.mode, Turn.source, Turn.started_ns, Turn.deadline_ns](data-model.md). [Nghiệm thu](../../docs/ai_improvement/PHASE_01_VOICE.md) · R04 · Cần A05 · PASS
- [X] T007 [US1] V02 · Theo dõi tts.py và gesture_response.py. Áp dụng [AudioChunk.turn, AudioChunk.seq, AudioChunk.sample_rate_hz, AudioChunk.channels, AudioChunk.format, AudioChunk.pcm, AudioChunk.final](data-model.md). [Nghiệm thu](../../docs/ai_improvement/PHASE_01_VOICE.md) · R03 · Cần V01 · PASS
- [X] T008 [US1] V03 · Đo PTT drain và auto endpoint độc lập. Giữ PASS phần đo. Đối chiếu tỷ lệ cắt theo cặp trước khi chọn thay đổi. [Nghiệm thu](../../docs/ai_improvement/PHASE_01_VOICE.md) · R04 · Cần V02 · PASS trên train
- [X] T009 [US1] V04 · Thử lịch gom chunk và reuse stream khi provider hỗ trợ. Giữ D14, D16. [Nghiệm thu](../../docs/ai_improvement/PHASE_01_VOICE.md) · R04 · Cần V03 · PASS lab, audio NOT_RUN
- [ ] T010 [US1] V05 · Thử cache danh sách câu tĩnh được phép. DROP theo D17, chỉ xét khi mở lại cache. [Nghiệm thu](../../docs/ai_improvement/PHASE_01_VOICE.md) · R03 · Cần V04 · DROP
- [X] T011 [US1] V06 · So cloud gốc, từng biến và tổ hợp tốt nhất trên cùng case. D17 kiểm cache tắt, tách logic, text và audio. [Nghiệm thu](../../docs/ai_improvement/PHASE_01_VOICE.md) · R03 R04 R08 · Cần V04 · PASS lab, audio NOT_RUN

## Nhóm 4 — US2 · P1 · Quyền xem ảnh

- [X] T012 [US2] I01 · Vẽ luồng transcript → quyền → prefetch → lease → capture → encode → attach → tool result. Áp dụng [Utterance.turn, Utterance.locale, Utterance.text, Utterance.is_final, Utterance.source](data-model.md). Áp dụng [VisionGrant.request_id, VisionGrant.turn, VisionGrant.scope, VisionGrant.expires_ns, VisionGrant.used](data-model.md). [Nghiệm thu](../../docs/ai_improvement/PHASE_02_VISION.md) · R05 · Cần A05 · PASS
- [X] T013 [US2] I02 · Tách fake camera có delay và deadline. Áp dụng [Frame.frame_id, Frame.captured_ns, Frame.clock_domain, Frame.rgb, Frame.depth_optional, Frame.calibration_id, Frame.pose_ts](data-model.md). [Nghiệm thu](../../docs/ai_improvement/PHASE_02_VISION.md) · R05 · Cần I01 · PASS
- [X] T014 [US2] I03 · So baseline với JPEG in-memory nếu khả thi, capture warm có quyền, prefetch cùng turn và resize từng biến. [Nghiệm thu](../../docs/ai_improvement/PHASE_02_VISION.md) · R05 · Cần I02 · PASS
- [X] T015 [US2] I04 · Đối chiếu ảnh giả có đáp án, ảnh trống, hai vật giống nhau, mâu thuẫn, vắng depth và frame stale. PASS phần đo, chưa xác nhận khoảng cách. [Nghiệm thu](../../docs/ai_improvement/PHASE_02_VISION.md) · R05 R06 · Cần I03 · PASS

## Nhóm 5 — US3 · P2 · So sánh cùng case

- [X] T016 [US3] L01 · Lập manifest tối thiểu cho ASR, LLM/VLM, runtime, tokenizer/projector, quyền dùng và khả năng ARM. [Nghiệm thu](../../docs/ai_improvement/PHASE_03_LOCAL_AI.md) · R08 · Cần A05 · PASS
- [X] T017 [US3] L02 · Tạo monitor và runner process riêng theo profile. [Nghiệm thu](../../docs/ai_improvement/PHASE_03_LOCAL_AI.md) · R08 · Cần A05 · PASS
- [X] T018 [US3] L03 · Chọn một ASR và một model 2B/4B khả thi, chạy reference. [Nghiệm thu](../../docs/ai_improvement/PHASE_03_LOCAL_AI.md) · R08 · Cần L01 L02 · PASS
- [X] T019 [US3] L04 · So bản 4-bit với reference, thêm 8-bit hoặc 5/6-bit khi cần. Tách PASS báo cáo khỏi kết quả từng tác vụ, loại cặp vi phạm Q53. [Nghiệm thu](../../docs/ai_improvement/PHASE_03_LOCAL_AI.md) · R08 · Cần L03 · PASS báo cáo
- [X] T020 [US3] L05 · Chỉ dùng cặp model/tác vụ đạt điều kiện P3. Chạy integrated model stack ở edge_8gb trước, sau đó theo cây quyết định profile. [Nghiệm thu](../../docs/ai_improvement/PHASE_03_LOCAL_AI.md) · R08 · Cần L04 · PASS sàng lọc train
- [X] T021 [US3] L06 · Chạy shadow router theo loại câu. [Nghiệm thu](../../docs/ai_improvement/PHASE_03_LOCAL_AI.md) · R08 · Cần L05 · PASS lab

## Nhóm 6 — US4 · P1 · Tác vụ và hủy

- [X] T022 [US4] S01 · Lấy tên, kiểu, enum và tham số bắt buộc từ tool đang dùng ở hai mode. Áp dụng [Intent.name, Intent.args, Intent.evidence, Intent.valid_until, Intent.clarification](data-model.md). [Nghiệm thu](../../docs/ai_improvement/PHASE_04_SKILLS.md) · R06 · Cần A05 · PASS
- [X] T023 [US4] S02 · Dựng FakeCoordinator theo service.py. Áp dụng [SkillRequest.request_id, SkillRequest.turn, SkillRequest.skill, SkillRequest.args, SkillRequest.deadline, SkillRequest.owner](data-model.md). Áp dụng [SkillStatus.request_id, SkillStatus.task_id, SkillStatus.phase, SkillStatus.terminal, SkillStatus.reason_code, SkillStatus.observed_ns](data-model.md). [Nghiệm thu](../../docs/ai_improvement/PHASE_04_SKILLS.md) · R06 R07 · Cần S01 · PASS
- [X] T024 [US4] S03 · Test hủy trước/sau ACK, timeout không rõ trạng thái, mất client và callback đảo thứ tự. [Nghiệm thu](../../docs/ai_improvement/PHASE_04_SKILLS.md) · R06 R07 · Cần S02 · PASS
- [X] T025 [P] [US4] S04 · Ghép ảnh tổng hợp với task, test nhầm mục tiêu, vật đổi chỗ, quyền camera hết, depth lỗi và gate đóng. Cả hai mode phải từ chối tiếp cận khi thiếu hiệu chuẩn. [Nghiệm thu](../../docs/ai_improvement/PHASE_04_SKILLS.md) · R05 R06 R07 · Cần S03 I04 · PASS lab

## Nhóm 7 — US5 · P3 · Nghiên cứu chỉ hướng

- [X] T026 [P] [US5] P01 · Kiểm kê robot description, extrinsics, timestamp, frame, action representation, dữ liệu hợp lệ và metric thành công. Áp dụng D04, giữ unknown khi thiếu căn cứ. [Nghiệm thu](../../docs/ai_improvement/PHASE_05_VLA.md) · R09 · Cần S01 I04 · PASS kiểm kê
- [X] T027 [US5] P02 · Dựng đối chứng nhận dạng → chọn mục tiêu → hình học → đề xuất skill trong lab riêng. Áp dụng [PolicyProposal.observation_id, PolicyProposal.contract_id, PolicyProposal.actions, PolicyProposal.dt_s, PolicyProposal.horizon, PolicyProposal.confidence_optional](data-model.md). [Nghiệm thu](../../docs/ai_improvement/PHASE_05_VLA.md) · R09 · Cần P01 · PASS lab
- [X] T028 [US5] P03 · Phân loại lỗi do perception, grounding, calibration hay hành vi theo thời gian. [Nghiệm thu](../../docs/ai_improvement/PHASE_05_VLA.md) · R09 · Cần P02 · PASS lab
- [ ] T029 [US5] P04 · Chỉ khi có nhu cầu, dữ liệu và budget được duyệt mới thử overfit một tập nhỏ, train dev, đánh giá held-out và rollout mô phỏng. [Nghiệm thu](../../docs/ai_improvement/PHASE_05_VLA.md) · R09 · Cần P03 · NOT_RUN (D24)

## Nhóm 8 — US6 · P2 · Bản tích hợp độc lập

- [X] T030 [US6] C01 · Tách lab và runtime, chặn nghiệm thu khoảng cách thật theo D04. Chốt manifest ứng viên, chứng cứ từng module và dependency. Thêm I04, S04, L06 theo module được ghép. [Nghiệm thu](../../docs/ai_improvement/PHASE_06_INTEGRATION.md) · R02 R08 · Cần V06 · PASS lab
- [X] T031 [US6] C02 · Ghép từng seam đã chốt qua cấu hình tương thích. [Nghiệm thu](../../docs/ai_improvement/PHASE_06_INTEGRATION.md) · R02 · Cần C01 · PASS lab
- [X] T032 [US6] C03 · Chạy test hiện hữu và suite mới. So dấu hiệu từng lỗi gốc theo research.md. [Nghiệm thu](../../docs/ai_improvement/PHASE_06_INTEGRATION.md) · R04 R06 · Cần C02 · PASS lab
- [X] T033 [US6] C04 · So toàn bộ diff từ ref cá nhân đã công bố, kể cả file mới. [Nghiệm thu](../../docs/ai_improvement/PHASE_06_INTEGRATION.md) · R01 R07 R10 R11 · Cần C03 · PASS lab
- [X] T034 [US6] C05 · Xác nhận từ worktree sạch ở SHA chốt. [Nghiệm thu](../../docs/ai_improvement/PHASE_06_INTEGRATION.md) · R01 R10 R12 · Cần C04 · PASS lab

## Nhóm 9 — US6 · P2 · Phần cứng chờ quyền

- [ ] T035 [US6] H01 · Sau khi chủ robot cho phép kiểm kê chỉ đọc, nhận bản tóm tắt Jetson thực, JetPack, RAM, kiến trúc, ổ đĩa, services, phiên bản và cấu hình đang chạy. [Nghiệm thu](../../docs/ai_improvement/PHASE_07_REAL_ROBOT.md) · R12 · Cần C05 · BLOCKED_HARDWARE
- [ ] T036 [US6] H02 · Khi có quyền triển khai riêng, chủ vận hành dùng runbook có thẩm quyền. [Nghiệm thu](../../docs/ai_improvement/PHASE_07_REAL_ROBOT.md) · R10 R12 · Cần H01 · BLOCKED_HARDWARE
- [ ] T037 [US6] H03 · H03c kiểm khởi động nguội với hai máy đã ngắt khi có quyền riêng. Sau duyệt test tĩnh, so PTT/auto, độ trễ âm học, AEC, loa, camera với sự đồng ý. [Nghiệm thu](../../docs/ai_improvement/PHASE_07_REAL_ROBOT.md) · R02 R12 · Cần H02 · BLOCKED_HARDWARE
- [ ] T038 [US6] H04 · Chỉ xem xét hồ sơ motion khi có phê duyệt riêng, người vận hành và quy tắc an toàn hiện hành. [Nghiệm thu](../../docs/ai_improvement/PHASE_07_REAL_ROBOT.md) · R07 R12 · Cần H03 · BLOCKED_HARDWARE

## Dependencies & Execution Order

T001–T005 tạo nền. Sau A05 chọn thẻ theo bảng việc, bỏ qua thẻ chờ quyền hoặc đã DROP. US1 đến V06 rồi mới xét C01. D17 bỏ V05 trong đợt này. V06 cần V04 PASS cùng phạm vi. US2, US3, US4 dùng baseline A05. S04 cần S03 và I04. US5 cần S01 và I04. P04 cần phê duyệt dữ liệu và ngân sách riêng. H01…H04 cần C05 và quyền riêng theo bước.

## Parallel Examples

Sau A05 có thể tách V01, I01, L01 và S01 theo tài nguyên. Sau I04, S04 kiểm task giả trong khi P01 kiểm hợp đồng VLA ở worktree khác. US6 giữ thứ tự C01–C05. Không chạy hai chủ trên cùng file.

## Implementation Strategy

Mỗi thẻ dùng phép thử độc lập trong [spec](spec.md) và tiêu chí phase. Kiểm fixture âm trước khi sửa, đối chiếu lại ca dương và baseline. Chốt MVP riêng, sau đó chỉ ghép module đủ bằng chứng. Áp dụng [giới hạn](research.md) khi xác nhận PASS.
