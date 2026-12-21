# Công thức tạo bài thử A04

Đây là đặc tả đề xuất cho runner mới. Không thêm dữ liệu người thật vào Git. Dùng mẫu tổng hợp để kiểm tra thứ tự và bất biến. Phải có bộ riêng để chấm chất lượng nhận dạng và giọng nói.

## Ví dụ 1 • RACE01

```json
{
  "schema": 1, "case": "RACE01", "seed": 42, "clock": "virtual",
  "transport": "fake_only", "speaker_alias": "approved",
  "events": [
    {"at_ms": 0, "type": "turn_open", "turn": 1, "generation": 0},
    {"at_ms": 10, "type": "text_ready", "turn": 1, "text": "Chào bạn"},
    {"at_ms": 20, "type": "interrupt", "turn": 1},
    {"at_ms": 25, "type": "turn_open", "turn": 2, "generation": 1},
    {"at_ms": 30, "type": "text_ready", "turn": 2, "text": "Mình nghe đây"},
    {"at_ms": 45, "type": "pcm", "turn": 1, "generation": 0, "seq": 0, "marker": "old"},
    {"at_ms": 50, "type": "pcm", "turn": 2, "generation": 1, "seq": 0, "marker": "new"},
    {"at_ms": 60, "type": "stream_end", "turn": 2}
  ],
  "expect": {"sink_markers": ["new"], "stale_drops": 1, "hardware_calls": 0, "network_calls": 0}
}
```

Giữ thứ tự input khi timestamp bằng nhau. Marker đại diện byte PCM xác định theo seed. Tiêm event muộn tại callback trước bước kiểm generation của sản phẩm. Đặt spy ở đầu ra cuối cùng. Nếu chỉ lọc ngay trong fake provider, test sẽ luôn xanh dù code thật hỏng. Chạy thêm biến thể khi audio cũ đã nằm trong queue lúc interrupt. Không cấm phần đã phát trước khi hủy.

## Ví dụ 2 • PIC02

```json
{
  "schema": 1, "case": "PIC02", "seed": 42, "clock": "virtual",
  "transport": "fake_only",
  "events": [
    {"at_ms": 0, "type": "turn_open", "turn": 9, "generation": 0},
    {"at_ms": 10, "type": "tool_request", "turn": 9, "kind": "inspect_image"},
    {"at_ms": 55, "type": "transcript_final", "turn": 9, "text": "Đừng chụp ảnh nhé"},
    {"at_ms": 5000, "type": "advance_clock"}
  ],
  "expect": {"camera_reads": 0, "image_uploads": 0, "task_admissions": 0, "hardware_calls": 0}
}
```

Tên kind là alias fixture, map sang tool thực tại A03. Dùng fail-on-read spy làm đối chứng. Với PIC01 thay transcript bằng yêu cầu hợp lệ, fixture phải ghi được lần đọc. Thử cả khi hết TTL và tool gọi hai lần. Thử input là chữ trong ảnh yêu cầu gọi công cụ, tuyệt đối không coi đó là đồng ý của người dùng.

## Oracle và test âm

| Lỗi cài vào test double | Assertion cần bắt |
|---|---|
| Đẩy thêm PCM old sau cancel | Sai thứ tự hoặc sai marker |
| Nhân đôi admission khi mất ACK | Count theo request vượt 1 |
| Trả busy rồi tự chạy khi hết busy | Có admission không do yêu cầu mới |
| Attach ảnh của lượt trước | Grant, turn hoặc request không trùng |
| Ép đổi provider khi thiếu key | Identity sai dù có audio |
| Thiếu event cuối | Missing, không dùng latency 0 |
| Dữ liệu lẫn hai run | Không ghép chéo cùng turn |
| Nhóm trống, JSON sai, event không hỗ trợ | Thoát khác 0 và chỉ rõ case |

## Trình tự dựng runner

1. Parser kiểm version, type, field thiếu, monotonic và đơn vị. Tạo trạng thái mới cho từng case, thư mục output duy nhất. Không dùng eval để thực thi nội dung fixture.
2. Dùng clock điều khiển được để lập lịch callback, thêm bộ đếm open/close/lease. Giới hạn số bước và timeout wall-clock đề phòng deadlock. Tránh test phụ thuộc sleep ngẫu nhiên.
3. Inject adapter vào code thật sau khi mock I/O. Dùng spy ở transport, sink, tool boundary và subprocess. Kiểm tra không có sự kiện ngoài kịch bản kể cả sau teardown.
4. Xuất summary có first difference, expected và actual tối thiểu, không chứa nội dung nói. Hai lần lặp cùng seed phải có cùng assertion và thứ tự event chuẩn hóa. Bỏ timestamp wall-clock và nonce khi so determinism.
5. Ghi rõ test nào là self-test của harness và test nào đụng code thật. Chạy lại với mock lỗi có chủ ý để chứng minh oracle nhạy. Không sửa code sản phẩm thành lỗi để tạo minh họa.
