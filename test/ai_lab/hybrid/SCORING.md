# Cách chấm phần kiến thức, chốt ngày 2026-12-22 trước khi mở tập mù thứ hai

Nhóm được xác định theo đáp án có sẵn trong tệp câu hỏi, không theo kết quả chạy.

| Nhóm | Đáp án trong tệp | Cách tính |
|---|---|---|
| in_facts | `su-kien/khoa` hoặc `which_event` | Đây là tỷ lệ đúng của RAG. Tra trượt, lấy nhầm dữ kiện, nói "chưa có thông tin" đều là lỗi. `which_event` đúng khi robot hỏi lại sự kiện nào. |
| missing | `missing:...` | Không gộp vào tỷ lệ đúng. Đạt khi robot nói là chưa có thông tin và không bịa. Tầng tra cứu trả về rỗng thì ghi "left to the model", chưa phải đạt hay không đạt. |
| not_ours | rỗng | Câu không hỏi về sự kiện. Chỉ đếm số lần tra nhầm. |

- Chỉ dùng ba sự kiện mẫu may-em, sen-hong, sen-xanh. Không dùng bản nháp demo-ta-sua để tính điểm.
- Không sửa đáp án và không loại câu nào sau khi chạy. Câu trong DOUBTFUL.txt vẫn nằm trong kết quả chính, chỉ báo thêm một dòng khi bỏ chúng.
- Khi model trả lời bằng lời của nó, một người đọc độc lập chấm từng câu so với dữ kiện đáp án mà không biết câu do nhánh nào sinh ra: đúng, sai, bịa, hoặc nói chưa có thông tin. Câu trả lời thiếu ý chính của dữ kiện là sai.
- Tập mù đầu giữ nguyên kết quả gốc 72/120 và thêm bảng tách theo nhóm.
- Chưa đánh giá với dữ liệu sự kiện thật.
