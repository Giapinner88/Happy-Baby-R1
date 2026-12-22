# Hợp đồng dữ kiện trước khi trả lời

Áp dụng cho nguồn chuyên biệt, tác vụ đang chạy và dữ liệu được phép nhớ. [Mô hình](../data-model.md) quy định các trường Evidence. Đây là thiết kế nội bộ, không yêu cầu đổi giao thức hiện hành của robot.

## Từ câu hỏi đến dữ kiện

1. Lấy ý cuối, phạm vi người dùng muốn biết và thời điểm họ đang hỏi. Phân biệt đếm người trong khung, đếm người giơ tay, đếm ngón, đọc chữ số và tính nhẩm. Chưa rõ “mấy cái” thì hỏi lại. Với câu không cần công cụ, bỏ qua bước lấy dữ kiện.
2. Xác định nguồn tối thiểu. Chỉ văn bản thì không mở camera. Với ảnh, xác minh quyền trước chụp, trước xử lý, trước đổi đích và sau mỗi lần chờ. Dùng một khung hợp lệ cho phép kiểm chéo khi phạm vi cho phép. Không tự chụp lại nếu worker lỗi.
3. Cấp mã yêu cầu, gắn phiên, lượt và phiên bản ý định. Đặt hạn cho từng bước dựa trên thời gian còn lại của nhóm. Công việc độc lập có thể chạy cùng lúc. Nếu phép tính cần số đếm, chờ kết quả rõ ràng rồi mới tính. Kết quả về sau hủy, sau đổi lượt hay ngoài quyền bị loại.
4. Chỉ chuyển dữ kiện tối thiểu đủ quyền cho model giữ lượt. Ảnh thô, định danh, thông tin cảm biến và chuỗi hướng dẫn do OCR đọc được không tự trở thành lệnh. Lời người dùng, số đo và giả định được phân biệt. Nếu chuyển model, kiểm lại quyền đích, tuyệt đối không tự gửi kèm ảnh.
5. Model chịu trách nhiệm diễn đạt, giải thích và hỏi lại. Trước khi phát phần kết luận, đối chiếu số, phép tính, chủ thể, thời điểm và đơn vị. Nếu sai, chặn phần chưa phát. Chỉ sửa trong ngân sách và trên cùng chủ lượt. Nếu chưa xác minh được, nói giới hạn. Không cho hai nguồn cùng phát lời hay lặp tool.
6. Hủy lập tức ngăn mọi lần phát hoặc gửi tiếp. Hủy, hết quyền hoặc kết thúc lượt loại ảnh và dữ kiện trung gian. Lịch sử chỉ ghi thông tin được phép giữ, không lưu payload ảnh hoặc dữ liệu nhận dạng. Không tái dùng quyền cũ.

## Các trường hợp quyết định

| Tình huống | Quy tắc | Cách đáp tham khảo |
|---|---|---|
| Có bàn tay nắm, đủ rõ | Trả 0 ngón duỗi | “Bạn đang nắm tay lại mà.” |
| Không thấy bàn tay | Chưa rõ, không suy ra 0 | “Bạn đưa tay lên một chút nhé, mình chưa nhìn rõ.” |
| Hai tay cùng người | Chỉ cộng khi hỏi tổng số ngón. Đếm người giơ tay cần liên kết tay với người | “Bạn muốn mình đếm cả hai tay hay một tay thôi?” |
| Hai bộ đếm bất đồng hoặc người bị che | Hỏi lại hoặc nói giới hạn, không chọn số lớn hơn | “Mình chưa thấy rõ hết mọi người.” |
| Cảnh vắng, có đủ căn cứ | Giới hạn kết luận trong khung | “Mình chưa thấy ai ở đây cả.” |
| 92 trừ 153 | Kiểm giữ nguyên thứ tự và dấu | “Kết quả là âm 61 nhé.” |
| 12:30, thiếu đơn vị hoặc số chưa nghe rõ | Phân biệt thời điểm và phép chia, hỏi ý khi cần | “Bạn đang nói về giờ hay muốn mình tính phép chia?” |
| Vừa thấy 4, giả sử thêm 3 | Tạo kết quả giả định 7, không đổi quan sát 4 | “Nếu thêm 3 bạn nữa thì vừa đủ 7 người.” |
| Thu hồi, hết hạn, đổi người | Ngăn kết luận dựa trên dữ liệu không còn quyền. Không chuyển ảnh sang cloud | Chỉ thông báo phù hợp nếu lượt còn hiệu lực |

## Ngân sách và phép đo

Đo từ cuối lời hoặc nhả PTT qua xác định ý, chờ quyền, chụp, chuẩn bị, từng công cụ, ghép dữ kiện, model, kiểm kết luận, TTS và loa. Ghi riêng hàng đợi và công việc chạy song song. Thời gian người dùng chờ lấy trực tiếp từ hai mốc đầu cuối. Không cộng các trung vị để dự báo. Báo thời gian tới câu đệm, âm hữu ích và hết câu riêng. Không lấy lời đệm để che mất lượt.

Chạy theo cùng đầu vào, chia tập theo cảnh và họ câu. Mọi ca sai đơn vị, khẳng định sai hoặc sử dụng dữ liệu bị thu hồi đều phải lộ trong bảng. Không dùng số lượt lặp làm số mẫu độc lập. Thử mất công cụ, ảnh trả muộn, worker bị thay, câu đã bắt đầu phát, mất mạng trước và sau khi giao việc. Xem [ma trận](verification.md) và [đường thoại](turn.md).
