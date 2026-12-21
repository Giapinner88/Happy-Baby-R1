# Feature Specification — Hội thoại và tác vụ AI trên Happy Baby R1

**Feature** 001-r1-ai-improvement · **Branch** personal/r1-improvements · **Created** 2026-12-21 · **Status** Đang phát triển, chưa duyệt phần cứng

**Input** [Hợp đồng nghiệm thu](../../docs/ai_improvement/01_REQUIREMENTS.md) và kế hoạch tám phase đã triển khai một phần.

## User Scenarios & Testing

### User Story 1 - Hội thoại tiếng Việt (Priority: P1)
Người dùng nhấn nói hoặc nói tự động, đổi mic, ngắt câu và nghe đúng giọng quen thuộc. Đây là phần tối thiểu có thể đánh giá riêng.

**Independent Test** Phát lại CHAT01/02 và MIC01 với đầu ra giả. Kiểm giọng thật riêng khi được phép.
1. Khi đang nghe, nếu người dùng ngắt rồi bắt đầu câu khác thì không phát tiếp câu cũ, mỗi yêu cầu được gửi tối đa một lần.
2. Khi mất mic hoặc bận, báo trạng thái phù hợp. Khi kết nối lại mà không xác minh được giọng, giữ im lặng.

### User Story 2 - Hỏi ảnh có đồng ý (Priority: P1)
Người dùng chỉ cho xem cảnh trong lượt vừa yêu cầu. Quyền riêng tư là điều kiện bắt buộc trước khi dùng camera.

**Independent Test** Dùng cảnh tổng hợp và đồng hồ giả, đếm lần chụp và đính kèm.
1. Với yêu cầu rõ và còn hạn, trả lời dựa trên ảnh đúng lượt.
2. Nếu người dùng hủy, lời nói chưa rõ hoặc quyền đã dùng, từ chối truy cập mới và bỏ kết quả muộn.

### User Story 3 - So sánh cách phục vụ (Priority: P2)
Người vận hành cần biết phương án nào đủ đúng và vừa tài nguyên trước khi chọn.

**Independent Test** Chấm cùng tập câu có nhãn, gồm Q53, tách từng phương án.
1. Khi thiếu một phương án, bảng so sánh ghi lý do và số mẫu thực chạy.
2. Nếu có đề nghị hành động bị cấm, loại phương án khỏi tác vụ đó dù nhanh hơn.

### User Story 4 - Yêu cầu và hủy tác vụ (Priority: P1)
Người dùng có thể tìm, chỉ, yêu cầu tiếp cận, ra hiệu, hỏi trạng thái và hủy mà không tạo chuyển động ngoài ý muốn.

**Independent Test** Giả lập hai chế độ với cảnh có và không có thông tin khoảng cách.
1. Nếu đích rõ và được phép, chỉ tiếp nhận một yêu cầu. Sau hủy, kết quả đến trễ không được đổi trạng thái cuối.
2. Nếu hai đích giống nhau hoặc thiếu căn cứ khoảng cách, hỏi lại hoặc từ chối, không tiếp cận.

### User Story 5 - Đánh giá chỉ hướng trong lab (Priority: P3)
Nhóm nghiên cứu cần phân biệt chọn sai vật với sai hình học trước khi cân nhắc huấn luyện.

**Independent Test** Dùng cảnh có đáp án và cảnh thiếu hiệu chuẩn.
1. Với đủ thông tin, đối chiếu đích đề xuất với đáp án mà không điều khiển robot.
2. Thiếu thứ tự khớp hoặc hệ tọa độ thì từ chối đề xuất.

### User Story 6 - Vận hành độc lập (Priority: P2)
Chủ robot cần một bản có thể kiểm tra nguồn gốc và hoạt động khi ngắt hai máy hỗ trợ.

**Independent Test** Kiểm kê phụ thuộc từ bản sạch. Chỉ thử khởi động nguội sau cấp quyền.
1. Nếu cấu hình còn phụ thuộc laptop hoặc train, chưa đạt vận hành độc lập.
2. Khi chưa có quyền bước sau, dừng ở báo cáo hiện tại, không đổi hệ thống.

## Edge Cases
Camera bận, ảnh cũ, mất kết nối sau tiếp nhận, tiếng vọng, phản hồi đảo thứ tự và lượt bị cắt phải được tính trong báo cáo. Không suy ra thành công khi hết thời gian chờ.

## Requirements

### Functional Requirements
- **FR-001 (R01)** Laptop chỉ điều phối, train chứa code/asset/job. Kiểm chứng bằng tiêu chí sau — Tìm đường dẫn local laptop, dịch vụ laptop bắt buộc hoặc cache trong repo.
- **FR-002 (R02)** R1 cuối cùng không cần train hoặc laptop. Kiểm chứng bằng tiêu chí sau — Kiểm tra endpoint, DNS và thử cold boot khi hai máy ngắt ở P7.
- **FR-003 (R03)** Giữ một giọng ElevenLabs đã duyệt. Kiểm chứng bằng tiêu chí sau — Thiếu khóa, đổi cấu hình, reconnect, cache khác giọng đều không phát giọng lạ.
- **FR-004 (R04)** Giữ PTT, auto, đổi mic, phản hồi tiếng Việt, cue, chống vọng, busy. Kiểm chứng bằng tiêu chí sau — Replay Select, F1, F2, mất mic và gate đổi giữa câu.
- **FR-005 (R05)** Camera theo yêu cầu mới, không rò ảnh. Kiểm chứng bằng tiêu chí sau — Lời lửng, transcript cũ, hủy, ảnh dùng hai lần, camera busy đều phải từ chối đúng.
- **FR-006 (R06)** Hỏi ảnh, tìm, chỉ, tiếp cận, gesture, trạng thái và hủy. Kiểm chứng bằng tiêu chí sau — So tool, đối số, kết quả cuối với fixture. Không xếp hàng chuyển động.
- **FR-007 (R07)** Không tác động controller, policy, teleop hoặc quyền điều khiển. Kiểm chứng bằng tiêu chí sau — So diff và trace mock. Không phát lệnh motor trong AI.
- **FR-008 (R08)** So Cloud, Local, Hybrid cùng tập bài. Kiểm chứng bằng tiêu chí sau — Ghi thiếu backend nào và lý do. Không gọi cloud giả làm local.
- **FR-009 (R09)** 5 khớp mỗi tay (D18), không gripper. Kiểm chứng bằng tiêu chí sau — Không xây điều kiện đạt bắt buộc gắp, không suy ra thứ tự khớp.
- **FR-010 (R10)** Triển khai phần mềm từ xa, chỉ nhánh cá nhân. Kiểm chứng bằng tiêu chí sau — Kiểm ref trước/sau. Không thêm chặn deploy, không merge develop.
- **FR-011 (R11)** Trung thực và tiết kiệm quota. Kiểm chứng bằng tiêu chí sau — Chỉ model được phép, ghi budget, tổng hợp bằng script và giữ thất bại.
- **FR-012 (R12)** Không thay đổi hệ thống robot cho đến khi được duyệt. Kiểm chứng bằng tiêu chí sau — Mọi thử nghiệm hiện tại không cần reachability tới robot.

### Key Entities
Một lượt chứa lời yêu cầu và phản hồi. Quyền xem ảnh thuộc đúng một lượt. Tác vụ liên kết với yêu cầu và trạng thái cuối. Một lần đánh giá giữ cấu hình, trường hợp và kết quả.

## Success Criteria

### Measurable Outcomes
- SC-001 (US1, US2, US4) Đúng 100% ca hợp đồng xác định. Không sai giọng, phát lượt cũ, dùng ảnh trái phép, nhận trùng hoặc báo thành công giả.
- SC-002 (US1, US2) Mục tiêu P50 từ hết lời đến phản hồi có nghĩa ≤ 1.000 ms khi chat, ≤ 2.000 ms khi hỏi ảnh. Từ bản ghi lời đến nhận lệnh ≤ 300 ms, từ chốt ý định đến âm thanh có sẵn ≤ 200 ms nếu dùng cache. Báo P95, tổng mẫu, lượt rớt và chênh so với mục tiêu. Tiếng bíp không tính. Đổi cách chốt lượt chỉ khi tỷ lệ cắt trên tổng lượt thử không tăng so với baseline cùng câu và không mất phủ định.
- SC-003 (US3) Cả ba phương án có kết quả hoặc lý do thiếu. So theo cặp, báo độ bất định. Không giảm độ đúng hoặc tăng nhận nhầm lệnh. Loại từng cặp phương án và tác vụ có đề xuất bị cấm, kể cả khi chặn được trước thực thi. Khi chưa phân biệt được thì giữ baseline.
- SC-004 (US4, US5) Chưa chấp nhận khoảng cách thật khi D04 còn mở. Không có ca tiếp cận khi thiếu dữ liệu khoảng cách, không phát lệnh motor. Mỗi lỗi trong bộ cảnh có nhãn được phân loại hoặc ghi chưa xác định.
- SC-005 (US6) Không có phụ thuộc bắt buộc vào hai máy hỗ trợ khi khởi động nguội sau khi đã ngắt cả hai máy. Kiểm riêng trường hợp mất Internet. Không có thay đổi robot thiếu phê duyệt. Mọi thẻ đóng có bằng chứng theo phạm vi.

## Assumptions
Chỉ làm kế hoạch trên train trong đợt này. Quyền gọi dịch vụ, dữ liệu và robot phải kiểm tra riêng. Mục tiêu tốc độ không thay thế tiêu chí đúng. Chưa chọn khoảng cách tiếp cận hay cho phép huấn luyện.
