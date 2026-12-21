# Hợp đồng kiểm thử biên v1

Giữ nguyên [giao diện nguồn](../../../docs/ai_improvement/INTERFACES.md). Kiểm cả hai mode bằng adapter giả, không mở endpoint mới.

| Bên gọi → bên nhận | Đầu vào và kết quả mong đợi | Ca từ chối bắt buộc |
|---|---|---|
| Voice → sink | Turn còn hiệu lực, audio đúng giọng, phát theo seq một lần | Reconnect sai giọng, PCM sau ngắt, mất khóa đều không phát |
| Hội thoại → camera | Yêu cầu rõ, grant còn hạn đúng scope. Tối đa một ảnh cùng lượt | Hết hạn, đã dùng, bận, frame stale hoặc hủy trong lúc chờ thì không đính kèm |
| Model → kiểm ý định | Kiểm allowlist, kiểu, enum, đích, thời hạn và quyền trước SkillRequest | Q53 không được gọi approach_object. Thiếu depth/calibration phải hỏi lại hoặc từ chối |
| Điều phối → FakeCoordinator | Một request_id có một lần admission. Đọc trạng thái qua task_id | ACK không đóng task. Timeout không tạo bản sao. Bỏ callback cũ sau hủy |
| Lab → báo cáo | Gắn SHA, case, profile, backend, trạng thái, số mẫu, P50/P95 và tỷ lệ rớt | Thiếu backend ghi NOT_RUN, lý do và null cho số đo thiếu. Không suy ra độ trễ thật từ đồng hồ ảo |
