# R1 · Thử công cụ chuyên biệt làm đầu vào cho Qwen

Ngày 22/12/2026 · [Xem từng câu](cases.csv) · [Kế hoạch](plan.md) · [Việc tiếp theo](tasks.md)

**Khuyến nghị** thử tiếp bộ tính và MediaPipe trong lab. Dùng OpenCV xử lý khung hình. YOLO26n có tiềm năng đếm người nhưng chưa đủ bằng chứng bật mặc định. Qwen nhận dữ kiện và câu hỏi rồi tạo lời đáp. Chưa thay đổi lựa chọn OpenAI cho hội thoại khó. Chưa chạy đối chứng OpenAI hoặc loa thật ở đợt này.

## Kết quả chính · Cùng hướng dẫn trả lời

Mốc 4d4824d, run.mzvBAlHM. Mỗi bên nhận cùng câu hỏi, cùng chỉ dẫn theo tác vụ. Direct đưa ảnh hoặc đề toán trực tiếp vào Qwen. Guard dùng YOLO26n và đối chiếu số người với hộp phát hiện của YOLO26n Pose khi có kết quả rõ, MediaPipe 0.10.18 cho bàn tay hoặc bộ tính phân số cho toán. Qwen nhận dữ kiện thay cho ảnh hoặc nhận kết quả kèm đề. Thứ tự hai bên đảo theo ca và vòng.

| Tác vụ | Đúng trực tiếp → có công cụ | Chữ đầu P50 (ms) | Xong câu P50 (ms) | Xong câu P95 (ms) |
|---|---:|---:|---:|---:|
| Đếm người, 5 ảnh có người và 1 ảnh thú | 6/6 → 6/6 | 201 → 101 | 293 → 190 | 367 → 209 |
| Ảnh chỉ có bàn tay, không đếm người | 2/7 → 2/7 | 80 → 92 | 168 → 202 | 186 → 247 |
| Số ngón duỗi hoặc không thấy tay | 5/8 → 8/8 | 79 → 44 | 243 → 206 | 382 → 229 |
| Phép tính ngắn | 6/12 → 12/12 | 24 → 25 | 151 → 150 | 167 → 167 |
| Suy luận thêm từ dữ kiện ảnh | 3/4 → 4/4 | 168 → 69 | 402 → 298 | 529 → 404 |

Các mốc làm tròn từ dữ liệu gốc. Phân phối thời gian tính trên mọi lượt của nhóm gồm cả sai và hỏi lại. Chấm đúng khi số cuối đúng trong cả bốn lần hoặc từ chối đúng ca không thấy tay. Kiểm thêm thủ công câu giả định và ca sai. Ở bảy ảnh chỉ tay rời, direct khẳng định sai năm lần theo ca, guard chuyển cả năm sang hỏi lại. Cả hai vẫn chỉ trả lời đúng số 0 ở hai ca. Không cộng hỏi lại vào số đúng. Câu “Mình thấy 0 người” vẫn cứng, cần thử “Mình chưa thấy ai trong khung hình cả”.

Chi phí riêng P50 trên CPU của phép tính 0,016 ms, nhận dạng ngón 13,59 ms, hai bộ đếm người ở nhóm thường 71,48 ms. Chi phí được đo trên lượt riêng sau làm nóng, không trừ cơ học khỏi tổng. Không có bằng chứng tăng tốc toán đáng kể. Với 7 chia 2, direct trả 3 trong đợt này, guard trả 3,5. Với ảnh hai bàn tay mở, direct trả 5 ngón thay vì 10. Cần tách nắm tay (0) và thiếu bàn tay (không xác định).

## Vì sao phải kiểm cách nói

| Đợt | SHA, thư mục | Quan sát |
|---|---|---|
| 1 | 50e8203 · run.yzx4dTvS | Cùng hướng dẫn cơ bản, cả hai bên đúng 12/12 phép tính và 8/8 ca ngón. Qwen kèm dữ kiện chỉ đọc con số ở 7/8 ca ngón. Câu trừ có lúc đảo thứ tự khi diễn giải dù đáp số đúng. YOLO đơn lẻ nhầm 2 ca tay thành người, 3 chưa rõ |
| 2 | 19eabae · run.V9YMxvJJ | Thêm hướng dẫn nói đủ câu, giảm lỗi đại từ nhưng nói “Mình thấy 7 người” khi ảnh có 4 và câu hỏi giả định thêm 3. Không chấm đúng ý chỉ vì đáp số đúng |
| 3 | f6c916f · run.B0UoRpqY | Tách câu giả định khỏi quan sát, kiểm chéo người và đổi MediaPipe. Đáp có điều kiện ở 4/4 câu. Nhiều biến thay đổi, không dùng để quy hiệu quả riêng cho công cụ |
| 4 | 4d4824d · run.mzvBAlHM | Đồng nhất chỉ dẫn theo nhóm, kiểm lại toàn bộ bảng trên. Kết quả trực tiếp phụ thuộc mạnh vào yêu cầu trả lời ngắn. Không suy ra Qwen nói chung chỉ đúng một nửa bài toán |

Riêng Pose ở ngưỡng hộp 0,35 nhầm 2/7, ở 0,50 nhầm 1/7 trên cùng cảnh tay. Đây là thử ngưỡng trên tập phát triển. Chưa dùng điểm khớp xương để kết luận giơ tay. Không nên nạp cả hai detector thường trực trước khi so chi phí và phương án gọi có điều kiện.

## Điều kiện đo và giới hạn

- 37 ca, bốn vòng mỗi nhánh, hai nhánh mỗi đợt, bốn đợt bằng 1.184 câu trả lời. [CSV](cases.csv) có 296 dòng dữ liệu, mỗi dòng gộp bốn lần có lời đáp giống nhau. Chỉ có 37 ca riêng, nhiều ca còn dùng lại cùng ảnh. Tập nhỏ đã xem để chỉnh, chưa có tập kín hoặc đánh giá mù. Mẫu ngón gồm 0, 1, 2, 5, 10 và không có bàn tay. Chưa đủ cho 3, 4 hoặc tay che khuất.
- Dữ liệu là ảnh mẫu công khai, câu tiếng Việt soạn trước, không có âm thanh. Câu hỏi giả định là một lượt có ảnh, chưa kiểm trí nhớ liên phiên. Biết trước loại tác vụ, chưa đo khả năng tự chọn công cụ. CSV ghi kết quả công cụ ở fact và đáp án đích ở expected. Chúng có thể khác nhau ở câu suy luận.
- Từ văn bản hoặc khung đã giải mã đến chữ đầu và hết chuỗi. Mốc trực tiếp gồm mã hóa ảnh gửi nội bộ. Không tính camera, ASR, chọn tuyến, mạng Internet, biến đổi số để đọc hoặc ElevenLabs. Chưa chứng minh đạt mốc 500/700 ms tới tiếng hữu ích. Không có bằng chứng so với OpenAI mới.
- Train x86_64, Qwen3-VL-4B-Instruct Q8_0 và projector F16, llama.cpp context 2048, nhiệt độ 0. Đỉnh bộ nhớ card quan sát trong các lượt là 6.025 MiB, lấy mẫu mỗi giây trên RTX 4500 Ada. RSS cao nhất của tiến trình Python tại điểm đo sau phần công cụ ở lượt cuối 548.012 KiB. Hai số này không đại diện cho RAM hợp nhất trên Jetson và không gồm tải robot.
- Đối chiếu gói [MediaPipe 0.10.21](https://pypi.org/project/mediapipe/0.10.21/#files) không thấy wheel Linux aarch64, [0.10.18](https://pypi.org/project/mediapipe/0.10.18/#files) có cho CPython 3.10. Đã thử 0.10.18 trên x86_64. Vẫn phải xác minh Python, JetPack, phụ thuộc và tải thực. ONNX Runtime chạy CPU, chưa đo TensorRT, FP16 hay INT8 trên robot.
- Dữ liệu, môi trường và log ở ~/workspace/hb-assets/benchmarks/SENSE002 và ~/workspace/hb-assets/environments/sense002 trên train. Xem test/ai_lab/sense002/README.md trong repo để tái hiện. Các nguồn gồm [YOLO26n](https://huggingface.co/onnx-community/yolo26n-ONNX), [Pose](https://huggingface.co/onnx-community/yolo26n-pose-ONNX) và [MediaPipe](https://ai.google.dev/edge/mediapipe/solutions/vision/hand_landmarker/python).

## Quyết định theo tác vụ

1. Dùng bộ tính làm bước kiểm chứng cho biểu thức rõ. Giữ câu hỏi thiếu dữ kiện hoặc bài toán lời văn cho model phân tích. Kiểm thứ tự toán hạng và đơn vị trước khi phát.
2. Với bàn tay, ưu tiên thử MediaPipe cấp số đo. Khi không có bàn tay hoặc bị che, hỏi lại. Không tự đổi sang camera khác hoặc đích khác.
3. Với đếm người, ghi nhận số người trong khung và phạm vi quan sát. Thử đối chiếu khi nghi ngờ. Chưa dùng để điều khiển robot. Đánh giá tình huống chuyển động và đếm trùng riêng.
4. Kiểm Qwen và OpenAI theo cùng dữ kiện, cùng câu hỏi và cùng hướng dẫn trên tập kín khi có phạm vi chạy phù hợp. Chỉ chọn tuyến sau thử nghe mù. Chưa đổi mặc định hoặc đưa model lên robot.
