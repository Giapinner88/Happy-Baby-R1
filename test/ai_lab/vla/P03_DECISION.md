# P03: có cần học để chỉ tay không

Trạng thái: đã chốt no-go cho huấn luyện (D24, 2026-12-21). Phương án (a) chờ phần cứng. Chưa huấn luyện gì.

**Đề xuất: chưa học. Làm phương án (a), đo khoảng cách tới vật rồi giữ phép hình học đang có. P04 để NOT_RUN.**

Lý do: khi biết đúng khoảng cách, hình học hiện tại chỉ lệch dưới 2° ở trung vị. Phần lệch lớn đến từ việc giả định vật luôn cách 1,5 m. Học không tự cho ra khoảng cách, và hiện chưa có dữ liệu được phép dùng.

## Giới hạn của bằng chứng

Mọi ảnh đều do máy vẽ, chỉ có bóng, hộp và cốc trơn. Vị trí camera là nominal. Model cloud là thật, nhưng kết quả này không thay cho ảnh thật. Dự án chưa có ngưỡng đạt; mốc 5° dưới đây chỉ để phân loại lỗi.

## Lỗi đến từ đâu

Mỗi cảnh hỏng hoặc lệch quá 5° nhận một nguyên nhân: thay từng đầu vào bằng đáp án, đầu vào nào sửa được một mình thì là nguyên nhân. Không có đầu vào nào sửa được một mình thì ghi chưa xác định.

| Tập cảnh | Hỏng / tổng | Khoảng cách giả định | Nhận dạng | Chọn vật | Chốt nhãn | Chưa xác định |
|---|---|---|---|---|---|---|
| P02 dev, bộ tách màu | 49/142 | 42 | 5 | 0 | 0 | 2 |
| P02 held-out, bộ tách màu | 123/308 | 91 | 31 | 0 | 0 | 1 |
| P02 kiểu mới, bộ tách màu | 34/52 | 3 | 31 | 0 | 0 | 0 |
| P03, model cloud | 59/120 | 54 | 3 | 0 | 0 | 2 |
| P03 kiểu mới, model cloud | 14/30 | 12 | 2 | 0 | 0 | 0 |

- Hiệu chuẩn và thời gian là 0 vì cảnh dùng đúng vị trí camera nominal và đứng yên. Không có nghĩa robot thật không bị.
- Các cảnh chưa xác định đều là vật bị che ở 1,0 m, lệch vì cả khoảng cách lẫn tâm khung.
- Năm lỗi "nhận dạng" của cloud có nhãn sai so với vật. Từ ngoài không tách được model nhìn nhầm hay cố chọn cho có.

## Model cloud trên cảnh giả

| Số đo | 120 cảnh | 30 cảnh kiểu mới |
|---|---|---|
| Chọn sai vật | 3/87 (khoảng 95%: 1,2 đến 9,7%) | 2/20 (2,8 đến 30,1%) |
| Từ chối nhầm | 0/84 (0 đến 4,4%) | 0/18 (0 đến 17,6%) |
| Từ chối đúng | 33/36 (78,2 đến 97,1%) | 10/12 (55,2 đến 95,3%) |
| Sai số tia, trung vị / P95 | 0,20° / 2,46° | 0,13° / 0,78° |

- Cả 5 lần chọn sai đều ở cảnh không có vật được hỏi (5/24). Model chọn vật gần giống rồi đặt nhãn theo câu hỏi, ví dụ gọi bóng hồng là "quả bóng đỏ".
- Chốt nhãn không chặn lần nào, cả đúng lẫn sai, vì nhãn đã lặp lại câu hỏi. Bốn trong năm lần chỉ dừng lại do vật nằm ngoài tầm đầu.
- Độ trễ 2,7 s trung vị, 3,5 s P95, khi gửi 8 yêu cầu song song từ máy lab. 151 lần gọi, 231.618 token vào và 9.079 token ra cho 150 cảnh.

## Khoảng cách cần đo chính xác tới đâu

Sai số góc tay, trung vị của 6 hướng với 2 tư thế tay ban đầu:

| Vật ở | Luôn giả định 1,5 m | Đo ngắn 20% | Ngắn 10% | Ngắn 5% | Dài 5% | Dài 10% | Dài 20% | Dài 30% |
|---|---|---|---|---|---|---|---|---|
| 1,0 m | 12,6° | 10,0° | 4,4° | 2,1° | 1,9° | 3,5° | 6,4° | 8,8° |
| 1,5 m | 0° | 5,0° | 2,2° | 1,0° | 0,9° | 1,8° | 3,3° | 4,8° |
| 2,5 m | 6,8° | 2,8° | 1,2° | 0,6° | 0,5° | 1,0° | 1,9° | 2,6° |

Để ca xấu nhất dưới 5°, phép đo không được ngắn quá 10% ở 1,0 m và 18% ở 1,5 m, không được dài quá 14% và 28%. Ở 2,5 m, lệch 30% vẫn đạt.

Model độ sâu đo tới mặt trước của vật, không phải tâm. Vật bán kính 10 cm ở 1,0 m đã ngắn đi khoảng 10%, tức là hết phần cho phép.

## Repo đã có khoảng cách dùng được chưa

Có đường tính, chưa có bằng chứng về độ chính xác.

- Luồng đi tới vật chạy model độ sâu DAC trên robot và lấy trung vị khoảng cách trên vùng vật (`p6_robot_local/runtime.py`, `masked_range`). Đơn vị là mét theo tia nhìn, khớp với `assumed_range_m`.
- Luồng chỉ tay chụp một ảnh, không chạy độ sâu. `pipeline.py` đã có tham số `--assumed-range-m`, nên có chỗ để đưa số đo vào.
- `target_odom.py` ghim được vật trong odom, nhưng chỉ chạy trong luồng đi tới vật.

Còn thiếu:

1. Đo sai số khoảng cách so với thước. `assistant/README.md` ghi độ sâu chưa nghiệm thu.
2. Một lần đo độ sâu ngay trên ảnh dùng để nhận dạng. Model hiện chỉ được nạp trong tác vụ đi tới (chờ nạp tối đa 20 s) và camera chỉ cho một tác vụ giữ.
3. Quy tắc khi không có số đo hợp lệ: nói rõ là ước lượng hoặc hỏi lại, không âm thầm quay về 1,5 m.
4. Bù từ mặt trước vật về tâm.
5. Vị trí camera đo được. P02 cho thấy lệch lắp đặt 5° làm tay lệch khoảng 7,6°.

DAV2 có mã trong repo nhưng không thấy nơi nào gọi tới.

## Thay đổi sau khi chụp

Cho biết đúng khoảng cách, chỉ thay đổi một thứ sau khi chụp. Trung vị ở 1,0 / 1,5 / 2,5 m:

| Thay đổi | Tay lệch |
|---|---|
| Thân xoay 5° | 10,8° / 7,7° / 6,3° |
| Thân xoay 10° | 21,3° / 15,4° / 12,6° |
| Góc đầu ghi trễ 2° | 4,3° / 3,1° / 2,5° |
| Vật dịch ngang 10 cm | 12,4° / 6,0° / 3,0° |
| Vật dịch ngang 50 cm | 48,3° / 28,2° / 14,5° |

- Trạng thái khớp cũ quá 0,1 s bị runtime từ chối. Vật hoặc người di chuyển trong 2,7 s chờ cloud thì không ai phát hiện.
- Chưa biết: robot thật lắc bao nhiêu khi đứng, độ trễ từ lúc phơi sáng, độ bám của tay, vật có hay di chuyển không.

## Ba phương án

| | (a) Đo khoảng cách + hình học | (b) Học bắt chước | (c) Tinh chỉnh VLA |
|---|---|---|---|
| Bằng chứng | Biết đúng khoảng cách thì tay lệch 0,1 đến 1,4° trung vị trên cảnh giả với model cloud | Chưa có | Chưa có |
| Lợi ích tối đa | Từ khoảng 13° (1,0 m) và 7° (2,5 m) xuống còn sai số của phép đo | Không rõ. Phần hình học còn lại quá nhỏ để cải thiện; vẫn phải đoán khoảng cách từ ảnh | Như (b). Model cloud đã không từ chối nhầm lần nào |
| Dữ liệu thiếu | Vài chục cặp khoảng cách đo và thước, ảnh vật thật | Episode có vị trí vật, ảnh, khớp, thời điểm chụp | Như (b), cần đa dạng vật và câu lệnh hơn |
| Quyền dùng | Tự đo, ảnh không có trẻ | Bộ 36 episode chỉ thẻ số chưa có license, chỉ tay trái, không có tọa độ vật | Như (b), thêm license của trọng số gốc |
| Compute | Dùng model DAC đang có trên robot, chưa đo khi chạy cùng luồng chỉ tay | Chưa ước lượng được khi chưa có dữ liệu | Chưa ước lượng. Chưa rõ có chạy được trên máy robot |
| Rủi ro | Độ sâu có thể sai có hệ thống | Học theo sai số của người dạy, khó giải thích lỗi | Như (b), thêm độ trễ và bộ nhớ |

## Điều kiện dừng

- (a): dừng và sửa phép đo nếu P95 sai số khoảng cách vượt 10% ở 1,0 m hoặc 18% ở 1,5 m sau khi bù mặt trước. Không chạy thử trên robot khi chưa có duyệt riêng.
- (b) và (c): không bắt đầu khi thiếu một trong bốn thứ: quyền dùng dữ liệu, tọa độ vật, hợp đồng action, đường chạy trên máy robot. Nếu đã bắt đầu thì dừng khi không overfit được tập nhỏ, hoặc không hơn (a) trên tập held-out.

## Điều gì làm đổi đề xuất

- Đo trên robot thấy tay vẫn lệch nhiều dù khoảng cách và vị trí camera đã đúng.
- Phép đo khoảng cách không đạt mức trên với vật thật, kể cả sau khi hiệu chỉnh.
- Mục tiêu đổi sang vật di chuyển, tương tác liên tục hoặc cầm nắm.
- Có bộ dữ liệu đủ quyền dùng, kèm tọa độ vật.

## Việc nên làm tiếp nếu duyệt (a)

1. Đo độ sâu DAC so với thước ở 0,8 đến 3 m, nhiều loại vật, robot đứng yên.
2. Nối số đo vào luồng chỉ tay ở chế độ chỉ ghi, không phát lệnh.
3. Xử lý ca vật không có trong ảnh: model cloud chọn vật gần giống và chốt nhãn không bắt được.
