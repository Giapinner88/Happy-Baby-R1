# Sổ kiểm thử

Chưa chạy trên R1. Mọi kết quả trên train là offline, không phải số đo độ trễ. Mỗi dòng chỉ báo một loại bằng chứng. Nếu có lỗi ghi thêm dòng mới khi thử lại cùng seed.

| Run ID | Thẻ | SHA | Lớp | Suite | Collected / pass / fail / skip | Kết luận | Lý do |
|---|---|---|---|---|---|---|---|
| run.wMHwuwsU | A05 | 45b1a91 | source+mock | voice + integration | 199 / 193 / 6 / 0 | Lỗi có trước | Test chưa cập nhật theo fallback giọng ở b1780e5. Thiếu OPENAI_API_KEY giả thì thêm 3 lỗi |
| run.wMHwuwsU | A05 | 45b1a91 | source+mock | voice_presets | 17 / 17 / 0 / 0 | PASS | |
| run.wMHwuwsU | A05 | 45b1a91 | source+mock | teleop | 138 đạt, 17 skip, 7 file không nạp được | BLOCKED một phần | Python hệ thống thiếu aiohttp và gói teleop |
| run.wMHwuwsU | A05 | f18a7bb | CPU | ctest controller | 62 / 55 / 7 / 0 | Lỗi có trước | 3 thiếu policy u11/u12/u13a, 3 thiếu locomotion_flat_plus*.example.yaml, 1 thiếu gói onnx. t1_policy_period_test đạt |
| run.wMHwuwsU | A04 | f18a7bb | source+mock | test/ai_lab | 18 ca / 14 PASS / 0 FAIL / 4 KNOWN_GAP | PASS | Xem lỗ hổng bên dưới |
| run.wMHwuwsU | V01 | ca5efab | source+mock | voice + integration | 207 / 201 / 6 / 0 | PASS | Tập lỗi trùng baseline, thêm 8 test mới |
| — | H03 | — | R1 | audio thực | — | BLOCKED | Chưa có robot |
| run.wMHwuwsU | V02 | xem Git | source+mock | voice + integration | 211 / 207 / 4 / 0 | PASS | 4 lỗi còn lại có trước: test ghim provider openai và require_external_mic true, khác tuning.yaml |
| run.wMHwuwsU | V02 | xem Git | source+mock | test/ai_lab | 18 ca / 15 PASS / 0 FAIL / 3 KNOWN_GAP | PASS | NET01 đã đạt |

## Lỗ hổng sản phẩm đã tái hiện

| ID | Ca | Hành vi | Nơi sửa |
|---|---|---|---|
| GAP-CONSENT-NEGATION | PIC02 | Tool gọi trước, người dùng nói "Đừng chụp ảnh nhé" thì ảnh vẫn được chụp và gửi. `consented()` chỉ đếm số từ | assistant/ là file sinh, cần nguồn export (D05) |
| GAP-CONSENT-CONTEXT | PIC02_FILLER | "ừ" không kèm câu hỏi nào vẫn mở quyền ảnh | Như trên |
| GAP-CONSENT-BASE | PIC02_BASE | Khi không bật overlay assistant, inspect_camera không có cổng đồng ý | voice/hb_voice/vision_tools.py |
| GAP-VOICE-IDENTITY | NET01 | Thiếu khóa ElevenLabs thì tự nói bằng giọng OpenAI | Đã đóng ở V02 |

## Bằng chứng tối thiểu cho mỗi run

```text
ID / UTC / card / base SHA / candidate SHA / resolved config hash
Class = harness | source+mock | local-real | provider-live | simulation | hardware
Command + cwd relative / version / artifact ID / seed / dataset hash / clock
Case set / scheduled / attempted / success / timeout / interrupted / missing / wrong
Exit / collected / passed / failed / skipped and reasons / expected vs actual
P50, P95, P99 (ms, n) / success fraction / paired delta / quality and uncertainty
Warm-up / cold / network / CPU RSS / GPU peak / enforcement type
Known gap or new regression / first bad event / reproduction / rollback result
Reviewer / verdict / excluded claims / next action
```

### Đối chiếu trước khi chốt

- [ ] Phân biệt test không chạy, không thu được test và test fail. Không thay null bằng zero.
- [ ] Cùng dữ liệu và điều kiện. Báo số lượt không khớp giữa A/B. Không gộp cache hit với cache miss nếu chưa có tỷ lệ thực.
- [ ] Báo cả lỗi cũ và lỗi mới. Không sửa test gốc chỉ để xanh. Đối chiếu evidence từ assistant/VALIDATION.md ở SHA tương ứng.
- [ ] Nếu có đổi behavior, link ID yêu cầu, kiểm mock, rollback và mức chưa thử. Định nghĩa trong [giao thức](03_BENCHMARK_PROTOCOL.md).
- [ ] Rà soát secret và quyền dữ liệu trước khi đưa summary vào Git.
