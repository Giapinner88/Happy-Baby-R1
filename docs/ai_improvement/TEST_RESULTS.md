# Sổ kiểm thử

Chưa chạy trên R1. Kết quả trên train là offline, trừ mục độ trễ live bên dưới. Mỗi dòng chỉ báo một loại bằng chứng. Nếu có lỗi ghi thêm dòng mới khi thử lại cùng seed.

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

## Độ trễ live tới OpenAI Realtime (V03, V04, V06)

Lớp bằng chứng: provider-live, model gpt-realtime-2.1, mạng của máy train, không gửi tool. Âm thanh là câu đọc FLEURS của người lớn. ElevenLabs được thay bằng sink im lặng trong lab, nên không có số PCM và không cộng được thành độ trễ nghe thấy.

| Chế độ | n | Gốc thời gian | Chữ đầu từ model P50 / P95 | Chữ đầu gửi TTS P50 / P95 |
|---|---|---|---|---|
| PTT, sentence | 24 | nhả nút | 771 / 1188 ms | 986 / 1468 ms |
| PTT, clause | 24 | nhả nút | 707 / 1201 ms | 767 / 1360 ms |
| Auto, medium | 17 | hết tiếng nói | — | 1852 / 4657 ms |
| Auto, low | 18 | hết tiếng nói | — | 1890 / 8113 ms |
| Auto, high | 18 | hết tiếng nói | — | 1894 / 2946 ms |

- PTT 48/48 lượt đạt. Mỗi lượt một yêu cầu và một câu trả lời.
- Riêng phần chờ gom chữ (từ chữ đầu của model tới lúc gửi TTS), so 24 cặp cùng câu: clause trừ sentence có trung vị -47 ms, từ -540 tới +351 ms. Phần chênh còn lại giữa hai dòng PTT đến từ dao động của server, không phải do clause.
- Auto: server tự chốt lượt, P50 khoảng 0,9–1,1 giây sau tiếng cuối. 6–7 trong 24 câu bị chốt khi người đọc mới nghỉ giữa câu. Sáu câu bị cắt giống nhau ở cả ba mức, đều có quãng nghỉ từ 0,96 giây. Đổi `vad_eagerness` không giải quyết được, giữ `medium`. Các lượt bị cắt không nằm trong P50 / P95.
- Mức low có 1 và mức high có 2 lượt quá hạn chờ, đều thuộc nhóm bị cắt giữa câu.
- Lỗi đã sửa: lượt đầu của mỗi phiên PTT gửi `response.create` hai lần kèm một bản chữ của câu hỏi (tái hiện 3/3 trên server thật, sau sửa 0/51). Kết quả tool đầu phiên auto cũng không còn kéo theo việc nạp lại hội thoại, phần này mới kiểm bằng mock.
- Giới hạn: câu đọc dài 5–10 giây có quãng nghỉ, khác câu hỏi ngắn của trẻ. Cần đo lại bằng mic thật.

## Đợt L01–L03, I03, I04, V06

- Voice 69 PASS. Integration 162 PASS, 4 FAIL có từ trước. ai_lab, resources và vision 189 PASS, local 63 PASS. Replay 35 PASS, 0 KNOWN_GAP.
- I04, 64 câu trên ảnh tổng hợp, model local: 384 đúng 54, 640 đúng 56, 960 đúng 56, gốc đúng 54. Chênh lệch quá nhỏ để chọn cỡ. Cả 5 câu hỏi khoảng cách, model đều nói "0 mét" thay vì từ chối. Đây không phải model robot đang dùng.
- Chạy overlay mà không đặt PYTHONDONTWRITEBYTECODE sẽ ghi file .pyc dưới assistant/. Git bỏ qua nên không thấy trong status.
- Thiếu depth ở mode `initial_median_then_diagnostic` bị từ chối nhờ một TypeError tình cờ (DEP02_MISSING_INITIAL). Kết quả đúng, lý do mong manh. Nằm trong assistant/, cần sửa ở nguồn export.

## S04, ghép ảnh tổng hợp với tác vụ

Lớp bằng chứng: source+mock. Coordinator, Search, consent, kiểm hiệu chuẩn, cửa sổ depth và cổng thực thi là mã thật. Grounding cloud, worker GPU, ACK của bộ điều khiển là giả. Ở base mode, `Manager.run` được thay bằng bản chạy cùng các phép kiểm trên dữ liệu tổng hợp, nên trạng thái kết thúc ở mode đó là của bản thay.

- Replay toàn bộ 58 PASS, 4 KNOWN_GAP, 0 FAIL. Test lab và vision 297 PASS. Agent báo 10 đột biến trên bản sao và 11 đột biến trong tiến trình đều bị bắt; nhóm trong tiến trình đã chạy lại.
- Đạt ở cả hai mode: hai vật giống nhau thì hỏi lại, vật vắng mặt, vật đổi chỗ, quyền camera dùng một lần và hết hạn sau 60 giây, depth thiếu, NaN, 0 hoặc cũ, hiệu chuẩn thiếu hoặc sai cỡ, đang bận thì không xếp hàng, callback trùng.
- Base mode không có tìm lại khi mất vật, không đọc trạng thái teleop hay armed lúc nhận việc: ghi unsupported.

| ID | Ca | Hành vi | Nơi sửa |
|---|---|---|---|
| S04-G1 | S04_NO_DATA_ADMISSION_A, _B | Việc đi tới vật được nhận trước khi biết có depth và hiệu chuẩn hay không. Di chuyển vẫn bị chặn sau đó | service.py, runtime.py trong assistant/ |
| S04-G2 | S04_NOT_ARMED_A | **Đã sửa** ở 6454931: robot chưa armed thì từ chối ngay lúc nhận việc, trả `not_armed`. Chế độ shadow vẫn cho quan sát | service.py |
| S04-G3 | S04_LABEL_MISMATCH_A, _B | **Đã sửa** ở 6454931: nhãn trái màu hoặc trái loại với yêu cầu thì hỏi lại, không chỉ và không đi | openai_grounding.py |

Kiểm bản sửa: 28 cặp chữ phải cho qua và 10 cặp phải chặn đều đúng. Gọi model cloud thật 30 lần trên ảnh hình khối tổng hợp: 26 lần chọn vật, không lần nào bị chặn nhầm; 4 lần vật không có trong ảnh, model tự từ chối. Mẫu nhỏ, chưa có ảnh thật.

Phần kiểm nhãn chỉ bắt mâu thuẫn rõ. Nhãn đúng mà khung sai vị trí, từ lạ, trái/phải và hai vật cùng loại cùng màu thì không bắt được. `object_search/` (bản cũ) chưa có phần kiểm này.

## Đợt L06, P03, V04, V06, C01–C05

Chạy từ worktree sạch ở `bf01990`.

- Voice 79 PASS. Integration 212 PASS, 4 FAIL có từ trước, cùng assertion như develop. ai_lab 198, vla và vision 201, local, resources và router 124 PASS. Replay 62 PASS, 2 KNOWN_GAP (S04-G1), 0 FAIL.
- V04, V06, phần chữ: 240 câu trả lời thật của cloud đi qua đường TTS của sản phẩm, chỉ thay socket nhà cung cấp. `sentence` và `clause` gửi đúng cùng số chữ, không mất chữ nào. `clause` bắt đầu sớm hơn ở 45 câu, không câu nào muộn hơn. Trở về `sentence` cho kết quả giống hệt lúc đầu. Không có cache. Độ trễ tới PCM và giọng đọc: NOT_RUN, null.
- Hands-free: câu mẫu 1696 cần 3,3 giây im lặng thì server mới chốt lượt. Lab từng chỉ gửi 3 giây nên có một lượt hết giờ, gửi 8 giây thì đạt.
- Ca PIC04 và PIC05 nay gọi thẳng hàm chụp sớm, vì sản phẩm không còn gọi nó (D25). Kỳ vọng của ca giữ nguyên. Ca mới PIC06: chỉ nói thì camera không mở.
- Phiếu bản ứng viên: [CANDIDATE_CHAT_01](CANDIDATE_CHAT_01.md).

## MuJoCo khép kín, 2026-12-21

`run_r1` thật, policy `flat_plus_gait_0917_armfree`, vòng đi tới vật thật của `assistant/`. Camera và depth thay bằng khoảng cách mô phỏng có sai số 3% và trễ 0,25 s. Mạng cách ly, chỉ loopback. Cách chạy: [mujoco_loop](../../test/ai_lab/mujoco_loop/README.md). Khoảng cách đo từ tâm thân tới mặt vật, lấy từ trạng thái vật lý chứ không lấy từ ước lượng của robot.

| Nhóm | Ca | Dừng cách vật | Ghi chú |
|---|---|---|---|
| Xuất phát 1,5–3 m, lệch 0 đến ±30° | 14 | 0,98–1,26 m | Đều báo tới nơi. Điểm gần nhất của thân cách vật 0,84–1,14 m |
| Đứng sẵn ở 0,8 và 1,1 m | 2 | Không bước | Báo tới nơi ngay |
| Depth báo gần hơn thật 10%, 20% | 2 | 1,18 m, 1,28 m | Dừng sớm |
| Depth báo xa hơn thật 10%, 20%, 40% | 3 | 0,91 m, 0,86 m, 0,82 m | Dừng gần hơn 1 m, chưa chạm |
| Nhiễu 8%, trễ 0,5 s, sàn trơn (ma sát 0,4), motor trễ 15 ms | 4 | 0,91–1,04 m | |
| Mất dấu vật giữa chừng | 1 | 1,04 m | Đi nốt theo ước lượng rồi dừng |
| Hủy, gạt cần tay cầm, tiến trình đi tới vật chết | 3 | — | Trôi thêm 7–11 cm, đứng yên sau 0,9–1,5 s |
| E-stop khi đang đi | 1 | — | Khớp về damping nên robot ngã, đúng thiết kế. Người vận hành phải đỡ |

- Không ca nào chạm vật. Trừ E-stop, thân nghiêng tối đa 2,7°.
- Trước bản sửa D27, 8 trong 27 ca tới đúng chỗ nhưng bị báo hủy, vì đi thẳng 1,5 m thì người lệch khoảng 20°. Sau khi sửa: 0 ca.
- Độ lệch hướng khi đi thẳng vẫn còn: lúc dừng, vật nằm lệch tới 29° so với mặt trước của robot.

Chỉ tay, 10 ca ở tay 5 khớp, vật cách 1–3 m:

| Vật | Lệch thật của tay |
|---|---|
| 3 m | 7,3–7,5° |
| 1,5 m, cao 0,15–0,5 m | 9,8–12,9° |
| 1,5 m, cao 1,3 m | 16,2° |
| 1 m | 19,0° |
| 1,5 m, lệch bên +45° và −35° | Không chỉ, báo ngoài tầm đầu để xoay người (D20) |

- Bộ tính góc cho ra lệch 0°, nhưng trong mô phỏng khớp tay lệch lệnh 5,6–7,4°. Phần còn lại là do giả định vật cách 1,5 m (D19). Ngưỡng 5° của cấu hình chỉ kiểm lời giải, không kiểm tay thật.
- Robot đứng vững khi chỉ: nghiêng tối đa 1,0°, trôi dưới 2 cm.
- Chưa mô phỏng: ảnh thật, tracker, sai số gắn camera, khớp đầu, tìm vật, người và vật cản. Không tính là PASS của H03 hay H04.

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
