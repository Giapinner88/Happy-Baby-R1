# Bộ định tuyến thử L06

So ba cách trả lời trên cùng câu: chỉ cloud, chỉ local, và hybrid (luật chọn cloud hoặc local). Đây là mã lab, chưa nối vào runtime và không gọi robot.

- `router.py`: luật chọn đường, chuyển đường tối đa một lần và chỉ trước tiếng đầu, một nơi duy nhất ghi nhận tool. Model local không được gọi tool.
- `cloud.py`: gọi model cloud thật bằng chữ, dùng chỉ dẫn và tool của sản phẩm. Có trả phí.
- `compare_routes.py`: `cloud` thu câu trả lời, `faults` cắt mạng thật, `report` tính bảng so sánh.
- `../local/cases/route.json`: 40 câu, đóng băng trước khi viết luật.

Kết quả: giữ cloud là đường chính (D23). Bảng số ở `docs/ai_improvement/MODEL_BENCHMARKS.md`.

Lỗi đã biết, chưa sửa vì bộ câu đã mở:

- Luật nhận nhầm một số câu có "mấy cái", "ở đâu" thành câu cần camera (Q21, Q41, Q53, R17, R18, R24).
- Khi mất mạng, Q29 bị gọi nhầm `cancel_task`.
- Bộ chấm ảnh trống không nhận cách nói dài của cloud là đúng, nên 5 ảnh trống bị tính sai cho cloud.

Muốn sửa luật thì cần một bộ câu mới để đánh giá.
