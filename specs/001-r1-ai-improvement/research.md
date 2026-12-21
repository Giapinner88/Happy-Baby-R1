# Phase 0 — Quyết định từ bằng chứng hiện có

Nguồn [tiến độ](../../docs/ai_improvement/PROGRESS.md), [quyết định](../../docs/ai_improvement/DECISIONS.md), [kết quả](../../docs/ai_improvement/TEST_RESULTS.md) và bản rà soát trên train ở ~/workspace/hb-assets/handoff-20261221/R1-PLAN-AUDIT-20261221.md. Mốc 71f9d1c.

| Vấn đề | Lựa chọn hiện tại và lý do | Phương án khác và điều kiện xét lại |
|---|---|---|
| V03 | PASS trên train trong phạm vi đã đo. Auto cắt 6–7/24, percentile chỉ trên 17–18 lượt | So cùng câu baseline, thống kê giao giữa timeout và cắt trước khi kết luận cải thiện |
| V04–V06 | D14 tắt clause-first, D16 hoãn ElevenLabs. Sink chỉ chứng minh logic. V05 DROP vì không có câu tĩnh thích hợp | Coordinator phải ghi ngoại lệ nếu muốn bỏ phụ thuộc V05 và kiểm đường cache tắt. Giữ V06 PARTIAL, C01 WAIT. Đo PCM và nghe thật khi đủ quyền |
| L04 | Cả F16, Q8 và Q4 đều đề xuất approach_object ở Q53 bị cấm. Chưa chọn model dù 29 cặp file kết quả đã có | Đối chiếu nhãn, prompt, parser và guard. Tách lỗi Q4 ở Q51, Q54, D15. Không gộp held-out thiếu hash với bộ quant |
| I04, S04, P01 | 5/5 câu khoảng cách ra 0 m. Thiếu depth hoặc hiệu chuẩn phải giữ unknown | D04 còn 1 m và 30 cm. Kiểm nguồn sinh, cấu hình, controller và hỏi chủ vận hành trước khi chọn |
| C03 | Giữ bốn lỗi integration gốc làm đối chứng | So tên test, assertion, cấu hình, môi trường và SHA. Cùng số lỗi chưa đủ, tách skip và lỗi mới |
