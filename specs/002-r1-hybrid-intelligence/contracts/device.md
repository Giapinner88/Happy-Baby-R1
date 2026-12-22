# Bàn giao thiết bị và quay lui

Mặc định BLOCKED_HARDWARE. Đọc docs/ai_improvement/{HARDWARE_VALIDATION_PENDING,PHASE_07_REAL_ROBOT}.md lúc thực hiện. Không kết nối thiết bị bằng hướng dẫn này. Mỗi quyền có phạm vi, thời điểm, người duyệt, người giám sát và điều kiện dừng riêng.

| Mốc | Phạm vi cần được duyệt | Đầu ra |
|---|---|---|
| H01a/b | Chỉ đọc biến thể, RAM, hệ điều hành, JetPack, chủ dịch vụ và phụ thuộc | Danh sách đã lọc, sai khác môi trường, bản đang chạy, phương án phục hồi |
| H02a/b | Sau quyền cài hoặc triển khai riêng, kiểm backend ARM, wheel, model, cold/hot và tải chung | Biểu đồ RAM hợp nhất, GPU, swap, nhiệt, giảm xung và ảnh hưởng vòng điều khiển so với nền |
| H03a/b | Thử tĩnh mic, loa, PTT, auto, ngắt, vọng, ảnh, quyền, độ sâu và thời điểm | Đo tới loa thật, xác minh một giọng, đúng khung. Chưa tự đóng D04 |
| H03c | Khởi động khi ngắt hẳn train và laptop ba lần, sau đó thử mất Internet riêng | Danh sách dịch vụ còn chạy, phụ thuộc cloud, thời gian phục hồi và lệnh trùng |
| H04a/b | Chỉ sau duyệt từng kỹ năng, D04 và quyền được xác minh, có người giám sát và cơ chế dừng độc lập | Biên bản tại chỗ theo từng kỹ năng và từng lỗi. Không suy từ mô phỏng sang robot |

Ngừng thử khi quyền không chắc chắn, giọng sai, ảnh sai phạm vi, mất kiểm soát, giảm ổn định vòng điều khiển, thiếu dữ liệu giám sát hoặc vượt ngân sách đã duyệt. Khi tài nguyên thiếu, dừng chạy ngầm rồi tắt local nếu cần. Mất Internet có thể mất cả ASR hoặc TTS, không cam kết thoại ngoại tuyến.

Quay lui thử trước trên train. Ngăn nhận việc mới, đối chiếu tác vụ đang chạy qua chủ điều khiển, thu hồi quyền và xác minh trạng thái an toàn. Tắt tính năng thử 002 ở đầu phiên mới. Với D37/D39 đã bỏ công tắc, chuẩn bị phiên bản nguyên bộ từ develop đã chốt SHA và cấu hình tương thích. Kiểm nguồn xuất, hash, phụ thuộc, quyền và đường quay lại bản trước. Việc thay phiên bản trên thiết bị cần quyền triển khai riêng. Chạy lại ca khởi động, ngắt lời, từ chối camera, trạng thái và dừng trong phạm vi được phép. Ghi kết quả riêng từng mục.

## So cấu hình trên thiết bị khi đủ quyền

So đường gốc, đường có công cụ và cloud, đường có công cụ và Qwen chỉ chữ, rồi cấu hình có projector nếu đủ RAM. Với từng cấu hình đo riêng nạp nguội, thường trú, tải đồng thời, mất Internet và phục hồi. Báo CPU, GPU, RAM hợp nhất, swap, nhiệt, xung, mức ảnh hưởng đến vòng điều khiển và thời gian ngắt. Đo YOLO riêng, đối chiếu Pose có điều kiện và MediaPipe trên ARM. Không quy đổi RSS và VRAM x86 thành giới hạn Orin. Chưa chốt đồng thời bao nhiêu model trước H01/H02. Khi không đủ tài nguyên thì tắt tuyến chưa đạt và trả lời trong phạm vi còn xác minh được.
