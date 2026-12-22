# R1 · RAG và độ trễ prompt, 22/12/2026

**Quyết định lab** giữ hướng dẫn cố định theo phiên và chỉ tra kiến thức có liên quan. Ưu tiên tính đúng của thông tin. Không hứa giảm thời gian bắt đầu nói trên thiết bị khi đã có cache.

## Thử nghiệm

Mốc mã 76a95a6 từ 043427a, thư mục run.RG7HDALs. 16 câu mẫu tiếng Việt × 3 cấu hình × 2 chế độ tái sử dụng prefix × 3 vòng bằng 288 phản hồi. Mỗi ô có 48 lượt từ 16 câu riêng. Qwen3-VL-4B Instruct Q8_0 chỉ chữ trên RTX 4500 Ada, llama.cpp, context 4096, một slot, temperature 0, giới hạn 80 token sinh. Hệ thống đã nạp model. Mỗi cấu hình được làm nóng trước, xoay thứ tự qua các vòng. Kiểm cache_n thực tế cho từng lượt. Không đưa thời gian nạp model vào bảng.

| Cấu hình | Token system | Dùng lại prefix | Tra cứu P50, ms | Chữ đầu P50 / P95, ms | Hết văn bản P50 / P95, ms |
|---|---:|---|---:|---:|---:|
| Prompt cũ và hướng dẫn công cụ | 1.568 | Không | — | 182,8 / 185,1 | 701,6 / 1.166,0 |
| Prompt gọn, cùng hướng dẫn và RAG | 1.195 | Không | 0,038 | 140,7 / 143,7 | 380,3 / 584,0 |
| Chỉ hội thoại và RAG | 235 | Không | 0,024 | 36,0 / 38,3 | 219,3 / 634,3 |
| Prompt cũ và hướng dẫn công cụ | 1.568 | Có | — | 18,4 / 20,6 | 562,7 / 1.006,9 |
| Prompt gọn, cùng hướng dẫn và RAG | 1.195 | Có | 0,032 | 19,5 / 21,8 | 232,9 / 463,5 |
| Chỉ hội thoại và RAG | 235 | Có | 0,022 | 18,6 / 21,1 | 202,2 / 449,2 |

- Prompt gọn giảm 373 token system (23,8%). Chưa tái sử dụng prefix thì chữ đầu sớm hơn khoảng 42 ms. Đã tái sử dụng prefix thì chậm hơn khoảng 1,1 ms. Nhóm hỏi sự kiện có cache là 18,1 → 21,5 ms. Vì vậy không đề xuất gọi tra cứu trên mọi lượt.
- Khi có cache, trung vị lượng văn bản sinh giảm từ 44,5 xuống 17,5 token. Kết thúc sớm hơn có phần do câu ngắn hơn. Sáu lượt đối chứng giới thiệu chương trình chạm giới hạn 80 token. Giữ trong bảng, không tính là trả lời trọn vẹn. Chưa tách riêng tác động của RAG và việc đổi câu chữ system.
- Cấu hình chỉ hội thoại không có hướng dẫn thực thi công cụ, không thể thay trực tiếp cấu hình có camera và chuyển động. Cấu hình có cử chỉ đo được 2.614 token system, chưa đo tốc độ. Token tính bằng tokenizer Qwen. Không bao gồm schema công cụ hay lịch sử dài.

## Độ tin cậy

Đối chứng Qwen với prompt cũ tự nêu giờ kết thúc 18h và nói có ưu đãi khi nguồn không xác nhận. Bản RAG thừa nhận thiếu dữ kiện nhưng có lúc gợi ý dùng ứng dụng chưa rõ có tồn tại. Bản bổ sung sau benchmark chặn trả lời tự do cho FAQ thiếu căn cứ. Trong CSV, raw là câu thực tế của model, with_faq_guard là kết quả phát lại qua lớp kiểm tra mới, không phải một lượt model mới. Đo riêng đường FAQ cục bộ với 700 lần khớp trong 1.600 lần thử lặp cho P50 khoảng 0,022 ms để lấy văn bản có sẵn. Đây không phải thời gian tới loa.

Dữ liệu sự kiện là ví dụ lấy từ prompt cũ với profile demo được bật trong benchmark. Không có xác minh rằng sự kiện hiện còn diễn ra. Kho thật mặc định tắt nội dung sự kiện. Dữ liệu cá nhân, động cơ, camera và hành động không lấy từ RAG.

## Giới hạn

Mốc bắt đầu là văn bản đã có, kết thúc là token hoặc văn bản, chưa có nhận giọng nói, TTS, loa, OpenAI Realtime hay Jetson. Cùng một câu lặp lại không phải mẫu độc lập. Bộ câu đã dùng phát triển, không đủ chứng minh chất lượng trên tập kín. Không triển khai lên robot. Xem [hướng dẫn](README.md) để tái hiện.
