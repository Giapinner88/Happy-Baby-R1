# Ranh giới adapter

Phụ thuộc hướng từ orchestrator vào interface. Không import Unitree trong mô-đun dữ liệu. Không tạo bản copy của logic skill cho mock và hardware. Dựa trên adapter hiện có khi đủ.

| Port | train fixture | train có model | R1 sau duyệt |
|---|---|---|---|
| AudioSource | WAV, event PTT/VAD | replay real-time | ALSA hoặc multicast hiện hữu |
| AudioSink | nhận PCM, đếm frame | WAV + timing | bridge R1 |
| FrameSource | PNG + metadata | video/ảnh hợp lệ | probe cũ hoặc broker đã kiểm thử |
| StateSource | trace theo clock | simulator | snapshot từ hệ thống sẵn có |
| SkillPort | FakeCoordinator | simulator cô lập | coordinator HB |
| Text/VisionBackend | stream đã ghi giả | local hoặc cloud duyệt | backend đạt tiêu chí |
| Clock | virtual | monotonic | monotonic cùng miền đo |

### Checklist từng adapter

- [ ] Khai báo định dạng, đơn vị, ownership, giới hạn buffer, timeout, close và cancellation trong [hợp đồng](INTERFACES.md).
- [ ] Viết contract suite chạy cùng assertion với mock và adapter thật khi có. Nếu backend thật vắng, ghi SKIPPED có lý do.
- [ ] Thử disconnect, duplicate, invalid payload và cleanup sau cancel. Run thứ hai không rò task, file handle, audio cũ.
- [ ] Backend phải được chọn rõ qua config. Không tự phát hiện rồi kết nối robot trên train. Trong bài offline, không tự chuyển sang API khi local lỗi.
- [ ] Chỉ ghi đích file trong thư mục run. Dừng sớm nếu profile mâu thuẫn, không chạy cầm chừng với cấu hình sai.
- [ ] Thử import trên phiên bản Python thấp nhất thực tế của từng module. `voice/pyproject.toml` yêu cầu Python ≥3.11, không giả định mọi thành phần robot dùng cùng interpreter.
