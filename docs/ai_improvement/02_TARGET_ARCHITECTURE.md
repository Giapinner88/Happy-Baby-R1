# Kiến trúc đích và đường chuyển đổi

Giữ vòng lặp điều khiển hiện có. Dùng các điểm thay thế nhỏ trong pipeline trước khi tạo module mới. Mọi node dưới đây là vai trò logic, không mặc định tạo thêm process hoặc dịch vụ mạng.

```text
Replay / mic → gate → TurnContext → nhận dạng và phân loại
                         ├─ chat → cloud / local → văn bản được phép nói
                         ├─ quan sát → quyền → frame lease → vision → kết quả
                         ├─ skill → xác thực → coordinator → kết quả thật
                         └─ hủy → coordinator ưu tiên, không chờ TTS
Văn bản được phép → kiểm tra identity → cache / ElevenLabs → PCM sink
Mọi cạnh → sự kiện thời gian cùng turn, không ghi nội dung nhạy cảm
```

## Ba cấu hình thử

| Cấu hình | Đầu vào và suy luận | Đầu ra |
|---|---|---|
| Cloud | Luồng Realtime gốc hoặc tối ưu, ảnh có phép, cùng tool và prompt | ElevenLabs trực tuyến cùng voice |
| Local | ASR, intent, vision và model trên train theo profile, tắt egress trong bài offline | Cache đã duyệt hoặc text-only khi thiếu câu. Ghi giới hạn rõ |
| Hybrid | Local xử lý câu đã biết, chuyển phần khó lên cloud nếu được phép | ElevenLabs cùng voice hoặc cache |

Không so transcript-only với end-to-end. Tách bài AI không TTS và bài nghe thật. Không dùng TTS local thay thế cho đến khi có quyền, kiểm tra tương đồng và duyệt riêng. Tránh việc hai backend cùng thực thi một tool. Coordinator duy nhất quyết định thực thi.

## Quyết định thiết kế theo bằng chứng

1. Thêm observation vào đường cũ, không đổi kết quả. Nếu bật tracing làm chậm đáng kể, giảm sampling đo phụ và giữ timestamp chính.
2. Trích adapter tại đúng ranh giới được mock. Dùng dependency injection cho clock, I/O, provider. Không di chuyển hàng loạt file.
3. Chạy shadow offline trên cùng input. Shadow chỉ sinh đề xuất, không gửi yêu cầu ra ngoài hoặc gọi skill thật.
4. Chuyển từng module qua cấu hình có giá trị mặc định tương thích. Thử rollback riêng ở từng bước. Đổi layout chỉ khi adapter cũ và mới đã qua cùng bài kiểm thử.
5. Đặt giới hạn hàng đợi theo thời lượng audio và số frame. Hủy turn làm vô hiệu output đang chờ. Chỉ bỏ frame cũ khi có frame mới hợp lệ cùng yêu cầu. Không âm thầm bỏ control event, không chạy lại command đã nhận ACK.

## Ranh giới deploy

Giữ `./hb` là giao diện hiện có. Prototype, mock và runner đặt dưới `test/` hoặc worktree nghiên cứu ngoài deploy. Chỉ đưa runtime đã đạt vào package đã xác minh được đồng bộ. Trước khi thêm thư mục top-level, kiểm tra quy tắc đóng gói và import trên ARM. Chưa mở listener mới, chưa yêu cầu dịch vụ thứ ba trong vận hành.
