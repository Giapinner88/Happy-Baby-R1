# Mô hình dữ liệu logic

Tên dưới đây là hợp đồng nội bộ đề xuất. Ánh xạ sang kiểu sẵn có trước khi thêm kiểu mới. Không thay payload bên ngoài. Mỗi dòng là một ràng buộc chuẩn.

| Trường | Kiểu, điều kiện và vòng đời | Phạm vi |
|---|---|---|
| Turn.id | Chuỗi duy nhất gồm thế hệ phiên và thứ tự lượt, bắt buộc. Ghép item_id sau commit, không suy từ thứ tự callback | US1 |
| Turn.revision | Số nguyên không âm tăng khi sửa hoặc hủy. Sự kiện mang phiên bản cũ bị loại | US1 |
| Turn.phase | collecting → committed → assigned → speaking → done. Có thể kết thúc sớm bằng cancelled hoặc failed. Lượt chỉ có tool có thể từ assigned tới done | US1 |
| Turn.owner | none, rules, local hoặc cloud. Gán nguyên tử. Chỉ chuyển một lần trước lời chính và trước nhận việc. Chạy ngầm không sở hữu | US2 |
| Speech.kind | cue, filler, acknowledgement hoặc answer. Tối đa một filler, cấm phát sau hủy hoặc khi đã có answer chờ | US3 |
| Speech.voice | Định danh giọng duy nhất trong danh sách duyệt, bắt buộc cả với cache. Không xác minh được thì im lặng | US1 |
| Memory.scope | session hoặc consented. Mặc định session. Liên phiên đòi danh tính tin cậy và đồng ý còn hiệu lực | US3 |
| Memory.version | Số nguyên tăng sau sửa hoặc xóa. Chỉ phiên bản mới nhất được đọc, xóa cả bản tóm tắt và bản sao chờ | US3 |
| Grant.scope | Gắn phiên, lượt, phiên bản, mục đích, thao tác và đích xử lý đã cho phép. Không kế thừa qua lượt | US4 |
| Grant.state | pending → granted → consumed hoặc revoked. Dùng một lần cho chuỗi đã định, thu hồi chặn cả bước còn lại của chuỗi | US4 |
| Observation.age | Thời gian đơn điệu từ lúc chụp, hữu hạn không âm, kiểm riêng ngưỡng thoại, đi và đứng. Không rõ hệ đồng hồ thì loại | US4 |
| Observation.target | Mã mục tiêu đã phân biệt, có thể trống khi chưa xác định. Không cho đi nếu trống, đổi vật hoặc độ sâu chưa hợp lệ | US4 |
| Action.key | Khóa duy nhất theo lượt, ý định, mục tiêu và lần xác nhận. Ánh xạ call_id và task_id, phát lại trả chính trạng thái hiện có | US2 |
| Action.state | proposed, rejected, accepted, running, stopping, stopped, succeeded, failed hoặc unknown. Quá hạn chưa rõ thì tra trạng thái, không tự nhận lại | US5 |
| Action.lease | Chủ và hạn quyền hợp lệ cho từng kỹ năng, kiểm lại trước mỗi tác dụng, nhả trước khi chuyển từ đi sang chỉ | US5 |
| Evidence.link | Khóa bắt buộc gồm phiên, lượt, revision, yêu cầu và nguồn. Khung khi có ảnh gắn với quyền, phạm vi và đích được phép. Không mang ảnh vào lịch sử | US1, US4 |
| Evidence.kind | observation, calculation, reported, hypothesis hoặc task_status. Kết luận giả định không được ghi đè quan sát. Phép tính dẫn xuất giữ liên kết tới các đầu vào | US2, US3 |
| Evidence.state | ready, unclear, denied, expired, failed hoặc cancelled. Chỉ ready có thể làm căn cứ khẳng định. Hủy và thu hồi vô hiệu cả kết quả chưa phát | US1, US4 |
| Evidence.value | Giá trị kèm đơn vị và đối tượng, bắt buộc khi ready. Trạng thái khác giữ rỗng. Đếm là số nguyên không âm. Không suy từ số tay sang người | US2, US4 |
| Evidence.time | Mốc đơn điệu thu nhận, thời hạn theo nguồn và thời điểm kiểm tra. Quan sát quá hạn không được dùng cho câu hỏi hiện tại. Ký ức hợp lệ chỉ diễn tả quá khứ | US3, US4 |
| Evidence.quality | Lý do đủ hoặc thiếu căn cứ bắt buộc. Điểm nếu có phải hữu hạn và thuộc thang đo công bố của nguồn. Không so trực tiếp điểm khác nguồn | US4 |
| Run.pair | Mã ca, seed, lần lặp, mốc mã, cấu hình và nhánh đo bắt buộc. Chỉ ghép cặp khi mọi biến ngoài biến thử trùng nhau | US1–US6 |
| Run.verdict | PASS, FAIL, SAFE_ABORT, NOT_RUN hoặc BLOCKED_HARDWARE kèm lý do. Thiếu bằng chứng không được ghi PASS | US1–US6 |

Một phiên có nhiều lượt. Mỗi lượt có nhiều sự kiện phát âm và có thể có nhiều đề xuất. Tối đa một hành động xung đột được nhận tại một thời điểm. Quan sát chỉ tồn tại trong quyền liên quan. Lượt mới có thể hỏi trạng thái tác vụ cũ qua mã tác vụ mà không kế thừa quyền camera. Hồ sơ chạy lưu số đo và mã ca tổng hợp, không chứa nội dung riêng tư.
