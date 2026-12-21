# Bản đồ nguồn tại b1780e5

Mỗi dòng dưới đây là đầu mối đọc mã. Cấu hình trên thiết bị hiện chưa biết. Trước khi sửa, tìm định nghĩa và nơi gọi trong checkout, ghi file, symbol, test và mode bật/tắt thay vì suy từ tên thư mục.

| Đường dẫn | Cần kiểm tra |
|---|---|
| `hb`, `integration/scripts/deploy_stack.sh` | Tập kiểm thử, đích đồng bộ và restart. Voice có liên quan integration và presets. Không dùng deploy để thử |
| `voice/config/tuning.yaml`, `voice/hb_voice/config.py` | OpenAI Realtime → text → ElevenLabs Flash v2.5. Kiểm tra khóa thiếu, fallback, VAD hai nguồn và timeout |
| `voice/hb_voice/app.py` | `_openai_session_properties`, `_create_external_tts`, `drain_audio_before_ptt_commit`, cài đặt tool và thứ tự frame |
| `voice/hb_voice/input.py`, `gate.py`, `output.py` | Chọn mic, switch F2, audio nền, marker speaking, chống vọng, xử lý ngắt |
| `voice/hb_voice/gesture_response.py`, `tts.py` | Guard văn bản theo lượt, kết nối lại và loại packet thuộc context đã đóng |
| `voice/hb_voice/latency.py`, `voice/tools/analyze_latency.py` | Điểm gốc turn_stopped. Bộ tổng hợp hiện chỉ xét first audio, cần kiểm tra p95 khi n nhỏ |
| `voice/hb_voice/vision_tools.py` | Prefetch theo transcript, khóa, subprocess, JPEG, Base64, gắn ảnh rồi báo kết quả tool |
| `assistant/HB.md`, `assistant/EXPORT.json` | Bản sinh từ VLA, truy nguồn trước khi sửa. Phân biệt assistant HB và gói thử độc lập |
| `assistant/runtime/r1_assistant/voice.py` | Overlay chờ transcript qua sleep 50 ms, thăm dò kết quả 200 ms, cơ chế đổi provider khi thiếu khóa, camera lease |
| `assistant/runtime/r1_assistant/service.py` | Phân xử tài nguyên, current task, hủy, dữ liệu trạng thái quá hạn và teleop |
| `docs/safety.md`, `docs/controls.md`, `docs/deploy.md` | Quyền vận hành, nút bấm, deploy, rollback |
| `assistant/VALIDATION.md` | Bằng chứng lịch sử. Có lỗi CTest từng ghi nhận với chu kỳ policy. Phải tái hiện trước khi quy lỗi cho phiên bản mới |

## Những điểm dễ đánh giá nhầm

1. Robot không cần PC để gọi API cloud. Đây chưa phải chạy offline. Cấu hình kho không chứng minh mode đã bật trên robot.
2. Đã có streaming, prefetch và reconnect. Đo mức cải thiện tăng thêm. Thời gian chờ tối đa 3 giây không phải là độ trễ cố định. Poll 50 ms chỉ ảnh hưởng trường hợp tool đến trước transcript.
3. Đọc `integration/scripts/run_voice.sh` để xác định overlay. Assistant tắt và bật có thể có tool, kiểm tra khóa và nhánh xử lý khác nhau. Tạo fixture cho cả hai, không bật cờ thật.
4. Có khác biệt giữa mô tả khoảng cách trong prompt/tool và tài liệu HB. Ghi riêng tại D04, xác minh cấu hình và bộ điều khiển có thẩm quyền. Không tự chọn hoặc sửa khoảng cách, không hứa độ chính xác từ LLM.
5. Theo `assistant/HB.md`, thay đổi assistant đi qua nguồn sinh và export. Nếu chưa có source đúng revision, tạo prototype ngoài export trong test, viết test contract và lưu blocker. Không sửa tay manifest, không push sang nhánh vla.
