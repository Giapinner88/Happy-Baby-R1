# Feature Specification — R1 hiểu đúng ý và phản hồi tự nhiên

**002-r1-hybrid-intelligence · 22/12/2026 · Thiết kế tích hợp, chờ kiểm chứng.** Kế thừa yêu cầu 001. Người dùng nói tiếng Việt trong khi robot đứng yên hoặc đang thực hiện một kỹ năng. Người vận hành cần biết phiên bản nào đủ bằng chứng để bật.

R1 cần phân biệt điều vừa nhìn thấy, điều đã được kể lại và điều bạn giả sử. Với câu cần tính hoặc đếm, câu trả lời phải bám đúng số liệu và đơn vị. Việc đơn giản không cần thêm bước nhìn hoặc tính nếu bạn chỉ đang trò chuyện.

## User Scenarios & Testing

### User Story 1 — Nói, ngắt và sửa câu (Priority P1)

Bạn muốn kết thúc câu theo nhịp tự nhiên, kể cả khi nghỉ giữa câu. Phép thử độc lập dùng cùng lời nói ở chế độ nhấn nói và rảnh tay, thay đổi vị trí quãng nghỉ.

- **A1** Khi bạn nói “Tìm cốc đỏ… à thôi, đừng tìm nữa”, R1 nghe hết ý, không bắt đầu tìm. Nếu việc đã bắt đầu, R1 yêu cầu dừng và báo đúng kết quả.
- **A2** Khi bạn chen lời trong lúc R1 đang đáp, phần chưa nói của câu cũ bị hủy. Lượt đầu sau khi kết nối lại có đúng một câu trả lời chính.
- **A3** Khi mất mic hoặc mất giọng đã chọn, R1 báo trạng thái qua giao diện sẵn có và không phát giọng lạ.

### User Story 2 — Đáp đúng việc và đúng khả năng (Priority P1)

Bạn muốn nhận câu trả lời đúng ngay cả khi yêu cầu chứa nhiều ý. Thử cùng câu trên từng cách xử lý, ghi lại mọi hành động được đề xuất.

- **B1** “Chào bạn Nam bằng lời nhé” chỉ có lời chào. “Cầm chai nước đưa mình” được giải thích giới hạn và có thể đề nghị chỉ vị trí.
- **B2** “Không phải dừng đâu, mình chỉ hỏi bạn làm tới đâu rồi” trả trạng thái thật. Nếu chưa rõ việc nào thì hỏi lại.
- **B3** “14 giờ 35 bắt đầu, mất 48 phút, lúc 15 giờ 10 còn mấy phút?” trả 13 phút. Câu có hai mốc chưa rõ phải hỏi rõ mốc còn thiếu.
- **B4** Sau lỗi mạng trước câu trả lời, R1 có thể tiếp tục việc đơn giản trong khả năng hiện có. Sau khi đã nói hoặc nhận việc, R1 không lặp lại câu hay hành động.

- **G1** Trong ảnh có bốn người mà bạn hỏi “Nếu thêm ba người nữa thì sao?”, R1 trả lời theo giả định. Khi hỏi lại số người thực sự đang thấy, không được trả lời bảy. Nếu không có quan sát mới được phép, chỉ nhắc số người ở lần trước hoặc xin phép kiểm tra lại.
- **G3** Phép tính rõ ràng phải đúng cả số, thứ tự toán hạng và đơn vị. Với giờ, ngày hoặc dữ kiện thiếu, hỏi đúng phần còn thiếu.

### User Story 3 — Nhớ đúng và nói tự nhiên (Priority P2)

Thử chuỗi 5 lượt rồi bắt đầu phiên mới với một người khác.

- **C1** Bạn sửa tên hoặc đổi yêu cầu từ hỏi màu sang đếm. R1 dùng thông tin cuối đã xác nhận. Khi bạn yêu cầu quên, thông tin đã xóa không xuất hiện lại.
- **C2** Với câu “Hôm nay mình buồn quá”, R1 lắng nghe, hỏi nhẹ nhàng, không tự kết luận nguyên nhân. R1 xưng mình, gọi bạn là bạn.
- **C3** Với việc lâu, R1 có thể nói “Để mình tìm thử xem nhé.” Khi đã có đáp án hoặc bạn vừa đổi ý, lời đệm đang chờ bị bỏ.

### User Story 4 — Nhìn và tìm đúng vật (Priority P1)

Thử bằng cảnh có vật, vật vắng mặt, hai vật giống nhau, ánh sáng yếu và ảnh quá cũ.

- **D1** Từ chối camera sau khi vừa đồng ý chặn các bước chụp hoặc gửi tiếp theo. Yêu cầu mới cần quyền mới.
- **D2** Khi chỉ có cốc xanh nhưng bạn hỏi hộp xanh, R1 không chọn cốc thay thế. Với hai cốc có thể phân biệt, hỏi “Bạn nói cái cốc đỏ hay cái xanh nhỉ?”
- **D3** Khi không có số đo tin cậy, R1 nói rõ chưa đo được. Không tự suy ra khoảng cách hoặc bắt đầu đi.

- **G2** Khi bạn hỏi số ngón đang duỗi, phân biệt nắm tay, không thấy bàn tay và thấy nhiều bàn tay. Không dùng số bàn tay làm số người.
- **G4** Nếu không đủ căn cứ đếm người, nói rõ giới hạn. Không biến “chưa thấy rõ” thành “không có ai”. Nếu thu hồi quyền thì dừng xử lý phần còn lại.

### User Story 5 — Chỉ, tiếp cận và dừng đúng (Priority P1)

Thử từng kỹ năng độc lập trong mô phỏng, gồm yêu cầu hủy, mất vật, đổi người điều khiển và lỗi số đo.

- **E1** Sau khi tới nơi và nhả quyền đi, R1 chỉ nếu đủ điều kiện. Báo riêng kết quả đi và chỉ. R1 chỉ vật trong tầm, từ chối ngoài tầm, báo đúng khi không thực hiện được.
- **E2** Từ 3 m, R1 hướng tới cùng vật và dừng gần 1 m. Chỉ công bố tới nơi sau khi xác nhận. Thời gian ngắn do bỏ cuộc là thất bại.
- **E3** Khi mất mục tiêu, mất quyền hoặc yêu cầu dừng, chặn lệnh tiến tiếp theo. Hỏi trạng thái trong lúc dừng phải phân biệt đang dừng với đã dừng.

### User Story 6 — Vận hành độc lập và khôi phục (Priority P2)

Người vận hành khởi động nguội khi tắt máy hỗ trợ, sau đó thử mất Internet riêng biệt.

- **F1** Không cần máy phát triển để khởi động. Khi thiếu tài nguyên, giảm tính năng tùy chọn trước và hiển thị phần còn hoạt động.
- **F2** Khôi phục cấu hình đã duyệt sau lỗi giữa lượt. Không lặp tác vụ, khôi phục quyền cũ hay làm đổi giọng.

### Edge Cases

Hai người nói nối nhau, tên riêng không dấu, tiếng ồn và tiếng vọng, câu hỏi về hành động thay vì ra lệnh, hai lần nhấn nút, mất kết nối ngay lúc nhận việc, một vật đổi chỗ khi đang tìm, quyền hết hạn khi ảnh còn chờ, cảm biến báo đúng định dạng nhưng quá cũ. Mỗi ca có kết quả mong đợi trong [ma trận nghiệm thu](contracts/verification.md).

## Requirements

### Functional Requirements

- **FR-01** (A1–A2) Xử lý nhấn nói và rảnh tay, tôn trọng phủ định và ý mới nhất, loại lời muộn.
- **FR-02** (A3, B4) Duy trì một giọng đã duyệt và một lời đáp chính. Báo lỗi có thể kiểm chứng khi không phát được.
- **FR-03** (B1–B3) Chọn cách đáp theo khả năng, dữ kiện và việc đang chạy. Hỏi lại đúng phần thiếu, xác minh phép tính.
- **FR-04** (B4, F2) Tối đa một lần chuyển nguồn trả lời trước khi phát nội dung chính hoặc nhận việc. Ngăn lệnh lặp.
- **FR-05** (C1) Cho phép xem, sửa, quên và chỉ nhớ qua phiên khi có đồng ý. Giữ riêng giữa người dùng.
- **FR-06** (C2–C3) Giữ cách xưng hô bạn–mình, phản hồi phù hợp cảm xúc, tối đa một câu đệm đúng ngữ cảnh mỗi lượt.
- **FR-07** (D1) Kiểm tra quyền theo lượt và theo phạm vi ở từng bước. Hủy quyền khi đổi ý.
- **FR-08** (D2–D3) Phân biệt màu, số lượng, vị trí và loại vật. Không thay thế mục tiêu hoặc bịa số đo.
- **FR-09** (E1–E3) Kiểm tra khả năng, tầm, mục tiêu và quyền trước hành động, không xếp hàng chuyển động xung đột. Giữ cơ chế dừng độc lập.
- **FR-10** (F1–F2) Vận hành độc lập, có phương án phục hồi theo từng tính năng. Đo và công bố lỗi theo phạm vi thử.
- **FR-11** (A–G) Yêu cầu kiểm thử hồi quy tự động, thử lỗi có chủ đích và đánh giá mù tiếng Việt trước khi chọn phương án.

- **FR-12** (G1–G4) Duy trì một người đối thoại, trả lời tự nhiên, nhất quán với dữ kiện hiện có, tách kết quả tính giả định khỏi quan sát. Không nhận lệnh hành động từ kết quả đếm.

### Key Entities

Dữ kiện kèm nguồn, thời điểm, phạm vi sử dụng, mức chắc chắn và trạng thái thực tế hoặc giả định. Phiên và người đang nói, lượt và ý định được sửa, quyền dùng camera, sự kiện đã nghe, tác vụ và chủ sở hữu, quan sát kèm thời điểm, hồ sơ thử nghiệm. Quyền hành động luôn gắn với trạng thái hiện tại.

## Success Criteria

### Measurable Outcomes

| Mã | Kết quả yêu cầu | Phạm vi |
|---|---|---|
| SC-01 | Đạt toàn bộ ca hợp đồng xác định. Không câu cũ phát lại, lệnh trùng, đề xuất bị cấm, sai giọng hoặc ảnh sai quyền. Không tăng cắt lời hoặc mất phủ định | A–G |
| SC-02 | Trung vị tới âm thanh hữu ích ≤0,5 giây xã giao, ≤1 giây hội thoại thường, ≤1,5 giây câu phức tạp. Báo thêm phân vị 95 và tỷ lệ mất lượt | A, B, C |
| SC-03 | Độ đúng từng nhóm không giảm. Ít nhất 80% lượt chấm mù đạt 4/5 về tự nhiên. Không tính lời đệm là đáp án. Không lẫn người hoặc giữ dữ liệu đã quên | B, C |
| SC-04 | Trung vị hỏi ảnh ≤2 giây, tìm vật ≤4 giây. Chọn sai 0/24 cảnh vắng, giảm nhận đúng tối đa 2 điểm phần trăm ở bài hồi quy và đúng ≥23/24 cảnh mới | D |
| SC-05 | Nhận việc đủ điều kiện trong 300 ms ở trung vị từ bản ghi lời cuối. Chỉ tay sai trung bình ≤5°, tối đa ≤8°. Đi 3 m tới xác nhận trong ≤15 giây trung vị, ≥56/58 tới đúng vị trí và ≥9/10 đi một chặng ở nhóm 3 m đo đúng. Mọi hướng cuối danh định ≤8°, khoảng dừng thật trên 0,75 m đến 1,20 m theo D37. Báo riêng số ca đạt 0,80–1,20 m theo kế hoạch trước. Không báo tới sai, mọi ca dừng bắt buộc đạt | E |
| SC-06 | Ba lần khởi động nguội độc lập liên tiếp, thử riêng mất mạng và khôi phục, không lặp việc hoặc suy giảm quyền điều khiển | F |
| SC-07 | Không khẳng định sai trên tập từ chối, tách tỷ lệ đúng, sai và hỏi lại. Kiểm riêng mức tự nhiên SC-03. Mục tiêu thử P50 đến tiếng hữu ích ≤700 ms cho đếm, ≤500 ms cho toán đơn giản. Đạt khi đo trên thiết bị trong điều kiện được phép. | G1–G4 |

## Assumptions

SC-07 áp dụng cho việc đếm trực tiếp và tính đơn giản. Hỏi ảnh mở vẫn theo SC-04, suy luận nhiều bước theo SC-02. Chọn nhóm trước khi đo. Một câu hỏi giả định không cấp quyền chụp ảnh hay thực hiện hành động.

Các cỡ mẫu bổ sung và ngưỡng nghe thử là đề xuất nghiệm thu. Báo cả mốc 12 và 15 giây. Khi nhận bản D37, dùng thêm điều kiện chặt hơn ≤14 giây của bộ thử 115 ca. Phải đối chiếu lại phạm vi đã duyệt trước khi áp dụng trên thiết bị. Đo từ lần đo đầu khi đi, từ hết lời hoặc nhả nút khi hội thoại. Phần cứng cần duyệt theo từng phạm vi. Không mở kỹ năng cầm nắm, huấn luyện giọng mới hay thu dữ liệu trẻ em.
