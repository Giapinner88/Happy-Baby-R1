<!-- Sync Impact Report | template → 1.0.0 | I–V, phạm vi, bằng chứng, quản trị.
Đã đối chiếu mẫu spec, plan, tasks, checklist. Dùng mẫu chung không sửa.
Không thay AGENTS.md, CLAUDE.md hoặc quy trình phát hành. -->
# Happy Baby R1 Constitution

## Core Principles

### I. Quyền điều khiển
Chỉ run_r1 ghi rt/lowcmd. AI chỉ đề xuất qua giao diện được duyệt. Giữ lease, gate, E-stop, hủy và một chủ điều khiển để ngăn lệnh xung đột. Lời nói không thay thế E-stop.

### II. Quyền riêng tư và danh tính
Ảnh cần quyền mới đúng lượt và phạm vi, hết hiệu lực khi hủy hoặc dùng xong. Chỉ dùng giọng ElevenLabs được duyệt. Khi không xác minh được, dừng phát. Dùng fixture tổng hợp, không thu dữ liệu trẻ em. Không lưu khóa, media hoặc log nhạy cảm vào Git.

### III. Cách ly nghiên cứu
Laptop điều phối, train giữ job và dữ liệu. Lab ở test/ai_lab hoặc ngoài payload. Không sửa controller, policy, teleop, hiệu chuẩn hay sửa tay assistant/. Giữ giao diện hiện hành để có thể quay lại baseline.

### IV. Bằng chứng trước quyết định
Tái hiện baseline, thử ca đúng và ca từ chối trên cùng đầu vào. Ghi SHA, cấu hình, lệnh, mẫu rớt và giới hạn trong hồ sơ kết quả. Phân biệt đo được với đạt yêu cầu. Một lỗi cứng loại ứng viên khỏi phạm vi liên quan.

### V. Phê duyệt theo phạm vi
Không liên hệ robot. Kiểm kê, deploy, thử tĩnh và chuyển động cần quyền riêng từng bước. Không dùng bằng chứng lab để cấp quyền. Tôn trọng ngân sách, quyền dữ liệu và chính sách model trong CLAUDE.md.

## Phạm vi
Chỉ công bố qua coordinator lên personal/r1-improvements sau review. Bảo toàn worktree hiện có. Không tự thêm hook, đổi dịch vụ hay merge develop.

## Bằng chứng và rà soát
Trước khi đóng thẻ, đối chiếu I–V với diff, hợp đồng và kết quả. Đọc PROGRESS theo đợt, TASK_BOARD theo phụ thuộc trong docs/ai_improvement. Thiếu phép đo ghi NOT_RUN và giá trị null.

## Governance
Áp dụng AGENTS.md, CLAUDE.md và docs/safety.md. Dừng bước xung đột để chủ dự án quyết định. Coordinator ghi lý do sửa đổi vào DECISIONS.md và rà lại spec, plan, tasks. Tăng major khi đổi nguyên tắc không tương thích, minor khi thêm nghĩa vụ, patch khi làm rõ.

**Version**: 1.0.0 | **Ratified**: 2026-12-21 | **Last Amended**: 2026-12-21
