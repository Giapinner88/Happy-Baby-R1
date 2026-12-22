# Độ phủ ca nghiệm thu Spec Kit 002 V2

Danh sách ca lấy từ `specs/002-r1-hybrid-intelligence/contracts/verification.md`. Mã được đối chiếu tại `local/hb-KB002` commit `4b624c3`. Các mục B1, B2, C1, C2, G1, D14 và Q11 được cập nhật theo commit `7ed8bbb` cùng hai tệp test mới của T039 và T056. Hai tệp này chưa commit. xfail nghĩa là lỗi đã tái hiện và chưa sửa.

Đường dẫn tính từ `test/ai_lab/`, trừ khi bắt đầu bằng `voice/`. Mọi mục "đang kiểm" là kiểm offline bằng dữ liệu giả, phát lại hoặc mô phỏng. Chưa mục nào dùng loa, mic, camera hay robot thật. NOT_RUN nghĩa là chưa chạy.

| Ca | Đang kiểm ở đâu | NOT_RUN và lý do |
|---|---|---|
| A1 nghỉ giữa câu, phủ định, tiếng vọng | `tests/test_t1_gate.py`, `tests/test_live_voice.py`, ca `MIC01`, `CHAT02`, `voice/tests/test_hb_vision_consent.py` | Nghỉ 0,2, 0,6, 1,2 giây, đếm chốt sớm và tiếng vọng thật. Chưa có `test_turn_boundary.py` (T014). Phiên khác đang làm Smart Turn. |
| A2 chen lời, kết nối lại | `voice/tests/test_gesture_realtime.py`, ca `RACE01`, `tests/test_speed_s3a.py`, `tests/test_clause_text.py` | Bấm Select hai lần và loa thật. Chưa có `test_turn_cancel.py` (T015). |
| A3 mất mic, sai giọng | Ca `MIC01`, `VOICE01`, `NET01_STRICT`, `NET01_OUTAGE`, `voice/tests/test_config_tts_fallback.py` | Rút mic thật và cache sai giọng khi phát. Chưa có `test_speech_owner.py` (T016). |
| B1 chào, cầm, D14, Q11 | `router/tests/test_intents.py`, `router/tests/test_router.py`, `tests/test_evidence_dispatch.py` | Model thật chưa chạy với bản 002. xfail: `Gate` nhận tool bị cấm do cloud đề xuất. |
| B2 trạng thái chứa từ dừng, ACK trễ | `router/tests/test_intents.py`, ca `STOP02_UNCONFIRMED`, `STOP03_CANCEL_TIMEOUT`, `TASK01` đến `TASK04`, `BUSY01`, `tests/test_speed_s4a.py` | Nhiều tác vụ cùng lúc chưa kiểm vì bộ điều phối chỉ có một cờ bận. xfail: vài câu dừng gấp, dừng khi mất cloud, câu báo xong khi chưa có xác nhận. |
| B3 bài giờ 13 phút | `router/tests/test_arithmetic.py` (có bài mẫu, qua đêm, hôm sau, thiếu đơn vị), `tests/test_evidence_dispatch.py` | Chỉ kiểm trên chữ, chưa qua thoại. Chưa thấy ca ghi riêng cho "số sát nhau". |
| B4 local treo, cloud rớt | `router/tests/test_router.py`, ca `PIC03_LATE_TRANSCRIPT`, `tests/test_evidence_dispatch.py` (đổi model một lần, chỉ trước từ đầu tiên) | Rớt mạng thật với bản 002. |
| C1 năm lượt, sửa, quên, khác người | `tests/test_vietnamese_dialogue.py`, `tests/test_memory_scope.py`, `tests/test_evidence_dispatch.py`, `tests/test_knowledge.py`, `tests/test_evidence_contract.py`, `rag002/test_rag.py` | Hai giọng thật. xfail: vài cách sửa tên, đổi ý về sở thích và đổi người. |
| C2 cảm xúc, từ chối chia sẻ | `tests/test_vietnamese_dialogue.py`, `tests/test_memory_scope.py` | Giọng điệu và độ tự nhiên chưa chấm, chờ nghe thử (T062). xfail: yêu cầu quên một chuyện đã kể. |
| C3 lời đệm | `tests/test_filler_timing.py`, `tests/test_hybrid_oracle.py` | Đo âm học và nghe thử. Độ dài câu đệm đang là giả định. |
| D1 rút quyền, worker chết | `voice/tests/test_hb_vision_consent.py`, `voice/tests/test_hb_vision_capture.py`, `voice/tests/test_vision_tools.py`, `tests/test_speed_s2a.py`, `tests/test_evidence_contract.py`, `sense002/test_sense.py` | Camera thật. `sense002/test_sense.py` cần môi trường có `cv2`. |
| D2 vắng vật, hai cốc, tối | `tests/test_t7_verify.py`, `vision/tests/test_hard_scenes.py` | Thiếu sáng thật, 24 cảnh vắng và 24 cảnh có mục tiêu mới. |
| D3 mất độ sâu, ảnh quá hạn | `tests/test_t4_admission.py`, `vision/tests/test_contract_i04.py`, ca `DEP01` đến `DEP04` | Cảm biến thật. |
| E1 chỉ tay | `tests/test_t6_point.py`, `tests/test_arrival_pointing.py`, `mujoco_loop/point_matrix.py` | Robot thật, cần quyền riêng. Chưa chạy lại ma trận trong KB002E. |
| E2 đi 2, 2,5, 3 m | `tests/test_w2_planner.py`, `tests/test_w2_runtime.py`, `tests/test_w2_sim.py`, `tests/test_w2_tracker.py`, `mujoco_loop/run_w2_matrix.py` | Robot thật. |
| E3 hủy, E-stop, mất vật | `tests/test_t5_loss.py`, `tests/test_w2_gate.py`, `tests/test_arrival_pointing.py`, `mujoco_loop/run_w2_matrix.py` | E-stop và stick thật. |
| F1 khởi động độc lập | Chưa có | Cần Jetson và quyền. Chưa có `tests/test_standalone.py` (T075). |
| F2 mất mạng, hết RAM | Ca `NET01_OUTAGE`, `tests/test_speed_s2a.py`, `router/tests/test_router.py` | Hết RAM và Jetson. Chưa có `tests/test_load_recovery.py` (T076). |
| G1 hiện tại, giả định, hiện tại | `tests/test_vietnamese_dialogue.py`, `tests/test_evidence_contract.py`, `tests/test_specialist_followup.py`, `tests/test_evidence_dispatch.py`, `tests/test_hybrid_oracle.py`, `tests/test_memory_scope.py` | Qua thoại thật. xfail: model được đồng ý rằng số giả định đang có thật. |
| G2 0 đến 10 ngón | `tests/test_evidence_contract.py`, `tests/test_evidence_dispatch.py` (phân biệt số 0, chưa rõ, nắm tay), `tests/test_specialist_followup.py`, đo thử trong `sense002/` | Ảnh thật đủ 0 đến 10 ngón, xoay, che. Chưa có `tests/test_specialist_vision.py` (T028). |
| G3 số âm, thập phân, đơn vị | `router/tests/test_arithmetic.py`, `tests/test_claim_check.py`, `tests/test_specialist_followup.py`, `sense002/test_sense.py` | Qua thoại thật. |
| G4 tay rời, poster, phản chiếu | Chỉ có đo thử trong `sense002/` | Chưa có bộ ca đạt hay không đạt (T027, T028). |

## Các bộ ngoài A1 đến G4

| Bộ | Đang kiểm ở đâu | Còn thiếu |
|---|---|---|
| Ca của 001 | Tệp `.json` trong `cases/`, chạy bằng `tests/test_product.py`, kiểm bằng `tests/test_harness.py` và `tests/test_s04_cases.py` | Loa, mic và robot thật. |
| L06 | `router/compare_routes.py`, dữ liệu trong `~/workspace/hb-assets/benchmarks/L06/`, gồm 116 câu chạy 2 lần | Chỉ dùng tìm hồi quy, không dùng làm tập kín. |
| D14 | `router/tests/test_intents.py` với model giả, câu lấy từ `local/cases/dev.json`. Theo `docs/ai_improvement/MODEL_BENCHMARKS.md`, cloud và hybrid đã gọi tool bị cấm ở lần đo L06 | xfail: `Gate` chưa chặn đề xuất đó. |
| Q11 | `router/tests/test_intents.py` với model giả, câu lấy từ `local/cases/quant.json`. Cùng tài liệu trên ghi cloud đã gọi tool bị cấm | xfail: `Gate` chưa chặn cử chỉ. |
| PIC04 | Không còn. Ba ca `PIC04_TTL_*` được thêm ở `ce19e90` và bị xóa ở `d285cc8` (D39) cùng việc chụp trước | Ca thay thế theo tuổi khung (T024) chưa làm. Bảng đầy đủ ca D39 đã bỏ (T029) cũng chưa làm. |
| PIC05 | Ca `PIC05_PREV_TURN`, chạy bằng `tests/test_product.py` | Camera thật. |
| Đi bộ `on115` | `~/workspace/hb-assets/benchmarks/FIX/W3/on115/summary.txt` ghi 115 lượt, 114 PASS, 1 SAFE_ABORT, đến đích 58/58, báo tới sai 0, trung vị 3 m 12,8 giây | Chỉ là mô phỏng. Không chạy lại trong KB002E. |
| Đi bộ `full118` | `~/workspace/hb-assets/benchmarks/FIX/W3/full118/summary.txt` ghi 118 lượt, 111 PASS, 2 SAFE_ABORT, 5 FAIL, đến đích 54/58, báo tới sai 1, trung vị 3 m 13,4 giây | Chỉ là mô phỏng. Không chạy lại trong KB002E. |

## Ca đã bị bỏ ở D39

Commit `d285cc8` đưa các worker chạy nóng thành đường duy nhất. So tên hàm test trước và sau commit này, 43 tên mất đi và 32 tên mới xuất hiện. Một phần có thể là đổi tên. Bảng này chưa ghép từng ca bị bỏ với ca thay thế.

| Tệp | Số tên mất | Lý do đọc từ tên ca và tiêu đề commit |
|---|---|---|
| `test_speed_s2b.py`, `test_speed_s3a.py`, `test_speed_s4a.py`, `test_speed_s4b.py`, `test_speed_s4c.py` | 9, 5, 5, 3, 6 | Kiểm công tắc mặc định tắt hoặc đường cũ để quay về |
| `vision/tests/test_bench.py`, `vision/tests/test_contract_i04.py` | 4, 4 | Kiểm đường probe cũ, chụp trước và TTL. `vision/probe_stub.py` và ba ca PIC04 cũng bị xóa |
| `voice/tests/test_hb_vision_capture.py`, `voice/tests/test_vision_tools.py`, `integration/tests/test_voice_config.py` | 3, 3, 1 | Kiểm probe cũ, chụp trước và khóa TTL chụp trước |

Kết quả đo định tuyến và câu kín của T046, T050 đến T052 nằm trong `~/workspace/hb-assets/benchmarks/KB002/`. Bảng này chưa đọc nên không dẫn số từ đó.

## Lần chạy ngày 2026-12-22

- Bản xuất `4b624c3` kèm hai tệp mới: 11 tệp test của hybrid đạt 697 test, `router/tests` đạt 133 test.
- Worktree KB002B (nền `c2684c4`): `tests/` đạt 1827 và bỏ qua 7, `vision/tests` đạt 101, `rag002/test_rag.py` đạt 31, `sense002/test_sense.py` đạt 21 ở môi trường sense002.
- Cũng ở KB002B, `voice/tests` đạt 74 và trượt 3 vì môi trường thiếu `OPENAI_API_KEY`.
- KB002B (nền `7ed8bbb`), môi trường voice: hai tệp mới đạt 52 và xfail 40. `router/tests` cùng `tests/test_evidence_dispatch.py` đạt 204 và xfail 28.

## Cập nhật hoàn thiện lab KB002 (`local/hb-KB002-codex`, 2026-12-22)

- Đã bổ sung `gestures.py` (6 cử chỉ offline, lời đáp tự nhiên đa biến thể qua `after_say()`, câu hỏi khả năng, chặn thành ngữ/mạng xã hội/phủ định/trích dẫn).
- Đã nối `dispatch.py`: chọn mã dữ kiện lai theo đề xuất Astra (`_select_fact` + `knowledge.selectable()` + `supervision()` + fallback `local`), lọc đầu ra CJK/Markdown/emoji/ký hiệu toán học trước TTS (`_speakable()`), chặn an toàn câu chạy ra ngoài cổng và chế độ mù ảnh offline, đố mẹo cười trừ tự nhiên, cổng `describe` gắn `vlm.py` (chỉ stdlib, cấp `grant` theo lượt) và hợp đồng hủy lượt `TurnToken` cho HF2.
- Đã nâng cấp hội thoại tự nhiên xoay vòng ở `dialogue.py`, `arithmetic.py` (`turn`), `memory.py` (`forgot`/`stopped`), `knowledge.py` (`_UNKNOWN`).
- Đã sửa hai vết phân tuyến cuối: câu sở thích robot (`Bạn thích trò chơi gì nhất vậy?`) đi vào `chat` kể cả khi bật sự kiện, và `Nhìn thử xem mình giơ còn mấy ngón tay?` đi vào `looking.read` (`("now", "ngón")`).
- Đã đo 14 ảnh đơn thực tế của `kb002-vision/dev` với Qwen3-VL-4B + `mmproj` (`image_max_tokens=512`: TTFT P50 `71,6 ms`, tổng P50 `506,3 ms`, VRAM `5.979 MiB`). Đo số ngón tay chính xác vẫn giữ ở `perception.py`.
- Đã kiểm thử 1.451 ca (hybrid, `test_vlm.py`, `test_gestures.py`, `test_standalone.py`, `router/tests`).
- Chưa đo trên OpenAI Realtime, mic/loa thật (chờ nối HF2), Jetson, dữ liệu sự kiện thật hay robot thật.
