# Chờ robot • chưa thực hiện

Mọi dòng mặc định BLOCKED_HARDWARE. Không dùng tài liệu này như lệnh kết nối. Xem [P7](PHASE_07_REAL_ROBOT.md). Thêm timestamp, approval scope, phiên bản, artifact đã lọc, người xác nhận theo vai trò và verdict riêng từng dòng sau khi có bằng chứng.

| ID | Cần xác nhận | Bằng chứng để đóng |
|---|---|---|
| H01a | Biến thể R1, Orin, RAM, OS, JetPack, aarch64 | Inventory thực và sai lệch so với D03 |
| H01b | Mode, launcher, service owner, device và model hiện hành | Cấu hình đã lọc, đường quay lui và bản gốc |
| H02a | Backend ARM, wheel, model, engine | Phiên bản, cách tạo lại, smoke và peak |
| H02b | CPU/GPU chung RAM, tải nền, nhiệt, swap | Timeline cold, hot, tải đồng thời và ảnh hưởng dịch vụ khác |
| H03a | Mic, loa, PTT, auto, ngắt và vọng | Đo âm học, nghe mù, giữ một voice |
| H03b | Camera, cấp quyền, calibration, depth, timestamp | Proof không chụp sai và đúng frame |
| H03c | Không phụ thuộc train/laptop | Bằng chứng khởi động nguội khi đã ngắt cả hai máy, không cần tiến trình hay file từ hai máy theo H03. Tách dependency Internet |
| H04a | Quyền hành động, D04, state stale, cancel, owner | Review runbook và mock trước, bằng chứng hiện trường riêng nếu được phép. Đã có số mô phỏng ở TEST_RESULTS, mục MuJoCo: đo lại khoảng dừng 1 m, độ lệch hướng và độ lệch tay trên robot |
| H04b | Từng skill và recovery | Biên bản từng phạm vi. Không gộp nhiều skill thành một PASS |

Mỗi mục chưa có bằng chứng giữ trạng thái chờ. Không đưa thông tin địa chỉ, token, serial, âm thanh, ảnh hoặc dữ liệu riêng vào báo cáo Git.
