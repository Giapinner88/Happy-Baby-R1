# Quyết định backend dựa trên dữ liệu

## Danh sách khảo sát, không phải cấu hình đã chọn

- ASR: Zipformer tiếng Việt INT8 với sherpa-onnx, một bản Whisper đa ngôn ngữ tương thích, đường Realtime hiện có. So số, tên, giọng vùng miền, câu phủ định, tiếng ồn, RTF và end-of-speech.
- VLM: Qwen3-VL-2B/4B/8B Instruct hoặc model tương thích tại lúc thử, Qwen3.5-2B dạng đa phương thức nếu runtime hỗ trợ. Kiểm riêng model card và vision adapter. Không dùng LLM text-only để chấm ảnh.
- LLM: nếu VLM text-only mode không đủ tốt hoặc quá nặng mới thêm model riêng. Đánh giá ứng viên 8B, 14B lượng tử và giải thích nếu loại. Không giữ cả hai resident khi không cần.
- Vision: detector nhỏ hoặc CV cổ điển cho lớp xác định, tracking khi có liên tục hợp lệ, VLM cho mô tả mở. Kiểm giấy phép model và deployment trước chọn.
- TTS: ElevenLabs cùng ID là chuẩn. Cache chính giọng đó. Local thay thế chỉ nghiên cứu có quyền và có phê duyệt nghe thử. Không tự dùng giọng khác.
- Policy: [SmolVLA](https://huggingface.co/docs/lerobot/smolvla) cho nghiên cứu có điều kiện, ACT hoặc Diffusion Policy cho baseline. Không đồng nhất ACT với VLA hiểu ngôn ngữ.

## Lựa chọn theo nhiệm vụ

Áp dụng theo thứ tự: có quyền sử dụng và có backend khả thi → không vi phạm invariant → giữ đúng chức năng và chất lượng → vừa tài nguyên cả pipeline → so P50/P95 và chi phí. Nếu local chỉ đạt một số nhóm, route đúng các nhóm đó. Không dùng điểm trung bình bù lỗi hành động. Khi hai bản ngang nhau trong sai số, ưu tiên bản ít phụ thuộc và dễ quay lui.

Bảng tối thiểu: 1 baseline cloud hiện hữu, 1 cloud tối ưu, 1 local, 1 hybrid. Có thể thiếu phép thử thật vì ngân sách. Ghi rõ phần còn thiếu. Phân biệt offline hoàn toàn với local inference + TTS cloud. Đo số ảnh, giây audio, ký tự TTS, số request, cost theo hóa đơn/rate card đã xác minh. Không tự suy giá.

## Kiểm tra trước tải

Dùng nguồn chính thức ghi version/date, hỗ trợ Linux x86_64 và đường aarch64 riêng, license model lẫn weights, kích thước file thật, revision cố định và SHA. Tham khảo [NVIDIA TensorRT Edge-LLM](https://nvidia.github.io/TensorRT-Edge-LLM/latest/user_guide/getting_started/supported-models.html), [llama.cpp](https://github.com/ggml-org/llama.cpp), [sherpa-onnx](https://k2-fsa.github.io/sherpa/onnx/). Không so token/s công khai với TTFA trên robot.
