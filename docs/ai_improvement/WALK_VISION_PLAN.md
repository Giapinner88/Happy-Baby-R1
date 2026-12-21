# Kế hoạch cải thiện khả năng đi thẳng và tốc độ phản hồi hình ảnh của Unitree R1

Astra 6.3 (medium) viết ngày 2026-12-22 trên mốc `c92b5fe`. Coordinator đã đối chiếu với code và số đo. Phần sửa so với bản của Astra:

- **S2, S3 và quyết định D25.** D25 đã chủ ý bỏ chụp sớm theo lời nói, vì danh sách từ không nhận hết cách người dùng từ chối. Bản gốc bật lại việc này mà không nhắc tới D25. Nay S2 chỉ giữ tiến trình chụp luôn sẵn sàng, vẫn mở camera sau khi model gọi tool. S3 chỉ thử ngoại tuyến cho tới khi D25 được mở lại.
- **W3, độ lệch đường.** Bản gốc cần vị trí robot, mà `K/approach.json` ghi `frame_verified: false` cho odom. Nay tính độ lệch từ chính phép đo camera và hướng đã chốt.
- **Thời gian model nhìn ảnh.** Thay khoảng ước tính 1–4 giây bằng số đo P03: P50 2,72 giây, P95 3,52 giây, 150 ảnh tổng hợp, gọi từ máy train.
- **Tổng ở 2,5 m.** Pha ACQUIRE đo được 0,8 giây, tổng 16,5 giây.
- **`r1_target_control/pipeline.py`** có trong repo, chỉ thiếu trong bản trích gửi cho Astra. File này gọi thêm tiến trình con cho từng bước (dòng 109–113), nên chi phí khởi động lặp lại là có thật.

## 1. Tóm tắt cho chủ robot

- Robot sẽ vừa tiến vừa chỉnh nhẹ sang trái, phải và chỉnh hướng mặt để đi thẳng tới vật.
- Khi vẫn nhìn rõ mục tiêu, robot tiếp tục đi, hạn chế dừng giữa đường để đo lại.
- Ở khoảng cách 3 m, hiện mất khoảng **26,7 giây**. Mục tiêu ban đầu là **16–19 giây**, sau đó thử đạt **14–16 giây**.
- Đây là ước tính từ mô phỏng. Cần kiểm tra xem robot có thực sự bước ngang được ở tốc độ nhỏ hay không.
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

### W1. Đo khả năng bước ngang trước khi sửa giao thức

**Ngoại tuyến → Robot · Sonnet high · Độc lập T5**

- **Mục tiêu:** xác định policy có thực hiện được lệnh ngang nhỏ, trong khi vẫn tiến.
- **File:** tạo `M/lateral_probe.py`, `M/test_lateral_probe.py`. Dựa trên `trial.py:73–77,186,324,350` và đường joystick hiện có. Không sửa `trial.py`.
- Quét `vx={0,12;0,15;0,16}`, `vy={0;±0,05;±0,08;±0,10}` m/s, mỗi tổ hợp 10 lượt, tổng 210. Giữ lệnh 4 giây, bỏ giây đầu khi tính vận tốc ổn định.
- Đo dịch chuyển theo trục thân từ trạng thái MuJoCo, vận tốc thực, trôi yaw, độ nghiêng, số lần ngã và ảnh hưởng lên tốc độ tiến. Kiểm thử chuyển hệ tọa độ bằng quỹ đạo giả.
- **Đạt** khi có ít nhất một mức ngang dùng được cả hai phía tại `vx=0,16`, đúng dấu ≥95%, vận tốc ngang trung vị đạt ≥50% lệnh, giảm vận tốc tiến ≤15%, yaw phát sinh ≤3°/s, không ngã.
- Xác nhận trên robot 20 lượt có giám sát trước khi bật sử dụng thật. Dừng ngay nếu mất thăng bằng.
- **Cấm** sửa policy, ngưỡng bước hoặc APV để làm đẹp kết quả. Nếu trượt, bỏ W3 và dùng W2 với yaw.

### W2. Vừa đi vừa đo lại liên tục

**Ngoại tuyến → Robot · Opus medium · Sau T5 và T3 hoàn chỉnh**

Đây là thay đổi có khả năng tiết kiệm thời gian lớn nhất.

- **File:** `A/navigation/visual_segments.py::observe,update,segment_progress`, tạo `rolling_approach.py`, `P6/runtime.py::Manager.run,build_navigation,validate_config`, `K/approach.json`, `M/test_rolling.py`.
- Trong ADVANCE, cập nhật khoảng cách và góc từ từng quan sát hợp lệ. Dùng trung vị ba mẫu gần nhất còn mới, đánh giá điều kiện dừng ở mỗi chu kỳ.
- Khi vượt mốc 0,5 m và vẫn đủ dữ liệu, lập đoạn tiếp ngay, không phanh. Thử giới hạn đoạn 0,8 rồi 1,2 m. Giữ giới hạn thời gian từng đoạn và tổng hành trình.
- Giới hạn tuổi nguồn bằng ngưỡng chặt nhất đang áp dụng, tối đa 0,6 giây. Không gia hạn bằng khung lặp. Đo tốc độ cập nhật thật trước khi tăng tốc.
- Phanh cuối theo khoảng dừng đo được cộng quãng đường đi trong thời gian trễ P95 và biên 5 cm. T8 quyết định khoảng đến đích.
- **Cấm** đi mù, dùng quãng đường tích phân lệnh thay phép đo, bỏ T4/T5 hoặc coi depth mục tiêu là cảm biến tránh vật cản.
- **Kiểm thử:** 64 cặp mỗi khoảng cách 2/2,5/3 m, thêm 40 ca mất ảnh, sai mục tiêu, hủy và chuyển quyền. Đạt khi thời gian trung vị 3 m ≤19 giây, tỷ lệ đến đích không giảm, không phát lệnh tiến sau điều kiện dừng.
- Nếu dữ liệu không đủ mới, dừng và xử lý theo T5. Nếu chất lượng giảm, quay về phân đoạn sau T5.

### W3. Bổ sung APV2 và điều khiển ngang phối hợp

**Ngoại tuyến → Robot · Opus medium · Sau W1 đạt, W2, T3 và T5**

- **File:** `C/input/ApproachReceiver.hpp::Lease::Receive,Tick,Apply`, `C/app/ApplicationPolicy.cpp`, `P6/runtime.py::APV.send,close,Manager.run`, `A/navigation/rolling_approach.py`. Tạo `M/test_apv2.py` và `controller/tests/ApproachReceiverV2.cpp`.
- APV2 dùng magic/version mới, bố cục little-endian 44 byte với ba float `vx,vy,wz`, ACK cùng kích thước, mã hóa tường minh tránh padding C++. APV1 giữ nguyên 40 byte và `vy=0`.
- Kiểm tra phiên bản, kích thước, số hữu hạn, nonce, sequence, deadline, ACK echo cả ba trục. Khóa phiên bản trong phiên. Chỉ chọn APV1 trước khi bắt đầu nếu cấu hình cho phép.
- Giữ ưu tiên điều khiển tay, emergency, ZeroOnly, giới hạn cũ. Mất lease hoặc hủy phải xóa cả ba trục. Không tự đổi phiên bản khi đang đi.

**Luật điều khiển đề xuất**, quy ước trái dương, góc tính bằng radian.

- Chốt hướng thân lúc đã quay mặt về vật. `r`, `b` là khoảng cách và góc mục tiêu đo từ camera (trái dương), `d` là góc thân đã xoay khỏi hướng chốt theo IMU. Độ lệch trái khỏi đường là `e = -r × sin(b + d)`, không cần odom.
- Kiểm dấu bằng test: robot nằm bên trái đường thì `e > 0` và `vy < 0`.
- `vy = clamp(-0,8 × deadzone(e, 0,025), ±0,08)` m/s.
- `wz = clamp(0,8 × deadzone(b, 0,035), ±0,12)` rad/s.
- Giới hạn thay đổi `vy` 0,10 m/s², `wz` 0,30 rad/s². Chỉ dùng mức ngang W1 xác nhận. Giảm ngang gần đích và ưu tiên quay mặt về vật.
- Khi góc hoặc khoảng cách đo quá hạn, hoặc IMU nhảy, đặt `vy=0`. Nếu `|b|>15°`, dừng tiến để chỉnh hướng. T3 và bộ điều khiển góc chỉ được có một bên sở hữu lệnh yaw tại mỗi thời điểm.

**Kiểm thử:** 200 gói lỗi và 64 cặp MuJoCo so với W2. Yêu cầu 100% gói lỗi bị loại, không ngã, RMS ngang giảm ≥15%, sai hướng cuối ≤6°, đảo chiều yaw trung bình ≤2,5. Nếu không hơn W2, giữ APV2 tắt.

### W4. Tăng tốc có kiểm soát và nghiệm thu khoảng dừng

**Ngoại tuyến → Robot · Sonnet xhigh · Sau W2, W3 nếu đạt và phối hợp T8**

- **File:** `K/approach.json`, `A/navigation/rolling_approach.py`, `M/trial.py::measure,drift`, tạo `M/speed_matrix.py`.
- So sánh 0,16/0,18/0,20 m/s. Chỉ tăng tốc khi còn xa và đủ ảnh mới. Tính lại khoảng phanh theo từng mức.
- Không vượt trần receiver, không sửa ngưỡng gait 0,15 hay tăng gia tốc để ép kết quả.
- Chạy 32 lượt mỗi tốc độ mỗi khoảng cách, thêm 30 lượt robot ở mức được chọn. Đạt khi giảm thêm ≥10% thời gian, ≥95% dừng trong 0,90–1,10 m theo T8, không ngã hoặc vượt giới hạn an toàn.
- Nếu trượt, giữ 0,16 m/s hoặc mức đã được xác nhận thấp hơn.

### Ước tính thời gian tiết kiệm

Ở 3 m sau T3, tổng ước tính `12,5 + 5,0 + 3,2 + 0,5 + 0,8 = 22,0 giây`, giả sử ACQUIRE không đổi. Bỏ hai trong ba lần phanh và đo lại có thể tiết kiệm `8,2 × 2/3 ≈ 5,5 giây`, còn 16,5 giây.

| Khoảng cách | Hiện tại | Mục tiêu W2–W3 |
|---|---:|---:|
| 2 m | 10,0 s | 9–10 s |
| 2,5 m | 16,5 s | 12–14 s |
| 3 m | 26,7 s | 16–19 s |

W4 có thể tiết kiệm thêm khoảng 1,4–2,5 giây ở 3 m nếu pha tiến 12,5 giây tỷ lệ nghịch với tốc độ tăng từ 0,16 lên 0,18–0,20. Chưa tính hao hụt do tăng tốc và phanh. Không cộng riêng lợi ích của `vy` khi chưa đo.

## 4. Phần B — Tăng tốc hỏi hình ảnh và tìm vật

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
| 0 | W1 và S1 phần phân tích log | Chỉ tạo file mới. T2, T3, T5 giữ các file đang sửa. |
| 1 | W2 và hoàn thiện S1 | T5 bàn giao navigation/P6 cho W2. T2 bàn giao voice cho S1. |
| 2 | W3 và S2 | W3 giữ controller, navigation, P6. S2 giữ camera và voice. |
| 3 | W4 cùng T8, S3 và S4 | Một agent duy nhất tích hợp `trial.py` và cấu hình di chuyển sau T6. S3 (nếu D25 mở lại) giữ voice, S4 giữ P4/P5 và backend sau T7. |
| 4 | Đo tích hợp | Một agent chạy toàn bộ ma trận, đối chiếu cấu hình triển khai và lập báo cáo. |

Nếu T7 cần sửa `P6/runtime.py`, hoàn tất và bàn giao trước W3. Không cho hai agent cùng chỉnh file này. Mỗi task phải giao cờ bật/tắt, test tự động, kết quả đối chứng và cách quay lại phiên bản trước.

**Làm ngay khi hết credit:** W1–W4 trên MuJoCo, S1–S4 với replay, API giả và kiểm thử lỗi. Có robot thì đo camera, depth, tải GPU và dáng đi mà không cần gọi OpenAI.

**Chờ credit:** đo Realtime, grounding, chất lượng câu trả lời và thời gian tìm vật thật. Chỉ bật mặc định sau khi vượt kiểm thử trên robot.

## 6. Rủi ro và quyết định đề xuất

| Rủi ro hoặc câu hỏi | Quyết định đề xuất |
|---|---|
| Lệnh ngang nhỏ không tạo bước ngang thực | Để W1 quyết định. Vẫn triển khai W2 bằng yaw. |
| `vy` và yaw cùng sửa một sai số gây lắc | Tách sai lệch đường và góc nhìn mục tiêu, một bộ điều khiển yaw tại mỗi thời điểm. |
| Camera chậm khiến robot đi quá đích | Giảm tốc theo tuổi ảnh và khoảng phanh thực, dừng khi quá hạn. |
| Bước ngang va vật bên cạnh | Chỉ thử trong vùng trống được xác nhận. Cấu hình hiện tại không bảo đảm phát hiện chướng ngại hai bên. |
| Tìm vật nhanh nhưng chọn nhầm | Đặt T7 và T6 làm điều kiện bắt buộc trước khi bật S4. |
| Chụp trước khi model gọi tool (trái D25) | Không làm ở S2. S3 chỉ mở khi qua cổng D25. |
| Ghép nhiều góc vào một ảnh | Chưa triển khai. Vật nhỏ dễ mất chi tiết, ánh xạ tọa độ và pose phức tạp hơn. |
| Chạy thêm mô hình trên Jetson | Hoãn đến khi đo được tải GPU, bộ nhớ và độ trễ depth. Thử PC riêng trước nếu cần. |
| Cấu hình snapshot khác máy thật | Đối chiếu cấu hình đã triển khai trước nghiệm thu. `K/robot.json` trong snapshot đang đặt `shadow`. |

**Thứ tự ưu tiên cuối cùng:** W1 và S1 để có số liệu, W2 để giảm thời gian đi, S2–S3 để trả lời nhanh, sau đó W3, S4 và W4 theo kết quả kiểm thử.
