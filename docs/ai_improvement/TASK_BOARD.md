# Bảng việc chuẩn • dependencies và owner

Trạng thái dưới đây là lúc bàn giao. Lấy trạng thái mới nhất trong [PROGRESS](PROGRESS.md) theo ID và đợt. Mở phase ở cột đầu để lấy hướng dẫn và tiêu chí nghiệm thu của từng ID. Không giao một phase lớn cho một agent tự quyết.

| Thẻ | Mục tiêu | Cần PASS trước | Worker | Ban đầu |
|---|---|---|---|---|
| [A01](PHASE_00_AUDIT.md) | Đọc [bản đồ nguồn](00_CURRENT_ARCHITECTURE.md), AGENTS, hb, deploy_stack và entry point voice | - | hb-audit | READY |
| [A02](PHASE_00_AUDIT.md) | Theo [train setup](TRAIN_SERVER_SETUP.md) kiểm tra host, quyền, toolchain, GPU, disk, môi trường, giấy phép và phạm vi mạng | - | hb-audit | READY |
| [A03](PHASE_00_AUDIT.md) | Đối chiếu [adapter](05_HARDWARE_ABSTRACTION.md) và [schema](INTERFACES.md) với code | A01 A02 | hb-architecture | WAIT |
| [A04](PHASE_00_AUDIT.md) | Dựng replay tối thiểu theo [standalone](04_PC_STANDALONE.md) | A03 | hb-benchmark | WAIT |
| [A05](PHASE_00_AUDIT.md) | Kiểm tra unit test gốc, chạy replay qua phần code thật có thể import, lập baseline theo [giao thức](03_BENCHMARK_PROTOCOL.md) | A04 | hb-validation | WAIT |
| [V01](PHASE_01_VOICE.md) | Đối chiếu voice/hb_voice/latency.py, app.py và voice/tools/analyze_latency.py | A05 | hb-voice | WAIT |
| [V02](PHASE_01_VOICE.md) | Theo dõi tts.py và gesture_response.py | V01 | hb-voice | WAIT |
| [V03](PHASE_01_VOICE.md) | Đo PTT drain và auto endpoint độc lập | V02 | hb-voice | WAIT |
| [V04](PHASE_01_VOICE.md) | Thử lịch gom chunk và reuse stream khi provider hỗ trợ | V03 | hb-voice | WAIT |
| [V05](PHASE_01_VOICE.md) | Thử cache danh sách câu tĩnh được phép | V04 | hb-voice | WAIT |
| [V06](PHASE_01_VOICE.md) | So cloud gốc, từng biến và tổ hợp tốt nhất trên cùng case | V04 | hb-validation | WAIT |
| [I01](PHASE_02_VISION.md) | Vẽ luồng transcript → quyền → prefetch → lease → capture → encode → attach → tool result | A05 | hb-vision | WAIT |
| [I02](PHASE_02_VISION.md) | Tách fake camera có delay và deadline | I01 | hb-vision | WAIT |
| [I03](PHASE_02_VISION.md) | So baseline với JPEG in-memory nếu khả thi, capture warm có quyền, prefetch cùng turn và resize từng biến | I02 | hb-vision | WAIT |
| [I04](PHASE_02_VISION.md) | Đối chiếu ảnh giả có đáp án, ảnh trống, hai vật giống nhau, mâu thuẫn, vắng depth và frame stale | I03 | hb-validation | WAIT |
| [L01](PHASE_03_LOCAL_AI.md) | Lập manifest tối thiểu cho ASR, LLM/VLM, runtime, tokenizer/projector, quyền dùng và khả năng ARM | A05 | hb-local-ai | WAIT |
| [L02](PHASE_03_LOCAL_AI.md) | Tạo monitor và runner process riêng theo profile | A05 | hb-edge | WAIT |
| [L03](PHASE_03_LOCAL_AI.md) | Chọn một ASR và một model 2B/4B khả thi, chạy reference | L01 L02 | hb-local-ai | WAIT |
| [L04](PHASE_03_LOCAL_AI.md) | So bản 4-bit với reference, thêm 8-bit hoặc 5/6-bit khi cần | L03 | hb-quantization | WAIT |
| [L05](PHASE_03_LOCAL_AI.md) | Chạy integrated model stack ở edge_8gb trước, sau đó theo cây quyết định profile | L04 | hb-edge | WAIT |
| [L06](PHASE_03_LOCAL_AI.md) | Chạy shadow router theo loại câu | L05 | hb-local-ai | WAIT |
| [S01](PHASE_04_SKILLS.md) | Lấy tên, kiểu, enum và tham số bắt buộc từ tool đang dùng ở hai mode | A05 | hb-skills | WAIT |
| [S02](PHASE_04_SKILLS.md) | Dựng FakeCoordinator theo service.py | S01 | hb-skills | WAIT |
| [S03](PHASE_04_SKILLS.md) | Test hủy trước/sau ACK, timeout không rõ trạng thái, mất client và callback đảo thứ tự | S02 | hb-skills | WAIT |
| [S04](PHASE_04_SKILLS.md) | Ghép ảnh tổng hợp với task, test nhầm mục tiêu, vật đổi chỗ, quyền camera hết, depth lỗi và gate đóng | S03 I04 | hb-validation | WAIT |
| [P01](PHASE_05_VLA.md) | Kiểm kê robot description, extrinsics, timestamp, frame, action representation, dữ liệu hợp lệ và metric thành công | S01 I04 | hb-vla | WAIT |
| [P02](PHASE_05_VLA.md) | Dựng đối chứng nhận dạng → chọn mục tiêu → hình học → đề xuất skill trong lab riêng | P01 | hb-vla | WAIT |
| [P03](PHASE_05_VLA.md) | Phân loại lỗi do perception, grounding, calibration hay hành vi theo thời gian | P02 | hb-vla | WAIT |
| [P04](PHASE_05_VLA.md) | Chỉ khi có nhu cầu, dữ liệu và budget được duyệt mới thử overfit một tập nhỏ, train dev, đánh giá held-out và rollout mô phỏng | P03 | hb-vla | CONDITIONAL |
| [C01](PHASE_06_INTEGRATION.md) | Chốt manifest ứng viên, chứng cứ từng module và dependency | V06 | hb-integration | WAIT |
| [C02](PHASE_06_INTEGRATION.md) | Ghép từng seam đã chốt qua cấu hình tương thích | C01 | hb-integration | WAIT |
| [C03](PHASE_06_INTEGRATION.md) | Chạy test hiện hữu và suite mới | C02 | hb-validation | WAIT |
| [C04](PHASE_06_INTEGRATION.md) | So toàn bộ diff từ ref cá nhân đã công bố, kể cả file mới | C03 | hb-review | WAIT |
| [C05](PHASE_06_INTEGRATION.md) | Xác nhận từ worktree sạch ở SHA chốt | C04 | hb-validation | WAIT |
| [H01](PHASE_07_REAL_ROBOT.md) | Sau khi chủ robot cho phép kiểm kê chỉ đọc, nhận bản tóm tắt Jetson thực, JetPack, RAM, kiến trúc, ổ đĩa, services, phiên bản và cấu hình đang chạy | C05 | hb-audit | BLOCKED_HARDWARE |
| [H02](PHASE_07_REAL_ROBOT.md) | Khi có quyền triển khai riêng, chủ vận hành dùng runbook có thẩm quyền | H01 | hb-edge | BLOCKED_HARDWARE |
| [H03](PHASE_07_REAL_ROBOT.md) | Sau duyệt test tĩnh, so PTT/auto, độ trễ âm học, AEC, loa, camera với sự đồng ý | H02 | hb-validation | BLOCKED_HARDWARE |
| [H04](PHASE_07_REAL_ROBOT.md) | Chỉ xem xét hồ sơ motion khi có phê duyệt riêng, người vận hành và quy tắc an toàn hiện hành | H03 | hb-review | BLOCKED_HARDWARE |

## Điều kiện theo đợt

- D17 loại V05. V06 cần V04 PASS trong phạm vi so sánh. C01 cần V06 PASS cùng phạm vi. Tách lab khỏi runtime theo [P1](PHASE_01_VOICE.md).
- L05 chỉ nhận cặp model và tác vụ đủ điều kiện theo [P3](PHASE_03_LOCAL_AI.md). D04 chặn nghiệm thu khoảng cách thật, không chặn fixture S04/P01.
- Các cột ban đầu là lịch sử. Tra [PROGRESS](PROGRESS.md) và kiểm tra điều kiện của từng thẻ trước khi nhận việc. Không chờ một nhánh độc lập chỉ vì nó xuất hiện trước trong bảng.

## Quy tắc di chuyển thẻ

- WAIT → READY khi đủ dependencies và có tài nguyên. READY → RUNNING khi có owner và lease. Worker trả PASS, FAIL, BLOCKED hoặc NOT_RUN. Coordinator chỉ chốt PASS khi đã kiểm tra bằng chứng đúng phạm vi. Không tự động chuyển BLOCKED nếu chưa giải quyết nguyên nhân.
- Thẻ audit được phép ghi thiếu dependency và vẫn hoàn thành báo cáo. Thẻ test thật thiếu dependency thì không tính PASS. Mọi số đo thiếu đặt null. Nếu thay input, contract hoặc source ảnh hưởng kết quả, mở bản chạy mới.
- Đường găng hội thoại A01 + A02 → A03 → A04 → A05 → V01…V04 → V06 (D17) → C01…C05. Song song I01…I04, L01 + L02, S01…S03 tùy slot. S04 đợi I04. P01…P04 là nghiên cứu tách biệt. Không dành GPU khi chỉ cần kiểm tra fixture.
- Khi ghép vision, skills hoặc inference mới, C01 cần thêm I04, S04 hoặc L06 tương ứng. Các lane chưa đạt ở ngoài phạm vi bản phát hành. P04 cần quyết định train riêng. H01…H04 luôn cần robot và quyền từng bước. hb-debug chỉ nhận reproduction khi có lỗi khó.
- Nếu cần chia thẻ, coordinator dùng hậu tố a/b và ghi phép kiểm chung để đóng ID cha. Ví dụ A04a dựng clock và sink, A04b thêm scenario. Không cho các thẻ phụ cùng viết một file.
