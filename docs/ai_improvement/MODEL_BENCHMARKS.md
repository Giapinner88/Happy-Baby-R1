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

Bổ sung độ chính xác theo nhóm, mẫu phủ định, tên và số, hallucination, timeout, frame lỗi, voice sai, chi phí egress, cold/warm và peak tổng hợp. Với ASR, RTF bằng thời gian xử lý chia độ dài audio. Với sinh văn bản ghi tốc độ decode sau token đầu và thời gian prefill riêng. TTFT không tương đương PCM. Text-only không có số audio. Mỗi kết luận phải ghi giới hạn về quality, latency, license, memory, portability và nhu cầu kiểm lại trên robot.
