# Căn cứ lựa chọn kiến trúc

## Quyết định hiện tại

[Thử nghiệm SENSE002](specialists.md) cho thấy cần tách chất lượng dữ kiện khỏi chất lượng diễn đạt. Cùng yêu cầu nói ngắn, số phép tính đúng tăng từ 6/12 lên 12/12, nhưng trong lượt dùng chỉ dẫn khác cả hai đã đúng 12/12. Chọn công cụ để kiểm số. Chưa coi đây là bằng chứng tăng tốc. Với ngón tay, ưu tiên kiểm MediaPipe trên mẫu mới. Đếm người cần kiểm cảnh vắng vì hỏi lại nhiều. Chưa có đối chứng OpenAI mới, nghe mù hoặc số đo Jetson.

Xét ba cách ghép. Gọi công cụ sau khi model yêu cầu phù hợp với câu khó hiểu, có thêm chi phí chờ. Chuẩn bị dữ kiện trước khi sinh câu cho tác vụ rõ có thể giảm thời gian chờ. Xử lý song song chỉ áp dụng cho việc độc lập đã đủ quyền. Chọn cách theo tác vụ, không chạy tất cả detector trên mọi lượt. Dùng [ma trận nghiệm thu](contracts/verification.md) và đo tải chung trước khi quyết định.

## Bằng chứng lịch sử của 001

Mốc đọc mã 10489ce trên train ngày 22/12/2026. Nguồn gồm docs/ai_improvement/{TEST_RESULTS,MODEL_BENCHMARKS,DECISIONS}.md và các đường dưới ~/workspace/hb-assets/benchmarks. Các số sau là kết quả lịch sử, cần ghim lại môi trường khi tái hiện.

## 1. Chọn theo tác vụ

L06/report.json ghi OpenAI đúng 218/232, local 140/232, phối hợp cũ 207/232. Phát lại chính sách hẹp đạt 222/232 nhưng vẫn có hai đề xuất cấm D14 và Q11. Giữ hai ca này làm hồi quy bắt buộc. Không chọn theo tổng điểm hoặc cho Qwen quyết định quyền hành động.

**Vì sao từng thấy 78%**. 12 lượt xã giao có trung vị 670 → 150 ms, giảm 77,6%. Trên 134 lượt dự kiến phản hồi, trung vị 657 → 645 ms, giảm khoảng 1,8%, P95 vẫn 2.010 ms. Mẫu này gồm 10 lượt chỉ có công cụ. Với 124 lượt có chữ, P50/P95 là 645/1.507 ms. Trong 11 lượt trên 1,2 giây có 6 yêu cầu ngoài khả năng, 3 câu mơ hồ, 1 chào bằng lời và 1 đứng yên. Ưu tiên xử lý giới hạn và hỏi lại. Đây là số đo từng phần, chưa phải thời gian tới loa. Không lấy dự báo 956 ms làm kết quả.

Chọn Q8_0 làm ứng viên duy nhất để kiểm soát tài nguyên. L05 trên RTX 4500 Ada ghi khoảng 5,87 GiB cho model, đỉnh tổng 8,92 GiB và nạp nguội 5,9 giây. Thử bật sẵn so với tắt khi thiếu bộ nhớ. Nếu local không đạt, giữ đường gốc có kiểm soát. [RouteLLM](https://arxiv.org/abs/2406.18665) gợi ý phân tuyến theo độ khó, cần kiểm riêng với tiếng Việt và tác vụ vật lý.

## 2. Tránh chờ tuần tự

voice/hb_voice/app.py khoảng dòng 95–102 bật create_response và tắt interrupt_response trong auto. Callback transcript ở 203–207 có thể đến sau khi đã bắt đầu đáp. Pipeline khoảng dòng 707 đi qua mic, guard, gom lượt, LLM, TTS ngoài khi bật, loa và gom câu trả lời. Giữ A làm đối chứng, thử B chạy ngầm để đo tranh tài nguyên rồi C tự điều phối. Loại phương án cho cả hai model cùng nói rồi hủy bên chậm. Xem [Realtime conversations](https://developers.openai.com/api/docs/guides/realtime-conversations) và [voice prompting](https://developers.openai.com/api/docs/guides/voice-prompting). Đối chiếu sự kiện thực tế của SDK cài trên train trước khi bật.

T1 sau chỉnh vẫn có 2/24 lượt không commit mỗi vòng, chốt sớm lần lượt 6 và 2. V04 có 45/240 ca đẩy chữ tới TTS sớm hơn, PCM chưa đo. S2B dùng SDK giả 347 → 84 ms. S3a tiết kiệm điển hình khoảng 0,22 ms. S4c có 60 cặp đồng kết quả và P95 4,32 → 3,92 giây. Ghi tách các tầng, không cộng các mức tiết kiệm. Kiểm lại 21 ca lỗi đã có, bổ sung mất mạng ngay sau commit và lúc đang phát.

## 3. Thị giác và vận động

T7 Q8 plain đạt 27/30 thường, 11/15 ánh sáng khó, 13/15 góc bên, 0/30 chọn sai khi vắng. Schema có 2/30 sai khi vắng. OP3 cả năm biến thể chưa đạt. Giữ plain làm đối chứng, kiểm thêm cốc, hộp, vật tương tự và vật chưa thấy. Đối chiếu FIX/OPEN/O08/cup_dev/table.md và FIX/OPEN/vlm-compare-20261222/task-pilot. Không coi điểm nhận dạng là bằng chứng đo được độ sâu.

FIX/T6/T6_REPORT.md mô phỏng chỉ tay giảm sai trung bình 11,78° → 4,58°, lớn nhất 6,99°, tăng khoảng 2,4 giây. Đo lại trên cùng tầm và bên tay. FIX/W3/full118/summary.txt ghi 111 đạt, 2 dừng an toàn, 5 trượt. Nhóm 58 có 54 tới vị trí, 53 đạt đủ, 57 đạt góc. Một báo tới sai ở đường cũ. 29/29 ca dừng đạt. Từ 3 m đo đúng có 6/10 một chặng, trung vị 13,4 giây. Tập trung bốn ca trượt ở 2–2,5 m khi độ sâu cao hơn 10%.

**CV1 chưa đạt**. FIX/W3/cv1/manifest.jsonl có 30 cặp. Đối chứng 7/10 một chặng, 20/24 không tiêm lỗi, trung vị 12,43 giây. Nhánh cv dừng cả 30 vì rolling_fault: stale metric, 0/10 và 0/24. Mốc 3,29 giây là thời gian dừng sớm. Năm ca thiếu fault_metric. Kiểm dấu thời gian và tình trạng tiêm lỗi theo [hợp đồng kỹ năng](contracts/skills.md). Không kết luận nguyên nhân trước khi có trace. Phải lấy SHA và cấu hình của FW3 từ chủ nhánh, tránh quy kết thử nghiệm này cho mã gốc.

## 4. Điều kiện thay đổi quyết định

Nếu chờ transcript làm C chậm, giữ auto cho nhóm phiên đó. Nếu cache âm thanh sai giọng hoặc ngữ cảnh, tắt cache. Nếu hồ sơ người nói không chắc chắn, chỉ giữ trong phiên. CV1 đã được thay thế trong D37. Dùng [kết quả mới](snapshot.md) và giữ riêng mốc lịch sử. Nếu thiếu bằng chứng thiết bị, chỉ công bố kết quả lab.
