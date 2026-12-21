# Kế hoạch cải thiện khả năng đi thẳng và tốc độ phản hồi hình ảnh của Unitree R1

Astra 6.3 (medium) viết ngày 2026-12-22 trên mốc `c92b5fe`. Coordinator đã đối chiếu với code và số đo. Phần sửa so với bản của Astra:

- **S2, S3 và quyết định D25.** D25 đã chủ ý bỏ chụp sớm theo lời nói, vì danh sách từ không nhận hết cách người dùng từ chối. Bản gốc bật lại việc này mà không nhắc tới D25. Nay S2 chỉ giữ tiến trình chụp luôn sẵn sàng, vẫn mở camera sau khi model gọi tool. S3 chỉ thử ngoại tuyến cho tới khi D25 được mở lại.
- **Không dùng lệnh đi ngang.** Chủ robot nói rõ ngày 2026-12-22: robot vừa tiến vừa quay nhẹ, tỷ lệ quay tự chỉnh để đi thẳng. Bỏ thí nghiệm đi ngang và giao thức APV2 trong bản gốc. W1 nay là phần tự chỉnh tỷ lệ quay, làm trong T3. W3 nay là lái theo góc nhìn vật.
- **Thời gian model nhìn ảnh.** Thay khoảng ước tính 1–4 giây bằng số đo P03: P50 2,72 giây, P95 3,52 giây, 150 ảnh tổng hợp, gọi từ máy train.
- **Tổng ở 2,5 m.** Pha ACQUIRE đo được 0,8 giây, tổng 16,5 giây.
- **`r1_target_control/pipeline.py`** có trong repo, chỉ thiếu trong bản trích gửi cho Astra. File này gọi thêm tiến trình con cho từng bước (dòng 109–113), nên chi phí khởi động lặp lại là có thật.

## 1. Tóm tắt cho chủ robot

- Robot sẽ vừa tiến vừa quay nhẹ, tự học tỷ lệ quay cần thiết để đi thẳng tới vật.
- Khi vẫn nhìn rõ mục tiêu, robot tiếp tục đi, hạn chế dừng giữa đường để đo lại.
- Ở khoảng cách 3 m, hiện mất khoảng **26,7 giây**. Bản thử “nhìn một lần rồi đi một mạch” trong MuJoCo đạt khoảng **15 giây**.
- Đây là ước tính từ mô phỏng, cần xác nhận trên robot.
- Khi mất mục tiêu, robot vẫn phải dừng và tìm lại.
- Với câu hỏi “Bạn nhìn thấy gì?”, mục tiêu là giảm **30–50% thời gian chờ** bằng cách giữ sẵn chương trình chụp và giảm số lượt hỏi mô hình. Phần giảm lượt hỏi cần mở lại một quyết định về quyền camera (S3).
- Với tìm vật, ưu tiên tìm ngay phía trước, vừa quay đầu vừa xử lý ảnh, dừng tìm sớm khi đủ căn cứ.
- Mục tiêu giảm **25–40% thời gian tìm vật dễ thấy**. Hiện chưa có số đo thực tế để cam kết số giây.
- Có thể làm phần lớn công việc lập trình và mô phỏng ngay khi tài khoản OpenAI hết tiền.
- Cần chủ robot hỗ trợ hai việc sau này là nạp credit để đo dịch vụ thật và bố trí khu vực trống để thử robot có giám sát.
- Chưa cần mua thêm máy tính hoặc GPU.

## 2. Hiện trạng sau khi đọc mã nguồn

Các đường dẫn dưới đây dùng tên viết gọn theo thư mục.

| Ký hiệu | Thư mục |
|---|---|
| V | `voice/hb_voice/` |
| R | `assistant/runtime/r1_assistant/` |
| A | `assistant/app/ai_modules/` |
| P4, P5, P6 | `assistant/app/experiments/r1_object_grounding/{p4_search,p5_voice_search,p6_robot_local}/` |
| C | `controller/src/` |
| M | `test/ai_lab/mujoco_loop/` |
| K | `assistant/config/` |

### 2.1. Điều khiển di chuyển

| Công đoạn | Mã nguồn và nhận xét |
|---|---|
| Nhận diện ban đầu | `P6/runtime.py:518–548` khởi động GPU, lấy ảnh và gọi mô hình xác định vật. |
| Theo dõi | `P6/runtime.py:303–405` chạy tracking và depth song song, ghi thời gian xử lý và số khung bị bỏ. |
| Lập kế hoạch | `A/navigation/visual_segments.py:49–129,167–253` có chế độ nhìn một lần rồi đi, phanh và đo lại. Đây là vùng T5 đang sửa. |
| Cấu hình | `K/approach.json:185–189,236–251` đặt khoảng cách tối đa mỗi lần nhìn 0,5 m, thời gian chạy 5 giây, tuổi dữ liệu riêng của visual segments 0,8 giây. Temporal dùng 0,6 giây. |
| Gửi lệnh | `P6/runtime.py:440–474,620` gửi APV1 qua UDP, hạn lệnh 100 ms, kiểm ACK và giá trị phản hồi. |
| Nhận lệnh | `C/input/ApproachReceiver.hpp:17–68,106–118` gói 40 byte, giới hạn tiến 0,20 m/s, ép `vy=0`. |
| Dáng đi | `C/app/ApplicationPolicy.cpp:344–377,608–610` nhận ba trục và tính pha bước từ độ lớn lệnh. |
| Giữ hướng | `C/util/HeadingHold_T3.hpp:39–74` giữ hướng đã chốt và nhường quyền khi có lệnh xoay đủ lớn. Cần kiểm tra lại tích hợp sau T3. |

Kết quả MuJoCo do nhóm cung cấp, mỗi khoảng cách 16 lượt, đơn vị giây.

| Xuất phát | Tiến | Phanh | Đo lại | Chỉnh hướng | Nhận ban đầu | Tổng các pha |
|---|---:|---:|---:|---:|---:|---:|
| 2 m | 4,8 | 2,1 | 1,7 | 0,6 | 0,8 | 10,0 |
| 2,5 m | 9,2 | 3,6 | 2,4 | 0,5 | 0,8 | 16,5 |
| 3 m | 11,6 | 6,3 | 4,9 | 3,1 | 0,8 | 26,7 |

Ở 3 m, robot dành 56,6% thời gian ngoài pha tiến. T3 đã giảm sai hướng cuối từ 11,3° xuống 5,4°, RMS lệch ngang từ 7,4 xuống 3,1 cm trên 64 cặp thử. Số lần đảo chiều xoay tăng từ 1,6 lên 3,2. Cần lấy bản T3 đã thêm vùng chết làm đối chứng.

### 2.2. Hỏi hình ảnh và tìm vật

| Công đoạn | Mã nguồn và nhận xét |
|---|---|
| Hội thoại | `voice/config/tuning.yaml:5,172` dùng `gpt-realtime-2.1`, TTL prefetch 15 giây. |
| Quyền camera | `V/app.py:304–317`, `V/camera_consent.py:192–194,303–320`, `R/voice.py:54–75,236–257` kiểm quyền, đặt chỗ camera, khóa file và giải phóng sau khi worker kết thúc. |
| Hỏi hình ảnh | `V/vision_tools.py:250–298,319–377` tạo subprocess, đọc JPEG, gửi ảnh vào hội thoại rồi tiếp tục sinh câu trả lời. |
| Chụp trước | `V/vision_tools.py:138–156,210–224` đã có `prefetch()`. Không tìm thấy lời gọi `.prefetch()` trong các file Python của snapshot. `V/app.py:821` có lệnh hủy. Đây là chủ ý theo D25. |
| Điều phối tìm vật | `R/voice.py:150–184` gửi tác vụ, hỏi trạng thái mỗi 200 ms. `R/service.py:144–301` kiểm đầu vào, tiếp nhận và chạy tác vụ. |
| Quét | `R/backends.py:196–214`, `P5/server.py:72–128` tạo tiến trình tìm kiếm. `P4/config.json:1–20` quét đầu +25°, −25°. `K/robot.json:22–32` cho phép thêm một vòng quay thân 180°. |
| Xử lý ảnh | `P4/search.py:196–240,316–330` đã có hai worker song song và dừng sớm. Nhánh này được ưu tiên trước batch. `P4/backends.py:139–168` vẫn tạo subprocess pipeline cho từng ảnh. |
| Mô hình | `p2_bbox_baseline/config.json:2–7`, `K/approach.json:16–21` dùng `gpt-6.1-sol`, reasoning low, detail high, JPEG không thu nhỏ. `A/vision/openai_grounding.py:214–266` tạo yêu cầu và đọc kết quả. |

**Nhật ký hiện có.** `V/latency.py:92–148`, `V/tts.py:110–115`, `V/output.py:249` đo thời gian camera, chữ đầu tiên, PCM và âm thanh. `P4/run.py:91`, `P4/search.py:69,105,154,193`, `P4/backends.py:167–168` ghi sự kiện và thời gian perception. P6 có `gpu_ready.json`, `control.jsonl`, `observations.jsonl` tại `runtime.py:531,570`.

Chưa có phân bố thời gian thực tế từng công đoạn trên Jetson. Riêng model nhìn ảnh có số đo P03: P50 2,72 giây, P95 3,52 giây (150 ảnh tổng hợp, máy train). `r1_target_control/pipeline.py:109–113` chạy từng bước bằng tiến trình con.

Số thoại không dùng tool trước sửa T1 là PTT khoảng 1 giây tới chữ đầu gửi TTS, rảnh tay P50 1,9 giây và P95 4,66 giây. Không dùng các số này làm thời gian trả lời hình ảnh.

## 3. Phần A — Đi thẳng trong khi di chuyển

Ưu tiên theo lợi ích và công sức. Các ngưỡng sau là **tiêu chí nghiệm thu đề xuất**. Mọi tính năng mới mặc định tắt.

### W1. Tự chỉnh tỷ lệ quay khi đi

**Ngoại tuyến → Robot · Sonnet xhigh (agent T3 đang làm) · Độc lập T5**

- **Mục tiêu:** robot trôi hướng đều, khoảng 1,7°/s trong MuJoCo. Bộ giữ hướng T3 chỉ sửa khi đã lệch. Cần học sẵn lượng quay bù để đi thẳng mà không lắc.
- **File:** `C/util/HeadingHold.hpp`, `C/app/ApplicationPolicy.cpp`, `controller/tests/approach_heading_test.cpp`, công tắc `approach_heading_hold_enabled` mặc định tắt.
- **Luật:** `wz = k × vx + kp × sai_hướng`. `k` là tỷ lệ quay trên mỗi mét đi, tự học chậm khi đang bước: `k += ki × sai_hướng × dt`. Có vùng chết nhỏ và giới hạn cho cả `k` lẫn `wz`.
- Không học khi đứng, phanh, đang chủ động quay, lệnh chạm giới hạn hoặc IMU nhảy. Giữ `k` qua các lần dừng trong cùng một lượt tiếp cận, xóa khi đổi chủ lệnh.
- **Cấm** đổi đường lái tay, policy, giao thức APV1 và giới hạn quay hiện có.
- **Đo:** tối đa 4 biến thể × 12 cặp, rồi 64 cặp với seed mới. Thêm trôi ngược chiều và trôi đổi giữa đường. Dừng khẩn cấp 30 lượt mỗi bên.
- **Đạt** khi lệch hướng cuối ≤8° (kể cả riêng ca 3 m), RMS lệch ngang giảm, số lần đổi chiều quay không tăng so với gốc, không ngã. Nếu trượt, giữ bản tốt nhất ở trạng thái tắt.

### W2. Nhìn một lần, đi một mạch, camera chỉ canh lúc dừng

**Ngoại tuyến → Robot · Opus medium · Sau T5 và W1**

Chủ robot đề xuất ngày 2026-12-22: chụp một lần, đo khoảng cách, tính quãng rồi đi. Coordinator đã thử trong MuJoCo, mỗi ô 3 lượt, bộ giữ hướng T3 bật trừ cột đầu. Thời gian (giây) và khoảng dừng (m) khi xuất phát cách vật 3 m:

| Khoảng cách đo được | Hiện tại, T3 tắt | A. Nhìn lại mỗi 0,5 m | B. Nhìn một lần | D. Nhìn một lần, camera canh khi đi |
|---|---:|---:|---:|---:|
| Đúng | 28,3 / 1,03 | 22,3 / 1,04 | 15,1 / 0,78 | 15,4 / 0,85 |
| Thiếu 10% | Chưa thử | 22,4 / 1,21 | 13,2 / 1,13 | 14,1 / 1,11 |
| Dư 10% | Chưa thử | 22,0 / 0,87 | 16,9 / 0,44 | 16,0 / 0,74 |

- Mỗi lần dừng nhìn thêm khoảng 1 giây ở đích (C) không giúp được gì, vì robot không lùi lại được.
- Đo đúng mà B vẫn dừng ở 0,78 m: robot bước xa hơn lệnh. Cần hiệu chỉnh quãng đi theo mét thực. D bắt đầu phanh hơi muộn, cần trừ thêm độ trễ ảnh.
- Tắt bộ giữ hướng thì nhìn một lần lệch 37° ở 3 m, nên W2 cần W1.
- Lần chạy đầu có 9 lượt lỗi do máy quá tải, đã chạy lại cùng seed. Chọn **D** làm hướng triển khai. Khung ảnh khi đi chỉ được kết thúc sớm quãng đi hoặc báo mất dấu, không được kéo dài.
- Dữ liệu và bản thử: `~/workspace/hb-assets/benchmarks/FIX/ONE/`.

- **File:** `A/navigation/visual_segments.py::observe,update,segment_progress`, tạo `rolling_approach.py`, `P6/runtime.py::Manager.run,build_navigation,validate_config`, `K/approach.json`, `M/test_rolling.py`.
- Trong ADVANCE, cập nhật khoảng cách và góc từ từng quan sát hợp lệ. Dùng trung vị ba mẫu gần nhất còn mới, đánh giá điều kiện dừng ở mỗi chu kỳ.
- Lần nhìn đầu lập kế hoạch cho cả quãng, tối đa 3 m. Giữ giới hạn thời gian và tổng hành trình. Hiệu chỉnh tỷ lệ quãng lệnh trên quãng thực bằng seed riêng, không dùng seed nghiệm thu.
- Giới hạn tuổi nguồn bằng ngưỡng chặt nhất đang áp dụng, tối đa 0,6 giây. Không gia hạn bằng khung lặp. Đo tốc độ cập nhật thật trước khi tăng tốc.
- Phanh cuối theo khoảng dừng đo được cộng quãng đường đi trong thời gian trễ P95 và biên 5 cm. Không cần chỉnh sát 1 m (D28). Bản thử D đạt khi đo đúng, trượt khi đo dư 10% (0,74–0,77 m), nên cần phanh sớm hơn.
- **Cấm** đi mù, dùng quãng đường tích phân lệnh thay phép đo, bỏ T4/T5 hoặc coi depth mục tiêu là cảm biến tránh vật cản.
- **Kiểm thử:** 64 cặp mỗi khoảng cách 2/2,5/3 m, thêm 40 ca mất ảnh, sai mục tiêu, hủy và chuyển quyền. Đạt khi thời gian trung vị 3 m ≤17 giây, khoảng dừng 0,80–1,20 m (D28) ở cả ba mức đo đúng, thiếu 10% và dư 10%, tỷ lệ đến đích không giảm, không phát lệnh tiến sau điều kiện dừng.
- Nếu dữ liệu không đủ mới, dừng và xử lý theo T5. Nếu chất lượng giảm, quay về phân đoạn sau T5.

### W3. Quay nhẹ theo góc nhìn vật khi đang đi

**Ngoại tuyến → Robot · Opus medium · Sau W1, W2 và T5**

- **Vì sao:** W1 giữ hướng đã chốt lúc xuất phát. Nếu chốt lệch hoặc robot đã trôi sang bên, đi thẳng vẫn không tới đúng vật. W3 dịch hướng cần giữ theo góc nhìn vật mới nhất, không dừng để xoay.
- **File:** `A/navigation/rolling_approach.py`, `P6/runtime.py::Manager.run`, `C/util/HeadingHold.hpp`, `C/app/ApplicationPolicy.cpp`, test mới `test/ai_lab/tests/test_rolling_heading.py`. Giữ nguyên gói APV1, vốn đã có `vx` và `wz`.
- Đang tiến thì lấy góc vật `b` từ khung mới, gửi `wz` nhỏ tỷ lệ với `b`, có vùng chết 2°, giới hạn 0,12 rad/s và giới hạn độ dốc 0,30 rad/s². Tới gần đích giảm dần.
- Controller hiện coi `|wz| > 0,05` là chủ động lái và nhả hướng đã chốt. Phải định rõ một chủ sở hữu yaw mỗi thời điểm: hoặc runtime dịch hướng tham chiếu, hoặc controller giữ hướng. Không để hai bộ cùng kéo, và `k` đã học vẫn được cộng vào.
- Chỉ dừng để xoay khi `|b| > 15°`. Góc quá hạn thì không lái theo góc đó, mất dấu thì theo T5.
- **Đo:** 64 cặp so với W2, thêm xuất phát lệch góc ±10° và ±15°. Đạt khi pha xoay tại chỗ gần bằng 0 với lệch đầu ≤15°, lệch hướng cuối ≤6°, số lần đổi chiều quay không tăng, không ngã. Nếu không hơn W2, để tắt.

### W4. Đi nhanh hơn 0,16 m/s

**Ngoại tuyến → Robot · Sonnet xhigh · Sau W2**

Đi 2 m ở 0,16 m/s đã mất 12,5 giây, nên tốc độ là phần chậm lớn nhất còn lại. Lái tay mức chậm là 0,4 m/s. Coordinator thử bản mẫu D trong MuJoCo với giới hạn được nới, 3 lượt mỗi ô, đo đúng:

| Tốc độ / gia tốc | 2 m: giây, dừng | 3 m: giây, dừng |
|---|---|---|
| 0,16 / 0,10 | 9,5 s, 0,97 m | 15,2 s, 0,88 m |
| 0,20 / 0,15 | 8,1 s, 0,97 m | 12,9 s, 0,89 m |
| 0,30 / 0,20 | 6,6 s, 1,03 m | 9,9 s, 1,03 m |
| 0,40 / 0,30 | 5,6 s, 1,05 m | 8,1 s, 1,08 m |

Ở 0,30 và 0,40 m/s từ 3 m (2 lượt mỗi ca): đo thiếu 10% dừng 1,28–1,49 m, đo dư 10% dừng 0,72–0,92 m, ảnh trễ 0,5 giây dừng 0,96–1,19 m. Không ngã, không chạm. Ca đo sai chưa đạt D28, cần chỉnh cách ước lượng khi đi.

- **Giới hạn phải nới:** `kMaxForwardMps=0,20` và độ dốc 0,2 m/s² trong `C/input/ApproachReceiver.hpp`, trần 0,16 m/s và 0,1 m/s² trong `A/navigation/visual_segments.py`. Đây là giới hạn an toàn, chỉ nới ở bản sản phẩm sau khi chủ robot duyệt và thử có giám sát, tăng dần 0,20 → 0,30 → 0,40.
- **Đo:** 32 lượt mỗi tốc độ mỗi khoảng cách, thêm hủy, mất dấu, giành lái, dừng khẩn cấp, sàn trơn, vì quãng trượt khi dừng tăng theo tốc độ.
- **Đạt** khi ≥95% dừng trong 0,80–1,20 m (D28), không ngã, không chạm, quãng đi thêm sau khi hủy được báo rõ.
- Dữ liệu: `~/workspace/hb-assets/benchmarks/FIX/ONE/V*`, bản thử `prototype-V.patch`.

### Ước tính thời gian tiết kiệm

Ở 3 m sau T3, tổng ước tính `12,5 + 5,0 + 3,2 + 0,5 + 0,8 = 22,0 giây`, giả sử ACQUIRE không đổi. Bỏ hai trong ba lần phanh và đo lại có thể tiết kiệm `8,2 × 2/3 ≈ 5,5 giây`, còn 16,5 giây.

| Khoảng cách | Hiện tại | Mục tiêu W2–W3 |
|---|---:|---:|
| 2 m | 10,0 s | 9–10 s |
| 2,5 m | 16,5 s | 12–14 s |
| 3 m | 26,7 s | 16–19 s |

Số đo của bản thử W2 và W4 ở trên thay cho ước tính này.

## 4. Phần B — Tăng tốc hỏi hình ảnh và tìm vật

> Các bước S1–S4 bên dưới được thay bằng [VISION_SPEED_PLAN](VISION_SPEED_PLAN.md).

### 4.1. So sánh kiến trúc

Ngân sách sau tính bằng giây, là **ước tính để thiết kế thí nghiệm**, chưa phải kết quả chạy thật. Hỏi ảnh tính từ kết thúc lời nói đến âm thanh có nội dung. Tìm vật tính đến quyết định đầu tiên, chưa gồm động tác chỉ tay.

| Kiến trúc | Hỏi ảnh theo công đoạn | Tìm vật mỗi góc nhìn |
|---|---|---|
| A. Giữ hiện tại | Gọi tool 0,8–2,0 + probe 0,3–1,5 + trả lời 0,8–2,0 + TTS 0,2–0,6 = **2,1–6,1** | Ổn định 0,5–1,5 + chụp/khởi động 0,3–1,2 + cloud 2,7–3,5 (đo) = **3,5–6,2** |
| **B. Camera sẵn sàng theo quyền, Realtime nhận ảnh trực tiếp, worker tìm vật dùng lại** | Nhận ý định 0,2–0,6 (cần S3) + ảnh 0,05–0,25 + trả lời 0,7–1,8 + TTS 0,2–0,6 = **1,15–3,25** | Ổn định 0,5–1,5 + ảnh 0,05–0,25 + cloud 2,7–3,5 (đo) = **3,25–5,25**, có thể chồng thời gian giữa các góc |
| C. Thêm nhận diện cục bộ | Ý định 0,2–0,6 + ảnh 0,05–0,25 + suy luận PC 0,3–0,8 + TTS 0,2–0,6 = **0,75–2,25** | Ổn định 0,5–1,5 + ảnh 0,05–0,25 + detector giả định 0,1–0,5 + xác minh cloud khi cần |

**Chọn B.** [Tài liệu Realtime của OpenAI](https://developers.openai.com/api/docs/guides/realtime-conversations) hỗ trợ đưa `input_image` vào hội thoại. Có thể thử giảm một lượt sinh phản hồi. [YOLO-World](https://arxiv.org/abs/2401.17270) là hướng nhận diện vật theo mô tả mở đáng thử sau này.

Qwen3-VL-4B đã đạt TTFT P50/P95 277/291 ms trên PC GPU 24 GB theo số liệu nhóm cung cấp, khoảng 5% ảnh robot gây mơ hồ. TTFT chưa bao gồm toàn bộ câu trả lời. Chưa có căn cứ áp các số này lên Jetson đang chạy depth.

### S1. Đo từng công đoạn và xác định nút thắt

**Ngoại tuyến → Robot → Credit · Sonnet high · Phối hợp T2**

- **File:** `V/latency.py`, `V/vision_tools.py::inspect_camera`, `R/voice.py::invoke`, `P5/server.py::run_search`, `P4/search.py::log`, `P4/backends.py::process_view`, tạo `M/vision_latency_report.py`.
- Gắn `turn_id`, `task_id`, `view_id`, đồng hồ monotonic vào các mốc kết thúc nói, cấp quyền, khởi động process, chụp, tải ảnh, API, quyết định, TTS, âm thanh và hoàn thành động tác.
- Tách PTT/rảnh tay, khởi động nguội/ấm, vật trước mặt/bên cạnh/không có. Không ghi ảnh hoặc nội dung thoại vào log đo.
- **Kiểm thử:** 100 lượt giả lập, 50 lần probe robot không dùng API, sau khi có credit đo 30 lượt mỗi nhóm. ≥99% lượt nối đủ mốc, sai số tổng thời gian ≤5%, overhead ≤20 ms/lượt.
- Nếu probe P50 <150 ms, giảm ưu tiên worker camera. Nếu cloud chiếm >60%, ưu tiên S3. Không dùng thời gian mock để báo tốc độ thật.

### S2. Giữ worker camera sẵn sàng

**Ngoại tuyến → Robot · Sonnet xhigh · Sau S1 và T2**

- **File:** tạo `V/camera_worker.py`, sửa `V/vision_tools.py::_capture_for_tool,_capture_frame`, `V/app.py`, `R/voice.py::capture`. Không sửa `V/camera_consent.py`.
- Giữ tiến trình Python đã nạp thư viện, chỉ mở hoặc đọc camera khi có quyền và lease. Dùng một ô chứa ảnh mới nhất của đúng lượt.
- Không gọi `prefetch()` (D25). Camera chỉ đọc sau khi model gọi tool và quyền của lượt cho phép. Kiểm timestamp nguồn khi gửi, đề xuất tuổi tối đa 0,5 giây, hết hạn phải chụp lại.
- Hủy lượt phải vô hiệu hóa ảnh ngay, giữ khóa đến khi worker thực sự ngừng đọc. Không tranh camera với tìm vật hoặc tiếp cận.
- **Kiểm thử:** 200 ca giả lập gồm hủy, đổi lượt, camera bận và ảnh cũ. Thử 100 lần trên robot. Không có lần dùng sai quyền/ảnh cũ, P95 chụp ấm ≤300 ms và giảm ≥30% so với S1.
- Nếu SDK không hỗ trợ worker ổn định, giữ probe hiện tại.

### S3. Trả lời hình ảnh bằng một lượt Realtime

**Ngoại tuyến → Credit + Robot · Opus medium · Sau S2, T2, chỉ nối vào sản phẩm khi D25 được mở lại**

- **Cổng D25:** phải có số đo S1/S2 cho thấy phần này đáng làm, và bộ nhận lời từ chối đạt 0 lần chụp sai trên bộ câu từ chối mới, chưa dùng để chỉnh. Hiện server tự tạo phản hồi (`V/app.py:99`), nên luồng mới phải nắm quyền tạo phản hồi mà không sinh hai câu trả lời.

- **File:** `V/app.py`, `V/vision_tools.py::inspect_camera`, `V/latency.py`, `R/voice.py::gated`, tạo `V/visual_turn.py` và `test_visual_turn.py`.
- Với câu hỏi thị giác rõ ràng bằng tiếng Việt, sau khi cấp quyền, đưa ảnh mới vào cùng lượt trước khi yêu cầu sinh phản hồi. Kiểm thứ tự sự kiện và ngăn hai phản hồi đồng thời.
- Truyền chữ trả lời sang TTS ngay khi có cụm đủ nghĩa. Giữ tool cũ cho câu mơ hồ, lỗi hoặc API không hỗ trợ luồng mới.
- Cấm tự chụp cho mọi câu nói, thay đổi quy tắc T2, bỏ quyền camera hoặc phát câu đệm để tính thành phản hồi nhanh.
- **Kiểm thử:** 200 câu ngoại tuyến, 60 cặp hỏi ảnh thật gồm cả PTT và rảnh tay. Không chụp sai quyền, không trả lời kép, P50 giảm ≥30%, P95 giảm ≥20%, độ đúng giảm tối đa 2 điểm phần trăm.
- Nếu nhận ý định quá muộn hoặc phải chờ transcript lâu hơn lợi ích, dùng S2 cùng tool hiện hành.

### S4. Tìm vật phía trước trước tiên và giảm chi phí mỗi ảnh

**Ngoại tuyến → Credit + Robot · Opus medium · Sau S1, T5, T6, T7**

- **File:** `P4/config.json`, `P4/search.py::parallel_round,earlier_view_decided,engage`, `P4/backends.py::process_view`, `P5/server.py::run_search`, `R/backends.py::_search`, tạo `P4/perception_worker.py`.
- Worker thay các tiến trình con trong `r1_target_control/pipeline.py`, kết quả phải giống từng trường với đường cũ. Thử góc 0° trước rồi hai bên, giữ độ phủ và ngân sách quay thân.
- Dùng lại worker xử lý ảnh, giữ tối đa hai yêu cầu song song. Duy trì thứ tự chọn theo ảnh chụp, kiểm pose, SHA, settle, hủy và kết thúc worker trước khi chuyển động tiếp.
- Đo riêng ảnh cạnh dài 960/1280 pixel so với ảnh gốc. Chỉ dùng ảnh giảm kích thước để sàng lọc khi vượt kiểm thử. Vật nhỏ, mơ hồ hoặc chuẩn bị chỉ tay phải xác minh trên ảnh phù hợp hiệu chuẩn.
- Không dùng kết quả tìm kiếm cũ để cấp quyền đi. P6 vẫn cần dữ liệu mới vượt T4. Giữ cách từ chối chọn nhầm của T7.
- **Kiểm thử:** 120 cảnh replay chia đều trước mặt, hai bên, mơ hồ, vắng vật. Sau đó 30 cặp thật mỗi nhóm. P50 vật trước mặt giảm ≥25%, P95 toàn bộ không tăng quá 5%, không tăng chọn nhầm hoặc sai số chỉ tay T6.
- Nếu góc 0° làm chậm tìm bên cạnh hoặc giảm độ phủ, giữ lịch quét cũ. Nếu worker lỗi, quay lại subprocess.

## 5. Các đợt triển khai và quyền sửa file

| Đợt | Công việc song song | Quyền sở hữu |
|---|---|---|
| 0 | W1 và S1 phần phân tích log | W1 do T3 làm, giữ controller. S1 chỉ tạo file mới. T2, T5 giữ các file đang sửa. |
| 1 | W2 và hoàn thiện S1 | T5 bàn giao navigation/P6 cho W2. T2 bàn giao voice cho S1. |
| 2 | W3 và S2 | W3 giữ controller, navigation, P6. S2 giữ camera và voice. |
| 3 | W4, S3 và S4 | Một agent duy nhất tích hợp `trial.py` và cấu hình di chuyển sau T6. S3 (nếu D25 mở lại) giữ voice, S4 giữ P4/P5 và backend sau T7. |
| 4 | Đo tích hợp | Một agent chạy toàn bộ ma trận, đối chiếu cấu hình triển khai và lập báo cáo. |

Nếu T7 cần sửa `P6/runtime.py`, hoàn tất và bàn giao trước W3. Không cho hai agent cùng chỉnh file này. Mỗi task phải giao cờ bật/tắt, test tự động, kết quả đối chứng và cách quay lại phiên bản trước.

**Làm ngay khi hết credit:** W1–W4 trên MuJoCo, S1–S4 với replay, API giả và kiểm thử lỗi. Có robot thì đo camera, depth, tải GPU và dáng đi mà không cần gọi OpenAI.

**Chờ credit:** đo Realtime, grounding, chất lượng câu trả lời và thời gian tìm vật thật. Chỉ bật mặc định sau khi vượt kiểm thử trên robot.

## 6. Rủi ro và quyết định đề xuất

| Rủi ro hoặc câu hỏi | Quyết định đề xuất |
|---|---|
| Tỷ lệ quay học trong MuJoCo khác robot thật | Không lưu cứng. Mỗi lượt đi tự học lại, giới hạn chặt. |
| Hai bộ cùng chỉnh yaw gây lắc | Mỗi thời điểm chỉ một bộ sở hữu yaw. |
| Camera chậm khiến robot đi quá đích | Giảm tốc theo tuổi ảnh và khoảng phanh thực, dừng khi quá hạn. |
| Va vật bên cạnh khi đi | Chỉ thử trong vùng trống được xác nhận. Cấu hình hiện tại không bảo đảm phát hiện chướng ngại hai bên. |
| Tìm vật nhanh nhưng chọn nhầm | Đặt T7 và T6 làm điều kiện bắt buộc trước khi bật S4. |
| Chụp trước khi model gọi tool (trái D25) | Không làm ở S2. S3 chỉ mở khi qua cổng D25. |
| Ghép nhiều góc vào một ảnh | Chưa triển khai. Vật nhỏ dễ mất chi tiết, ánh xạ tọa độ và pose phức tạp hơn. |
| Chạy thêm mô hình trên Jetson | Hoãn đến khi đo được tải GPU, bộ nhớ và độ trễ depth. Thử PC riêng trước nếu cần. |
| Cấu hình snapshot khác máy thật | Đối chiếu cấu hình đã triển khai trước nghiệm thu. `K/robot.json` trong snapshot đang đặt `shadow`. |

**Thứ tự ưu tiên cuối cùng:** W1 và S1 để có số liệu, W2 để giảm thời gian đi, S2–S3 để trả lời nhanh, sau đó W3, S4 và W4 theo kết quả kiểm thử.
