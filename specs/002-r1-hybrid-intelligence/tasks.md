# Tasks — 002 · Dữ kiện, hội thoại và kỹ năng

Đọc [kiến trúc](plan.md), [hợp đồng dữ kiện](contracts/evidence.md), [cách chấm](contracts/verification.md) và [bảng đổi mã](migration.md). Mã ở đây thay cho mã của dc75242. Dấu chọn chỉ xác nhận thử nghiệm đã chạy trong lab. Phần tích hợp và các phép đo mới chưa hoàn thành. [P] là các tệp có thể giao riêng sau khi đủ đầu vào. Đường dẫn mới là đề xuất.

## Phase 1 · Setup · Mốc đối chứng

Điều phối viên chốt nguồn, quyền tệp và lỗi nền. Tách PT1 đã ghép khỏi bản pilot.

- [ ] T001 Ghi SHA, trạng thái, diff, chủ việc và khóa tệp D37, PT1, SP1 và SENSE002. Dùng nhánh chính 043427a hoặc mốc sạch mới hơn đã xác minh, ghi vào docs/ai_improvement/TASK_BOARD.md theo snapshot.md. Tách việc chờ bản ghép khỏi việc lab độc lập.
- [ ] T002 [P] Lập hồ sơ môi trường, venv, model, SDK, phiên bản prompt và thiết bị trong test/ai_lab/hybrid/inventory.py, lọc khóa và định danh.
- [ ] T003 [P] Soạn bản đồ các ca 001, L06, D14, Q11, PIC04, PIC05 và ma trận 118/115 trong test/ai_lab/hybrid/coverage.md. Ghi ca bị bỏ và lý do.
- [ ] T004 Kiểm hash nguồn của assistant/EXPORT.json và test/ai_lab/vla/contract.json trên từng mốc sạch, ghi sai khác vào docs/ai_improvement/TEST_RESULTS.md. Lặp lại khi có bản ghép.
- [ ] T005 Chạy mốc offline theo quickstart.md, ghi mã thoát, KNOWN_GAP và lỗi tích hợp tái hiện vào docs/ai_improvement/TEST_RESULTS.md, giữ log ngoài Git.

## Phase 2 · Foundational · Dữ kiện và bộ chấm dùng chung

Nhóm thử nghiệm giao bộ chấm bắt lỗi cố ý, schema và đồng hồ đo. Đạt khi phân biệt 0, chưa rõ, đã hủy, quá hạn và giả định.

- [ ] T006 [P] Viết kiểm thử đầu vào thiếu, trùng cặp, nhầm SHA, đồng hồ lệch và tính sai mẫu số, nhầm ca lặp thành mẫu độc lập trong test/ai_lab/tests/test_hybrid_metrics.py.
- [ ] T007 [P] Viết ca cố ý cài đề xuất cấm đã bị chặn, phát sai giọng, nhầm giả định thành sự kiện, nhận hai lần và SAFE_ABORT bị tính là tới đích trong test/ai_lab/tests/test_hybrid_oracle.py.
- [ ] T008 Xây manifest và bộ ghép theo data-model.md Run.pair, Run.verdict trong test/ai_lab/hybrid/metrics.py. Xuất P50, P95, số thiếu, chi phí và khoảng tin cậy.
- [ ] T009 Tạo bộ chấm độc lập nhìn thấy cả đề xuất trước chặn trong test/ai_lab/hybrid/oracle.py, chứng minh T006–T007 bắt đúng sai số.
- [ ] T010 Khóa chia tập phát triển và tập kín theo ý định, cảnh, người, seed và thứ tự A/B/C ở test/ai_lab/hybrid/splits.py. Chỉ lưu mã ca đã lọc. Người rà độc lập giữ đáp án kín.
- [ ] T011 [P] Tạo ca cố ý đảo đơn vị, nhầm 0 với chưa rõ, thiếu nguồn, trùng yêu cầu, quá hạn và giả định ghi đè thực tế trong test/ai_lab/tests/test_evidence_contract.py.
- [ ] T012 Xây kiểu dữ kiện dùng chung tại test/ai_lab/hybrid/evidence.py theo data-model.md Evidence.link, Evidence.kind, Evidence.state, Evidence.value, Evidence.time, Evidence.quality. Kiểm mọi nguồn qua cùng bộ xác thực.
- [ ] T013 Gắn mốc chọn nguồn, hàng đợi, gọi song song, hủy, kiểm kết luận và phát âm trong test/ai_lab/hybrid/trace.py. Đối chiếu thời gian đầu cuối trên đồng hồ giả và làm lộ phép cộng trùng.

## Phase 3 · US1 P1 · Nói, ngắt và sửa ý

Nhóm thoại thử độc lập A1–A3 bằng SDK và công cụ giả. Hủy phải đến được mọi nguồn đang chờ.


### Kiểm thử trước tích hợp

- [ ] T014 [P] [US1] Dựng A1 với nghỉ giữa lời, xả audio trễ, mất mic và phủ định cuối và lệnh hủy khi chờ phép đếm trong test/ai_lab/tests/test_turn_boundary.py.
- [ ] T015 [P] [US1] Dựng A2 với callback đảo thứ tự, double-tap, mất mạng khi hủy và lượt mới sau reconnect trong test/ai_lab/tests/test_turn_cancel.py.
- [ ] T016 [P] [US1] Dựng A3 với cache sai giọng, TTSStartedFrame muộn, loa bị mượn và mất nhà cung cấp trong test/ai_lab/tests/test_speech_owner.py.

### Thực hiện và kiểm lại

- [ ] T017 [US1] Dựng máy trạng thái và ghép item_id theo data-model.md Turn.id, Turn.revision, Turn.phase ở test/ai_lab/hybrid/turn.py. Thử callback muộn trước khi chuyển logic dùng chung sang voice/hb_voice/turn.py.
- [ ] T018 [US1] Gắn đồng hồ hết lời, commit, transcript, chữ, PCM và loa trong voice/hb_voice/latency.py. Ghi rõ mốc không đo được.
- [ ] T019 [US1] Bảo toàn hàng rào xả PTT và thử từng thay đổi kết thúc lượt trong voice/hb_voice/input.py và voice/hb_voice/gate.py, so lại T1 theo cùng câu.
- [ ] T020 [US1] Kiểm giọng theo data-model.md Speech.voice ở voice/hb_voice/tts.py và loại frame cũ trước mở loa ở voice/hb_voice/output.py.
- [ ] T021 [US1] Điều phối viên nối hủy loa, ảnh, công cụ, model và xử lý lỗi từng bước trong voice/hb_voice/app.py. Kiểm đường mượn loa và reconnect ở voice/hb_voice/resilience.py.
- [ ] T022 [US1] Phát lại A1–A3, 21 ca lỗi, ngắt lúc chờ công cụ và mẫu V04 trong test/ai_lab/replay.py, ghi số cắt sớm, rớt, lặp và mốc cache 200 ms vào docs/ai_improvement/TEST_RESULTS.md.

## Phase 4 · US4 P1 · Nhìn, đếm và tìm đúng vật

Nhóm thị giác thử D1–D3, G2, G4 bằng khung mẫu, worker giả và dữ kiện có quyền. Bàn giao theo nguồn đủ điều kiện. Không buộc toán chờ một detector chưa đạt.

### Bằng chứng pilot đã có

- [x] T023 [US4] Đo YOLO26n, kiểm tra chéo với Pose, MediaPipe và biên thu hồi giả trong test/ai_lab/sense002/pose_probe.py và test/ai_lab/sense002/sense.py.

### Kiểm thử trước tích hợp

- [ ] T024 [P] [US4] Chuyển ca PIC04 sang biên tuổi khung và kiểm PIC05, rút quyền tại từng bước ở voice/tests/test_hb_vision_consent.py.
- [ ] T025 [P] [US4] Kiểm worker chết trước/sau nhận ảnh, tranh camera, timeout và nhiều tool trong voice/tests/test_vision_tools.py.
- [ ] T026 [P] [US4] Dựng cảnh vắng, vật tương tự, hai mục tiêu, lệch góc và thiếu độ sâu trong test/ai_lab/tests/test_t7_verify.py.
- [ ] T027 [P] [US4] Theo phân hoạch chung, khóa tập kín G2/G4 theo contracts/verification.md trong test/ai_lab/hybrid/vision_split.py. Bổ sung ngón 3, 4 và ảnh nhiều người có che khuất. Không dùng ảnh đã xem làm tập kín.
- [ ] T028 [P] [US4] Viết ca phân biệt tay nắm, tay khuất, hai tay một người, hai detector bất đồng và kết quả ảnh sau hủy tại test/ai_lab/tests/test_specialist_vision.py.

### Thực hiện và kiểm lại

- [ ] T029 [US4] Đối chiếu D39 trên 043427a hoặc SHA bàn giao mới hơn với snapshot.md. Lập ánh xạ ca bị bỏ và ca thay thế trong test/ai_lab/hybrid/coverage.md, chặn ghép nếu mất kiểm quyền.
- [ ] T030 [US4] Hoàn thiện vòng đời quyền theo data-model.md Grant.scope, Grant.state tại voice/hb_voice/camera_consent.py, dùng lại cơ chế D39 khi đã đủ.
- [ ] T031 [US4] Kiểm tuổi ảnh theo data-model.md Observation.age ở voice/hb_voice/camera_client.py. Loại ảnh sai request, quá hạn và sau hủy.
- [ ] T032 [US4] Giữ thứ tự ảnh, kết quả tool, yêu cầu đáp và nhánh nhiều tool tại voice/hb_voice/vision_reply.py và voice/hb_voice/vision_tools.py. Kiểm quyền sau mỗi lần chờ.
- [ ] T033 [US4] Ánh xạ mục tiêu theo data-model.md Observation.target trong test/ai_lab/vision/bench.py. Kiểm hai worker, lỗi bbox, chuyển vật và cấm gửi lại ảnh đã giao.
- [ ] T034 [US4] Sau T027 và T029, ghép worker giả D39 với test/ai_lab/hybrid/perception.py, kiểm cùng khung, cùng quyền, kết quả muộn và không lặp camera. So chạy Pose khi cần với chạy thường trực.
- [ ] T035 [US4] Nối bộ nhận diện vào test/ai_lab/hybrid/perception.py theo data-model.md Evidence.quality, Evidence.value, Evidence.time. So một detector, đối chiếu theo điều kiện và luôn đối chiếu trên cùng khung. Báo sai và hỏi lại riêng.
- [ ] T036 [US4] Chạy T7 cũ và 24+24 cảnh mới cùng S2B, S3a, S4a–c ở test/ai_lab/tests/test_speed_s4c.py và các tệp cùng nhóm. Chấm thêm G2/G4 theo nguồn, số trả lời sai và số phải hỏi lại. Ghi thời gian hỏi ảnh, tìm theo góc, sai nhãn và lần dùng ảnh trong docs/ai_improvement/TEST_RESULTS.md.

## Phase 5 · US2 P1 · Hiểu câu hỏi, tính và chọn cách đáp

Nhóm điều phối kiểm B1–B4, G1, G3 bằng dữ kiện giả trước. Ghép từng nguồn đạt từ US4. Bàn giao bảng chọn nguồn và model riêng theo nhóm, thử được cả câu không cần công cụ.

### Bằng chứng pilot đã có

- [x] T037 [US2] Kiểm thử biểu thức đơn giản và đầu vào cần từ chối trong test/ai_lab/sense002/test_sense.py và test/ai_lab/sense002/sense.py.
- [x] T038 [US2] So đầu vào trực tiếp và dữ kiện cho cùng Qwen, thử cách xưng hô, câu giả định và xuất bảng từng ca qua test/ai_lab/sense002/bench.py và test/ai_lab/sense002/audit.py.

### Kiểm thử trước tích hợp

- [ ] T039 [P] [US2] Kiểm B1–B2 với D14, Q11, tên riêng, phủ định, nhiều ý và trạng thái chưa rõ trong test/ai_lab/router/tests/test_intents.py.
- [ ] T040 [P] [US2] Kiểm B3 với giờ qua ngày, đơn vị thiếu và dữ kiện thừa trong test/ai_lab/router/tests/test_arithmetic.py.
- [ ] T041 [P] [US2] Kiểm B4 với local treo, hai response.create, PTT tự đáp, ACK mất, chuyển tuyến muộn và tool gọi lại trong test/ai_lab/tests/test_route_race.py.
- [ ] T042 [P] [US2] Tạo G1/G3 trong test/ai_lab/tests/test_specialist_followup.py. Kiểm nhiều lượt, số tiếng Việt, nghĩa của phép trừ, câu hỏi giờ và nhầm đại từ.
- [ ] T043 [P] [US2] Thử câu chào không mở camera, câu hỏi có từ đi, số viết khác ngón tay, thiếu quyền, model trả đúng số nhưng sai ý và model phát lệnh từ số đếm tại test/ai_lab/tests/test_evidence_dispatch.py.

### Thực hiện và kiểm lại

- [ ] T044 [US2] Ánh xạ khả năng, trạng thái, ý cuối và câu hỏi làm rõ trong test/ai_lab/router/router.py. Ghi lý do chọn và mọi đề xuất bị từ chối.
- [ ] T045 [US2] Dùng lại bộ tính SENSE002 đã kiểm, thêm xác minh phép tính và giờ có kiểm đơn vị trong test/ai_lab/hybrid/arithmetic.py. Từ chối biểu thức ngoài phạm vi hỗ trợ.
- [ ] T046 [US2] Tách A và B trong test/ai_lab/router/compare_routes.py, khóa đầu ra chạy ngầm, so tải Qwen Q8_0 theo cấu hình research.md.
- [ ] T047 [US2] Xây C theo data-model.md Turn.owner và Action.key tại test/ai_lab/hybrid/dispatch.py. Kiểm chuyển trước phát, chống trùng và phản hồi tiếp theo sau tool.
- [ ] T048 [US2] Dựng bước chọn nguồn và dùng lại dữ kiện hợp lệ trong test/ai_lab/hybrid/dispatch.py theo data-model.md Evidence.link, Evidence.state. Kiểm chuỗi đếm rồi tính, giới hạn thời gian, hủy giữa bước và cấm dùng nhãn bộ thử để định tuyến.
- [ ] T049 [US2] Tạo kiểm tra trước TTS tại test/ai_lab/hybrid/claim_check.py theo data-model.md Evidence.kind, Evidence.value. Đối chiếu dấu, đơn vị, chủ thể, điều kiện giả định và cấm khẳng định khi dữ kiện chưa rõ.
- [ ] T050 [US2] So ngân sách chờ và thứ tự sự kiện trong test/ai_lab/hybrid/route_bench.py, tách chi phí transcript, hàng đợi, suy luận và phát.
- [ ] T051 [US2] Chạy L06 rồi bộ phát triển từng nhóm, giữ tập kín cho phép so cuối qua test/ai_lab/router/compare_routes.py. Xuất bảng A/B/C, mẫu 12/124/134/232 và số bị loại riêng trong docs/ai_improvement/MODEL_BENCHMARKS.md.
- [ ] T052 [US2] Sau T042 và T034 cho phần cần ảnh, chạy độc lập phần toán, đo riêng công cụ, cùng dữ kiện với Qwen và OpenAI trong phạm vi được phép rồi đo bộ phân tuyến không gắn nhãn tại test/ai_lab/hybrid/route_bench.py. Ghi NOT_RUN khi thiếu quyền, báo sai ý và mức tự nhiên theo nhóm.
- [ ] T053 [US2] Sau T052, ghi quyết định tuyến lab theo tác vụ vào docs/ai_improvement/DECISIONS.md. Tách quyết định chọn công cụ, chọn model và cách nói. Không bật mặc định khi còn thiếu bằng chứng.
- [ ] T054 [US2] Sau khi qua kiểm ở lab, điều phối viên ghép tuyến đủ điều kiện vào voice/hb_voice/dispatch.py, voice/hb_voice/config.py và voice/hb_voice/app.py. Thử quay lại A trong phiên mới. Nếu không nhóm nào đạt thì ghi quyết định giữ đường an toàn vào docs/ai_improvement/DECISIONS.md.

## Phase 6 · US3 P2 · Nhớ và nói tự nhiên

Nhóm hội thoại kiểm C1–C3 và G1 với đồng hồ và phiên giả. Đạt khi không đổi sự kiện thật sau câu giả định, không lẫn người và không phát đệm thừa.


### Kiểm thử trước tích hợp

- [ ] T055 [P] [US3] Kiểm xem, sửa, quên, đổi người và callback mang bản cũ trong test/ai_lab/tests/test_memory_scope.py.
- [ ] T056 [P] [US3] Dựng hội thoại năm lượt, tâm sự, đổi ý, hiện tại và giả định và yêu cầu ngừng chia sẻ trong test/ai_lab/tests/test_vietnamese_dialogue.py.
- [ ] T057 [P] [US3] Thử đệm khi vừa có kết quả công cụ, khi câu trả lời sắp tới, giữa lời, khi bị ngắt và khi dừng khẩn cấp trong test/ai_lab/tests/test_filler_timing.py.

### Thực hiện và kiểm lại

- [ ] T058 [US3] Dựng đọc, sửa, xóa và vô hiệu bản tóm tắt theo data-model.md Memory.scope, Memory.version trong test/ai_lab/hybrid/memory.py, dùng kho giả cho liên phiên.
- [ ] T059 [US3] Tách ký ức quá khứ, giả định và sự kiện hiện tại ở test/ai_lab/hybrid/memory.py theo data-model.md Evidence.kind, Evidence.time. Hồi quy 4 → giả sử 7 → lúc nãy 4 → bây giờ cần quyền mới.
- [ ] T060 [US3] Xây bộ câu phân biệt chưa thấy, chưa rõ và bằng 0, cách nói tự nhiên bạn–mình và quy tắc hỏi lại theo ngữ cảnh trong test/ai_lab/hybrid/dialogue.py. Loại câu tả thao tác máy, suy diễn cảm xúc và lời hứa chưa xác minh.
- [ ] T061 [US3] Thử im lặng, đệm cố định và thích ứng theo data-model.md Speech.kind trong test/ai_lab/hybrid/filler.py, kiểm không lặp và không chồng tiếng.
- [ ] T062 [US3] Đánh giá mù theo contracts/verification.md, tổng hợp điểm từng trục, thời gian chờ cảm nhận, thời gian tới đáp án và tỷ lệ bị ngắt bằng test/ai_lab/hybrid/listening.py.
- [ ] T063 [US3] Chuyển phần đã đạt vào voice/hb_voice/dialogue.py và hàng đợi voice/hb_voice/output.py. Tắt lưu liên phiên khi không chứng minh được cách ly và xóa. Lặp C1–C3 với phiên sạch.

## Phase 7 · US5 P1 · Đi, chỉ và dừng

Nhóm mô phỏng thử E1–E3 với vật giả rồi chạy lại sau ghép. Đếm không cấp quyền hành động. Chủ VLA chịu trách nhiệm thay đổi nguồn và xuất lại.


### Kiểm thử trước tích hợp

- [ ] T064 [P] [US5] Mở rộng test/ai_lab/tests/test_arrival_pointing.py từ PT1 với ngoài tầm, mục tiêu đổi, mất quyền lúc bù, hủy, stick và E-stop.
- [ ] T065 [P] [US5] Kiểm biên số đo khi đi và đứng, khung bám mới nhưng metric cũ, worker mất và ACK trễ trong test/ai_lab/tests/test_w2_planner.py.
- [ ] T066 [P] [US5] Kiểm số đếm không thể tự tạo lệnh đi, cài ca nhận trùng, hết lease, hủy giữa đi và chỉ, trả trạng thái quá sớm trong test/ai_lab/tests/test_w2_gate.py.

### Thực hiện và kiểm lại

- [ ] T067 [US5] Chạy test/ai_lab/tests/test_assistant_interface.py trên bản ghép D37/PT1, đối chiếu assistant/EXPORT.json, test/ai_lab/mujoco_loop/trial.py và bộ chấm trước/sau ghép. Ghi SHA nguồn vào docs/ai_improvement/DECISIONS.md.
- [ ] T068 [US5] Ánh xạ kết quả và quyền theo data-model.md Action.state, Action.lease trong test/ai_lab/drivers.py. Kiểm /status/wait khi dừng và khi chưa rõ ACK, mô phỏng đi đạt nhưng chỉ bị từ chối.
- [ ] T069 [US5] Kiểm điều kiện tiếp nhận và trả trạng thái tại voice/hb_voice/approach_tools.py và voice/hb_voice/gesture_tools.py. Gửi lỗi phía dịch vụ cho chủ nguồn VLA, kiểm lại bản xuất.
- [ ] T070 [US5] Gắn trace thời điểm chụp, nhận, lọc, metric, chặng, ACK, lỗi đã tiêm và quãng trôi ở test/ai_lab/mujoco_loop/trial.py, xác minh không đổi thời gian mô phỏng.
- [ ] T071 [US5] Tạo báo cáo hai khoảng dừng, phân biệt tới đích và dừng sớm, kiểm trường hợp sát ngưỡng bằng test/ai_lab/mujoco_loop/run_w2_matrix.py. Giữ nguyên bộ chấm chuẩn để đối chiếu.
- [ ] T072 [US5] Phát lại on115 và phần giao full118 theo test/ai_lab/mujoco_loop/README.md. Ghi tỷ lệ, góc, số chặng, thời gian 3 m, mất khung và kết quả từng lỗi vào docs/ai_improvement/TEST_RESULTS.md.
- [ ] T073 [US5] Chạy lại point3 và bộ đầy đủ qua test/ai_lab/mujoco_loop/point_matrix.py, đối chiếu góc khi nói, sau bù, lúc cuối, độ trôi, trả quyền và tay về vị trí. Tách biến thể early_fix.
- [ ] T074 [US5] Rà độc lập E1–E3 sau ghép tại docs/ai_improvement/DECISIONS.md, ghi riêng kết quả D37, khoảng cũ, PT1 và phần thiếu bằng chứng. Không đóng D04 từ mô phỏng.

## Phase 8 · US6 P2 · Tải chung, phục hồi và thiết bị

Nhóm vận hành thử F1–F2 bằng môi trường giả. Mọi bước liên hệ thiết bị giữ BLOCKED_HARDWARE tới khi có quyền riêng.


### Kiểm thử trước tích hợp

- [ ] T075 [P] [US6] Viết ca tắt phụ thuộc train/laptop và mất Internet riêng trong test/ai_lab/tests/test_standalone.py.
- [ ] T076 [P] [US6] Viết ca hết RAM, local treo, worker chết, khôi phục sau tiếp nhận và mất TTS trong test/ai_lab/tests/test_load_recovery.py.
- [ ] T077 [P] [US6] Dựng ca cạnh tranh tài nguyên giữa detector, projector, TTS, camera và mô phỏng điều khiển ở test/ai_lab/tests/test_specialist_budget.py. Khi thiếu RAM phải vô hiệu tính năng phụ và giữ quyền ngắt.

### Thực hiện và kiểm lại

- [ ] T078 [US6] Thử từng cấu hình trong contracts/device.md và tải đồng thời và ghi đỉnh bộ nhớ, thời gian nạp, suy giảm dịch vụ và độ trễ ngắt trong test/ai_lab/hybrid/load.py. Báo giới hạn ngoại suy sang Jetson.
- [ ] T079 [US6] Kiểm hạ tải và phục hồi không lặp việc ở voice/hb_voice/resilience.py, tắt chạy ngầm trước, giữ giọng và loại quyền cũ.
- [ ] T080 [US6] Điều phối viên ghép các phần đủ bằng chứng trên train, thử quay lui 002 và bản nguyên bộ cho D37/D39, ghi kết quả vào docs/ai_improvement/TEST_RESULTS.md.
- [ ] T081 [US6] Lập bảng quyền, nguồn xuất, điều kiện dừng, cấu hình và cách phục hồi trong docs/ai_improvement/HARDWARE_VALIDATION_PENDING.md. Chờ duyệt từng bước phần cứng sau T082.
- [ ] T082 [US6] Sau T080–T081, người rà độc lập kiểm toàn bộ A1–G4 trên train, bộ chấm lỗi cố ý, SHA và hồ sơ quay lui trong docs/ai_improvement/TEST_RESULTS.md. Chốt phần đủ điều kiện xin thử thiết bị.
- [ ] T083 [US6] Khi được duyệt riêng, ghi H01a/b và H02a/b vào docs/ai_improvement/HARDWARE_VALIDATION_PENDING.md, tách chỉ đọc khỏi cài đặt. Không đạt thì chặn bước phụ thuộc.
- [ ] T084 [US6] Khi được duyệt thử tĩnh, xác minh H03a–c, ba lần khởi động, âm học, quyền ảnh và mất Internet theo docs/ai_improvement/PHASE_07_REAL_ROBOT.md, lưu kết quả đã lọc.
- [ ] T085 [US6] Sau H01–H03 được duyệt, đối chiếu ARM, RAM hợp nhất, tải chung và mốc loa thật theo SC-07 tại docs/ai_improvement/HARDWARE_VALIDATION_PENDING.md. Ghi riêng điều kiện không nạp được model và tuyến phải khóa.
- [ ] T086 [US6] Chỉ khi đủ quyền vận động và D04 đã giải quyết, xác nhận H04a/b riêng từng kỹ năng theo docs/ai_improvement/PHASE_07_REAL_ROBOT.md, ghi kết quả và phục hồi vào docs/ai_improvement/HARDWARE_VALIDATION_PENDING.md.

## Phase 9 · Polish · Bàn giao theo phạm vi

Điều phối viên chốt kết quả lab sau T082. Bổ sung kết quả phần cứng khi được phép.

- [ ] T087 Điều phối viên ghi từng quyết định giữ, bật, loại hoặc chờ vào docs/ai_improvement/DECISIONS.md. Đóng báo cáo lab kể cả khi T083–T086 còn chờ, cập nhật riêng khi có kết quả thiết bị.
- [ ] T088 Đối chiếu docs/ai_improvement/PROGRESS.md và docs/ai_improvement/TASK_BOARD.md với hồ sơ, rà diff không chứa media, khóa hoặc tệp xuất ngoài phạm vi. Bàn giao SHA và giới hạn, không tự phát hành.


## Dependencies & Execution Order

- T001–T005 → T006–T013. T006, T007 và T011 có thể chuẩn bị cùng lúc. T012 dùng kết quả T011, T013 phải kiểm lại bộ đo T008. Các thử nghiệm lịch sử T023, T037 và T038 không thay thế phần này.
- Sau T013, mở song song các bộ ca thoại, thị giác, tính toán và mô phỏng theo tài nguyên. T022 cần trước khi ghép đường phát. T029 kiểm nguồn trước T030–T036. T034 dùng camera giả trước khi nối bộ xử lý thật.
- T039–T049 thử với dữ kiện giả. T050–T053 cần T022 và kết quả của nguồn liên quan tại T036, gồm cả quyết định loại hoặc giữ khóa. T051 chỉ dùng tập phát triển. T052 mở tập kín sau khi chốt cấu hình. T054 chỉ ghép trong lab phần được T053 cho phép, tắt mặc định.
- T055–T063 có thể chuẩn bị bằng lịch sử giả, T063 cần T054. T064–T074 có thể bắt đầu độc lập, kiểm ghép sau T036 và T054. Không có mã điều khiển mới trong lab.
- T075–T077 dùng fixture sau T013. T078–T082 cần quyết định theo nhóm ở T054, T063 và T074. Đóng hồ sơ lab theo T082 → T087 → T088. Đường có quyền phần cứng đi từ T082 qua T083–T086 rồi cập nhật lại T087–T088. Không quy định phải có quyền robot để bàn giao lab.

## Parallel Examples

| Nhóm | Hai việc độc lập | Đồng bộ |
|---|---|---|
| US1 | T014 và T015 | T017 |
| US4 | T024 và T028 | T029 |
| US2 | T039 và T043 | T044 |
| US3 | T055 và T057 | T058 |
| US5 | T064 và T065 | T067 |
| US6 | T075 và T077 | T078 |

## Implementation Strategy

Mốc thoại độc lập ở T022. Mốc dùng dữ kiện đầu tiên ở T054 gồm nói và ngắt, không gọi thừa, lấy dữ kiện, kiểm đáp án rồi phát một lần. Khi chưa đạt thì bàn giao báo cáo lỗi và giữ tuyến an toàn đã kiểm chứng. Đo nghe mù và hội thoại nhiều lượt trước khi xét phát hành. Điều phối viên duy nhất ghép app.py, config.py và tài liệu chung. Mỗi người nhận tệp riêng, tối đa hai worker thông thường theo quy trình dự án, rà độc lập trước bàn giao. Đo GPU tuần tự. Mỗi kết quả kèm lệnh, SHA, cấu hình, giới hạn và cách quay lui.
