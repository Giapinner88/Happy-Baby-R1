# Đối chiếu mã và dữ liệu ngày 22/12/2026

## Mốc tích hợp hiện tại

Kiểm tra lại khi chốt kiến trúc, personal/r1-improvements và PT1 cùng ở 043427a. Dùng 043427a làm đối chứng tích hợp sau khi xác nhận SHA và cấu hình ở T001. Mã phát hành vẫn cần review. voice/hb_voice/app.py còn create_response=True và interrupt_response=False, cần kiểm chủ lời đáp trước khi bật tuyến chủ động. Chạy thêm test/ai_lab/tests/test_assistant_interface.py và test_arrival_pointing.py trên bản ghép. Số liệu pilot được thu trong lab độc lập từ nền 10489ce, không phải số liệu tích hợp 043427a.

## Các mốc lịch sử phải tách riêng

| Nguồn | Đã thấy trên train lúc 13:52 giờ Việt Nam | Cách sử dụng |
|---|---|---|
| personal/r1-improvements | 10489ce, sạch, hơn tracking branch 62 commit | Mốc tái hiện 001. origin/develop cục bộ ở b1780e5 là mốc lịch sử khác |
| FW3, hiện dùng local/hb-SP1 | 36d794a chứa D37. Có thay đổi chưa commit cho D39, hash git diff lúc đọc bắt đầu 3309bd10b8e6 | Đọc thiết kế D39 để lập ca. Khóa SHA mới sau bàn giao trước khi kết luận |
| PT1 | 1b2721c xuất phát từ 10489ce. Tại lần đọc đang ghép 36d794a, có xung đột assistant/EXPORT.json, assistant/README.md và test/ai_lab/mujoco_loop/trial.py | Chờ chủ nhánh xác nhận nguồn xuất và bộ chấm. Không tự giải xung đột |
| PLAN002 | Nhánh tài liệu từ 10489ce | Giữ riêng với mọi thay đổi sản phẩm |

## D37 thay đổi cả thuật toán lẫn tiêu chí

Đọc assistant/app/ai_modules/navigation/rolling_approach.py ở 36d794a, nhất là các dòng 60–70, 434 và 521. Chỉ còn một cách đi. Bỏ visual_segments, look_once và các công tắc cũ. Khi đi, phân biệt độ mới của khung bám, số đo hợp lệ và các lỗi phải dừng ngay. Khi đứng yên, khoảng đo để xác nhận là (0,75, 1,08] m. Đây là ngưỡng trên cảm biến. Bộ chấm dùng khoảng thật đến 1,20 m.

FIX/W3/on115/summary.txt có 114 PASS, 1 SAFE_ABORT do nén độ sâu, 0 FAIL, 0 lần báo tới sai theo D37. Khoảng gần nhất trong toàn bộ lượt là 0,758 m. 58/58 danh định một chặng, 6/6 rớt khung một chặng. Nhóm 3 m không lệch có 10/10 một chặng, P50 12,8 giây. Chưa đo robot thật.

Đọc lại 58 dòng nominal trong manifest.jsonl, trường settled_range_m nhỏ nhất 0,7604 m và lớn nhất 1,0981 m. Góc tuyệt đối stop_bearing_deg lớn nhất 7,5°. **16 lượt dưới 0,80 m** nên còn 42/58 trong khoảng cũ. Đây là phép đếm theo khoảng dừng, chưa chấm lại toàn bộ quy tắc cũ. Không so trực tiếp 114/115 và 111/118. Giao hai bộ ca theo điều kiện, seed và lỗi tiêm. Báo rõ phần giao và phần chỉ xuất hiện ở một bộ. Giữ tiêu chí cũ khi nghiệm thu mốc cũ.

## PT1 cần kiểm sau khi ghép

1b2721c dùng vị trí từ lần nhìn cuối khi đã dừng, kiểm quyền, chỉ khoảng hai giây, bù một lần theo encoder, hạ tay và trả quyền. Hai công tắc chỉ tay đã bỏ. Trong FIX/W3/point3, ba lượt thường có sai góc cuối 4,51°, 5,49°, 7,29° (trung bình 5,76°). Cặp góc ghi trong lúc nói của d3_h08 là 19,35° và 7,73°. Ca f_cancel trả quyền sau 0,05 giây. Chưa đủ để đóng E1. Tách góc đầu khi nói, góc sau bù và góc cuối. Xác minh cách lấy mẫu và nguồn bản chạy trước khi gán số đo cho commit. Không gộp với T6.

## D39 đang làm

Đối chiếu diff voice/config/tuning.yaml, voice/hb_voice/{app,camera_client,vision_tools,vision_reply,config,latency}.py và assistant/runtime/r1_assistant/voice.py. Dự kiến dùng worker camera thường trú, bỏ probe và prefetch_ttl_s. Thấy cấu hình chờ sẵn sàng 5.000 ms, dừng 250 ms, tuổi ảnh 1.000 ms, chờ phản hồi tool 2.000 ms. Dùng /status/wait, hai worker tìm vật và bbox cùng tiến trình. Giữ nhánh xử lý nhiều tool của Pipecat. Chuyển ca TTL cũ sang tuổi khung và quyền lượt, xác minh ca bị xóa đã có phép thử tương đương. Không suy ra ảnh được dùng lại từ tuổi còn mới.

Nếu D39 đổi trước khi bàn giao, lập lại bảng tệp và giá trị, không dùng hash diff làm định danh bản phát hành.

## Kiểm tra lại lúc 13:59 giờ Việt Nam

Nhánh chính, SP1 và PT1 vẫn ở ba SHA nêu trên. PT1 vẫn còn ba tệp xung đột. Hash git diff của SP1 đã đổi sang 47f90e3ba177, D39 vẫn chưa commit. Bản point3 hiện có thêm biến thể d3_h08_early_fix với cặp góc 10,15° và 7,59°, góc cuối 7,40°. Không trộn biến thể này vào ba ca gốc. Ba ca f_takeover, f_stick, f_estop ghi thời gian nhả quyền 0,08, 0,08 và 0,19 giây. Cả ba không còn giữ tay. Riêng f_estop không về trung tính, cần kiểm yêu cầu dừng độc lập với tư thế tay.

## Cập nhật SENSE002 sau 14:30

PT1 đã ghép xử lý đi và chỉ ở c348074, sau đó ghép phần tốc độ ở 043427a với cha thứ hai dd8082b. Lúc kiểm tra cây PT1 sạch, xung đột trước đã giải quyết. D39 từng là diff trong FW3, nay đã có d285cc8 và bản sửa tiếp theo. Nhánh chính lúc kiểm tra vẫn là 10489ce. T029 và T067 theo mã mới cần kiểm SHA này hoặc bản bàn giao mới hơn thay vì chờ xung đột cũ. SENSE002 chạy độc lập trong lab từ nhánh tài liệu 29d781b. Chưa ghép vào PT1.
