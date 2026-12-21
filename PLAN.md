# Happy Baby R1 • Kế hoạch phát triển AI cá nhân

**Bắt đầu bằng [START_HERE](docs/ai_improvement/START_HERE.md).** Trạng thái ban đầu là tài liệu bàn giao. Chưa có kết quả đo mới, chưa cài môi trường và chưa thay đổi runtime. Mốc đối chiếu mã là `b1780e50cfe4bad711595c3e8c606ca920defcb6`. Ghi riêng SHA sau commit tài liệu khi thực thi.

## Kết quả cần đạt

Trẻ hỏi bằng tiếng Việt, R1 hiểu câu hỏi, giữ một giọng ElevenLabs, chỉ dùng ảnh theo yêu cầu và có thể gọi kỹ năng đúng ngữ cảnh. Mục tiêu giảm thời gian đến phản hồi có nghĩa, không đánh đổi độ đúng, tự ý dùng camera, đổi giọng hoặc nói đã làm xong khi mới nhận lệnh. Phần mềm vận hành cuối cùng nằm trên robot. Cloud được phép cho dịch vụ đã duyệt. Laptop và máy train không phải là dịch vụ bắt buộc của R1.

## Lịch làm việc theo điều kiện

| Đợt | Đọc và làm | Điều kiện kết thúc |
|---|---|---|
| 0 | [Khảo sát](docs/ai_improvement/PHASE_00_AUDIT.md) và [chạy độc lập](docs/ai_improvement/04_PC_STANDALONE.md) | Có replay không mạng, baseline và hợp đồng dữ liệu |
| 1A | [Hội thoại](docs/ai_improvement/PHASE_01_VOICE.md) | Có so sánh cache, streaming và thử ngắt lời |
| 1B | [Thị giác](docs/ai_improvement/PHASE_02_VISION.md) | Đúng yêu cầu ảnh, quản lý tranh chấp camera và đo được chi phí |
| 1C | [Local và hybrid](docs/ai_improvement/PHASE_03_LOCAL_AI.md) | Ma trận mô hình, số đo bộ nhớ và quyết định theo tác vụ |
| 2 | [Kỹ năng](docs/ai_improvement/PHASE_04_SKILLS.md) | Mock kiểm tra đúng ACK, kết quả, hủy và quyền điều khiển |
| 3 | [VLA](docs/ai_improvement/PHASE_05_VLA.md) | Có baseline hình học, quyết định có cần học và hồ sơ dữ liệu |
| 4 | [Tích hợp](docs/ai_improvement/PHASE_06_INTEGRATION.md) | Candidate có hồi quy, cách chạy lại và cách quay lui |
| 5 | [Robot thật](docs/ai_improvement/PHASE_07_REAL_ROBOT.md) | Để chờ robot và phê duyệt. Ghi riêng từng phép thử |

1A, 1B và 1C có thể chạy song song sau khi chốt interface. Có thể bắt đầu 2 với mock ngay khi hợp đồng ổn định. Không đợi training để đóng phiên bản hội thoại. Kiểm thử E2E định kỳ từ đợt 0. Mỗi thay đổi lớn phải giữ đường chạy cũ cho đến khi qua kiểm tra tương đương.

## Cách dùng bộ tài liệu

- Tìm chức năng phải giữ trong [yêu cầu](docs/ai_improvement/01_REQUIREMENTS.md), đối chiếu [hiện trạng](docs/ai_improvement/00_CURRENT_ARCHITECTURE.md) và [kiến trúc đề xuất](docs/ai_improvement/02_TARGET_ARCHITECTURE.md).
- Mở [bảng việc](docs/ai_improvement/TASK_BOARD.md), [tiến độ](docs/ai_improvement/PROGRESS.md), [quy tắc phân việc](docs/ai_improvement/MULTI_AGENT_WORKFLOW.md). Chỉ đọc sâu phần liên quan.
- Kỹ thuật dùng chung nằm ở [giao diện](docs/ai_improvement/INTERFACES.md), [adapter](docs/ai_improvement/05_HARDWARE_ABSTRACTION.md), [phép đo](docs/ai_improvement/03_BENCHMARK_PROTOCOL.md).
- Trước khi chọn mô hình đọc [ngân sách Jetson](docs/ai_improvement/JETSON_RESOURCE_EMULATION.md), [lượng tử hóa](docs/ai_improvement/QUANTIZATION_STRATEGY.md), [quy tắc chọn](docs/ai_improvement/MODEL_SELECTION.md).
- Chỉ ghi số liệu đã chạy trong [sổ thử nghiệm](docs/ai_improvement/TEST_RESULTS.md) và [bảng model](docs/ai_improvement/MODEL_BENCHMARKS.md). Chốt lựa chọn ở [nhật ký quyết định](docs/ai_improvement/DECISIONS.md).
- [Danh mục](docs/ai_improvement/INDEX.md) liên kết tất cả hướng dẫn và agent. Các ví dụ lệnh gắn nhãn **đề xuất** chỉ dùng sau khi đã triển khai và kiểm tra help. Không coi chúng là tính năng sẵn có.
