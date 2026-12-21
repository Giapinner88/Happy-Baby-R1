# P2 • Hỏi ảnh, camera và tìm vật

Đọc vision_tools.py cùng định nghĩa tool và cách gắn ảnh. Mục tiêu rút ngắn đường từ yêu cầu hợp lệ đến ảnh hữu ích. Phân biệt chụp để trả lời với quyền sử dụng chuỗi frame của một skill đang chạy.

| ID | Chờ | Agent | Việc làm | Đầu ra và cách nghiệm thu |
|---|---|---|---|---|
| I01 | A05 | hb-vision | Vẽ luồng transcript → quyền → prefetch → lease → capture → encode → attach → tool result. Đếm mọi nhánh đọc ảnh/egress kể cả lỗi. | PIC01 đúng một yêu cầu. PIC02, turn cũ, phủ định, câu không liên quan, grant dùng rồi đều không chụp/gửi. Có test tool tới trước transcript. |
| I02 | I01 | hb-vision | Tách fake camera có delay và deadline. Tái hiện hai consumer, timeout, hủy trong lúc subprocess còn sống, worker treo và camera busy. | Không nhả lease sớm hoặc giữ vĩnh viễn. Không dùng lại frame từ yêu cầu khác. Không có file tạm sót sau lỗi mô phỏng. |
| I03 | I02 | hb-vision | So baseline với JPEG in-memory nếu khả thi, capture warm có quyền, prefetch cùng turn và resize từng biến. Giữ nguyên orientation và thông tin màu. | Bảng stage ms, bytes, CPU, peak, tỷ lệ đúng màu, số lượng, chữ nhỏ và vật xa. Không dùng frame khi người nói chưa yêu cầu. |
| I04 | I03 | hb-validation | Đối chiếu ảnh giả có đáp án, ảnh trống, hai vật giống nhau, mâu thuẫn, vắng depth và frame stale. Kiểm tra overlay không ghi file export. | Kết quả xác định có ID frame, sai lệch rõ. Không suy khoảng cách metric từ ảnh thiếu calibration. Ghi khác biệt cần upstream. |

## Kịch bản tranh chấp

- Replay yêu cầu A có quyền tại t0. Tool B đến trước transcript, A bị hủy khi chụp. Cùng lúc task C giữ camera. Kiểm tra B không lấy frame A, A không attach sau hủy, C không mất quyền và việc mới chỉ có thể nhận lease sau cleanup thật.
- Mock thời gian tại TTL trừ một nhịp, đúng TTL và sau TTL. Kiểm TTL prefetch trong phiên bản nguồn, không dùng mặc định cache như căn cứ cấp quyền. Khi đồng hồ không so được thì từ chối dùng cho hành động.
- Với overlay, đọc vòng chờ transcript khoảng 50 ms. Thử event notification trong prototype bên ngoài export, bao gồm event đến trước await, timeout và disconnected. Poll trạng thái khoảng 200 ms đo riêng. Không quy toàn bộ thời gian này cho mỗi lần chat.
- Dùng bảng màu RGB/BGR, chữ nhỏ, vật trái/phải khi mirror, ảnh quay, frame trùng và vật bị dời. Sweep cạnh dài 384/640/960 cùng một JPEG quality trước khi đổi quality. Không upscale ảnh bé chỉ để đủ ma trận. Ghi kích thước thật và chi phí token nếu provider trả về.
- Lỗi camera trả trạng thái không có ảnh, không kể nội dung giả. Lời yêu cầu mới phải tạo grant mới. Không mở camera liên tục chỉ để giảm first frame. Khi chất lượng giảm, giữ profile hiện tại hoặc tăng độ phân giải riêng cho OCR sau kiểm chứng. Rollback bằng adapter cũ và tắt tối ưu gây lỗi.
