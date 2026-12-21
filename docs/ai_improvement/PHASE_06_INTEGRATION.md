# P6 • Tích hợp trên train, kiểm tra hồi quy và phát hành có phạm vi

Định nghĩa **candidate** bằng danh sách capability, SHA, adapter, model và cấu hình. Có thể công bố từng đợt độc lập. Các thẻ C01–C05 mặc định cho hội thoại. Nếu thêm vision cần I04, skills cần S04, backend mới cần L06. Mỗi lần mở rộng dùng ID đợt khác và chạy lại C01–C05. Không đưa thử nghiệm VLA vào bản hội thoại.

| ID | Chờ | Agent | Việc làm | Đầu ra và cách nghiệm thu |
|---|---|---|---|---|
| C01 | V06 | hb-integration | Chốt manifest ứng viên, chứng cứ từng module và dependency. Đọc app.py, config.py, run_voice.sh và deploy_stack.sh. Kiểm tra candidate không import lab. | Bảng enabled/disabled/missing, đường quay lui, source sinh và ảnh hưởng deploy. Không sửa công cụ deploy. Chỉ chọn capability có bằng chứng. |
| C02 | C01 | hb-integration | Ghép từng seam đã chốt qua cấu hình tương thích. Đo integrated latency và memory từ startup tới shutdown. Xác minh overlay trong harness. | Import khi thiếu dependency tùy chọn vẫn qua ở legacy. Sai config candidate fail rõ. Không cần endpoint tại laptop/train cho cấu hình đích. |
| C03 | C02 | hb-validation | Chạy test hiện hữu và suite mới. Thử lỗi liên hoàn, reconnect, khởi động lại, nhiều lượt và tắt candidate. So lại với mốc gốc. | Sổ TEST_RESULTS phân biệt lỗi có trước, lỗi mới, skip và thiếu coverage. Không có vi phạm cứng. Kết quả lặp lại bởi người khác. |
| C04 | C03 | hb-review | So toàn bộ diff từ ref cá nhân đã công bố, kể cả file mới. Đọc evidence ở đúng SHA. Kiểm tra license, secrets, scope, runtime dependency, mặc định và rollback. | Không lỗi chặn chưa xử lý. Nếu vi phạm chuyển thẻ về owner. Lỗi nhiều module dùng hb-debug rồi test lại. |
| C05 | C04 | hb-validation | Xác nhận từ worktree sạch ở SHA chốt. Dùng manifest để chạy lại smoke và chứng minh quay về profile cũ trong lab. Bàn giao coordinator. | Release note ghi phạm vi đạt, phần chưa thử, lệnh, SHA, artifact và rollback. Chỉ coordinator công bố theo quy trình Git. P7 vẫn chờ. |

## Ma trận tích hợp

| Kịch bản | Kiểm tra |
|---|---|
| Legacy không cài gói mới | CLI, config precedence, tool schema, import và phản hồi cũ |
| Candidate cloud có và thiếu credential | Không đổi voice, lỗi hiển thị rõ, không tự gửi media |
| Local offline nếu đưa vào bản | Ngắt outbound trong test transport, không dùng hostname train, thiếu model, CPU fallback khai báo |
| Hybrid nếu đưa vào bản | Mạng mất giữa câu, retry trước side effect, ACK thất lạc, một executor |
| Assistant off và on qua fixture | Không tool trùng, không mất guard, không thay đổi quyền camera |
| Khởi động lại và tải dài | Tối thiểu smoke 10 vòng, sau đó 100 lượt giả lập nếu đủ thời gian. Theo dõi RSS, VRAM, file handle, orphan và queue |
| Rollback | Tắt cấu hình mới, khởi tạo lại harness với cấu hình cũ, test hành vi cũ và không còn event của phiên trước |

### Cổng công bố

- Tài liệu và harness được công bố theo đúng phạm vi kiểm chứng. Bản có thay đổi runtime cần test thực cho đường bị sửa, hồi quy và đối chứng. Không dùng PASS của mock để bật mặc định hay tuyên bố cải thiện live. Nếu thiếu quyền dịch vụ, giữ feature thử nghiệm tách biệt, công bố giới hạn cụ thể.
- So sánh config resolved đã lọc, requirements, package data, đường đồng bộ và import ARM. Đảm bảo không đưa lab, checkpoint, cache hay .env vào payload. Chưa deploy để kiểm chứng.
- Lưu trạng thái trước thay đổi, từng cờ nếu có và SHA ổn định. Rehearsal luôn ở train. Khi fail không merge thay đổi lỗi, hoặc revert có kiểm soát rồi thử lại. Xem [quy trình Git](GIT_WORKTREE_WORKFLOW.md). Xác nhận riêng bằng chứng hardware trong [sổ chờ](HARDWARE_VALIDATION_PENDING.md).

## Phạm vi C01

Manifest ghi rõ PASS lab hay runtime cho từng đường theo [P1](PHASE_01_VOICE.md). Giữ tắt mọi cặp model/tác vụ bị loại theo [P3](PHASE_03_LOCAL_AI.md). Với D04, chưa nghiệm thu tiếp cận theo khoảng cách thật cho tới khi đối chiếu nguồn sinh, cấu hình hiệu lực, controller, hiệu chuẩn và xác nhận chủ vận hành. Khi thiếu căn cứ, chỉ thử giả lập, hỏi lại hoặc từ chối. Không tự chọn 1 m hoặc 30 cm.
