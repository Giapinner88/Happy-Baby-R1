# Danh mục tài liệu

**Bắt đầu từ [START_HERE](START_HERE.md) trên máy train.** ZIP chứa bộ tài liệu và định nghĩa agent ở đúng đường dẫn trong repo. Nếu đã clone nhánh chứa commit, không giải nén chồng lên thư mục nguồn. Nếu chỉ đọc ZIP thì các đường dẫn mã nguồn, AGENTS.md và test được nhắc trong văn bản cần tra ở repo đầy đủ.

## Khởi động và điều phối
- [CLAUDE](../../CLAUDE.md) — Happy Baby R1 • personal AI track
- [PLAN](../../PLAN.md) — Happy Baby R1 • Kế hoạch phát triển AI cá nhân
- [START_HERE](START_HERE.md) — Bắt đầu từ laptop, làm việc trên train
- [TASK_BOARD](TASK_BOARD.md) — Bảng việc chuẩn • dependencies và owner
- [PROGRESS](PROGRESS.md) — Checkpoint cho coordinator
- [MULTI_AGENT_WORKFLOW](MULTI_AGENT_WORKFLOW.md) — Điều phối theo thẻ việc
- [DISPATCH_EXAMPLES](DISPATCH_EXAMPLES.md) — Lệnh giao việc mẫu cho coordinator
- [AGENT_FILE_OWNERSHIP](AGENT_FILE_OWNERSHIP.md) — Phân quyền theo file
- [CLAUDE_TOKEN_BUDGET](CLAUDE_TOKEN_BUDGET.md) — Cách dùng Claude Code tiết kiệm quota

## Kỹ thuật
- [00_CURRENT_ARCHITECTURE](00_CURRENT_ARCHITECTURE.md) — Bản đồ nguồn tại b1780e5
- [01_REQUIREMENTS](01_REQUIREMENTS.md) — Ma trận nghiệm thu
- [02_TARGET_ARCHITECTURE](02_TARGET_ARCHITECTURE.md) — Kiến trúc đích và đường chuyển đổi
- [03_BENCHMARK_PROTOCOL](03_BENCHMARK_PROTOCOL.md) — Giao thức đo • khóa trước lần chạy đầu
- [04_PC_STANDALONE](04_PC_STANDALONE.md) — Standalone trên máy train không màn hình
- [05_HARDWARE_ABSTRACTION](05_HARDWARE_ABSTRACTION.md) — Ranh giới adapter
- [INTERFACES](INTERFACES.md) — Hợp đồng logic v1 • đề xuất, chưa thay wire protocol
- [FIXTURE_COOKBOOK](FIXTURE_COOKBOOK.md) — Công thức tạo bài thử A04

## Theo giai đoạn
- [PHASE_00_AUDIT](PHASE_00_AUDIT.md) — P0 • Lấy mốc đối chứng và dựng đường chạy độc lập
- [PHASE_01_VOICE](PHASE_01_VOICE.md) — P1 • Giảm độ trễ hỏi đáp và giữ một giọng
- [PHASE_02_VISION](PHASE_02_VISION.md) — P2 • Hỏi ảnh, camera và tìm vật
- [PHASE_03_LOCAL_AI](PHASE_03_LOCAL_AI.md) — P3 • Sàng lọc AI local, hybrid và lượng tử hóa
- [PHASE_04_SKILLS](PHASE_04_SKILLS.md) — P4 • Tác vụ và thao tác qua mock
- [PHASE_05_VLA](PHASE_05_VLA.md) — P5 • Nghiên cứu VLA độc lập trên train
- [PHASE_06_INTEGRATION](PHASE_06_INTEGRATION.md) — P6 • Tích hợp trên train, kiểm tra hồi quy và phát hành có phạm vi
- [PHASE_07_REAL_ROBOT](PHASE_07_REAL_ROBOT.md) — P7 • Khi robot có mặt và được phép
- [CANDIDATE_CHAT_01](CANDIDATE_CHAT_01.md) — Phiếu bản ứng viên hội thoại, đợt 1

## Hạ tầng và model
- [REMOTE_DEVELOPMENT](REMOTE_DEVELOPMENT.md) — Phát triển qua SSH
- [TRAIN_SERVER_SETUP](TRAIN_SERVER_SETUP.md) — Kiểm kê train • A02
- [GIT_WORKTREE_WORKFLOW](GIT_WORKTREE_WORKFLOW.md) — Quy trình Git trên train
- [GPU_SCHEDULING](GPU_SCHEDULING.md) — Lập lịch GPU dùng chung
- [JETSON_RESOURCE_EMULATION](JETSON_RESOURCE_EMULATION.md) — Sàng lọc trong ngân sách Jetson, không giả lập hiệu năng
- [QUANTIZATION_STRATEGY](QUANTIZATION_STRATEGY.md) — Ma trận lượng tử hóa
- [MODEL_SELECTION](MODEL_SELECTION.md) — Quyết định backend dựa trên dữ liệu
- [ARTIFACT_MANAGEMENT](ARTIFACT_MANAGEMENT.md) — Dữ liệu và khả năng chạy lại

## Sổ bằng chứng
- [DECISIONS](DECISIONS.md) — Nhật ký quyết định
- [TEST_RESULTS](TEST_RESULTS.md) — Sổ kiểm thử
- [MODEL_BENCHMARKS](MODEL_BENCHMARKS.md) — Phiếu so sánh model
- [HARDWARE_VALIDATION_PENDING](HARDWARE_VALIDATION_PENDING.md) — Chờ robot • chưa thực hiện

## Agent theo yêu cầu
- [hb-audit](../../.claude/agents/hb-audit.md) • sonnet high • [Tài liệu chính](00_CURRENT_ARCHITECTURE.md)
- [hb-architecture](../../.claude/agents/hb-architecture.md) • opus high • [Tài liệu chính](INTERFACES.md)
- [hb-benchmark](../../.claude/agents/hb-benchmark.md) • sonnet high • [Tài liệu chính](03_BENCHMARK_PROTOCOL.md)
- [hb-voice](../../.claude/agents/hb-voice.md) • sonnet high • [Tài liệu chính](PHASE_01_VOICE.md)
- [hb-vision](../../.claude/agents/hb-vision.md) • sonnet high • [Tài liệu chính](PHASE_02_VISION.md)
- [hb-local-ai](../../.claude/agents/hb-local-ai.md) • opus medium • [Tài liệu chính](PHASE_03_LOCAL_AI.md)
- [hb-quantization](../../.claude/agents/hb-quantization.md) • opus medium • [Tài liệu chính](QUANTIZATION_STRATEGY.md)
- [hb-edge](../../.claude/agents/hb-edge.md) • opus medium • [Tài liệu chính](JETSON_RESOURCE_EMULATION.md)
- [hb-skills](../../.claude/agents/hb-skills.md) • opus medium • [Tài liệu chính](PHASE_04_SKILLS.md)
- [hb-vla](../../.claude/agents/hb-vla.md) • opus high • [Tài liệu chính](PHASE_05_VLA.md)
- [hb-integration](../../.claude/agents/hb-integration.md) • opus medium • [Tài liệu chính](PHASE_06_INTEGRATION.md)
- [hb-validation](../../.claude/agents/hb-validation.md) • sonnet high • [Tài liệu chính](04_PC_STANDALONE.md)
- [hb-review](../../.claude/agents/hb-review.md) • opus low • [Tài liệu chính](01_REQUIREMENTS.md)
- [hb-debug](../../.claude/agents/hb-debug.md) • opus high • [Tài liệu chính](INTERFACES.md)
