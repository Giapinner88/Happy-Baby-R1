# Checkpoint cho coordinator

**Tiếp tục sau gián đoạn** — Tra dòng mới nhất theo thẻ, kiểm tra [bảng việc](TASK_BOARD.md) và [quy trình tiếp tục](../../specs/001-r1-ai-improvement/quickstart.md). D17 thay điều kiện V06 cho đợt không cache. Không thay trạng thái nghiệm thu cũ.

**Mốc bàn giao tài liệu ban đầu, chỉ để tra lịch sử**. Nguồn đối chiếu `b1780e50cfe4bad711595c3e8c606ca920defcb6`. Lấy SHA commit tài liệu từ clone. Chưa xác nhận host train, GPU trống, quyền API, model hay robot. Chưa có phép đo nào thuộc kế hoạch này. A01 và A02 sẵn sàng để khảo sát khi vào phiên SSH hợp lệ. H01–H04 chờ phần cứng.

## Phiên đầu

- [x] Xác nhận branch, origin, tree sạch, HEAD (model/effort của worker chưa xác minh được, nên làm tuần tự) bằng [START_HERE](START_HERE.md).
- [x] Nhận A01 và A02 theo [bảng việc](TASK_BOARD.md). Chưa tải model.
- [x] Tạo run dir riêng sau khi kiểm dung lượng. Ghi dependencies thiếu và nhóm test không bị chặn.
- [x] Chốt contract A03, sau đó làm A04 và A05. Cập nhật sổ theo mẫu.

## Lịch sử đợt

Chỉ coordinator cập nhật. Dòng mới nhất cho cùng đợt và ID thay trạng thái cũ. Không ghi địa chỉ máy, tên người, PID hoặc secret. Sổ lease live nằm ngoài Git. Cập nhật cục bộ trong đợt, gom các thay đổi tài liệu thành checkpoint riêng để không trộn với patch.

| UTC | Đợt / ID | Trạng thái | Worker / model | Base → integrated | Contract | Run / kết quả | Tiếp theo |
|---|---|---|---|---|---|---|---|
| — | Bàn giao | DOCS_ONLY | — | b1780e5 → xem Git | v1 đề xuất | NOT_RUN | A01 + A02 |
| 2026-12-21 | P0 / A01 | PASS | coordinator | 45b1a91 | — | Bảng ánh xạ ở INTERFACES | A03 |
| 2026-12-21 | P0 / A02 | PASS | coordinator | 45b1a91 | — | Ubuntu 22.04 x86_64, 32 luồng, 60 GiB RAM, 2 GPU rảnh, còn 61 GB đĩa. Thiếu nvcc, rg, cross-compiler aarch64, gói onnx. Không có khóa API | A03 |
| 2026-12-21 | P0 / A03 | PASS | coordinator | 45b1a91 | v1 ánh xạ | Xem INTERFACES | A04 |
| 2026-12-21 | P0 / A04 | PASS | coordinator | 45b1a91 → f18a7bb | v1 | 18 ca: 14 PASS, 4 KNOWN_GAP; 6 lỗi cài cố ý đều bị bắt | A05 |
| 2026-12-21 | P0 / A05 | PASS | coordinator | f18a7bb | v1 | Lỗi có trước đã phân loại ở TEST_RESULTS. Độ trễ thật: null | V01, I01, L01, L02, S01 |
| 2026-12-21 | P1 / V01 | PASS | coordinator | f18a7bb → ca5efab | v1 | Marker nhả nút → PCM đầu, sửa p95. Chế độ auto chưa có mốc cuối lời | V02 |
| 2026-12-21 | P1 / V02 | PASS | coordinator | 772329c → xem Git | v1 | Chặn đổi giọng ở config, launcher (overlay) và lúc đang chạy. HB.md và README trong assistant/ còn mô tả hành vi cũ, chờ export | V03, I01, S01 |
| 2026-12-21 | P2 / I01 | PASS | coordinator | a1359c3 → 7941e77 | v1 | Cổng đồng ý trong voice/ cho cả ba tool camera, đóng 3 KNOWN_GAP. Phát hiện prefetch chưa từng chạy vì aggregator nuốt transcript, đã sửa | I02 |
| 2026-12-21 | P2 / I02 | PASS | coordinator | 7941e77 → 18c5ca3 | v1 | Hủy giữa lúc chụp không còn nhả khóa sớm. Kiểm cả tiến trình con treo, lỗi, file tạm | I03 cần model hoặc camera thật để chấm chất lượng |
| 2026-12-21 | P1 / V03 | PARTIAL | coordinator | 18c5ca3 → 43ac48d | v1 | Xả PTT cục bộ P50 2,88 ms (n=100). Endpoint auto do OpenAI quyết, live NOT_RUN | Cần khóa API |
| 2026-12-21 | P1 / V04 | PARTIAL | coordinator | 18c5ca3 → 43ac48d | v1 | `tts.first_chunk: clause`, mặc định tắt. PASS logic, chưa nghe thử, latency live NOT_RUN | Cần khóa ElevenLabs và người nghe |
| 2026-12-21 | P4 / S01 S02 S03 | PASS | coordinator | 43ac48d → xem Git | v1 | Ma trận tool ở INTERFACES. 5 ca mới qua Coordinator thật và backend giả | S04 chờ I04 |
| 2026-12-21 | P3 / L02 | PASS | hb-edge | 0fbe16e → 1c64eb2 | v1 | Runner và monitor theo profile, chặn vượt trần GPU thật | L03 |
| 2026-12-21 | P2 / I03 | PASS | hb-vision | 0fbe16e → 0f6ca27 | v1 | JPEG trong tmpfs lợi khoảng 1%. Chụp sẵn tiết kiệm bằng phần nhỏ hơn giữa thời gian model và camera | I04 |
| 2026-12-21 | P3 / L01 | PASS | hb-local-ai | 0fbe16e → a3f8f28 | v1 | Manifest và adapter cho ASR, VLM | L03 |
| 2026-12-21 | P3 / L03 | PASS | hb-local-ai | → 993d718 | v1 | Zipformer-vi và Qwen3-VL-4B F16 chạy thật, xem MODEL_BENCHMARKS | L04 |
| 2026-12-21 | P1 / V05 | DROP | hb-voice | — | v1 | Mọi câu nói đều do model sinh nên cache gần như không trúng. Không ghép vào nhánh | — |
| 2026-12-21 | P1 / V03 | PASS trên train | coordinator | → aa2e101 | v1 | Đo live PTT và auto. Sửa lượt đầu gửi hai yêu cầu trả lời. Xem TEST_RESULTS | Mic thật ở H03 |
| 2026-12-21 | P1 / V04 | PARTIAL | coordinator | 43ac48d | v1 | Live tới TTS text: vế đầu nhanh hơn. Chưa có PCM và chưa nghe thử | Cần ElevenLabs và người nghe |
| 2026-12-21 | P1 / V06 | PARTIAL | hb-validation + coordinator | → xem Git | v1 | Đo tới lúc gửi chữ cho TTS, sink im lặng thay ElevenLabs | Phần từ TTS tới PCM: NOT_RUN |
| 2026-12-21 | P2 / I04 | PASS | hb-validation | 993d718 → 0565b3f | v1 | 64 câu cảnh khó đã đóng băng, 8 ca hợp đồng mới | S04, P01 |
| 2026-12-21 | P3 / L04 | PASS báo cáo | hb-quantization + coordinator | 993d718 → xem Git | v1 | Chọn Q8, context 2048 dùng được. Loại cả ba bản khỏi đi tới, chỉ vật, cử chỉ và nói khoảng cách. Xem MODEL_BENCHMARKS | L05 chỉ với Q8 cho trò chuyện và mô tả ảnh |
| 2026-12-21 | P5 / P01 | PASS kiểm kê | hb-vla | 0565b3f → d285a48 | v1 | 40 mục: biết, chưa biết, mâu thuẫn. D18–D21 chốt tay 5 khớp, 1,5 m, giới hạn đầu; sửa assistant/ ở 3f85c9f, chưa thử trên robot | P02, chỉ dùng fixture |
| 2026-12-21 | P4 / S04 | PASS lab | hb-validation | 0565b3f → baae9c1 | v1 | 27 ca ở hai mode: 23 PASS, 4 KNOWN_GAP. Thiếu depth hoặc hiệu chuẩn thì không có lệnh di chuyển nào. Ba lỗ hổng ở TEST_RESULTS, đều nằm trong assistant/ | Chủ nguồn VLA xem ba lỗ hổng |
| 2026-12-21 | P4 / S04 sửa lỗ hổng | PASS lab | coordinator | bd77654 → 6454931 | v1 | Đóng S04-G2 và S04-G3 trong assistant/ (D22). Còn G1. 28 ca: 26 PASS, 2 KNOWN_GAP. Chưa thử trên robot | Đưa bản sửa về nguồn VLA trước lần xuất sau |
| 2026-12-21 | P3 / L05 | PASS sàng lọc train | coordinator | 6454931 → a96ce1d | v1 | Q8 cho trò chuyện và mô tả ảnh, ASR trên CPU. Đỉnh GPU 5,87 GiB, GPU + RAM 8,92 GiB. Chưa rõ trên Jetson. Xem MODEL_BENCHMARKS | L06 |
| 2026-12-21 | P5 / P02 | PASS lab | hb-vla | 6454931 → xem Git | v1 | Cảnh giả, 308 cảnh held-out. Khoảng cách giả định 1,5 m là nguồn sai số lớn nhất. Xem test/ai_lab/vla/README.md | P03 |
| 2026-12-21 | P3 / L06 | PASS lab | coordinator | d70e1af → 125cffd | v1 | Cloud 218, hybrid 207, local 140 trên 232 lượt. Giữ cloud (D23). Cắt mạng thật 21/21 đạt. Chưa có tiếng nói, Jetson | Bộ câu mới nếu muốn chỉnh luật |
| 2026-12-21 | P5 / P03 | PASS lab | hb-vla | d70e1af → b534bf4 | v1 | Không huấn luyện (D24). 54/59 cảnh hỏng với model cloud là do khoảng cách giả định | Đo khoảng cách trên robot |
| 2026-12-21 | P5 / P04 | NOT_RUN | — | — | v1 | Theo D24, chưa có nhu cầu, dữ liệu và ngân sách được duyệt | — |
| 2026-12-21 | P1 / V04 | PASS lab, audio NOT_RUN | coordinator | 125cffd → c9921d7 | v1 | Hai cách cắt gửi cùng chữ, `clause` vẫn tắt (D14, D16) | Nghe thử khi có ElevenLabs |
| 2026-12-21 | P1 / V06 | PASS lab, audio NOT_RUN | coordinator | 125cffd → c9921d7 | v1 | Không cache, quay lui giống hệt, so theo cặp cùng câu | Nghe thử khi có ElevenLabs |
| 2026-12-21 | P6 / C01–C03 | PASS lab | coordinator | c9921d7 → 627fc44 | v1 | Phiếu ứng viên, so với develop, 100 lượt giả lập, chạy thật qua OpenAI | C04 |
| 2026-12-21 | P6 / C04, C05 | PASS lab | Astra 6.3 + coordinator | 627fc44 → bf01990 | v1 | Rà soát tìm ra lỗi camera chụp hoặc gửi ảnh sau khi bị từ chối hoặc đã dừng, đã sửa (D25). Kiểm từ worktree sạch. Chưa deploy. Xem CANDIDATE_CHAT_01 | H01, cần robot và quyền |
| 2026-12-21 | Thử MuJoCo trước H04 | PASS mô phỏng | coordinator + Astra 6.3 | fdcc656 → xem Git | v1 | Dừng 1 m (D04), ghim policy (D26), sửa báo hủy nhầm khi đã tới nơi (D27). 30 ca đi tới vật, 10 ca chỉ tay. H01–H04 vẫn cần robot | Đo trên robot khi có quyền |
| 2026-12-21 | Kế hoạch sửa lỗi | Đề xuất | Astra 6.3 + coordinator | ad6a435 | v1 | Thứ tự xử lý các lỗi còn lại ở [FIX_PLAN](FIX_PLAN.md). Mới xác nhận: micro ngừng gửi sau 1,5 giây làm 2/24 câu không được trả lời | Sửa micro trước |

## Mẫu chuyển phiên

```text
Milestone / branch / published SHA / integration SHA / dirty paths and owner
Cards accepted + evidence / running + lease file / blocked + exact reason
Model, effort, remaining quota if known / GPU slots and job recovery reference
Last reproducible command / first difference / next single action
Current contract and decision IDs / files not to touch / pending approvals
```

Khi quay lại, đối chiếu Git và job thật trước khi tiếp tục. Không tin tuyệt đối trạng thái đã ghi nếu checkout khác. Nếu đã có source mới, xác định test nào cần chạy lại. Không nạp mọi log vào prompt.
