# P4 • Tác vụ và thao tác qua mock

Giữ điều phối và quyền điều khiển hiện tại. AI chỉ phân tích ý định. Mọi thử nghiệm ở đây chỉ tạo bản ghi trong bộ nhớ. Không mở socket thật đến dịch vụ robot, không tải SDK điều khiển.

| ID | Chờ | Agent | Việc làm | Đầu ra và cách nghiệm thu |
|---|---|---|---|---|
| S01 | A05 | hb-skills | Lấy tên, kiểu, enum và tham số bắt buộc từ tool đang dùng ở hai mode. Ánh xạ find, point, approach, gesture, status và cancel theo những gì thực sự có. | Ma trận câu → intent → action được phép → lý do từ chối. Capability chưa có ghi unsupported. Xác nhận D04 còn mở. |
| S02 | S01 | hb-skills | Dựng FakeCoordinator theo service.py. Mô phỏng lease, stale state, teleop, duplicate request, ACK trễ và busy. Chặn transport thật. | BUSY01, TASK01, STOP01, DEP01. Tối đa một admission cho một yêu cầu. Không tự restart khi task khác đang chạy. |
| S03 | S02 | hb-skills | Test hủy trước/sau ACK, timeout không rõ trạng thái, mất client và callback đảo thứ tự. Đưa kết quả vào lớp câu trả lời qua mock TTS. | Không báo thành công khi chỉ được nhận. Cancel chỉ thành công khi có xác nhận. Không phát lại action sau reconnect. |
| S04 | S03 I04 | hb-validation | Ghép ảnh tổng hợp với task, test nhầm mục tiêu, vật đổi chỗ, quyền camera hết, depth lỗi và gate đóng. Kiểm tra hai mode assistant. | Trace có căn cứ frame, turn, task, owner và terminal. Không phát lệnh vật lý. Ghi upstream cần thiết riêng. |

## Bảng chuyển trạng thái logic để viết test

| Trước | Sự kiện | Điều được phép |
|---|---|---|
| Idle | “Đừng đi tới quả bóng” | Không admission. Phân biệt phủ định với lệnh hủy tác vụ đang chạy theo context |
| Idle | Hai quả bóng, người dùng nói “chỉ quả đó” | Hỏi lại. Không chọn bằng độ tự tin LLM |
| Proposed | owner khác, thiếu bằng chứng hoặc state cũ | Reject, không xếp hàng |
| Requested | Hết deadline chưa nhận ACK | Unknown. Hỏi trạng thái theo ID nếu protocol cho phép |
| Accepted | Có task_id | Chỉ thông báo đang xử lý, chưa nói đã hoàn thành |
| Active | Hủy, mất quyền hoặc preempt | Báo đang yêu cầu hủy. Đợi terminal phù hợp từ owner |
| Terminal | Callback trùng hoặc trễ | Không ghi đè kết quả đã chốt, không nói lại |
| Bất kỳ | Ngắt lời TTS | Dừng audio cũ. Xử lý hủy task riêng theo ý định và chính sách |

Dùng mapping thực tế nếu wire state khác. Với sự kiện không thể phân biệt, báo chưa xác nhận. Không thêm giao thức tự chế lên controller. Từ chỉ tay, quay người, tiếp cận và gắp có ý nghĩa khác nhau. Không đề xuất gripper. Không chọn 0,3 m hay 1 m làm khoảng cách thật. Mức khoảng cách và giới hạn chỉ do nguồn có thẩm quyền xác nhận. Khi thiếu nguồn sinh hoặc calibration, chỉ giao test mock và đặc tả. Rollback về adapter cũ và vô hiệu hóa capability chưa chứng minh trong candidate.
