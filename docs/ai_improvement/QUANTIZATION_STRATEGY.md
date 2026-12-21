# Ma trận lượng tử hóa

Câu hỏi cần trả lời: model lớn ở độ chính xác thấp có tốt hơn model nhỏ ở độ chính xác cao trong cùng ngân sách hay không? Chạy matched trials cùng prompt template, tokenizer, context, seed, ảnh, điểm kết thúc và backend nếu có thể. Khi phải đổi kernel/backend, gắn nhãn confound.

| Tỷ tham số | FP16/BF16 GB | INT8 GB | INT4 GB |
|---:|---:|---:|---:|
| 2 | 4 | 2 | 1 |
| 4 | 8 | 4 | 2 |
| 8 | 16 | 8 | 4 |
| 14 | 28 | 14 | 7 |
| 32 | 64 | 32 | 16 |

Trọng số thô tính theo N×bits/8 byte hệ thập phân. Chưa bao gồm vision tower, workspace, K/V, scale, zero point, padding, runtime và copy tạm. 14B FP16 không vừa một card 24 GiB. 32B FP16 không vừa cả hai chỉ bằng chia trọng số. Không mặc định có phiên bản VLM từng kích thước. Không tải model chỉ để lấp bảng.

## Tiến trình tối thiểu

1. Thiết lập reference cho 2B/4B và một 8B khi phù hợp. 14B làm ứng viên chất lượng INT4 nếu có đường inference ARM. 32B chủ yếu dùng so chất lượng nếu ngân sách cho phép. Với reference sharded, đánh dấu chỉ so chất lượng. Ghi model revision, giấy phép và hash tokenizer.
2. Tách bộ calibration tiếng Việt gồm số, tên đồ vật, đối thoại, tool JSON, ảnh nhiều vật nếu công cụ hỗ trợ. Không lấy tập held-out. Khởi đầu bằng bản quant tin cậy có metadata khớp, hoặc quant cục bộ từ cùng checkpoint. Không tái lượng tử từ bản đã mất thông tin.
3. Lượt rẻ: thử một bản 4-bit và một bản độ chính xác cao hơn. GGUF Q4_K_M/Q5_K_M/Q6_K cho llama.cpp khi kiến trúc hỗ trợ, AWQ/GPTQ/INT8 theo runtime. Xác minh định dạng projector đi cùng VLM. Không giả định mọi backend đọc mọi format. Thử mixed precision giữ encoder/projector hoặc output head nếu lỗi ảnh tăng.
4. Chỉ sau khi chọn chính xác trọng số mới đo KV quant. Với attention thường, K+V xấp xỉ `2 × layers × batch × tokens × kv_heads × head_dim × bytes`. Kiểm sliding window, GQA, image tokens, speculative buffers và kiến trúc lai bằng số đo. Sweep 512, 2.048, 4.096 token khi hỗ trợ, ảnh 1 và nhiều lượt. Tách prefill và decode.
5. So lệch intent, schema JSON, gọi thừa tool, nhận dạng màu/trái phải, hallucination và đa lượt. Nếu chất lượng giảm, cô lập quant trọng số/KV, ảnh resize, prompt template hoặc backend. Giữ cùng seed. Nếu không đạt thì loại hoặc nâng precision và đo lại.
6. Đóng gói manifest theo [quy ước](ARTIFACT_MANAGEMENT.md), lệnh tái tạo đầy đủ, giới hạn context và fallback. Không nạp custom code không kiểm duyệt, không cập nhật hệ thống để ép framework chạy.

## Dừng sớm

Nếu chỉ trọng số đã vượt profile, đánh dấu bất khả thi theo cấu hình. Nếu không có kernel ARM tương thích, kết quả chỉ là desktop. Nếu âm thanh hoặc tác vụ tạo lỗi an toàn, tách riêng ca lỗi, không tiếp tục xếp hạng bản đó theo tốc độ.
