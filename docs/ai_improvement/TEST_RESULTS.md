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
| GAP-CONSENT-NEGATION | PIC02 | "Đừng chụp ảnh nhé" vẫn chụp và gửi | Đã đóng ở I01, voice/hb_voice/camera_consent.py |
| GAP-CONSENT-CONTEXT | PIC02_FILLER | "ừ" không kèm câu hỏi nào vẫn mở quyền ảnh | Đã đóng ở I01 |
| GAP-CONSENT-BASE | PIC02_BASE | Tắt overlay thì không có cổng đồng ý | Đã đóng ở I01 |
| GAP-VOICE-IDENTITY | NET01 | Thiếu khóa ElevenLabs thì tự nói bằng giọng OpenAI | Đã đóng ở V02 |

## Đợt I01, I02, V03, V04, S01–S03

Lớp bằng chứng: source+mock. Không có API, camera hay robot thật.

- Voice 69 PASS. Integration 162 PASS, 4 FAIL có từ trước. ai_lab 45 PASS. Replay 27 PASS, 0 KNOWN_GAP.
- Câu chưa dùng để viết luật, đợt 1: nhận đúng 17/25 yêu cầu nhìn, 15/16 câu không liên quan, 14/16 lời từ chối. Sửa luật rồi thử đợt 2: 9/12, 10/10, 11/11. Câu do coordinator tự soạn, chưa phải lời trẻ em thật.
- Số từ phải chờ trước khi gửi TTS, 8 câu trả lời tự soạn, trung vị: 14,5 (cả câu) và 8 (vế đầu). Chưa quy ra ms vì chưa đo tốc độ sinh chữ.
- Gợi ý cử chỉ của GestureTurnGuardProcessor cũng không nhận được transcript, nên bộ đệm lời đệm cử chỉ chưa chạy. Chưa sửa: bật lên sẽ làm chậm các câu như "xin chào".
- arecord chạy với period mặc định. Âm cuối còn trong bộ đệm lúc nhả nút sẽ bị bỏ. Cần đo trên mic thật ở H03.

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
