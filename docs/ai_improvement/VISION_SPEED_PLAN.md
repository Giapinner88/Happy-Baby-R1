# Kế hoạch kiến trúc S1–S4: trả lời về hình ảnh và tìm vật nhanh hơn

Astra 6.3 (medium) viết ngày 2026-12-22, thay mục 4 của [WALK_VISION_PLAN](WALK_VISION_PLAN.md). Coordinator bổ sung, ưu tiên hơn nội dung bên dưới khi khác nhau:

- **Không chờ T2.** T2 đang dừng vì hết credit và chưa có agent giữ file. S1b, S2b, S3a được sửa `V/app.py`, `V/config.py` ngay khi task trước của chúng xong. T2 làm sau, trên mã đã có S.
- **Phần chờ T7 của S4b.** T7 phải giữ nguyên chữ ký `build_request`, `query_openai`, `extract_proposal`. Khi đó S4b không cần chờ T7.
- **Máy train không có Python 3.8 thì** kiểm cú pháp bằng `ast.parse(..., feature_version=(3, 8))` và ghi rõ là chưa chạy bằng 3.8 thật.
- `bench.py` nạp module con theo tên. Mỗi phiên thêm module riêng, không sửa file của phiên khác.

## 1. Tóm tắt

- **Làm được ngay khi chưa có credit và robot.** Dùng máy chủ OpenAI giả, SDK giả và đồng hồ đo thật trên Linux.
- Mỗi ảnh tìm vật mất P50 2,72 giây, P95 3,52 giây ở phía nhà cung cấp, theo 150 ảnh P03. Đây là phần nằm ngoài khả năng điều chỉnh của robot (`docs/ai_improvement/WALK_VISION_PLAN.md:77`).
- Phần có thể giảm gồm khởi động Python, nạp SDK, chuyển ảnh qua ổ đĩa, chờ callback, hỏi trạng thái định kỳ và nạp lại mô hình depth.
- **S2** giữ tiến trình camera sẵn sàng. Chỉ mở camera sau khi có quyền. Ước tính chi phí chuẩn bị mỗi câu từ 150–600 ms xuống 10–50 ms, chưa tính thời gian SDK đọc ảnh.
- **S3** giữ hai phản hồi kỹ thuật của Realtime, nhưng người dùng chỉ nghe một câu trả lời. Mục tiêu giảm phần chờ sau khi có ảnh xuống dưới 50 ms trước khi yêu cầu phản hồi tiếp theo.
- **S4** bỏ hai lần khởi động chương trình xử lý cho mỗi góc nhìn. Chi phí khởi động đã biết khoảng 460 ms trên máy train, mục tiêu dưới 50 ms khi tiến trình đã sẵn sàng.
- Thay vòng hỏi trạng thái 200 ms bằng thông báo khi tác vụ kết thúc. Ước tính giảm trung bình khoảng 100 ms.
- Với lệnh đi tới vật, dùng lại lần nạp depth của T4 trong cùng tác vụ. Mức tiết kiệm và bộ nhớ GPU trên Jetson chưa biết.
- Các con số dự kiến là mục tiêu kỹ thuật, chưa phải kết quả đo trên robot. Mọi đường mới mặc định tắt.
- D25 giữ nguyên. Không chụp trước theo từ khóa, không dùng ảnh tìm kiếm cũ để cấp quyền di chuyển.

## 2. Luồng hiện tại từng bước

### Quy ước đường dẫn và số liệu

Các đường dẫn rút gọn dưới đây tính từ thư mục gốc dự án.

| Ký hiệu | Thư mục |
|---|---|
| `V` | `voice/hb_voice` |
| `R` | `assistant/runtime/r1_assistant` |
| `A` | `assistant/app` |
| `G` | `assistant/app/experiments/r1_object_grounding` |
| `P2` | `G/p2_bbox_baseline` |
| `P4` | `G/p4_search` |
| `P5` | `G/p5_voice_search` |
| `P6` | `G/p6_robot_local` |
| `C` | `assistant/app/experiments/r1_target_control` |
| `L` | `test/ai_lab` |

**Bản chạy thực tế** nằm trong `assistant/app`. Service dùng `app_root`, agent chạy `app_root/agent/robot_agent.py`, còn tìm kiếm nạp `experiments.r1_object_grounding.p5_voice_search.server` (`R/deploy.py:230-242`, `R/backends.py:196-212`). `object_search/.venv` cung cấp trình thông dịch tìm kiếm. Điều này không có nghĩa mã nguồn trong `object_search/` là bản đang được gọi (`assistant/config/robot.json:11-25`).

Hai số 300 ms và 160 ms là số đo khởi động trên máy train do chủ dự án cung cấp. Snapshot xác nhận vị trí tạo hai tiến trình tại `P4/backends.py:139-154` và `C/pipeline.py:109-113,163-164`, chưa có số đo tương ứng trên Jetson.

### 2.1. Hỏi về hình ảnh

| Bước | Mã hiện tại | Ai chịu thời gian | Quan hệ thực hiện | Thời gian đã biết |
|---|---|---|---|---|
| 1. Người dùng ngừng nói | `V/app.py:93-100,702-715` | Robot và OpenAI | Nhấn để nói phải đẩy hết âm thanh trước commit. Rảnh tay dùng phát hiện kết thúc của server | Chưa đo riêng, thuộc phạm vi T2 |
| 2. Commit âm thanh | `V/app.py:123-146,175-192` | OpenAI, mạng | Nhận `speech_stopped`, `committed` qua WebSocket | Chưa đo |
| 3. Phản hồi 1 quyết định gọi tool | `V/app.py:150-159,213-220` | OpenAI | Sau commit. Server tự tạo phản hồi khi rảnh tay | Chưa đo |
| 4. Xác nhận lời nói và quyền | `V/app.py:199-202,316-317,335`, `V/camera_consent.py:265-301,320-343` | Cả hai | Transcript có thể tới trước hoặc sau tool. Handler chờ nếu chưa có | Giới hạn chờ 3 giây, TTL 60 giây tại `V/camera_consent.py:172-173` |
| 5. Kiểm tra bổ sung của assistant | `R/voice.py:42-78,219-235,277-284` | Robot | Sau lớp quyền bên ngoài. Có thể chờ transcript qua vòng lặp | Ngủ 50 ms mỗi vòng, tối đa 3 giây |
| 6. Xếp hàng và chiếm camera | `V/vision_tools.py:172-208`, `R/voice.py:236-257`, `R/service.py:332-368` | Robot | Tuần tự. Khóa asyncio, lease HTTP rồi `flock` | Chưa đo. Lease cấu hình 15 giây |
| 7. Chạy chương trình chụp | `V/vision_tools.py:319-365` | Robot | Tạo thư mục tạm, mở Python, đợi tiến trình thoát | Chưa đo trên Jetson |
| 8. Đọc JPEG và kiểm tra | `V/vision_tools.py:361-380` | Robot | Tìm đúng một file, đọc bytes, kiểm tra kích thước, JPEG và SHA | Chưa đo |
| 9. Đính ảnh | `V/vision_tools.py:250-282` | Robot và mạng | Base64 một lần, kiểm tra permit, gửi `conversation.item.create` với `input_image` | Chưa đo |
| 10. Trả kết quả tool | `V/vision_tools.py:283-317`, `V/app.py:223-245` | Robot và Pipecat | Gọi `result_callback`. Aggregator có cơ chế trì hoãn kết quả đến khi audio dừng | Chưa biết mức chờ thực tế |
| 11. Phản hồi 2 đọc ảnh | `V/gesture_response.py:50-72`, `V/app.py:213-220` | OpenAI | Sau kết quả tool. Guard tắt sau khi nhận biết tool để phản hồi sau có thể phát sớm | Chưa đo. Không áp số P03 vào Realtime |
| 12. Tạo tiếng nói | `V/app.py:247-263,646-647`, `V/tts.py:15-43,67-85,102-116` | Robot và ElevenLabs nếu dùng TTS ngoài | Có thể chạy khi văn bản vẫn đang về | Đã có tùy chọn đọc vế đầu. Mặc định `sentence` tại `V/config.py:216-218` |
| 13. Phát âm thanh | `V/output.py:238-249,351-423` | Robot | Chuẩn bị tiến trình phát, ghi PCM và `drain()` | Chưa đo tới thời điểm loa thực sự phát |

**Giới hạn của snapshot.** Probe được cấu hình tại `/home/unitree/Foundation_Unitree/tools/r1_video_rpc_probe.py` (`V/config.py:18-20`, `V/vision_tools.py:98-101`). Không tìm thấy nguồn chương trình này trong snapshot. File `L/vision/probe_stub.py:1-19` chỉ giả lập chương trình bằng cách sao chép JPEG và ngủ theo cấu hình. Không được dùng thời gian của stub để kết luận chi phí nạp DDS thật.

Có thể tham khảo cách gọi SDK có trong `A/agent/capture_observation.py:21-52`. File này khởi tạo DDS, đăng ký LowState, tạo `VideoClient`, gọi `Init()` rồi `GetImageSample()`. Đây là chương trình chụp của tìm vật, chưa chứng minh được hành vi nội bộ của probe thoại.

### 2.2. Tìm đồ vật và đi tới vật

| Bước | Mã hiện tại | Ai chịu thời gian | Quan hệ thực hiện | Thời gian đã biết |
|---|---|---|---|---|
| 1. Nhận tool tìm hoặc đi tới vật | `V/camera_consent.py:25-26,303-343`, `R/voice.py:150-189` | Robot | Kiểm quyền rồi POST `/tasks` | Chưa đo |
| 2. Nhận tác vụ | `R/service.py:144-223` | Robot | Kiểm tra tác vụ đang chạy, lưu admission, chạy thread | Chưa đo |
| 3. Thoại đợi kết quả | `R/voice.py:159-168` | Robot | Song song với tác vụ, gọi `/status` rồi ngủ | 200 ms mỗi vòng, giới hạn 320 giây |
| 4. T4 kiểm tra đầu vào khi thực thi approach | `R/service.py:225-239`, `R/backends.py:50-55`, `P6/runtime.py:281-299` | Robot | Trước tìm và quay. Shadow bỏ qua bước kiểm tra thực thi này | Chưa đo |
| 5. Nạp depth lần đầu | `P6/runtime.py:202-228,233-275,277-296` | Robot, GPU | Sensor và tiến trình kiểm tra chạy song song. Engine đóng sau kiểm tra | Nhớ kết quả thành công 600 giây. Chưa đo thời gian nạp |
| 6. Khởi động tìm kiếm | `R/backends.py:196-213`, `P5/server.py:72-76,101-145` | Robot | Giữ `flock`, tạo tiến trình P4 cho tác vụ | Chưa đo. P5 đợi tối đa 230 giây trước quy trình hủy |
| 7. Liên lạc agent | `P4/run.py:75-84`, `P4/backends.py:88-100`, `G/p6_onboard/local_bridge.py:11-39` | Robot | Python gọi socket loopback trực tiếp | Đã tránh tạo tiến trình cho từng RPC |
| 8. Quay đầu và chờ ổn định | `P4/search.py:77-108,196-217`, `P4/config.json:2-37` | Robot, cơ khí | Từng góc tuần tự, có thể chồng lên xử lý ảnh trước | +25°, −25°. Ba mẫu mới liên tiếp, kiểm tra mỗi 50 ms, tối đa 12 giây |
| 9. Chụp ảnh kèm tư thế | `A/agent/robot_agent.py:223-243`, `A/agent/capture_observation.py:39-63` | Robot | Tạo tiến trình Python và thư mục cho từng ảnh. Có thể thử lại khi JPEG lỗi | Tối đa ba lần, timeout tiến trình 10 giây/lần |
| 10. Chạy pipeline | `P4/backends.py:139-165` | Robot | Một tiến trình cho mỗi ảnh | Đã đo khoảng 300 ms khởi động trên máy train |
| 11. Chạy bbox và chuẩn bị ảnh | `C/pipeline.py:137-165`, `P2/run.py:52-110` | Robot | Pipeline sao chép ảnh, tạo tiến trình bbox, lưu PNG và ảnh gửi API | Đã đo khoảng 160 ms khởi động bbox trên máy train |
| 12. Nhận diện vật | `A/ai_modules/vision/openai_grounding.py:214-240`, `P2/run.py:109-112` | OpenAI và mạng | Tối đa hai yêu cầu đồng thời qua P4 | P50 2,72 giây, P95 3,52 giây theo P03 |
| 13. Kiểm tra và chọn | `P4/search.py:165-240,304-329`, `C/pipeline.py:36-65,173-190` | Robot | Thu kết quả theo thứ tự chụp. Đợi các việc đã gửi kết thúc, ưu tiên hỏi lại khi mơ hồ | Chưa đo |
| 14. Quay thân nếu cần | `P4/config.json:7-14`, `P4/run.py:44-50`, `assistant/config/robot.json:22-31` | Robot | Sau vòng quét đầu | P4 gốc có 55°, 110°, 165°, 220°, 275°. Cấu hình assistant giới hạn một bước 180° khi bật tìm kiếm tương ứng |
| 15. Chỉ tay hoặc hướng người về vật | `P4/search.py:242-287`, `R/backends.py:72-96` | Robot | Tìm thông thường gọi `point_or_recenter`. Approach dùng `face_target` và nhả search owner | Chưa đo |
| 16. Khởi động P6 sau khi hướng về vật | `R/backends.py:124-151`, `P6/runtime.py:514-533` | Robot, GPU | Tạo worker mới, đợi GPU sẵn sàng rồi mới mở sensor lấy ảnh đầu | Engine nạp và warm-up lần thứ hai tại `P6/runtime.py:316-322` |
| 17. Nhận diện lại và cấp quyền đi | `P6/runtime.py:533-552,506-512`, `R/service.py:240-258` | Cả hai | Lấy ảnh mới, grounding mới, kiểm tra điểm đo và admission | Chưa đo riêng |
| 18. Theo dõi và di chuyển | `P6/runtime.py:130-141,334-404`, `R/backends.py:144-185` | Robot | Tracking và depth có thể song song. Có vòng tìm lại vật nếu mất mục tiêu | Giữ nguyên giới hạn và điều kiện an toàn của T4/T5 |

`assistant/config/robot.json:2-7` đang đặt `mode=shadow`. Luồng tìm rồi hướng người trước khi đi chỉ chạy khi `execute` và `approach_search` cùng bật (`R/backends.py:132-143`). Các bài thử giả phải chạy cả hai chế độ, tuyệt đối không đổi cấu hình triển khai thành `execute`.

## 3. Kiến trúc đích

### 3.1. Tiến trình và vòng đời

```text
Voice service — voice/.venv, Python >= 3.11, sống suốt phiên
│
├── Realtime WebSocket
│   ├── response 1 → tool call → CameraConsent → permit của lượt
│   └── image item → function output → đúng một response 2
│                                            └── TTS → loa
│
├── Camera worker — /usr/bin/python3, Python 3.8
│   ├── sống cùng voice, chỉ nạp thư viện và DDS khi rảnh
│   ├── nhận quyền đọc qua Unix socket riêng
│   └── trả JPEG trong bộ nhớ
│
└── HTTP loopback → Assistant service — approach_python
    │
    ├── Coordinator → thông báo khi task kết thúc
    │
    ├── P5 → P4 — search_python, sống trong một lượt tìm
    │   ├── hai worker xử lý ảnh được nạp trước
    │   │   └── pipeline → bbox → OpenAI giả/thật
    │   └── Agent socket → robot_agent.py — Python 3.8
    │                       └── chụp kèm LowState như hiện tại
    │
    └── Approach
        ├── T4 → worker depth nạp một lần cho tác vụ
        ├── P4 tìm và quay về vật → nhả quyền
        └── P6 dùng lại worker depth → ảnh mới → admission → đi
```

Ranh giới Python lấy theo `voice/pyproject.toml:5-7`, `R/deploy.py:230-242`, `assistant/config/robot.json:16-20`, `P6/runtime.py:63-71`. Không nhập SDK camera vào venv thoại. Không nạp TensorRT vào process điều phối hoặc process P4.

Bản đầu không gộp camera thoại với camera tìm vật. Tìm vật cần LowState gần thời điểm RPC, tư thế thân và kiểm tra eo (`A/agent/robot_agent.py:223-243`). Dùng lại JPEG thoại sẽ làm mất các bằng chứng này.

### 3.2. Giao thức camera đề xuất

Dùng `socket.socketpair(AF_UNIX, SOCK_STREAM)` riêng giữa voice và worker. Truyền đầu socket cho tiến trình con bằng `pass_fds`. Không mở cổng TCP hay tạo socket có tên công khai.

Mỗi bản tin gồm số nguyên 4 byte big-endian chỉ độ dài JSON, JSON UTF-8 tối đa 4.096 byte, sau đó đúng `jpeg_bytes` byte nhị phân nếu là kết quả thành công.

| Bản tin | Các trường bắt buộc |
|---|---|
| Khởi động | `{"v":1,"op":"warm","generation":1,"interface":"eth10","domain":0}` |
| Sẵn sàng | `{"v":1,"op":"ready","generation":1,"pid":123,"ready_ns":123456}` |
| Đọc ảnh | `{"v":1,"op":"read","generation":1,"request_id":"uuid","turn_id":12,"permit_id":"uuid","lease_id":"task-id","deadline_ns":123456,"timeout_ms":500,"attempts":1,"max_bytes":2000000}` |
| Hủy | `{"v":1,"op":"cancel","generation":1,"request_id":"uuid","permit_id":"uuid"}` |
| Thành công | `{"v":1,"op":"frame","generation":1,"request_id":"uuid","turn_id":12,"permit_id":"uuid","rpc_begin_ns":123,"rpc_end_ns":456,"jpeg_bytes":12345,"sha256":"64-hex"}` |
| Thất bại | `{"v":1,"op":"error","generation":1,"request_id":"uuid","code":"timeout","jpeg_bytes":0}` |
| Tắt | `{"v":1,"op":"shutdown","generation":1}` |

Các giá trị minh họa không phải cấu hình mặc định. `code` chỉ nhận `busy`, `cancelled`, `expired`, `timeout`, `invalid_jpeg`, `oversize`, `sdk_error`, `protocol_error`.

Mọi thời điểm dùng `time.monotonic_ns()` trên cùng máy. `generation` tăng khi đổi worker. Không tái sử dụng `request_id` hoặc `permit_id`.

### 3.3. Quyền, khóa và trạng thái camera

D25 quy định chỉ mở camera sau khi model gọi tool và lời nói của lượt cho phép (`docs/ai_improvement/DECISIONS.md:29`).

| Trạng thái | Được phép | Chuyển tiếp |
|---|---|---|
| `COLD` | Chưa có process | Khởi động thành công sang `WARM`, lỗi sang `FAILED` |
| `WARM` | Import SDK và khởi tạo DDS chung. Không tạo `VideoClient`, không đăng ký luồng ảnh, không đọc ảnh | Có yêu cầu hợp lệ và đầy đủ khóa mới sang `READING` |
| `READING` | Tạo client, gọi `Init()`, đọc đúng yêu cầu được cấp quyền | Thành công về `WARM`. Hủy sang `CANCELLED`. Lỗi nghiêm trọng sang `FAILED` |
| `CANCELLED` | Không đọc thêm, không trả ảnh cho model. Chờ RPC đang chạy kết thúc hoặc thu hồi process | Xác nhận không còn RPC mới về `WARM` hoặc `COLD` |
| `FAILED` | Từ chối yêu cầu mới | Đóng socket, thu hồi process, tăng generation. Thử khởi động lại ở lượt sau |

Giữ thứ tự khóa hiện tại của overlay tại `R/voice.py:236-257`. Hàng đợi và permit vẫn do `V/vision_tools.py:162-208` quản lý.

Thứ tự bắt buộc cho đường mới gồm nhận permit, vào hàng đợi, lấy lease `/camera/acquire`, chiếm `flock`, kiểm tra permit lần cuối khi gửi yêu cầu đọc, đợi RPC kết thúc, nhả khóa rồi trả lease.

Voice chuyển bản sao FD đang giữ `flock` cho worker bằng `SCM_RIGHTS` cùng yêu cầu đọc. Worker giữ FD trong suốt RPC và đóng sau khi kết thúc. Nhờ vậy nếu voice chết, khóa vẫn bảo vệ camera cho tới khi worker dừng. Không gọi `LOCK_UN` trên FD dùng chung trước khi worker kết thúc.

Dùng một vùng nhớ chia sẻ nhỏ cho trạng thái permit của yêu cầu đang chạy. Parent ghi trạng thái thu hồi ngay khi `revoke()`. Worker kiểm tra trước khởi tạo client và trước mỗi lần đọc. Đồng bộ quyết định bắt đầu đọc với thu hồi bằng khóa liên tiến trình riêng, chỉ giữ trong lúc xác nhận quyền bắt đầu. RPC đã được cấp quyền và đang chạy được phép kết thúc, kết quả sau thu hồi phải bị bỏ.

Ảnh chỉ hợp lệ khi khớp generation, request, lượt và permit, có `rpc_begin_ns` sau cấp quyền, `rpc_end_ns` không nằm trong tương lai, chưa vượt giới hạn tuổi, SHA và JPEG đúng. Kiểm tra lại ngay trước gửi WebSocket.

Không thể xác nhận tuổi thật của ảnh trong bộ đệm phần cứng chỉ từ thời gian RPC. Ghi rõ giới hạn này trong báo cáo robot. Với tìm vật và di chuyển, tiếp tục dùng timestamp gốc và tư thế của đường P4/P6.

### 3.4. Giao thức xử lý tìm kiếm và depth

Worker tìm vật nhận JSON qua `multiprocessing.Connection` được tạo trong P4. Không nhận câu lệnh shell tùy ý.

```json
{
  "v": 1,
  "op": "process_view",
  "task_id": "uuid",
  "view_id": 1,
  "capture_dir": "/tmp/r1_p4_capture_...",
  "output_dir": "/.../view_001",
  "query": "cái cốc đỏ",
  "capture_sha256": "64-hex",
  "captured_at_s": 123.45,
  "deadline_ns": 123456789
}
```

Kết quả gồm `v`, `op="view_result"`, `task_id`, `view_id`, `ok`, `output_dir`, `capture_sha256`, `started_ns`, `finished_ns`, `error_code`. Giữ nguyên các file bằng chứng mà `P4/backends.py:155-190` và `C/pipeline.py:44-65` đang đọc.

Worker depth chỉ sống trong một tác vụ approach. Bản tin điều khiển gồm `v`, `op`, `task_id`, `generation`, `engine_key`, `deadline_ns`. `op` nhận `probe`, `park`, `track`, `stop`. Kết quả gồm `v`, `op`, `task_id`, `generation`, `ok`, `ready_ns`, `valid_pixels`, `source_ns`, `error_code`. Dữ liệu ảnh, tư thế, seed và observation dùng `LatestSlot` như `P6/runtime.py:519`. Không truyền ảnh cũ từ giai đoạn `probe` sang `track`.

## 4. Công việc giao cho từng phiên agent

### Quy định chung cho mọi phiên

**Phạm vi cấm chung F** gồm `EXPORT.json`, toàn bộ `object_search/`, controller C++, `A/ai_modules/navigation/visual_segments.py`, `L/mujoco_loop/`, file của agent khác và mọi file ngoài danh sách được giao. Không thay đổi prompt nhận diện, điều kiện từ chối, giới hạn động cơ hoặc chuẩn admission.

Mỗi phiên tạo một file kiểm thử riêng tại `L/tests/test_speed_<id>.py`. ID viết thường. Không sửa bài kiểm thử cũ để làm cho kết quả mới đạt.

Mọi tính năng mới có khóa cấu hình mặc định tắt. Giá trị sai kiểu hoặc ngoài giới hạn phải gây lỗi cấu hình trước khi sử dụng camera hay động cơ. Không dựa vào phép chuyển `bool("false")`.

Lệnh chung chạy từ gốc dự án trên Linux, dùng môi trường thoại theo `L/README.md:7-10`.

```bash
export PY="$HOME/workspace/hb-assets/environments/voice/bin/python"
export HB_RUN="$(mktemp -d)"
export PYTHONDONTWRITEBYTECODE=1
unset OPENAI_API_KEY ELEVENLABS_API_KEY
export PYTHONPATH="$PWD/voice:$PWD/assistant/runtime:$PWD/assistant/app"

suite() {
  "$PY" -m pytest -q -p no:cacheprovider \
    voice/tests integration/tests test/ai_lab/tests
}

speed_test() {
  "$PY" -m pytest -q -p no:cacheprovider \
    "test/ai_lab/tests/test_speed_$1.py"
}
```

Mỗi phiên chạy lệnh riêng ghi dưới đây và `suite`. Nếu môi trường thiếu dữ liệu nhị phân, ghi chính xác test nào bị chặn, chạy lại trên môi trường có tài sản chuẩn trước khi hợp nhất. Không ghi nhận test bị bỏ qua là đạt.

**Báo cáo chung B** gồm danh sách file, SHA phiên bản, cấu hình trước/sau, số ca đạt và lỗi, P50/P95 từng công đoạn, số lần gọi provider, số lần tạo process, số ảnh bị loại, thời gian hủy, kết quả chạy đường cũ và lệnh tái lập. Không ghi JPEG, khóa API hoặc toàn bộ transcript vào log hiệu năng.

### S1a. Dựng máy chủ giả và phép đo chi phí nội bộ

**Agent — Sonnet high.** Công việc độc lập, có giao thức và công thức đo xác định.

**File tạo:** `L/speed/__init__.py`, `L/speed/fakes.py`, `L/speed/metrics.py`, `L/speed/bench.py`, `L/tests/test_speed_s1a.py`.

**Cấm:** F và toàn bộ mã sản phẩm. Chỉ đọc `L/drivers.py:176-318,682-786,832-892`, `L/replay.py:36-97`, `L/live_voice.py:64-115,298-345,608-658`.

**Giao diện mới**

```python
class DelayProfile:
    # Mọi trường là int, đơn vị ms, khoảng 0..30000.
    commit_ms = 50
    transcript_ms = 80
    tool_ms = 200
    answer_ms = 400
    grounding_ms = 500
    tts_ms = 150
    sdk_init_ms = 250
    camera_rpc_ms = 80
    head_settle_ms = 300
    depth_load_ms = 800
    depth_infer_ms = 30

class FakeProvider:
    async def start(self, profile, script): ...
    async def close(self): ...

def mark(trace_id, stage, edge, *, provider=False, **fields): ...
def summarize(spans, start_ns, end_ns): ...
```

Các giá trị trên là giả định phục vụ kiểm thử. Không dùng chúng làm dự báo thời gian thật.

1. Tạo HTTP `/v1/responses`, WebSocket Realtime và transport TTS giả trên `127.0.0.1` với cổng do hệ điều hành chọn.
2. Realtime giả phải phát được transcript trước hoặc sau tool, `response.done`, các delta văn bản, kết quả lỗi, hủy và mất kết nối. Chỉ sinh câu trả lời ảnh sau khi nhận đủ ảnh và kết quả đúng `call_id`.
3. Tạo SDK giả cho `ChannelFactoryInitialize`, `VideoClient.Init`, `GetImageSample`, LowState, TensorRT và owner. Từng đối tượng ghi số lần gọi và thời điểm. Sinh JPEG bằng Pillow trong thư mục test.
4. Chặn kết nối ra ngoài loopback trong tiến trình test và mọi process con. Chỉ tiêm transport giả từ harness, không tạo đường đổi endpoint tùy ý trong cấu hình robot.
5. Dùng đồng hồ thật cho benchmark. Replay logic tiếp tục dùng đồng hồ xác định như hệ thống kiểm thử hiện có.
6. Mỗi sự kiện ghi `trace_id`, `task_id`, `turn_id`, `view_id`, `stage`, `edge`, `monotonic_ns`, `pid`, `provider`, `status`. ID không áp dụng ghi `null`.
7. Tính thời gian nội bộ theo công thức dưới đây.

```text
total_ms = (end_ns - start_ns) / 1e6

fake_provider_ms =
    độ dài hợp các khoảng provider giả đang xử lý
    nằm trong cửa sổ [start_ns, end_ns]

own_ms = total_ms - fake_provider_ms
```

Không cộng hai khoảng provider chồng nhau. SDK giả, thời gian cơ khí giả và depth giả thuộc `own_ms`. Báo cáo thêm `software_ms` sau khi trừ hợp các khoảng thiết bị giả để phân biệt chi phí Python với thời gian phần cứng. Không dùng `software_ms` thay tiêu chí chính.

**Kiểm thử**

- `test_union_overlapping_requests` — hai yêu cầu 500 ms chồng 300 ms phải trừ đúng 700 ms.
- `test_provider_delay_invariance` — tăng độ trễ provider từ 100 lên 600 ms giữ nguyên chi phí nội bộ của luồng tuần tự.
- `test_network_is_loopback_only` — mọi truy cập ngoài loopback bị chặn.
- `test_fake_sdk_never_reads_without_request` — khởi tạo SDK không làm tăng số lần đọc.

**Lệnh**

```bash
speed_test s1a
"$PY" test/ai_lab/replay.py --out "$HB_RUN/replay"
```

**Đạt khi** sai số phép tính tổng hợp dưới 1 ms trên dữ liệu dựng sẵn, P50 `own_ms` của ca tuần tự chênh không quá 15 ms giữa hai mức delay qua 30 cặp, không có truy cập mạng thật.

**Dừng và quay lui** nếu không ghi được mốc provider bắt đầu hoặc kết thúc. Đánh dấu mẫu lỗi, không thay thời gian thật bằng giá trị delay cấu hình.

**Báo cáo:** B và bảng phân biệt thời gian giả, phần mềm, provider.

### S1b. Đặt mốc đo vào đường chạy thật

**Agent — Sonnet high.** Cần bám đúng các điểm gửi, nhận và phát âm thanh.

**File sửa:** `V/latency.py::TurnLatencyTracker`, `V/vision_tools.py::inspect_camera,_capture_frame`, `V/app.py::ServerTurnRealtimeLLMService`, `V/tts.py::_send_text,append_to_audio_context`, `V/output.py::_write_audio_locked`. Tạo `L/speed/voice_adapter.py`, `L/tests/test_speed_s1b.py`.

**Cấm:** F, `V/input.py`, các nhánh quyết định kết thúc lượt của T2. Chờ T2 bàn giao `V/app.py`.

**Giao diện**

```python
def trace_stage(self, name: str, *, edge: str = "point",
                call_id: str | None = None, **fields) -> None: ...
```

`HB_SPEED_TRACE=0|1`, mặc định `0`. `HB_SPEED_TRACE_DIR` phải là đường dẫn tuyệt đối khi bật.

1. Giữ nguyên các mốc tại `V/latency.py:92-136`. Bổ sung ID độc lập cho từng lượt và tool.
2. Ghi các mốc `speech_end`, `release`, `commit_sent`, `committed`, `transcript_final`, `response1_tool`, `consent_granted`, `lease_acquired`, `capture_begin`, `capture_end`, `image_sent`, `callback_begin`, `callback_end`, `function_output_sent`, `response2_create`, `response2_first_text`, `tts_text`, `pcm_received`, `pcm_written`.
3. Quan sát bản tin WebSocket thực sự phát ra. Không suy luận `function_output_sent` từ lúc callback trả về. Dùng cách quan sát tương tự `L/live_voice.py:633-658`.
4. Đặt `pcm_written` sau `stdin.drain()` tại `V/output.py:423`. Giữ riêng `turn_to_first_audio_ms` hiện có tại `V/output.py:249`.
5. Ghi JSONL qua hàng đợi giới hạn 2.048 sự kiện, thread ghi riêng. Khi đầy, tăng `dropped_events`, không chặn audio.
6. Đo đường cũ với fake probe có delay khởi tạo và RPC tách biệt. Không đổi CLI cũ.

**Kiểm thử:** `test_first_turn_one_commit`, `test_trace_tool_output_on_wire`, `test_trace_cancelled_turn_isolated`, `test_trace_off_identical_events`. Kiểm tra đúng thứ tự, không trộn lượt, không thêm request khi bật đo.

**Lệnh**

```bash
speed_test s1b
"$PY" test/ai_lab/speed/bench.py voice --variant legacy \
  --pairs 50 --out "$HB_RUN/s1b"
```

**Đạt khi** 50/50 lượt thành công có đủ mốc bắt buộc, không mất sự kiện, chi phí bổ sung P95 dưới 10 ms. Chạy cả PTT và rảnh tay.

**Dừng** nếu việc đo làm thay đổi thứ tự bản tin hoặc số phản hồi. Giữ bộ đo bên ngoài S1a, tắt trace sản phẩm.

**Báo cáo:** B, biểu đồ thời gian từng lượt và số lần callback phải đợi audio trước.

### S2a. Tạo camera worker Python 3.8, chưa nối với thoại

**Agent — Sonnet xhigh.** Phần khó nằm ở quyền đọc, IPC, hủy và giải phóng khóa khi process chết.

**File tạo:** `V/camera_worker.py::main,warm,read_frame,serve`, `V/camera_ipc.py::send_packet,recv_packet`, `V/camera_client.py::CameraWorkerClient`, `L/tests/test_speed_s2a.py`.

**Cấm:** F, toàn bộ controller thoại hiện tại và mã assistant. Không dùng cú pháp chỉ có ở Python 3.9 trở lên trong hai file worker và IPC.

**Giao diện**

```python
class CameraWorkerClient:
    def start(self) -> None: ...
    def read(self, permit, lease_fd: int, lease_id: str,
             turn_id: int, deadline_ns: int) -> CameraCapture: ...
    def cancel(self, permit_id: str) -> None: ...
    def close(self) -> None: ...
```

Dùng bản tin mục 3.2. Cấu hình nội bộ `warm_timeout_ms=5000` trong `[500,15000]`, `kill_grace_ms=250` trong `[50,1000]`, `frame_max_age_ms=1000` trong `[200,3000]`.

1. Chạy `camera_python -u camera_worker.py --fd N`. Không dùng `-m hb_voice` hoặc import Pipecat trong worker.
2. Khởi tạo DDS khi nhận `warm`, không gọi API camera. Chuyển lỗi import thành `sdk_error`.
3. Chỉ nhận tối đa một `read` đang hoạt động. Kiểm tra kiểu, số byte, hạn chót, ID và FD trước khi gọi `VideoClient`.
4. Đọc JPEG theo mẫu SDK tại `A/agent/capture_observation.py:47-52`. Đóng client sau mỗi yêu cầu theo API SDK đã xác minh. Nếu SDK không hỗ trợ đóng an toàn, chặn triển khai robot và tiếp tục đo giả.
5. Mỗi lần thử lại kiểm tra thu hồi và hạn chót. Không trả JPEG bị thiếu byte hoặc quá hạn.
6. Khi socket đóng, dừng nhận việc, hoàn thành hoặc hủy RPC, đóng FD và thoát. Parent timeout phải terminate, đợi grace, kill nếu cần rồi `wait()`.
7. Sau lỗi process, không tự chụp lại trong cùng lượt. Cho phép tối đa một lần khởi động lại ở lượt mới. Ba lỗi liên tiếp trong 60 giây khóa đường mới tới khi khởi động lại voice.

**Kiểm thử**

- `test_warm_has_zero_video_calls` — 200 lần warm và hủy, không tạo client camera.
- `test_revoke_before_read` — quyền bị thu hồi trước khi bắt đầu, số lần đọc bằng 0.
- `test_cancel_during_rpc` — RPC đang chạy không dẫn đến gửi ảnh hoặc đọc lần hai.
- `test_parent_death_keeps_flock` — process khác không lấy được khóa khi worker còn RPC.
- `test_worker_crash_generation`, `test_malformed_packet`, `test_expired_frame` — loại toàn bộ bản tin sai hoặc cũ.
- `test_python38_worker_syntax` — parse bằng Python 3.8 trong môi trường kiểm thử riêng.

**Lệnh**

```bash
speed_test s2a
python3.8 -m py_compile voice/hb_voice/camera_worker.py \
  voice/hb_voice/camera_ipc.py
```

**Đạt khi** 200/200 ca quyền và lỗi đúng, không còn process con hoặc FD rò sau 100 lần khởi động/tắt. Với SDK giả đọc 80 ms và JPEG 512 KiB, P95 từ gửi `read` đến nhận bytes dưới 130 ms sau warm.

**Dừng** nếu worker phải mở camera để warm hoặc không giữ được khóa khi parent chết. Giữ `COLD`, không tích hợp.

**Báo cáo:** B, số lần gọi từng API SDK, thời gian warm riêng và bằng chứng tương thích Python 3.8.

### S2b. Nối worker vào tool thoại và overlay assistant

**Agent — Sonnet xhigh.** Cần bảo toàn hai lớp kiểm quyền và quyền sở hữu camera của assistant.

**File sửa:** `V/config.py::VoiceConfig`, hàm đọc cấu hình tại `V/config.py:333-348,439-445`, `V/app.py::run_bot`, `V/vision_tools.py::_Permit,VisionToolController`, `R/voice.py::install` trong hàm `capture`. Tạo `L/tests/test_speed_s2b.py`.

**Cấm:** F, `V/camera_consent.py`, `R/service.py`, mã P4/P6. Chờ S2a và T2 bàn giao.

**Cấu hình mới trong `camera`**

| Khóa | Mặc định | Giá trị |
|---|---:|---|
| `worker_enabled` | `false` | Boolean |
| `worker_warm_timeout_ms` | 5000 | 500–15000 |
| `worker_kill_grace_ms` | 250 | 50–1000 |
| `worker_frame_max_age_ms` | 1000 | 200–3000 |

Giữ giới hạn `capture_timeout_s`, `attempts`, `process_timeout_s`, `max_jpeg_bytes` tại `V/config.py:339-348`.

```python
def _capture_authorized(self, permit, *, lease_fd, lease_id): ...
def _Permit.authorize_read(self, dispatch): ...
async def start_camera_worker(self): ...
async def close_camera_worker(self): ...
```

1. Cấp `permit_id` mới khi tạo `_Permit`. Liên kết permit với lượt đã được `hold_permit()` xác nhận tại `V/vision_tools.py:162-170`.
2. Khi bật, khởi động worker bằng task nền lúc `run_bot` đã tạo controller. Không đợi worker để kết nối Realtime. Đóng tại `finally` quanh runner (`V/app.py:885-890`).
3. Giữ `CameraConsent.gate()` và lớp `gated()` của overlay. Không chuyển kiểm quyền sang transcript observer.
4. Sau khi `_capture_serialized` lấy đủ khóa, truyền FD và lease ID xuống `_capture_authorized`. Bản không có overlay chỉ bật worker nếu lấy được khóa độc quyền tương đương. Thiếu khóa thì từ chối đường mới.
5. Giữ `asyncio.shield` và task sở hữu camera tại `V/vision_tools.py:172-224`. Khi hủy, thu hồi permit ngay nhưng chỉ nhả khóa khi worker đã dừng đọc.
6. Nhận JPEG bytes, trả `CameraCapture` như `V/vision_tools.py:50-56`, đặt `subprocess_ms=0` cho lần warm và ghi riêng `worker_ipc_ms`.
7. Nếu worker không sẵn sàng trước khi gửi `read`, cho phép dùng probe cũ sau khi kiểm tra lại permit. Nếu đã gửi `read`, tuyệt đối không chạy probe dự phòng trong cùng lượt.
8. Không gọi `prefetch()` trên đường mới. Đường tắt cờ giữ nguyên toàn bộ mã cũ.

**Kiểm thử:** `test_worker_overlay_exclusive`, `test_worker_without_overlay_fails_closed`, `test_worker_no_prefetch`, `test_barge_in_while_waiting_lease`, `test_no_image_after_revoke`, `test_old_probe_unchanged`, `test_worker_one_base64`. Chạy thêm test hiện hữu ở `voice/tests/test_hb_vision_capture.py`, đặc biệt tình huống overlay tại dòng 193.

**Lệnh**

```bash
speed_test s2b
"$PY" -m pytest -q voice/tests/test_hb_vision_capture.py
"$PY" test/ai_lab/speed/bench.py voice --variant legacy,worker \
  --pairs 100 --out "$HB_RUN/s2b"
```

**Đạt khi** 200 ca hỗn hợp không có lần chụp sai quyền, ảnh cũ hoặc hai RPC chồng nhau. Khi SDK giả khởi tạo 250 ms và đọc 80 ms, P95 chụp warm dưới 150 ms, P50 `own_ms` toàn lượt giảm ít nhất 150 ms so với đường cũ. Không tạo thư mục JPEG ở đường warm.

**Dừng** khi có bất kỳ lỗi quyền hoặc mất lease. Tắt `camera.worker_enabled`, chạy lại suite đường cũ.

**Báo cáo:** B, phân bố cold/warm riêng, số lần dùng probe dự phòng và lý do.

### S3a. Gửi ảnh và kết quả tool liên tiếp, chỉ tạo một phản hồi tiếp theo

**Agent — Sonnet xhigh.** Cần kiểm tra cách Pipecat quản lý function call, context và phản hồi đang hoạt động.

**File tạo:** `V/vision_reply.py::VisionReplyCoordinator`, `L/tests/test_speed_s3a.py`. Sửa `V/app.py::ServerTurnRealtimeLLMService,ToolResultSafeAssistantAggregator`, `V/vision_tools.py::inspect_camera`, `V/config.py::VoiceConfig`.

**Cấm:** F, `V/input.py`, `V/camera_consent.py`, `V/gesture_response.py`, mã Pipecat cài trong venv.

**Giao diện**

```python
async def complete_image_call(
    self, *, turn_id: int, call_id: str, permit,
    image_item, result: dict, result_callback
) -> None: ...

def invalidate_turn(self, turn_id: int) -> None: ...
```

`camera.direct_tool_reply=false`, Boolean. `camera.reply_timeout_ms=2000`, số nguyên `[250,5000]`.

1. Trước khi sửa, đọc mã Pipecat đúng phiên bản đang cài trong môi trường `voice/uv.lock`. Xác định nơi tạo `function_call_output`, `response.create` và nơi kết thúc function call trong context. Lưu tên hàm và phiên bản vào báo cáo. Snapshot chỉ xác nhận cơ chế trì hoãn tại `V/app.py:223-245`.
2. Đo đường cũ bằng S1b. Nếu từ `image_sent` đến yêu cầu tạo phản hồi tiếp theo đã dưới 100 ms ở P95 và không có phản hồi trùng, kết thúc phiên với test bảo vệ hành vi hiện tại. Không thêm đường gửi thủ công.
3. Nếu vượt ngưỡng, tạo coordinator cho duy nhất tool `inspect_camera`. Chỉ nhận một function call trong response 1 đã kết thúc và không có tool khác đang chờ.
4. Dùng đúng một nơi chịu trách nhiệm gửi ba bản tin theo thứ tự sau.

```text
conversation.item.create
  item.type = message
  item.role = user
  item.content = [{type: input_image, image_url: data:image/jpeg;base64,...,
                   detail: auto}]

conversation.item.create
  item.type = function_call_output
  item.call_id = call_id gốc
  item.output = JSON của result hiện tại

response.create
```

5. Dùng cùng `image_item` và chuỗi base64 đã tạo. Không nhúng JPEG vào `result`, không gửi lại transcript, không chờ server echo từng item.
6. Trong adapter Pipecat, hoàn tất callback phục vụ quản lý nội bộ với chế độ không yêu cầu model chạy lại. Lọc đúng output đã gửi theo `call_id` tại nơi chuyển context thành bản tin. Không lọc theo nội dung chuỗi. Không tắt callback toàn cục.
7. Nếu phiên bản Pipecat không cho phép tách cập nhật context và gửi phản hồi bằng điểm mở rộng kiểm thử được, dừng đường gửi thủ công. Giữ callback hiện tại, ghi lại chỗ chờ đã đo. Không sửa thư viện bên ngoài dự án.
8. Dùng khóa gửi của phiên, đánh dấu `NEW → IMAGE_SENT → OUTPUT_SENT → RESPONSE_REQUESTED → DONE`. Kiểm tra permit trước mỗi bước. Hủy hoặc mất kết nối chuyển `ABORTED`. Không phát lại ảnh sau khi không chắc server đã nhận.
9. Tool lỗi trước khi gửi ảnh dùng callback lỗi cũ. Lỗi giữa ba bản tin phải kết thúc turn và phục hồi phiên với context sạch trước lượt tiếp theo. Không gửi một `response.create` thứ hai để thử.

**Kiểm thử**

- `test_single_followup_wire_sequence` — đúng một ảnh, một output cùng `call_id`, một follow-up.
- `test_no_wait_for_bot_stopped` — giả lập callback trì hoãn 500 ms, đo thời điểm tạo phản hồi.
- `test_no_duplicate_after_context_update` — transcript hoặc context tới trễ không tạo phản hồi thêm.
- `test_cancel_between_image_and_output`, `test_disconnect_after_output` — không gửi tiếp, không dùng lại ảnh.
- `test_multitool_uses_legacy`, `test_first_turn_ptt_and_handsfree` — giữ nguyên các trường hợp ngoài phạm vi.

**Lệnh**

```bash
speed_test s3a
"$PY" test/ai_lab/speed/bench.py voice --variant worker,direct \
  --callback-delay-ms 500 --pairs 50 --out "$HB_RUN/s3a"
```

**Đạt khi** 100% lượt hợp lệ có đúng hai phản hồi kỹ thuật tính từ commit, chỉ một phản hồi trả lời ảnh. P95 từ gửi ảnh đến gửi `response.create` dưới 50 ms trên loopback. Ca callback trì hoãn phải giảm `own_ms` ít nhất 350 ms. Ca thường không được chậm thêm quá 20 ms ở P95.

**Dừng** ngay khi phát hiện gửi trùng hoặc rò ảnh giữa lượt. Tắt `camera.direct_tool_reply`.

**Báo cáo:** B, bản ghi thứ tự event đã bỏ dữ liệu nhạy cảm và phần thời gian thực sự loại bỏ so với callback cũ.

### S3b. Cho người dùng nghe vế trả lời đầu sớm hơn

**Agent — Sonnet high.** Đã có bộ chia vế, chỉ cần áp dụng đúng phạm vi và đo.

**File sửa:** `V/tts.py::FirstClauseAggregator,ResilientElevenLabsTTSService`, `V/app.py::_create_external_tts,run_bot`, `V/config.py::VoiceConfig`. Tạo `L/tests/test_speed_s3b.py`.

**Cấm:** F, chính sách guard của `V/gesture_response.py`, prompt chung, giọng nói và cấu hình tốc độ đọc.

**Cấu hình:** `tts.vision_first_chunk="inherit"` nhận `inherit|sentence|clause`. `inherit` dùng `tts.first_chunk` hiện có. Không đổi mặc định `sentence` của hệ thống.

```python
def set_vision_reply(self, response_id: str, enabled: bool) -> None: ...
```

1. Đánh dấu `response_id` của câu trả lời sau tool ảnh từ coordinator hoặc event thực tế của đường callback.
2. Chỉ bật `FirstClauseAggregator` cho câu trả lời này khi cấu hình `clause`. Dùng quy tắc ba từ và dấu phẩy hoặc hai chấm đã có tại `V/tts.py:22-43`.
3. Xóa trạng thái ở cuối phản hồi, ngắt lời, mất kết nối hoặc đổi lượt. Giữ cơ chế bỏ PCM của context đã nghỉ tại `V/tts.py:77-125`.
4. Không chia hình thức đọc số thập phân, địa chỉ, câu quá ngắn hoặc phần mô tả chưa đủ ba từ. Không phát lời đệm trong response gọi tool.
5. Với native Realtime audio, bỏ qua hoàn toàn tính năng này.

**Kiểm thử:** `test_first_clause_vi`, `test_short_clause_waits`, `test_native_audio_unchanged`, `test_cancelled_tts_context_silent`, `test_nonvision_reply_unchanged`. Ghép lại các đoạn được gửi TTS và kiểm tra nội dung không mất hoặc lặp từ.

**Lệnh**

```bash
speed_test s3b
"$PY" test/ai_lab/speed/bench.py voice --variant sentence,clause \
  --pairs 50 --out "$HB_RUN/s3b"
```

**Đạt khi** với kịch bản delta chứa vế đầu cách phần còn lại 300 ms, PCM đầu tới sớm hơn ít nhất 200 ms ở P50, không tăng `own_ms` quá 20 ms ở P95. Phân biệt phần được lợi nhờ phát song song với model và phần giảm chi phí xử lý nội bộ.

**Dừng** nếu mức cải thiện thời gian nghe dưới 100 ms hoặc phát lời đệm trước tool. Trả `inherit`.

**Báo cáo:** B, thời gian tới văn bản đầu, vế đầu, PCM đầu và PCM ghi ra loa.

### S4a. Báo kết quả tác vụ ngay khi hoàn tất

**Agent — Sonnet high.** Thay vòng ngủ cố định bằng chờ điều kiện, không thay kết quả nghiệp vụ.

**File sửa:** `R/service.py::Coordinator.__init__,_run,cancel,route`, `R/voice.py::invoke`. Tạo `L/tests/test_speed_s4a.py`.

**Cấm:** F, `R/backends.py`, P4/P6. Chờ S2b nếu cùng sửa `R/voice.py`.

**Giao diện**

```python
def wait_status(self, task_id: str, wait_ms: int) -> dict: ...
```

`R1_ASSISTANT_WAIT_STATUS=0|1`, mặc định `0`. Endpoint mới POST `/status/wait`, JSON `{"task_id":"...","wait_ms":1000}`. `wait_ms` trong `[50,1500]`, trả cùng cấu trúc `snapshot()` tại `R/service.py:117-130`. Giữ timeout HTTP ba giây tại `R/voice.py:120-126`.

1. Tạo `threading.Condition(self.lock)` dùng khóa hiện tại `R/service.py:83`.
2. Chờ bằng predicate kiểm tra kết thúc, `fault`, tác vụ không tồn tại hoặc hết hạn. Nhả khóa trong khi chờ.
3. `notify_all()` ngay sau mọi thay đổi kết thúc, lỗi, hủy được xác nhận và phục hồi owner.
4. Trong `invoke`, thay cặp `/status` và `sleep(.2)` bằng `/status/wait` khi bật. Không thêm vòng ngủ khi server trả.
5. Nếu server cũ trả 404, quay về polling cho tác vụ đó. Nếu mất liên lạc, giữ cách yêu cầu hủy theo `request_id` tại `R/voice.py:169-181`.
6. Giữ tổng thời hạn 320 giây và hành vi chưa xác nhận dừng.

**Kiểm thử:** `test_finish_before_wait`, `test_finish_during_wait`, `test_cancel_while_waiting`, `test_unknown_task_returns_immediately`, `test_wait_does_not_block_camera_or_cancel`, `test_old_server_poll_fallback`.

**Lệnh**

```bash
speed_test s4a
"$PY" test/ai_lab/speed/bench.py status --pairs 100 \
  --out "$HB_RUN/s4a"
```

**Đạt khi** P95 từ kết thúc task đến callback thoại dưới 30 ms trên loopback. Với 100 ca kết thúc phân bố đều trong chu kỳ 200 ms, P50 giảm ít nhất 80 ms và P95 giảm ít nhất 140 ms. Không tăng thời gian nhận `/cancel` quá 20 ms.

**Dừng** nếu giữ khóa Coordinator trong khi đợi hoặc trả trạng thái thành công khi task vẫn chạy. Tắt biến môi trường.

**Báo cáo:** B, số HTTP request mỗi tác vụ và độ trễ từ kết thúc đến thoại.

### S4b. Gộp pipeline và bbox thành hàm gọi trực tiếp

**Agent — Sonnet xhigh.** Phải bảo toàn toàn bộ kiểm tra bằng chứng ảnh và kết quả hình học.

**File sửa:** `C/pipeline.py::main,verify_capture,read_bbox`, `P2/run.py::main`. Tạo `C/view_core.py`, `L/tests/test_speed_s4b.py`.

**Cấm:** F, `A/ai_modules/vision/openai_grounding.py`, `P4/search.py`, mọi nhánh điều khiển robot. Chỉ tích hợp khi T7 đã chốt giao diện grounding.

**Giao diện**

```python
def run_bbox(*, image, query, config, output_dir,
             query_fn=None, argv=None) -> dict: ...

def run_captured_view(*, capture_dir, query, output_dir,
                      bbox_config, vision_config, runtime_root,
                      query_fn=None) -> dict: ...
```

Thêm lựa chọn CLI `--inline-bbox`, mặc định không bật. Hàm mới chỉ nhận ảnh đã chụp, không nhận `--robot`, `--execute` hoặc tác vụ SSH.

1. Tách thân `P2/run.py:33-145` thành hàm. Giữ `main()` làm adapter CLI, giữ mã thoát và file lỗi.
2. Tách nhánh `--capture-dir` trong `C/pipeline.py:144-190` thành hàm. Với `--inline-bbox`, gọi `run_bbox` trực tiếp thay `command([sys.executable,...])`.
3. Bảo toàn `verify_capture`, `read_bbox`, kiểm hiệu chuẩn, kích thước ảnh, SHA, `observation_id`, bbox, ray, kết quả target và T7.
4. Không thay mã hóa JPEG/PNG hay kích thước. `P2/config.json:4-7` đang dùng JPEG và không giới hạn cạnh ảnh.
5. Không sửa `sys.argv`, đổi `cwd`, ghi đè cấu hình toàn cục hoặc đổi đường dẫn của process đang chạy. Truyền đối số rõ ràng vào hàm.
6. Khi chạy test, truyền `query_fn` gọi fake HTTP. Khi chạy thật, mặc định dùng `grounding.query_openai` tại `A/ai_modules/vision/openai_grounding.py:229-240`.

**Kiểm thử:** `test_cli_inline_equivalence`, `test_calibration_changed_rejected`, `test_capture_sha_mismatch_rejected`, `test_bbox_id_mismatch_rejected`, `test_inline_no_nested_process`, `test_provider_error_no_target`.

So sánh JSON sau khi loại đúng trường timestamp, đường dẫn output, PID, thời lượng, câu lệnh và thông tin phiên bản chạy. Mọi trường quyết định, SHA, bbox, ID xác định từ dữ liệu, hiệu chuẩn và target phải giống nhau. Số thực cho phép sai số tuyệt đối `1e-9`.

**Lệnh**

```bash
speed_test s4b
"$PY" test/ai_lab/speed/bench.py bbox --variant cli,inline \
  --pairs 50 --out "$HB_RUN/s4b"
```

**Đạt khi** 120/120 trường hợp tương đương, không tạo tiến trình bbox trong đường mới, P50 giảm ít nhất 100 ms trên máy có chi phí khởi động tương ứng. Nếu máy kiểm thử nhanh hơn, bổ sung phép đo có giả lập 160 ms khởi động và báo riêng kết quả thực.

**Dừng** nếu thay đổi bất kỳ quyết định nhận diện hoặc target nào. Giữ CLI cũ.

**Báo cáo:** B và bảng so sánh từng nhóm trường, gồm cả `ask`, `not_found` và lỗi.

### S4c. Nạp trước hai worker xử lý ảnh trong một lượt tìm

**Agent — Sonnet xhigh.** Cần giữ thứ tự xử lý, hủy và vòng đời process bên trong P4.

**File tạo:** `P4/perception_worker.py::ViewPool,worker_main`, `L/tests/test_speed_s4c.py`. Sửa `P4/backends.py::PipelineBackend`, `P4/run.py::main`, `P5/server.py::run_search`, `R/backends.py::_search`, `R/config.py::load`, `assistant/config/robot.json`.

**Cấm:** F, `P4/search.py`, mã T7 và agent camera. Chờ T5 bàn giao `R/backends.py`.

**Cấu hình**

```json
{
  "search": {
    "worker_enabled": false,
    "worker_count": 2,
    "worker_ready_timeout_s": 10,
    "worker_view_timeout_s": 120
  }
}
```

`worker_count` nhận `1|2`, ready timeout `[1,30]`, view timeout `[5,120]`. P5 truyền `--perception-workers 0|1|2` tới P4, mặc định `0`.

```python
class ViewPool:
    def start(self): ...
    def process(self, request) -> dict: ...
    def cancel(self): ...
    def close(self): ...
```

1. Tạo worker bằng `multiprocessing.get_context("spawn")` trong P4. Trình thông dịch phải là `search_python`.
2. Khởi động pool ngay sau khi xác nhận cấu hình P4, trước `REST_ARMS` và lần quay đầu đầu tiên. Không đợi warm trước khi thực hiện các thao tác vốn có.
3. Nạp `view_core`, Pillow, OpenCV và cấu hình dùng chung trong worker. Không mở camera, gọi provider hoặc thực hiện chuyển động khi warm.
4. Mỗi worker nhận một ảnh tại một thời điểm theo giao thức mục 3.4. Không vượt hai ảnh đang xử lý. Phân bổ `view_id` theo thứ tự chụp trước khi gửi.
5. Thay phần tạo `pipeline.py` tại `P4/backends.py:146-154` bằng lời gọi pool. Giữ phần đọc kết quả và kiểm tra tại `P4/backends.py:155-190`.
6. Giữ `parallel_round` hiện có tại `P4/search.py:196-225`. Không chọn theo tốc độ mạng. Trong khi đợi vẫn gọi `state()` để giữ lease.
7. Nếu pool chưa sẵn sàng trước khi có việc đầu tiên và hết ready timeout, đóng pool rồi dùng subprocess cũ. Khi đã giao ảnh, lỗi worker làm thất bại vòng đó, không gọi provider lần hai.
8. Khi hủy, ngừng nhận việc, thu hồi worker, chờ process thoát và giữ nguyên quy trình `stop` của P4 tại `P4/search.py:372-374`. Worker đóng trong `finally` của P4.
9. Nếu bật HTTP keep-alive thử nghiệm, một kết nối riêng cho từng worker, chỉ mở sau khi có yêu cầu hợp lệ. Không gửi request giả tới OpenAI để warm. Chỉ giữ thay đổi khi S1 đo được ít nhất 100 ms lợi ích.

**Kiểm thử:** `test_max_two_workers`, `test_capture_order_beats_completion_order`, `test_ask_precedes_selection`, `test_cancel_reaps_workers`, `test_dead_worker_no_duplicate_request`, `test_staged_pose_and_hash_still_checked`, `test_no_worker_motion`.

**Lệnh**

```bash
speed_test s4c
"$PY" test/ai_lab/speed/bench.py search --variant legacy,pool \
  --pairs 60 --out "$HB_RUN/s4c"
```

**Đạt khi** không tạo `pipeline.py` hoặc `P2/run.py` theo từng ảnh ở đường mới. Chi phí gửi/nhận worker đã warm P95 dưới 50 ms, không tính xử lý ảnh. Với mô phỏng hai lần khởi động 300 và 160 ms, P50 `own_ms` mỗi ảnh giảm ít nhất 300 ms, P95 toàn tác vụ không tăng quá 5%.

**Dừng** khi có process sót, chuyển động trước khi thu đủ kết quả hoặc đổi thứ tự chọn vật. Đặt `worker_enabled=false`.

**Báo cáo:** B, cold/warm, biểu đồ chồng thời gian quay đầu với chuẩn bị worker và số lần dùng đường cũ.

### S4d. Thử nhìn thẳng trước khi quét hai bên

**Agent — Sonnet high.** Thay lịch quan sát có giới hạn, giữ nguyên bộ quyết định.

**File sửa:** `P4/config.json`, `P4/search.py::validate_config,parallel_round,engage`, `P4/run.py::main`. Tạo `L/tests/test_speed_s4d.py`.

**Cấm:** F, P2, grounding, `R/backends.py`, mã điều khiển cơ khí và giới hạn an toàn.

**Cấu hình:** `front_first=false`, Boolean. `front_wait_ms=0`, số nguyên `[0,500]`. Không thay `head_yaws_deg`, `settle_samples`, `max_observations`, `body_offsets_deg`.

```python
def scheduled_heads(self, body_offset_deg: float) -> list: ...
def validate_before_engage(self, observation) -> None: ...
```

1. Khi tắt, trả đúng danh sách cũ. Khi bật, vòng thân đầu dùng `[0,25,-25]`, các vòng sau vẫn `[25,-25]`.
2. Chụp góc 0° sau khi đủ ba mẫu ổn định. Nếu đầu đã ở 0° vẫn kiểm tra mẫu mới, không dùng pose trước đó.
3. Gửi ảnh đầu cho worker ngay. Bắt đầu quay sang +25° theo lịch cũ, không đợi model trả xong. Chỉ thử `front_wait_ms` trong benchmark, mặc định 0.
4. Tái sử dụng `earlier_view_decided()` tại `P4/search.py:227-240`. Chỉ bỏ ảnh chưa chụp. Không bỏ kết quả đã gửi và không đè quyết định `ask`.
5. Trước `engage`, kiểm lại trạng thái, tuổi observation, heading hiện tại, SHA, pose và tình trạng hủy. Không nới giới hạn 0,2 giây của state hoặc giới hạn observation tại `P4/config.json:29-37`.
6. Giữ điều kiện xác minh T6/T7. Khi ảnh không còn đủ mới theo chính sách T6/T7, yêu cầu quan sát lại hoặc trả không xác nhận. Không chuyển sang chỉ tay từ bbox hết hạn.
7. Thử thêm đúng một lịch đối chứng `[25,-25]`. Không loại góc bên để bù chi phí ảnh thứ ba.

**Kiểm thử:** `test_front_at_zero`, `test_front_miss_keeps_both_sides`, `test_body_budget_unchanged`, `test_ambiguous_front_no_point`, `test_stale_before_engage`, `test_absent_object_no_selection`, `test_no_action_before_join`.

**Lệnh**

```bash
speed_test s4d
"$PY" test/ai_lab/speed/bench.py search --variant pool,front \
  --scenes 120 --grounding-ms 2720 --out "$HB_RUN/s4d"
```

**Đạt khi** 120 cảnh gồm 30 trước mặt, 30 hai bên, 30 mơ hồ, 30 vắng vật. Nhóm trước mặt giảm P50 `own_ms` ít nhất 100 ms và thời gian tổng ít nhất 15%. P95 toàn bộ và từng nhóm hai bên, vắng vật không tăng quá 5%. Không tăng chọn nhầm, không giảm độ phủ hoặc vượt ngân sách.

**Điều kiện dừng quan trọng.** Ảnh thứ ba có thể khiến cả lượt chậm hơn vì chỉ có hai worker. Nếu không đạt bất kỳ ngưỡng nào, giữ lịch cũ và chỉ triển khai S4c. Không tăng số worker để cứu kết quả.

**Báo cáo:** B, số ảnh và chi phí provider từng nhóm, biểu đồ thời gian của ba góc. Không suy ra độ chính xác thật từ provider giả.

### S4e. Dùng chung worker depth giữa T4 và P6 trong một tác vụ

**Agent — Opus low.** Đây là phiên duy nhất cần Opus vì phải chuyển vòng đời GPU giữa hai giai đoạn mà không thay quyền di chuyển.

**File tạo:** `P6/depth_session.py::DepthSession,depth_session_main`, `L/tests/test_speed_s4e.py`. Sửa `P6/runtime.py::InputProbe,check_inputs,probe_depth,perception,Manager`, `R/backends.py::check_inputs,_approach_round,_approach,cancel`, `R/service.py::_run`, `assistant/config/approach.json`.

**Cấm:** F, mã lựa chọn vật của T7, `Manager.accept` và thuật toán navigation. Chờ T5, T7 và S4c bàn giao.

**Cấu hình:** `reuse_depth_within_task=false`, Boolean. `depth_park_timeout_s=180`, số nguyên `[10,300]`. Giữ nguyên `gpu_ready_timeout_s=20` tại `assistant/config/approach.json:184` và giới hạn tuổi đầu vào tại dòng 232.

```python
class DepthSession:
    def start(self, task_id, config): ...
    def probe(self, frames, cancel) -> dict: ...
    def park(self) -> None: ...
    def begin_tracking(self, seed_path, task_id) -> None: ...
    def close(self) -> None: ...

def check_inputs(config, cancel, *, depth_session=None): ...
```

1. Cấp `DepthSession` theo `task_id` trong backend cho approach thực thi. Tạo trước các slot dùng chung, event và pipe bằng cùng context `spawn`. Không gửi đối tượng đồng bộ multiprocessing mới qua pipe sau khi process đã sinh.
2. Tách `Geometry`, `TensorRT`, dữ liệu warm-up tại `P6/runtime.py:202-228,316-322` thành tài nguyên do một worker sở hữu.
3. Khi bật đường mới, bỏ sử dụng kết quả nhớ 600 giây cho việc xác nhận depth của tác vụ mới. Mỗi tác vụ thực hiện một lần đo mới với kiểm tra T4 đầy đủ tại `P6/runtime.py:281-299`.
4. `probe` dùng ảnh mới của `InputProbe`, kiểm hiệu chuẩn, finite, số pixel hợp lệ và tuổi. Nếu lỗi, trả `not_ready`, đóng worker. Không tìm, quay hoặc phát lệnh đi.
5. Sau khi T4 thành công, đóng sensor và lease T4. Đưa worker sang `park`. Xóa dữ liệu đầu vào đã đọc, đánh dấu sequence cuối cùng. Trong lúc P4 tìm vật, worker không đọc camera, không chạy inference và không giữ khóa camera.
6. Sau khi P4 hướng người thành công và nhả quyền, P6 lấy lease mới. Đối chiếu `engine_key` gồm đường dẫn, kích thước, `mtime_ns` của engine, geometry và cấu hình tiền xử lý. Sai khác buộc dừng tác vụ và kiểm tra lại từ đầu ở lượt mới.
7. `begin_tracking` dùng lại engine đang nạp. Tạo tracker và bộ lọc thời gian mới, reset mọi trạng thái theo mục tiêu. Sensor mới phải phát sequence thuộc generation mới sau thời điểm bàn giao.
8. Giữ `wait_seed_frame`, grounding ảnh mới, `Manager.accept` và `_admit` tại `P6/runtime.py:506-512,533-552`, `R/service.py:240-258`. Cấm lấy seed từ ảnh P4 hoặc T4.
9. Giữ nguyên `run_branches` và kiểm tra quá hạn tại `P6/runtime.py:130-141,334-404`. Không thêm hàng đợi ảnh.
10. Đóng worker trong `finally` của `_run`, kể cả `not_ready`, hủy trong tìm kiếm, lỗi owner, hết park timeout hoặc lỗi GPU. Không tái sử dụng worker qua tác vụ khác trong phiên bản này.

**Kiểm thử**

- `test_first_approach_engine_loaded_once` — so sánh hai lần nạp cũ với một lần nạp mới.
- `test_t4_failure_before_motion` — lỗi depth, calibration hoặc ảnh cũ gây 0 lệnh.
- `test_park_releases_camera` — P4 lấy được khóa khi worker giữ engine.
- `test_probe_frame_never_used_for_tracking` — không dùng lại frame và sequence cũ.
- `test_engine_changed_during_search`, `test_worker_died_while_parked` — dừng an toàn.
- `test_cancel_during_each_phase`, `test_admit_refused_no_motion` — tất cả nhánh hủy giữ T4.
- `test_shadow_legacy_unchanged` — không thay luồng shadow.

**Lệnh**

```bash
speed_test s4e
"$PY" test/ai_lab/speed/bench.py approach \
  --variant legacy,reuse --depth-load-ms 800 \
  --pairs 40 --out "$HB_RUN/s4e"
```

**Đạt khi** 40 cặp cold đều chỉ nạp một engine trên đường mới, P50 `own_ms` giảm ít nhất 600 ms với giả định nạp 800 ms. Không phát lệnh trước admission, không giữ lease trong `park`, không có hai engine đồng thời, không còn worker sau khi tác vụ kết thúc.

**Dừng** nếu thay đổi kết quả T4, lẫn slot giữa các giai đoạn, không giải phóng được GPU hoặc không xác nhận được dừng. Tắt `reuse_depth_within_task`.

**Báo cáo:** B, số lần nạp engine, số frame qua từng generation, thời gian giữ GPU và danh sách phép đo còn thiếu trên Jetson. Bộ nhớ GPU thật hiện chưa biết.

## 5. Thứ tự, phụ thuộc và quyền sở hữu file

| Đợt | Agent 1 | Agent 2 | Agent 3 | Điều kiện |
|---|---|---|---|---|
| 0 — bắt đầu hôm nay | S1a, bộ giả và đo | S2a, worker độc lập | Để trống | T3 và T5 tiếp tục công việc hiện tại. S2a dùng fake riêng tối thiểu trước khi S1a bàn giao |
| 1 | S1b, đo thoại | S4a, service và voice overlay | Để trống | S1a xong. S1b cần T2 nhả `V/app.py` |
| 2 | S2b, tích hợp camera | S4b, tách pipeline và bbox | Để trống | S4a hoàn thành trước S2b. T7 chốt giao diện trước S4b |
| 3 | S3a, đường trả ảnh | S4c, worker tìm vật | Để trống | S2b xong. T5 đã nhả `R/backends.py` |
| 4 | S3b, đọc vế đầu | S4d, lịch quét | Để trống | S3a và S4c đã có kết quả |
| 5 | S4e, dùng lại depth | Coordinator chạy hồi quy | Để trống | T5, T6, T7 đã bàn giao. Coordinator chỉ đọc mã khi agent đang sửa |

**Quy tắc bàn giao**

- Agent S1a sở hữu `L/speed/bench.py` và giao diện fake. Các phiên sau thêm module benchmark riêng trong `L/speed/` qua cơ chế đăng ký theo tên module. Không có hai agent sửa `bench.py`.
- Agent S2a bàn giao giao thức đã kiểm thử trước khi S2b nối controller.
- S4a hoàn thành toàn bộ thay đổi `R/voice.py` trước khi S2b bắt đầu.
- T2 giữ quyền thay đổi kết thúc lượt tại `V/app.py`, `V/input.py`, `V/config.py`. Không gộp thay đổi turn detection vào số đo cải thiện S2/S3.
- T5 giữ `R/backends.py`, `visual_segments.py` và `L/mujoco_loop` đến khi bàn giao.
- T6 xác nhận sai số chỉ tay. T7 xác nhận hành vi khi vật vắng mặt. S4d không được bật trên robot trước cả hai.
- Coordinator duy nhất cập nhật `EXPORT.json` và kiểm tra phạm vi export. Bản đồ nguồn export có tồn tại tại `R/bundle.py:187`. Agent không tự đồng bộ ngược sang `object_search/`.
- Tối đa ba agent đồng thời. Không cần dùng đủ ba khi còn phụ thuộc chưa hoàn thành.

## 6. Việc đo sau này

### 6.1. Khi có credit trở lại

Đo trên máy train trước, dùng cùng ảnh, transcript và cấu hình cho từng cặp. Đảo thứ tự A/B theo seed cố định. Dùng các hàm thống kê và ghép cặp có sẵn tại `L/live_voice.py:64-115,238-268`.

| Phép thử | Số lượng tối thiểu | Điều kiện giữ tính năng |
|---|---:|---|
| Hỏi ảnh qua callback cũ và đường S3a | 50 cặp, chia đều PTT/rảnh tay | Không phản hồi trùng, không tăng số ảnh hoặc số lần gọi. Phần chờ nội bộ giảm ít nhất 100 ms khi có nút thắt |
| Đọc nguyên câu và đọc vế đầu | 50 cặp câu tiếng Việt | PCM đầu sớm hơn ít nhất 100 ms, không mất hoặc lặp từ |
| Pipeline cũ và worker mới | 30 cặp mỗi nhóm trước mặt, bên cạnh, mơ hồ, vắng vật | Không tăng chọn nhầm, không giảm tỷ lệ tìm đúng, không vượt sai số T6 |
| Lịch 0° trước | 30 cặp mỗi nhóm | P50 trước mặt giảm ít nhất 15%, P95 từng nhóm còn lại tăng không quá 5% |
| HTTP dùng lại kết nối | 50 cặp ảnh giống kích thước | Chỉ giữ nếu phần kết nối tiết kiệm ít nhất 100 ms và không phát lại POST ngoài ý muốn |

Đo riêng DNS, TCP, TLS, gửi request, thời gian chờ byte đầu và nhận xong. `openai_grounding.py:229-240` hiện gọi `urllib.request.urlopen` cho từng request. Không mặc định rằng tái sử dụng kết nối chắc chắn mang lại mức giảm đáng kể.

Dùng ảnh tổng hợp hoặc dữ liệu được phép gửi. Không mở camera robot cho bài kiểm tra nhà cung cấp.

### 6.2. Khi có robot, chưa cần credit

1. **Xác minh SDK.** Đọc probe thật ở đường dẫn `V/config.py:18-20`. Ghi phiên bản SDK, Python, DDS, API đóng client, thời gian khởi tạo, hành vi bộ đệm và khả năng warm mà không mở camera.
2. **Đo camera.** Thực hiện 100 lượt cold và 100 lượt warm bằng các yêu cầu đã được cấp quyền. P95 chụp warm mục tiêu không quá 300 ms, giảm ít nhất 30% so với probe cũ. Điều kiện này kế thừa mục tiêu tại `docs/ai_improvement/WALK_VISION_PLAN.md:201`.
3. **Thử quyền.** Chạy tối thiểu 200 trường hợp gồm từ chối, rút lại yêu cầu, transcript trễ, đổi lượt, ngắt lời, mất service, worker chết, lease bận và JPEG hỏng. Cho phép 0 lần mở camera trái quyền hoặc gửi nhầm ảnh.
4. **Đo tìm kiếm.** Dùng provider giả có độ trễ 0, 500, 2720 và 3520 ms. Ghi thời gian quay đầu, ổn định, tạo process camera, ghi ảnh, nạp pipeline, chuẩn bị bbox và join. Tách ảnh thứ nhất khỏi các ảnh sau.
5. **Đo GPU.** So sánh T4 và P6 cũ/mới qua 30 tác vụ cold. Ghi bộ nhớ toàn hệ thống, GPU, CPU, nhiệt độ, thời gian nạp, warm-up, thời gian giữ engine trong khi P4 chạy và mức trễ điều khiển.
6. **Thử lỗi GPU.** Mô phỏng thiếu bộ nhớ, process chết và engine đổi giữa hai giai đoạn. Mọi trường hợp phải từ chối đi hoặc dừng theo quy trình hiện hành.
7. **Kiểm tra an toàn khi dừng.** Thử hủy trong từng giai đoạn khi chưa cấp quyền chuyển động. Chỉ thử chuyển động thật sau khi các cổng T4–T7 đạt và có người giám sát cùng phương tiện dừng vật lý.

Không bật S4e nếu Jetson có lỗi thiếu bộ nhớ, giảm tần số do nhiệt, tăng P95 vòng điều khiển quá 5% hoặc còn engine sau khi tác vụ đã đóng. Chưa có số liệu để đặt trước giới hạn bộ nhớ GPU tuyệt đối.

## 7. Quyết định đã chọn thay chủ robot

| Quyết định | Lý do | Điều kiện mở lại |
|---|---|---|
| **Giữ D25** | Quyền phụ thuộc cả tool và lời nói từng lượt. Transcript đơn lẻ không đủ để nhận diện mọi cách từ chối (`docs/ai_improvement/DECISIONS.md:29`) | Chủ robot duyệt cơ chế cấp quyền mới, có bộ kiểm thử từ chối độc lập và bằng chứng kiểm soát thu hồi |
| **S3 dùng hai phản hồi kỹ thuật, một câu nói cho người dùng** | Với giao thức hiện tại, model phải tạo tool trước khi có quyền đọc ảnh. Ảnh xuất hiện sau quyết định đó, nên cần lần sinh tiếp theo (`V/app.py:150-159`, `V/vision_tools.py:250-317`) | Có cơ chế model tạm dừng rồi tiếp tục cùng phản hồi sau tool được xác minh, hoặc chủ robot duyệt cách cấp quyền trước phản hồi đầu |
| **Không chờ mở lại D25 để làm S2/S3** | Có thể loại khởi động process, file tạm, chờ callback và chờ đủ câu mà vẫn giữ nguyên thời điểm mở camera | Dừng từng tính năng nếu thử nghiệm chứng minh lợi ích dưới ngưỡng |
| **Warm DDS, chưa warm `VideoClient`** | Nguồn SDK thật của probe thoại chưa có trong snapshot. `VideoClient.Init()` có thể liên quan tài nguyên camera | Xác minh bằng nguồn SDK và quan sát robot rằng thao tác đó không mở camera, không nhận ảnh |
| **Không gộp camera tìm kiếm và camera thoại trong đợt đầu** | Tìm vật cần đồng bộ LowState và kiểm tra tư thế riêng (`A/agent/capture_observation.py:39-63`) | S1 đo khởi động camera tìm kiếm trên 100 ms mỗi góc và có giao thức giữ đầy đủ bằng chứng ảnh–tư thế |
| **Worker tìm kiếm sống trong một tác vụ** | Loại khởi động lặp theo ảnh, đồng thời giới hạn dữ liệu tồn tại và giảm rủi ro tái sử dụng nhầm | Thời gian warm đầu tác vụ vẫn vượt 100 ms sau khi chồng với quay đầu, đã kiểm thử cách ly nhiều tác vụ |
| **Worker depth sống từ T4 tới hết một tác vụ** | Loại lần nạp engine thứ hai nhưng không giữ GPU vô hạn. Đường cũ đóng engine sau probe rồi tạo engine mới (`P6/runtime.py:202-228,316-322`) | Có số đo GPU, nhiệt và độ trễ điều khiển trên Jetson chứng minh có thể giữ lâu hơn |
| **Không giảm số mẫu ổn định hoặc nới tuổi dữ liệu** | Ba mẫu khác nhau bảo vệ việc chụp khi đầu còn chuyển động (`P4/search.py:86-108`) | T6 có kết quả thực nghiệm chứng minh độ chính xác và độ an toàn tương đương |
| **Không giảm kích thước ảnh hoặc đổi mô hình trong đợt này** | Có thể ảnh hưởng vật nhỏ, cảnh mơ hồ và sai số chỉ tay. Trọng tâm hiện tại là chi phí kiến trúc | T6/T7 hoàn tất và thử riêng ảnh 960/1280 pixel đạt cùng chuẩn nhận diện |
| **Bỏ các thay đổi riêng lẻ dưới khoảng 100 ms** | Không dành phiên riêng cho giảm lần SHA, đổi thư viện JSON, sửa sleep 50 ms của lớp quyền, thêm polling nhanh hoặc chỉnh các phép sao chép nhỏ khi chưa có bằng chứng | S1 chứng minh tổng thời gian trên đường xử lý chính vượt 100 ms và có thể loại bỏ mà không mất bằng chứng hoặc quyền |

**Ưu tiên triển khai cuối cùng** là S1a và S2a ngay hôm nay, tiếp theo S4a, S2b, S4b–S4c. S3a và S3b được giữ khi phép đo xác nhận giảm thời gian người dùng phải chờ. S4d và S4e có cổng kiểm tra riêng vì lịch quan sát có thể tăng số lần gọi API, còn việc giữ depth có thể tăng tải GPU.

Toàn bộ kế hoạch có thể phát triển và nghiệm thu chức năng bằng môi trường giả. Việc bật trên robot là quyết định riêng, dựa trên kết quả đo thật và các điều kiện an toàn nêu trên.