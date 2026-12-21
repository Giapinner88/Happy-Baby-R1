# P1 • Giảm độ trễ hỏi đáp và giữ một giọng

Đầu vào là baseline A05, voice ID do chủ dự án cấu hình ngoài Git, cùng mẫu tiếng Việt. Đọc [ngưỡng](01_REQUIREMENTS.md) và [giao thức đo](03_BENCHMARK_PROTOCOL.md). Chia độ trễ thành endpoint, chờ model, chờ guard, gom văn bản, TTS, buffer và sink.

| ID | Chờ | Agent | Việc làm | Đầu ra và cách nghiệm thu |
|---|---|---|---|---|
| V01 | A05 | hb-voice | Đối chiếu voice/hb_voice/latency.py, app.py và voice/tools/analyze_latency.py. Đặt timestamp không có nội dung hội thoại tại ingress, commit, delta, release, send TTS và sink. | Một timeline cùng lượt. Test restart cùng turn_id, missing, n=1, n=21, duplicate. So overhead trace bật/tắt. Giữ dòng log cũ. |
| V02 | V01 | hb-voice | Theo dõi tts.py và gesture_response.py. Khóa speaker trước khi tạo provider, tái kiểm tra ở reconnect, callback và trước phát. Thêm fixture lỗi cấu hình và PCM cũ. | VOICE01, RACE01, NET01 không đổi giọng, không phát trùng. Kiểm tra cả overlay trong mock. Báo phần cần export riêng. |
| V03 | V02 | hb-voice | Đo PTT drain và auto endpoint độc lập. Chạy A/B từng tham số với quãng lặng, cuối câu nhỏ, nhả sớm và F2. Chỉ thay cấu hình thử. | CHAT01, CHAT02, MIC01 và câu phủ định giữ đủ chữ, không tăng false endpoint hay vọng. Ghi thời gian từ last_speech, không chỉ từ turn_stopped. |
| V04 | V03 | hb-voice | Thử lịch gom chunk và reuse stream khi provider hỗ trợ. Kiểm tra văn bản được phép nói ngay trước khi enqueue. So với baseline đã streaming. | Nghe hoặc chấm riêng số thập phân, tên, câu hỏi, từ phủ định, tool bị từ chối. Không đọc JSON hoặc báo xong trước ACK. Ghi P50/P95 và mất chữ. |
| V05 | V04 | hb-voice | DROP theo D17. Chỉ khi mở lại mới thử cache danh sách câu tĩnh được phép. Vô hiệu hóa cache nếu sai version, voice, settings, format hoặc nội dung. Đo cold miss tách warm hit. | Fixture hit đúng một lần, đổi ID phải miss, file lỗi không phát. Không cache transcript cá nhân, không lặp phần đã phát sau timeout. |
| V06 | V04 | hb-validation | So cloud gốc, từng biến và tổ hợp tốt nhất trên cùng case. Kiểm tra tắt candidate. Live chỉ nếu có quota và quyền. | Bảng paired delta, lỗi và hiệu ứng chồng lấn. Nếu chỉ mock, ghi PASS logic kèm NOT_RUN latency live. Không quảng bá tốc độ khi chưa có dữ liệu. |

## Thứ tự xử lý bắt buộc

1. Lập ma trận provider cấu hình × API key có/thiếu × voice ID hợp lệ/sai × overlay bật/tắt × reconnect. Đọc giá trị ở config.py và đường khởi tạo thực. `HB_TTS_STRICT=1` là điểm cần kiểm tra khi thiếu khóa. Xác nhận provider chọn tường minh cũng đúng. Không trông cậy duy nhất vào strict.
2. Kiểm tra cấu hình candidate trước khi nhận lượt. Nếu không có giọng hợp lệ, dùng cache hợp lệ theo quyền hoặc hiển thị unavailable/text. Không chọn giọng OpenAI thay thế. Sau PCM đầu, lỗi kết nối không tự đọc lại câu từ đầu. Giữ cơ chế im lặng khi gate yêu cầu.
3. Quy tắc chunk thử nghiệm ở lab có thể so chờ dấu câu với ngưỡng 8/16 từ và deadline 80/150 ms sau text đủ điều kiện. Xem đây là các giả thuyết. Không cắt grapheme, số “3,5”, cụm “không được” hoặc markup lệnh. Nếu guard chưa release thì deadline không cho phép phát.
4. VAD chỉ chỉnh một nguồn mỗi lần sau khi xác minh nguồn nào có hiệu lực. Không bỏ drain cuối PTT để làm đẹp số. Thử barge-in khi PCM đang nằm ở buffer cuối. Đo cả thời gian ngừng phát sau khi người dùng ngắt.
5. Cache theo fingerprint gồm nhà cung cấp, voice, model, language, text đã chuẩn hóa có version, settings, codec, rate, số kênh và version postprocess. Chỉ ghi khi stream hoàn chỉnh, xác minh checksum, ghi atomic và có quyền lưu. Không đưa key hay ID cá nhân vào log. Không trả trước “đã tìm thấy” hay “đã dừng”.
6. Dùng cùng đoạn mẫu được phép để kiểm giọng. Không mặc định mua quyền dùng voice có nghĩa được trích xuất model, clone voice hoặc huấn luyện. Kiểm điều khoản tài khoản và chủ giọng trước thử nghiệm ngoài phạm vi hiện có.

Rollback từng biến theo thứ tự ngược. Nếu đường cũ có fallback sai giọng thì dùng trạng thái im lặng trong profile một giọng đến khi cấu hình hợp lệ. Không tự sửa assistant/ để che lỗi overlay.

## Nghiệm thu theo phạm vi D14, D16, D17

- V03 giữ kết quả đo trên train. Trước khi chọn thay đổi endpoint, ghép từng câu cùng âm thanh, mode, cấu hình đối chứng và mốc hết lời. Tỷ lệ cắt = số lượt chốt trước khi nói xong / tổng lượt thử. Báo timeout, giao với nhóm cắt và số lượt đủ dữ liệu cho P50/P95. Chỉ chọn khi tỷ lệ cắt không tăng, không mất phủ định và đạt ca hợp đồng. Thiếu cặp thì giữ baseline. Medium 7/24, low và high 6/24 là số đã đo, chưa đủ kết luận cải thiện.
- V04 và V06 ghi ba kết quả riêng. Logic kiểm fixture đúng/sai, hủy, giọng, không phát trùng, tắt candidate. Text so theo cặp tới chữ gửi TTS, ghi mốc đầu, mất chữ và lỗi. Audio đo tới PCM, nghe kiểm giọng và đo âm học riêng khi có quyền. Mốc nhả nút khác hết lời. Không dùng chữ hay sink để xác nhận SC-002.
- V04 chỉ đóng phạm vi lab sau khi coordinator xác nhận logic, text và cấu hình clause tắt. V06 cần V04 đạt phạm vi đó, kiểm cache tắt hoặc vắng đường cache, đối chiếu cùng case và rollback. D16 cho phép ghi audio NOT_RUN, số đo null. Không tự nâng hai thẻ PARTIAL. PASS lab chỉ mở C01 cho tài liệu/harness. Đường runtime thay đổi cần test thật tương ứng theo P6 trước khi đưa vào ứng viên runtime.
