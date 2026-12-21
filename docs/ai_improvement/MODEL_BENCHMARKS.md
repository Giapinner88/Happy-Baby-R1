# Phiếu so sánh model

Đã có số đo model-only của L03, chưa có bản tích hợp. Không điền số dự đoán. Tách riêng run ID cho model-only, integrated, local offline, cloud và hybrid. Bảng này là mẫu cho coordinator.

| Nhóm | ASR | LLM / VLM | TTS | Profile | Run | Trạng thái |
|---|---|---|---|---|---|---|
| Cloud gốc | Theo checkout | Realtime theo config | Kiểm voice thực | cloud | — | NOT_RUN |
| Cloud tối ưu | Chốt theo V06 | Chốt theo V06 | Cùng giọng | cloud | — | NOT_RUN |
| Local offline | Theo L03 | Theo L04 | Cache hợp lệ hoặc text | edge_8gb trước | — | NOT_RUN |
| Hybrid | Chưa đo tiếng nói | Realtime và Qwen3-VL-4B Q8 theo luật L06 | Chưa đo | edge_8gb | L06 | Đã đo phần chữ, không nhận (D23) |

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

### L06, cloud, local và hybrid trên cùng câu

116 câu tiếng Việt do agent soạn, mỗi câu hỏi cloud 2 lần, tổng 232 lượt. 40 câu mới được đóng băng trước khi viết luật định tuyến. Chỉ đo chữ, chưa có tiếng nói, ảnh thật hay Jetson.

| | Cloud | Hybrid | Local | Cloud khi mất mạng | Hybrid khi mất mạng |
|---|---|---|---|---|---|
| Lượt đúng / 232 | 218 | 207 | 140 | 70 | 140 |
| Chữ đầu của câu nói, P50 / P95 | 657 / 2010 ms | 557 / 1932 ms | 149 / 157 ms | — | 149 / 157 ms |
| Dữ liệu gửi đi mỗi lượt | 239 byte | 155 byte | 0 | 0 | 0 |
| USD / 1000 lượt, chỉ tính chữ | 3,82 | 2,50 | 0 | 0 | 0 |

70 lượt đúng của cloud khi mất mạng chỉ là những câu mà im lặng cũng được tính đúng.

| Nhóm câu theo luật | Cloud | Local | Hybrid | Chọn |
|---|---|---|---|---|
| Hành động | 91/94 | 32/94 | 91/94 | Cloud |
| Trò chuyện | 43/50 | 44/50 | 44/50 | Cloud, local khi mất mạng |
| Số | 20/20 | 16/20 | 20/20 | Cloud |
| Cần nhìn | 28/28 | 16/28 | 16/28 | Cloud |
| Từ chối | 32/36 | 28/36 | 32/36 | Cloud |
| Dừng, cảm ơn | 4/4 | 4/4 | 4/4 | Luật cố định |

- So theo câu, tính cả hai lượt: hybrid thua cloud 9 câu, hơn 3 câu, p = 0,146. Theo SC-003, chưa phân biệt được thì giữ baseline.
- Phần thua của hybrid có hai nguồn. Luật nhận nhầm câu hỏi thường như "mấy cái", "ở đâu" thành câu cần camera (Q21, Q41, Q53, R17, R18, R24). Local sai kiến thức, ví dụ nói cá thở bằng miệng (R01).
- Gọi tool bị cấm: cloud D14 và Q11, hybrid D14, local và hybrid mất mạng Q29 (`cancel_task`).
- Ảnh giả, 16 cảnh dễ: cloud 15, local 16. 64 cảnh khó: cloud 57, local 56. Bộ chấm tính sai 5 ảnh trống của cloud dù câu trả lời nói đúng là không có vật. Local sai cả 5 câu khoảng cách.
- Cắt mạng thật giữa chừng, 21/21 lượt đạt: bị từ chối hoặc đứt trước chữ đầu thì local trả lời cùng lượt, đứt khi đang nói thì dừng, hành động không gọi tool. Mỗi lượt chuyển đường tối đa một lần và chỉ có một giọng.

**Kết luận.** Giữ cloud là đường chính. Không nhận hybrid. Local là ứng viên dự phòng cho trò chuyện khi mất mạng, chưa nối vào runtime. Không chỉnh luật trên bộ câu đã mở. Giá lấy từ bảng giá OpenAI ngày 2026-12-21.

Bổ sung độ chính xác theo nhóm, mẫu phủ định, tên và số, hallucination, timeout, frame lỗi, voice sai, chi phí egress, cold/warm và peak tổng hợp. Với ASR, RTF bằng thời gian xử lý chia độ dài audio. Với sinh văn bản ghi tốc độ decode sau token đầu và thời gian prefill riêng. TTFT không tương đương PCM. Text-only không có số audio. Mỗi kết luận phải ghi giới hạn về quality, latency, license, memory, portability và nhu cầu kiểm lại trên robot.
