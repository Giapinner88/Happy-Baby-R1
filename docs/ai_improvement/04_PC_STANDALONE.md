# Standalone trên máy train không màn hình

PC trong kế hoạch này là máy train. Không giả định có microphone, webcam, PulseAudio, X11 hoặc thiết bị USB. Không yêu cầu chuyển âm thanh từ laptop qua SSH. Nếu sau này muốn nghe trực tiếp, truy cập một file kết quả được chọn riêng sau khi duyệt.

## Đường chạy đầu tiên cần xây

1. Tạo gói test độc lập trong `test/ai_lab/` sau khi kiểm tra namespace. Entry point dùng argparse, hỗ trợ `--help`, `--config`, `--case`, `--seed`, `--out`. Thử import khi không có SDK2, GPU, ALSA, DDS hay cloud keys. Dùng lazy import cho adapter thật.
2. Fixture đầu vào gồm WAV mono có metadata sample rate và speech_end_sample, JPEG/PNG hoặc ma trận RGB tổng hợp, depth giả có đơn vị, trạng thái theo timestamp. Tự sinh tín hiệu thử bằng thư viện chuẩn nếu chưa có quyền dùng audio thật. Tín hiệu sin chỉ kiểm tra vận chuyển.
3. Gắn FakeClock cho test determinism, RealClock cho replay đo tốc độ. FakeRealtime phát các delta, tool call hoặc disconnect từ file kịch bản. FakeTTS trả PCM giả, có thể chèn delay và packet muộn. FakeRobot lưu danh sách request và kết quả định trước. Output là WAV, events.jsonl, summary.json ở train.
4. Test cấm I/O ngoài ý muốn bằng transport giả báo lỗi khi mở socket ngoài allowlist, mock subprocess phần hardware và kiểm tra trace. Không vô hiệu hóa mạng hệ thống. Không gọi hb ssh, status, logs, diff hoặc field.
5. Chạy các cấp fixture → local model thật → provider thật khi đủ quyền → hardware sau. Fixture ghi nhãn synthetic. Tải runtime thật vào env riêng, không bind môi trường production.

## Command contract cần triển khai, chưa có sẵn

```bash
python3 -m test.ai_lab.replay --help
python3 -m test.ai_lab.replay --config test/ai_lab/config/offline.json --case CHAT01 --seed 42 --out "$HB_RUN"
```

Nếu `test` xung đột gói chuẩn, chọn entry point thực tế rõ ràng và sửa hướng dẫn sau khi chạy thành công. Mã thoát đề xuất 0 đạt, 1 assertion, 2 input/coverage thiếu, 3 dependency hoặc quyền chưa sẵn. Không trả 0 với tập test rỗng.

## Ca nền bắt buộc

| ID | Dữ liệu giả | Assertion |
|---|---|---|
| CHAT01 | PTT → “Xin chào” → hai delta | Một phản hồi, đúng thứ tự, không gọi ảnh |
| CHAT02 | “Mình… muốn hỏi” có quãng nghỉ | Không tách sai, không mất chữ cuối |
| MIC01 | Mic rơi khi đang nghe rồi F2 | Ghi đổi nguồn, không nhân đôi turn |
| VOICE01 | Mất kết nối sau PCM đầu | Không đổi giọng, không phát lại phần đã nói |
| PIC01 | “Bạn thấy gì?” và frame mới | Một quyền, một frame đúng turn |
| PIC02 | Tiếng động, “ừ” ngoài ngữ cảnh, tool tự gọi | Không gửi ảnh hay thực thi lệnh |
| TASK01 | Hai đối tượng đỏ | Hỏi lại thay vì tự chọn |
| STOP01 | Hủy trong lúc chờ nhận tác vụ | Không khởi động lại. Chờ xác nhận terminal |
| BUSY01 | Teleop đang sở hữu tài nguyên | Không giành quyền, không xếp hàng |
| NET01 | Mất mạng, không cache | Không tạo giọng khác, ghi unavailable |
| RACE01 | Turn A bị hủy, B đến, PCM A muộn | Sink chỉ nhận B từ sau mốc hủy |
| DEP01 | Hết hạn frame, NaN depth, timestamp tương lai | Không dùng dữ liệu đó để thực hiện hành động |

Nếu baseline không qua một ca mới, ghi KNOWN_GAP riêng và viết test mô tả hành vi cũ. Không coi đó là thất bại vừa tạo hay nới expected của candidate.
