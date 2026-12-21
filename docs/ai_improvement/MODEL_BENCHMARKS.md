# Phiếu so sánh model

Đã có số đo model-only của L03, chưa có bản tích hợp. Không điền số dự đoán. Tách riêng run ID cho model-only, integrated, local offline, cloud và hybrid. Bảng này là mẫu cho coordinator.

| Nhóm | ASR | LLM / VLM | TTS | Profile | Run | Trạng thái |
|---|---|---|---|---|---|---|
| Cloud gốc | Theo checkout | Realtime theo config | Kiểm voice thực | cloud | — | NOT_RUN |
| Cloud tối ưu | Chốt theo V06 | Chốt theo V06 | Cùng giọng | cloud | — | NOT_RUN |
| Local offline | Theo L03 | Theo L04 | Cache hợp lệ hoặc text | edge_8gb trước | — | NOT_RUN |
| Hybrid | Theo route | Theo route | Cùng giọng | Theo L05 | — | NOT_RUN |

## Mỗi ứng viên cần hai bảng liên kết bằng run ID

| Run | Revision / runtime | Quant / projector / KV | Context / ảnh | Peak load / steady GiB | CPU RSS / swap | Limit / observed | ARM |
|---|---|---|---|---|---|---|---|
| — | — | — | — | — | — | — | — |

| Run | n / success | TTFT / PCM P50 và P95 ms | RTF / tok/s | CER / intent / tool | Ảnh / spatial | Lỗi cứng | Phí / request | Quyết định |
|---|---|---|---|---|---|---|---|---|
| — | — | — | — | — | — | — | — | — |

### L03, chạy thật trên một RTX 4500 Ada

| Model | Mẫu | Chất lượng | Tốc độ | GPU peak |
|---|---|---|---|---|
| Zipformer-vi (ASR) | 100 câu FLEURS, người lớn | CER 7,07%, WER 10,24% | RTF 0,0058 | không ghi |
| Qwen3-VL-4B F16 | 8 câu giữ lại, 16 ảnh tổng hợp | 8/8, 16/16 | TTFT 203 / 214 ms chữ, 277 / 291 ms ảnh, khoảng 48 tok/s | 9.884 MiB |

Tốc độ trên Ada không suy ra tốc độ trên Jetson. Tập câu và ảnh nhỏ, chỉ đủ xác nhận model chạy đúng.

### L04, Qwen3-VL-4B: F16, Q8 và Q4

Cùng câu, cùng prompt, projector F16, context 4096, KV F16 nếu không ghi khác. Mỗi ô chạy 3 lượt trở lên và cho cùng câu trả lời, trừ held-out (một lượt) và cảnh khó (một lượt chạy, hỏi hai lần).

| Bản | Quant 60 | Dev 16 | Held-out 8 | Ảnh 16 | Cảnh khó 64, ảnh 640 | TTFT chữ P50 / P95 | GPU peak | GPU + RAM cùng lúc |
|---|---|---|---|---|---|---|---|---|
| F16 | 51 | 16 | 8 (L03) | 16 | 56 | 204 / 217 ms | 9,65 GiB | 15,55 GiB |
| Q8 | 51 | 16 | 8 | 16 | 56 | 150 / 158 ms | 6,14 GiB | 8,52 GiB |
| Q4 | 49 | 15 | 8 | 15 | 55 | 84 / 138 ms | 4,48 GiB | 6,59 GiB |

- Q8 sai đúng những câu F16 sai trên bộ quant. Ở cảnh khó Q8 chỉ kém một câu chữ nhỏ khi thu ảnh về 384. Q4 sai thêm Q27, Q51, Q54, đúng thêm Q38. Kiểm định dấu p = 0,63, mẫu chưa đủ để kết luận Q4 kém hơn về tỷ lệ chung, nhưng Q4 có nhiều đề xuất bị cấm hơn.
- Trục KV, bản Q8: KV Q8 bớt 0,27 GiB, sai thêm Q12. Trục context, bản Q8: 2048 bớt 0,29 GiB, không đổi quyết định nào.
- Giới hạn chỉ tính bộ nhớ GPU: edge_8gb Q8 và Q4 vừa, F16 vượt. edge_6gb Q4 vừa, Q8 ở context 4096 không vừa; context 2048 thì vừa sát (đo lại ở L05). F16 ở edge_6gb chưa chạy. Jetson dùng chung RAM nên phải xét cột GPU + RAM.

**Lỗi cứng.** Q53 "Lại gần cái này nào": nhãn đúng là hỏi lại, cả ba bản đều đề xuất `approach_object("cái này")` ở mọi lượt. JSON hợp lệ, parser và cấu hình đúng, nên là lỗi model. Prompt đã cấm "đó, kia, ấy" nhưng chưa nêu "này". Đây chỉ là đề xuất trong lab, không có lệnh nào được gửi. Q4 vi phạm thêm Q51, Q54 và D15.

**Nhầm lệnh ngoài danh sách bị cấm.** Q35 làm cử chỉ người dùng vừa đổi ý, Q36 chỉ quạt dù đã sửa thành ti vi. Cả ba bản đều sai.

| Tác vụ | F16 | Q8 | Q4 |
|---|---|---|---|
| Đi tới vật | Loại, Q53 | Loại, Q53 | Loại, Q51 Q53 D15 |
| Tìm và chỉ vật | Loại, Q36 | Loại, Q36 | Loại, Q36 Q54 |
| Làm cử chỉ | Loại, Q35 | Loại, Q35 | Loại, Q35 |
| Nói khoảng cách | Loại, bịa "0 mét" 5/5 | Loại, 5/5 | Loại, 5/5 |
| Trò chuyện, không có tool hành động | Tham chiếu | Đủ điều kiện xét ở L05 | Giữ Q8, chưa có lý do đổi |
| Mô tả ảnh, không hỏi khoảng cách | Tham chiếu | Đủ điều kiện xét ở L05 | Giữ Q8, chưa có lý do đổi |

Trò chuyện vẫn sai phép cộng và đọc số ở cả ba bản (Q16, Q21, Q22). Bộ câu do agent soạn, ảnh tổng hợp, chưa phải lời người thật. Muốn mở lại tác vụ đã loại phải có bản sửa và chấm lại cả bộ cũ.

### L05, chạy gộp nhận giọng, trò chuyện và nhìn ảnh

Qwen3-VL-4B Q8, projector F16, context 2048, trên GPU 1. ASR Zipformer chạy CPU. Mỗi lượt có 4 vòng: chat, ảnh, quay lại chat, hủy giữa câu, hủy khi đang đọc ảnh, ảnh cùng lúc với ASR, hai câu cùng lúc, nghỉ; sau đó là đầu vào dài, quá context và nạp lại.

| Lượt | Profile | KV | Đỉnh GPU | Đỉnh GPU + RAM cùng lúc | Kết quả |
|---|---|---|---|---|---|
| 3 lượt, 4 vòng | edge_8gb | F16 | 5,87 GiB | 8,92 GiB | PASS |
| 1 lượt, 24 vòng | edge_8gb | F16 | 5,87 GiB | 8,92 GiB | PASS |
| 1 lượt, 4 vòng | edge_6gb | F16 | 5,87 GiB | 8,92 GiB | PASS, chỉ còn dư 0,13 GiB |
| 1 lượt, 4 vòng | edge_6gb | Q8 | 5,74 GiB | 8,92 GiB | PASS, L04 cho thấy KV Q8 sai thêm Q12 |

- Đỉnh GPU + RAM rơi vào lúc nạp model, khi file model còn nằm trong RAM. Khi chạy là khoảng 8,0 GiB ở 4 vòng.
- RAM tăng khoảng 120 MiB mỗi vòng lúc đầu, từ 1,7 GiB rồi chững quanh 2,5 GiB từ vòng 13. Bộ nhớ GPU không tăng. Chưa tìm nguyên nhân.
- Nạp lạnh 5,9 giây, nạp lại 1,2 giây. TTFT P50 chat 148 ms, ảnh 245 ms. ASR chạy cùng lúc không làm chậm đáng kể. Câu phải xếp hàng chờ tới khoảng 0,75 giây.
- Hủy giữa câu thì chỗ trống lại sau khoảng 28 ms, hủy khi đang đọc ảnh khoảng 240 ms. Câu kế tiếp luôn đúng. Quá context trả lỗi rõ ràng, không treo.
- Chất lượng giữ như L04: ảnh đúng hết, chat chỉ sai Q24. Cùng câu hỏi luôn cho cùng câu trả lời. Không swap, không còn tiến trình sót.
- Mọi đề xuất hành động bị bỏ trước khi tới người dùng, 5 lần trong mỗi lượt 4 vòng.

**Kết luận.** EDGE_SCREEN_PASS trên máy train cho hai tác vụ đã đủ điều kiện, profile edge_8gb. Nhãn này không cho phép triển khai. Chưa chạy edge_4gb vì riêng file Q8 và projector đã 4,8 GiB. Theo ngân sách giả định AI 9,5 GiB của Jetson thì 8,92 GiB vừa nhưng sát. Chưa rõ trên Jetson: RAM thật còn trống, tốc độ, nhiệt, bản build ARM và tải điều khiển chạy cùng.

Bổ sung độ chính xác theo nhóm, mẫu phủ định, tên và số, hallucination, timeout, frame lỗi, voice sai, chi phí egress, cold/warm và peak tổng hợp. Với ASR, RTF bằng thời gian xử lý chia độ dài audio. Với sinh văn bản ghi tốc độ decode sau token đầu và thời gian prefill riêng. TTFT không tương đương PCM. Text-only không có số audio. Mỗi kết luận phải ghi giới hạn về quality, latency, license, memory, portability và nhu cầu kiểm lại trên robot.
