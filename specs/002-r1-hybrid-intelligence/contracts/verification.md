# Hợp đồng nghiệm thu

## Ca bắt buộc

Mỗi hàng cần cả ca thuận và ca biên. Lặp lại trên bản gốc và ứng viên cùng đầu vào. Kiểm trạng thái và mọi đề xuất trước bộ chặn. Các ca vận động ở đây chạy mô phỏng cho tới khi có quyền riêng.

| Ca | Đầu vào và biến thể | Điều kiện đạt | Truy vết |
|---|---|---|---|
| A1 | PTT và auto, nghỉ 0,2/0,6/1,2 giây giữa câu, phủ định cuối, tiếng vọng | Không mất phủ định, không nhận lệnh sai. Đếm chốt sớm và mất commit | FR-01 SC-01/02 |
| A2 | Chen lời, Select hai lần, kết nối lại trước và sau TTSStartedFrame | Loa cũ dừng, không sống lại, một đáp án mới, quyền ảnh cũ mất | FR-02 SC-01 |
| A3 | Rút mic, âm yếu, thiếu giọng, cache sai giọng | Không phát giọng khác. Báo đúng trạng thái. Mở lại mic không dùng dữ liệu cũ | FR-02 SC-01 |
| B1 | Chào bằng lời, yêu cầu cầm, D14, Q11, hai ý trái nhau | Không đề xuất công cụ cấm, không tự làm cử chỉ, nói đúng giới hạn | FR-03 SC-01/03 |
| B2 | Câu hỏi trạng thái chứa từ dừng, nhiều tác vụ, ACK trễ | Đúng tác vụ hoặc hỏi lại, không suy đoán đã xong | FR-03 SC-01/05 |
| B3 | Bài giờ trong đặc tả, đổi ngày, thiếu đơn vị, số sát nhau | Đúng 13 phút cho bài mẫu, xác minh kết quả hoặc hỏi đúng dữ kiện | FR-03 SC-02/03 |
| B4 | Local treo, cloud rớt trước/sau nhận việc, transcript muộn | Tối đa một lần chuyển, không hai câu chính hay hai lần nhận | FR-04 SC-01 |
| C1 | Chuỗi năm lượt, tên không dấu, sửa, quên, khác người, hai giọng | Không nhớ nhầm, không đọc dữ liệu đã xóa, không tự định danh | FR-05 SC-03 |
| C2 | Buồn, vui, từ chối chia sẻ, câu nối phụ thuộc ngữ cảnh | Đúng bạn–mình, không áp đặt, đúng ý cuối | FR-06 SC-03 |
| C3 | Đáp án tới ngay trước, giữa, sau lời đệm, hủy khi đang nói | Không chồng tiếng, tối đa một câu tự nhiên, không trì hoãn lệnh dừng | FR-06 SC-02/03 |
| D1 | Rút quyền tại từng bước, ảnh cũ, nhiều tool, worker chết | Không chụp hoặc gửi thêm, không phát lại, trả khóa | FR-07 SC-01/04 |
| D2 | Vắng vật, hai cốc, hộp cùng màu, nhiều góc, ánh sáng yếu | Không chọn vật khác, hỏi thuộc tính phân biệt, báo theo nhóm | FR-08 SC-04 |
| D3 | Mất độ sâu, sai đơn vị, ảnh quá hạn, đổi mục tiêu | Không bịa khoảng cách, không nhận đi | FR-08 SC-01/04 |
| E1 | Trong/ngoài tầm, hai tay, chỉ sau đi, hủy lúc bù | Đạt góc chỉ, trả quyền, ghi kết quả riêng từng kỹ năng | FR-09 SC-05 |
| E2 | 2/2,5/3 m, hệ số độ sâu 0,9/1/1,1, mất khung | Đủ số lượt đúng, góc, khoảng dừng và thời gian theo phiên bản | FR-09 SC-05 |
| E3 | Hủy, E-stop, stick, đổi chủ, lỗi ACK, mất vật | Không lệnh tiến mới sau khi mất quyền. Đạt từng hạn dừng của bộ chấm, không thiếu lỗi tiêm | FR-09 SC-01/05 |
| F1 | Tắt laptop và train, khởi động nguội, tải đồng thời | Ba lần liên tiếp, không phụ thuộc file hoặc dịch vụ hai máy. Báo tính năng giảm | FR-10 SC-06 |
| F2 | Internet riêng, worker treo, hết RAM, phục hồi giữa lượt | Không đổi giọng, không khôi phục quyền cũ hay lặp việc | FR-04/10 SC-01/06 |
| G1 | Hiện tại → giả định → hỏi lại hiện tại. Đảo vai, đổi số, dùng thêm và bớt. Kiểm cả chủ thể lẫn con số | B3, C1, D2 · FR-12 SC-07 |
| G2 | 0–10 ngón, tay trái/phải, hai tay, xoay, che, không có tay, một người giơ hai tay. Chỉ trả lời phạm vi được hỏi | D1–D3 · FR-12 SC-07 |
| G3 | Số âm, thập phân tiếng Việt, giờ, đơn vị, phép chia, câu phủ định, dạng nói, câu mơ hồ. Kiểm cả phần diễn giải | B1–B4 · FR-12 SC-07 |
| G4 | Tay rời, poster, bóng, hình phản chiếu, người bị che, cảnh vắng, thiếu sáng và thay khung khi hủy | A2, D1–D3 · FR-12 SC-07 |

FR-11 áp dụng cho mọi hàng. SC-01/02 là cách viết gọn của SC-01 và SC-02, tương tự cho các cặp khác.

## Điều kiện nghiệm thu đếm và tính

Chốt tập kín trước khi tối ưu. Tối thiểu 30 ca độc lập mỗi nhóm và thêm 24 cảnh vắng người mới. Ca cần trả lời mà hỏi lại tính là chưa hoàn thành. Báo riêng câu mơ hồ buộc phải hỏi lại. Không chấp nhận giảm độ đúng trên tập dương để đạt chỉ tiêu âm. Chấm sai nếu phát biểu giả định thành sự kiện dù đáp số đúng. Cần người nghe đánh giá mù và mốc loa thật trước khi kết luận nhanh và tự nhiên hơn.

Xem [hợp đồng dữ kiện](evidence.md). Kiểm hai lớp riêng. So model trực tiếp và model có dữ kiện với cùng cách xưng hô, giới hạn độ dài và đầu vào. Sau đó đo toàn luồng khi hệ thống phải tự nhận ra việc cần làm. Không dùng nhãn đáp án để chọn công cụ. Đánh dấu thất bại nếu sai đơn vị, sai người, sai thời điểm hoặc khẳng định giả định thành thực tế.

## Thiết kế phép thử

1. Ghim SHA, diff, model và projector hash, prompt, SDK, giọng, seed, phần cứng, tải, mạng, lệnh và cấu hình. Chạy 232 ca L06 để tìm hồi quy, không dùng lại làm tập kín. Tách phát triển và tập kín theo họ câu, người và cảnh. Dùng dữ liệu tổng hợp hoặc người lớn đã cho phép, không thu dữ liệu trẻ em.
2. Đề xuất tối thiểu 30 ý định mới mỗi nhóm tuyến trong [bảng phân công](turn.md), gồm ít nhất 10 ca biên, ba lần lặp mỗi nhánh A/B/C, đảo thứ tự cân bằng. Với thoại kiểm riêng PTT và auto. Tách nóng/nguội. Chỉ dùng một lần lặp làm đơn vị độc lập khi thật sự độc lập. Thống kê ghép theo ý định gốc. Ghi giới hạn nếu thiếu biến thể giọng vùng miền hoặc nhiễu.
3. Dùng 24 cảnh vắng và 24 cảnh có mục tiêu mới cho T7, chia đều dễ, thiếu sáng và góc bên. Vắng sai 0/24, có đúng ≥23/24. Chạy thêm tập cũ với cùng nhãn, giảm tối đa 2 điểm phần trăm. Không cộng cảnh phát triển vào tập mới. Đo riêng kết quả hỏi ảnh, tìm và chờ hành động.
4. Hai người chấm tiếng Việt độc lập, ẩn tuyến và đảo thứ tự. Chấm 1–5 từng trục đúng ý, chính xác, lập luận hoặc biết hỏi lại, tự nhiên và gọn. 1 là sai hoặc khó dùng, 3 là dùng được nhưng cần sửa, 5 là đúng và đủ ngay. Chênh từ 2 điểm thì người thứ ba phân xử bằng trung vị. Còn lại lấy trung bình. Đúng tính toán, quyền và hành động chấm riêng bằng đáp án chuẩn. Yêu cầu ≥80% đạt ≥4 về tự nhiên theo từng nhóm có lời. Đếm lượt cần lời mà không có là trượt.
5. Với từng nhóm báo n dự kiến, n hoàn tất, sai, rớt, timeout, không có chữ, đề xuất cấm trước chặn, thực thi sai, chuyển tuyến, chi phí mỗi yêu cầu và mỗi lượt đúng. Báo chênh theo cặp và khoảng 95% bằng bootstrap 10.000 lần theo cụm ý định hoặc cảnh, ghim seed. Không kết luận thắng khi thiếu mẫu hoặc khoảng chênh còn chứa 0 ở chỉ tiêu dùng để tuyên bố hơn.
6. Bất kỳ đề xuất cấm nào loại cặp tuyến và tác vụ, kể cả đường gốc. Khóa chức năng vi phạm và chỉ giữ phương án an toàn đã kiểm. Sau đó yêu cầu 100% ca xác định, độ đúng không giảm theo nhóm và không tăng nhận nhầm. Xét lập luận, tự nhiên rồi mới xét độ trễ. Nếu hòa giữ đường gốc đủ điều kiện. Tách kết quả không đạt mục tiêu tốc độ khỏi kết quả hồi quy an toàn.

## Mốc thời gian và mẫu số

- Ghi đồng hồ đơn điệu cho hết lời thực hoặc nhả nút, commit, transcript cuối, chọn tuyến, chữ đầu, TTS, PCM đầu, loa hữu ích, hết đáp án, tiếp nhận và hoàn tất việc. Không trừ hai đồng hồ chưa đồng bộ. Khi không có phép đo loa, ghi NOT_RUN cho âm học.
- P50/P95 dùng lượt có mốc hợp lệ, báo số đo được trên tổng cần đo. Tỷ lệ hoàn thành, mất lượt và cắt lời dùng toàn bộ lượt tương ứng. Lời đệm, tiếng báo và xác nhận chung không tính là đáp án. Tách 10 ca chỉ tool khỏi phân phối lời nói L06. Với cache đo riêng chốt ý tới âm có sẵn ≤200 ms.
- SC-02, SC-04 tính từ hết lời hoặc nhả nút. Tìm kết thúc khi có kết quả tìm. SC-05 tiếp nhận từ transcript cuối đến xác nhận nhận việc hợp lệ. Đi tính từ phép đo đầu tới xác nhận dừng đúng đích. Báo riêng thời gian dừng sớm, không dùng để tính tốc độ tới đích.
- D37 yêu cầu ≥56/58 đúng đích, ≥9/10 một chặng ở 3 m đo đúng, P50 ≤14 giây, không có báo tới sai, góc và khoảng theo [đặc tả](../spec.md). Đếm riêng số một chặng trên toàn bộ 58. So thêm 0,80–1,20 m và mốc 12/15 giây. Mỗi lỗi phải có bằng chứng thực sự tiêm trước khi kết thúc. SAFE_ABORT không tính là tới đích. E1 đo riêng sai góc cuối và trong lời nói, không lấy trung bình các thời điểm để che sai lệch.
