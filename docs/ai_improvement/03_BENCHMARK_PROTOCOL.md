# Giao thức đo • khóa trước lần chạy đầu

## Bộ dữ liệu

Tạo manifest cố định có ID, hash, vùng giọng, độ ồn, độ dài, mode, intent đúng, tool được phép, đáp án chấp nhận và đánh dấu cuối lời thủ công. Dùng audio tổng hợp được phép hoặc người lớn đồng ý. Chia train/dev/test theo người nói và cảnh. Không dùng tập test để chỉnh prompt hoặc lượng tử. Tạo nhóm khó có từ phủ định, nói ngắt, 2 vật giống nhau, sai tên riêng, mất mạng và nhiều lượt tiếp nối.

| Phép thử | Mốc đầu | Mốc cuối | Ý nghĩa |
|---|---|---|---|
| Chat/ảnh E2E | last_speech | audible_first_meaningful | Trải nghiệm thực, cần ghi âm đối chứng |
| Chat phần mềm | last_speech | first_pcm_sink | Proxy trên train, chưa tính thiết bị |
| PTT | button_release | first_pcm_sink | Báo riêng độ trễ tay nhả so với last_speech |
| Auto | last_speech | endpoint_commit | Phát hiện cuối lời |
| AI | request_sent | first_usable_text | Không tính transcript hoặc lời bị guard chặn |
| TTS | first_text_sent | first_pcm_received | Tách thời gian gom câu |
| Camera | lease_request | image_attached | Tách wait, probe, encode, gửi và prefetch |
| Skill | transcript_final | intent_validated | Tách admission, execution, terminal và cancellation |

Dùng đồng hồ monotonic_ns cùng host. Khi khác clock, đo round trip tại một đầu hoặc đồng bộ có ghi sai số. Replay tăng tốc dùng cho logic, không báo số đo real-time. Với audio chạy đúng tốc độ, mốc cuối lời lấy sample index / sample rate trên đồng hồ phát. Đo âm học bằng kênh tham chiếu phát và kênh mic cùng clock, bỏ cue, đánh dấu khi bắt đầu tiếng nói có nghĩa. Nếu thiếu thiết bị ghi, để null.

## Thiết kế thí nghiệm

1. Đóng băng revision, model/version, hash prompt, voice settings, endpoint, rate, độ phân giải, profile và danh sách câu. Dùng cùng cấu hình máy, batch 1, cùng điều kiện mạng. Không ghi nội dung riêng tư.
2. Smoke 3 ca để phát hiện lỗi. Tách cold start thành nhóm riêng. Warm-up 3 lượt đề xuất, loại khỏi thống kê nhưng giữ trace. Chạy ít nhất 30 cặp/nhóm nếu đủ quota. Xen kẽ AB và BA theo seed, reset session đúng kịch bản. Chạy lại ca lỗi dưới ID mới có liên kết.
3. Khi chưa có ngân sách API, chạy mock CI ngay, để live ở NOT_RUN. Báo counts scheduled, attempted, success, missing audio, timeout, interrupted, wrong voice, false tools. Không bỏ lượt lỗi khỏi mẫu số. Phân vị chỉ trên lượt thành công, kèm tỷ lệ thành công trên toàn bộ.
4. P50 dùng median. P95/P99 dùng rank ceil(p×n), index từ 1. Với 21 số từ 1 đến 21 thì P95 = 20. Với 30 mẫu, P99 gần như max, chỉ tham khảo. Báo paired delta theo case, bootstrap theo cặp khi đủ mẫu. Đơn vị ms, ghi cả throughput và RAM đỉnh. Không cộng phân vị từng stage thành tổng.
5. Thêm bảng chất lượng tách ASR WER/CER, intent exact, tool arguments, người đánh giá chấm mù câu trả lời 1–5, mất chữ và sai thanh điệu. Đánh giá số, tên, phủ định riêng. Nghe A/B cùng mức âm lượng, thứ tự ngẫu nhiên. Ghi inconclusive nếu chưa đủ người chấm.
6. Tìm đường chậm bằng waterfall từng lượt. Nếu first_text tốt nhưng first_pcm muộn, phân tách chờ câu với provider. Nếu image_attached muộn, kiểm tra lease/probe. Nếu P95 xấu, đối chiếu reconnect, queue và contention. Sửa một biến và thử lại.

## Log cũ và mới

Chạy trên file đã lọc hợp lệ ở train, từ gốc repo. Công cụ hiện hữu có thể trả 2 khi thiếu nhóm gesture dù chat có số liệu.

```bash
python3 voice/tools/analyze_latency.py "$HB_RUN/voice.log" --minimum 20
```

Giữ tương thích VOICE_LATENCY. Đề xuất thêm JSONL dạng dưới, toàn bộ số chỉ minh họa.

```json
{"schema":1,"run":"demo","session":"s1","turn":4,"attempt":1,"kind":"chat","event":"first_pcm_sink","mono_ns":3200000000,"status":"ok","mode":"fixture"}
```

Khóa ghép gồm run, session, turn, attempt. Không ghép turn=1 của hai lần restart. Khi nhận late packet giữ ID gốc, timestamp thiếu ghi missing. Event đến chéo thứ tự là khả năng thực tế, đặc biệt tool trước transcript. Lưu kết quả theo [quy ước artifact](ARTIFACT_MANAGEMENT.md).
