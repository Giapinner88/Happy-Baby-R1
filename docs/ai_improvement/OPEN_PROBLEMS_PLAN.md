# Ba vấn đề còn mở: phạm vi thực hiện

Kế hoạch chi tiết do Astra 6.3 (medium) viết ngày 2026-12-22, lưu tại `benchmarks/FIX/OPEN/PLAN_DETAIL.md` trong thư mục asset trên máy train (O1–O18). GPT-6.2-Sol (low) viết mã, Sonnet (medium) kiểm tra, coordinator gộp. Bảng dưới là phạm vi coordinator giữ lại; khi khác bản chi tiết thì theo bảng này.

| Đợt | Việc | Giữ | Bỏ hoặc rút gọn |
|---|---|---|---|
| 1 | O2, O3 | Gom giả lập OpenAI vào `test/ai_lab/fake_openai/`, chỉ loopback, từ chối khóa thật, test chặn sản phẩm import | O1: đã có số nền. O3 chỉ làm phần O8 và O12 cần |
| 2 | O4–O8 | Qwen3-VL trên GPU 1 làm giám khảo trong lab, thêm kiểm tra hình dạng, chạy P03 một lần | O5: 120 cảnh phát triển và 120 cảnh kín thay cho 480 và 480 |
| 3 | O9–O12 | T2: tự nhận biết hết câu, mặc định tắt, đo với độ trễ giả lập | Phần gọi OpenAI thật có trần chi phí để sau |
| 4 | O15–O17 | Kiểm kê công tắc, kiểm tra trước khi chạy, phân tích log, phiếu thử robot | O13, O14: từng tính năng đã có bài so sánh riêng |
| 5 | O18 | Xóa giả lập không còn test nào dùng, phần còn lại ở một chỗ | |

Giới hạn: giả lập chứng minh được luồng xử lý, lỗi và thời gian của mình. Nó không chứng minh OpenAI trả lời đúng hay nhanh. Chưa có việc nào ở đây được chạy trên robot.
