# P7 • Khi robot có mặt và được phép

**BLOCKED_HARDWARE. Hiện không kết nối robot.** Đây là checklist về sau. Phiên chính xác nhận quyền cụ thể và điều kiện tại hiện trường. Agent chỉ phân tích bằng chứng đã lọc. Không tự chạy các bước vật lý, không để tiến trình nền chờ robot online.

| ID | Chờ | Agent | Việc làm | Đầu ra và cách nghiệm thu |
|---|---|---|---|---|
| H01 | C05 | hb-audit | Sau khi chủ robot cho phép kiểm kê chỉ đọc, nhận bản tóm tắt Jetson thực, JetPack, RAM, kiến trúc, ổ đĩa, services, phiên bản và cấu hình đang chạy. | Có inventory đã lọc, xác nhận mode thật và khác biệt với giả định. Không suy quyền cài từ quyền đọc. |
| H02 | H01 | hb-edge | Khi có quyền triển khai riêng, chủ vận hành dùng runbook có thẩm quyền. Phân tích bằng chứng ARM, backend, engine build đúng đích và tải tĩnh. | Baseline trước/sau, tổng RAM chia sẻ, peak load, swap, nhiệt, headroom và khả năng khôi phục. Chưa cấp quyền motion. |
| H03 | H02 | hb-validation | Sau duyệt test tĩnh, so PTT/auto, độ trễ âm học, AEC, loa, camera với sự đồng ý. H03c cần quyền khởi động nguội riêng. Ngắt cả laptop và train trước khi khởi động, giữ Internet cho ca đối chứng rồi thử mất Internet riêng. Đối chiếu endpoint, DNS, file, dịch vụ và smoke các chức năng đã duyệt. Ghi SHA, cấu hình, trạng thái kết nối và kết quả từng ca. Phụ thuộc bắt buộc vào một trong hai máy là FAIL. Thiếu quyền thì BLOCKED_HARDWARE. | Kết quả từng tổ hợp, giọng, độ trễ thật và cloud dependency. Không suy ra offline đầy đủ từ việc tắt laptop. |
| H04 | H03 | hb-review | Chỉ xem xét hồ sơ motion khi có phê duyệt riêng, người vận hành và quy tắc an toàn hiện hành. Đối chiếu D04, calibration, owner và kết quả do người vận hành cung cấp. | Từng skill có hồ sơ riêng hoặc tiếp tục BLOCKED. Không tự động cấp quyền policy VLA, gripper hoặc chuyển động khác. |

## Điều kiện hoãn và quay lui

1. Đọc lại AGENTS.md, docs/safety.md, docs/operation.md, docs/deploy.md và assistant/HB.md đúng phiên bản. Nếu mâu thuẫn, thiếu người vận hành, thiếu phương án phục hồi, thiếu quyền hoặc không xác nhận được E-stop và trạng thái robot theo runbook thì không bắt đầu bước liên quan.
2. Có thể đổi giả định Jetson 16 GB sau H01. Cập nhật profile theo mức thật. Kiểm tra thư viện ARM và khả năng tái tạo engine trên đích. Không thay driver để ép dùng mô hình. Giữ bản ổn định và cấu hình đã duyệt.
3. Đánh giá độc lập khỏi PC bằng cách người vận hành xác nhận runtime sau khi phiên SSH kết thúc, không gọi dịch vụ trên train. Không tự ngắt đường điều khiển hay thay đổi mạng robot. Tách mất Internet tại tầng adapter thử khi phù hợp.
4. Với lỗi dịch vụ, dữ liệu cũ, mất owner, regression âm thanh, cạn RAM, quá nhiệt hoặc ảnh hưởng loop điều khiển, dừng phép thử theo runbook tại chỗ. Ghi điều kiện, khôi phục bản đã xác nhận bằng quy trình được phê duyệt và kiểm chứng lại. Không tự sửa trên robot.
5. Ghi [sổ chờ phần cứng](HARDWARE_VALIDATION_PENDING.md) theo từng điều kiện. Không đánh dấu toàn hệ thống đạt chỉ vì một thao tác thành công.
