# Implementation Plan — Happy Baby R1 AI

**Branch** personal/r1-improvements · **Date** 2026-12-21 · **Base** 71f9d1c · [Spec](spec.md)

## Summary
Tiếp tục luồng đã có ở [bảng việc](../../docs/ai_improvement/TASK_BOARD.md). Chọn MVP hội thoại US1 qua replay, chưa đưa lên robot. Giữ nguyên hành vi mặc định tới khi có bằng chứng. US2 và US4 có thể kiểm riêng. US3 là so sánh ngoại tuyến, US5 là nghiên cứu tùy điều kiện, US6 kiểm tra khả năng tích hợp và vận hành.

## Technical Context
Train Ubuntu 22.04 x86_64, Python từ môi trường voice/uv.lock, pytest, replay đồng hồ ảo. Đích Ubuntu 20.04 aarch64 cần xác minh lại ở H01. Đo tài nguyên theo profile từ edge_8gb, không nội suy từ GPU train sang Jetson. Dữ liệu tổng hợp và JSON kết quả ở train, ngoài payload. Giữ một tác vụ chủ động, dùng deadline đơn điệu và hủy theo generation. Đo SC-001…005 theo [giao thức](../../docs/ai_improvement/03_BENCHMARK_PROTOCOL.md).

## Constitution Check
Đối chiếu [nguyên tắc](../../.specify/memory/constitution.md) trước thiết kế và sau khi chốt hợp đồng.

| Điều | Trước thiết kế | Sau thiết kế và cách kiểm |
|---|---|---|
| I | Chỉ mock tác vụ | S02–S04 thử hủy, C04 so diff vùng cấm |
| II | Dùng fixture và sink | V02/V06 kiểm giọng, I01–I04 kiểm quyền, PCM còn chờ |
| III | Tách lab và runtime | C02 so cấu hình, C05 kiểm dependency từ bản sạch |
| IV | Giữ baseline A05 | L04 kiểm Q53, C03 đối chiếu từng lỗi |
| V | Không có quyền phần cứng | P04 và H01–H04 giữ điều kiện riêng |

Thiết kế đáp ứng năm nguyên tắc trong phạm vi lập kế hoạch. Chưa đủ bằng chứng phát hành.

## Project Structure
- voice/hb_voice/ xử lý lượt nói, TTS và mốc đo. Đọc assistant/runtime/ để đối chiếu, giữ nguyên export.
- integration/ và object_search/ là biên tác vụ. test/ai_lab/ chứa replay, tests, vision, local và resources.
- [Nghiên cứu](research.md), [mô hình dữ liệu](data-model.md), [hợp đồng](contracts/interaction.md), [kiểm tra](quickstart.md), [thẻ](tasks.md) dùng chung với docs/ai_improvement, nơi lưu kết quả và quyết định chính thức.

## Trình tự và nghiệm thu

P0–P7 là nhóm công việc gốc. Lập lịch theo phụ thuộc trong [bảng việc](../../docs/ai_improvement/TASK_BOARD.md). Các nhóm sau A05 độc lập trừ điều kiện giao nhau ghi dưới đây. Khi tiếp tục, chọn đúng một thẻ đủ điều kiện theo [quickstart](quickstart.md).
1. P0 A01–A05 xác minh nguồn, môi trường và baseline. Dùng lại bằng chứng còn đúng SHA/đầu vào.
2. P1 V01–V06 kiểm giọng, thời gian và lượt rớt. D17 loại V05. V06 cần V04 PASS đúng phạm vi và bằng chứng không dùng cache. Không bật đọc vế đầu.
3. P2 I01–I04 kiểm quyền và cảnh lỗi. P3 L01–L06 so reference và lượng tử, chỉ đo stack và router shadow cho cặp model/tác vụ được chấp nhận theo P3. P4 S01–S04 kiểm task giả, đợi I04 trước S04. P5 P01–P04 tách khỏi phát hành.
4. P6 C01 cần V06 PASS cùng phạm vi (lab chỉ cho tài liệu/harness) và I04/S04/L06 tương ứng nếu ghép vision/skills/inference. C02 ghép từng thay đổi qua cấu hình, quay về baseline khi sai hợp đồng. C03–C05 kiểm hồi quy, diff và SHA sạch.
5. P7 H01–H04 chỉ lập hồ sơ chờ quyền. Tách cold boot, kiểm tĩnh và motion. Không tự chạy sau C05.
