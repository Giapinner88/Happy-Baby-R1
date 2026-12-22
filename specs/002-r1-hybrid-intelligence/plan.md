# Implementation Plan — 002 · R1 dùng dữ kiện để trả lời

22/12/2026 · local/hb-SENSE002 · [Yêu cầu](spec.md) · [88 công việc](tasks.md) · [Thử nghiệm](specialists.md) · [Tái hiện](quickstart.md)

## Summary

R1 xác định dữ kiện còn thiếu trước khi chọn cách trả lời. Bộ tính xác minh phép toán. OpenCV chuẩn bị ảnh, MediaPipe ước lượng ngón tay, YOLO phát hiện người. Khi cần, Pose đối chiếu số người trên cùng khung hình. Qwen hoặc OpenAI nhận câu hỏi, ngữ cảnh và dữ kiện hợp lệ để suy luận và nói bằng cùng một giọng. Mỗi lượt chỉ có một bên chịu trách nhiệm trả lời chính.

**Mốc thử đầu tiên** là một cuộc trò chuyện liền mạch trên train. Bạn hỏi “Có mấy người?”, R1 có căn cứ để đáp “Mình thấy 4 người”. Bạn hỏi “Thêm 3 người nữa thì sao?”, R1 đáp “Nếu thêm 3 người thì có 7 người”. Khi bạn hỏi lại “Lúc nãy có mấy người?”, R1 vẫn trả lời 4. Hỏi “Bây giờ thì sao?” đòi thông tin mới và quyền phù hợp. Cùng bản thử phải biết hỏi lại khi ảnh thiếu căn cứ, ngừng khi bị ngắt và trả lời câu chào mà không mở camera.

## Luồng của một lượt

~~~mermaid
flowchart TD
  A[PTT hoặc rảnh tay] --> B[Chốt ý cuối và kiểm hủy]
  B --> C{Cần dữ kiện nào?}
  C -->|Đã đủ| F[Kiểm nguồn, quyền, thời điểm và đơn vị]
  C -->|Tính| D[Bộ tính]
  C -->|Nhìn| E[Kiểm quyền và lấy một khung hợp lệ]
  E --> V[OpenCV và bộ nhận diện phù hợp]
  V --> F
  D --> F
  C -->|Trạng thái| S[Tra trạng thái tác vụ]
  S --> F
  F --> M[Chọn một bên trả lời · Qwen hoặc OpenAI]
  M --> K[Kiểm con số, ý nghĩa và phạm vi]
  K --> L[Một hàng đợi giọng nói có thể ngắt]
  K --> H[Lưu phần đã nói và kết quả đã xác nhận]
  B -->|Yêu cầu hành động rõ| T[Kiểm kỹ năng, quyền, chủ điều khiển và chống trùng]
  T --> S
~~~

1. **Nghe và sửa ý.** Cùng mã lượt theo suốt PTT, VAD, transcript, công cụ, model và loa. Hủy làm mất hiệu lực ngay cả khi mạng lỗi. Dừng và thu hồi quyền được ưu tiên. Giữ đường điều khiển độc lập.
2. **Chọn việc cần làm.** Quy tắc nhận ra câu tính rõ, tình trạng tác vụ và giới hạn kỹ năng. Nếu chưa rõ câu hỏi, hỏi đúng phần thiếu. Với đề văn nhiều ý, model đang giữ lượt được yêu cầu bổ sung đúng dữ kiện qua công cụ, chịu cùng giới hạn thời gian và quyền. Không buộc chạy Qwen trước mọi lượt OpenAI.
3. **Lấy dữ kiện tối thiểu.** Chỉ chạy bộ cần thiết. Với đề bài phụ thuộc số đếm, chờ số đo hợp lệ rồi mới tính. Có thể chuẩn bị ngữ cảnh và xử lý ảnh song song sau khi đủ quyền. Cấm chụp trước, tự gửi ảnh khi chuyển tuyến hoặc dùng lại ảnh từ lượt khác.
4. **Kiểm dữ kiện trước khi đưa vào model.** Giữ riêng số 0, chưa rõ, không có quyền và quá hạn. Dữ kiện không có quyền không đi vào prompt. Nếu model và công cụ bất đồng, chặn khẳng định chưa được kiểm chứng. Hợp đồng cụ thể nằm ở [dữ kiện](contracts/evidence.md).
5. **Trả lời và giữ ngữ cảnh.** Chỉ một chủ lời chính. Kiểm ý và số trước khi đưa mệnh đề có kết luận sang TTS. Hủy câu đệm đang chờ khi có đáp án. Chỉ ghi phần đã phát, cất giả định tách khỏi điều từng thấy, xử lý sửa và quên. Câu đệm không tính vào tốc độ.
6. **Thực hiện kỹ năng.** Dữ kiện đếm không cấp quyền hành động. Mọi yêu cầu tìm, chỉ hay đi tiếp tục qua Coordinator và cơ chế kiểm quyền hiện có. Chỉ thông báo theo trạng thái xác nhận.

## Phân công theo tác vụ

| Yêu cầu | Dữ kiện cần lấy | Quyết định cần kiểm trước khi bật |
|---|---|---|
| Chào, tâm sự, kể chuyện | Chỉ ngữ cảnh còn quyền | So độ tự nhiên của Qwen và OpenAI. Không gọi công cụ nếu không cần |
| Toán đơn giản | Biểu thức, thứ tự, đơn vị, đáp số xác minh | Ưu tiên độ đúng. Đợt cùng hướng dẫn chỉ chênh khoảng 1 ms khi trả xong |
| Đếm ngón | Số ngón duỗi theo tay, phạm vi hỏi, tay bị che | Kiểm nắm tay, thiếu tay, hai tay, ngón 3–4 chưa có trong pilot |
| Đếm người | Khung hiện tại và phát hiện người. Thử đối chiếu Pose khi nghi ngờ | Chấm riêng sai và hỏi lại. Chưa bật mặc định vì 5/7 cảnh tay rời phải hỏi lại |
| Hỏi tiếp, giả định | Sự kiện trước còn được phép dùng, điều kiện mới, kết quả tính riêng | Không chụp lại khi chỉ hỏi giả định. Không dùng kết quả giả định như số người hiện tại |
| Ảnh mở, nhận vật lạ | Thuộc tính còn thiếu, ảnh khi được phép | So Qwen-VL với OpenAI theo từng nhóm. Không tự chuyển ảnh sang đích khác |
| Đọc chữ, chữ số, đếm qua nhiều khung | Thử OCR hoặc theo dõi khi có nhu cầu và tập đánh giá riêng | Chưa chọn model. Tách số ngón, số viết, số vật hiện có và số lượt đi qua |
| Chỉ, đi, dừng | Mục tiêu, khoảng cách, chủ điều khiển và trạng thái thật | Kiểm D37, PT1 và D39 trên bản ghép đã chốt, không suy quyền từ hội thoại |

## Cách quyết định tuyến

Đo ba biến riêng. Thứ nhất, so trực tiếp với có công cụ trên cùng model và cùng cách hỏi. Thứ hai, giữ nguyên dữ kiện hợp lệ để so Qwen và OpenAI. Thứ ba, chạy toàn luồng A (hiện tại), B (chạy ngầm), C (điều phối chủ động) với đầu vào chưa gắn nhãn. Các tổ hợp ngoài quyền hoặc ngân sách ghi NOT_RUN. Không dùng kết quả chữ trên train để tuyên bố đạt thời gian tới loa.

Loại trước các tuyến vi phạm quyền, hành động, giọng hoặc đưa ra khẳng định sai trong ca bắt buộc. So độ đúng, biết hỏi lại, hiểu ngữ cảnh, mức tự nhiên rồi mới đến P50/P95 và tài nguyên. Giữ OpenAI làm đường hiện hành ở phần đã đạt. Chỉ xét một model ngôn ngữ local là Qwen3-VL-4B Q8_0. Không mặc định mọi model thị giác phải thường trú. So Qwen có hoặc không nạp phần ảnh, bộ nhận diện gọi theo nhu cầu và phương án chỉ dùng công cụ với OpenAI. Tách mất Internet khỏi tắt máy hỗ trợ.

## Trình tự và điều kiện bàn giao

| Pha | Task | Kết quả cần đạt |
|---|---|---|
| 1 · Ghim mốc | T001–T005 | Nhánh chính đã ghép PT1 ở 043427a. Giữ 10489ce làm mốc cũ và dc75242 làm hồ sơ pilot. Xác minh lại SHA mới nhất trước khi đo |
| 2 · Hợp đồng chung | T006–T013 | Bộ chấm bắt được dữ kiện sai quyền, sai thời điểm, sai phép tính và đề xuất cấm |
| 3 · US1 | T014–T022 | Ngắt được cả công cụ và loa. Có đường thoại đối chứng cùng mốc |
| 4 · US4 | T023–T036 | Kiểm từng bộ nhìn trên cùng quyền. Trả dữ kiện hợp lệ hoặc lý do chưa đủ |
| 5 · US2 | T037–T054 | Mốc thử tích hợp đầu tiên. Bộ tính, đếm, hỏi tiếp và chọn tuyến chạy qua một lượt. Chưa bật trên robot |
| 6 · US3 | T055–T063 | Trí nhớ tách thực tế và giả định, câu đệm phù hợp, nghe mù theo nhóm |
| 7 · US5 | T064–T074 | Không dùng kết quả đếm để tự khởi động kỹ năng. Kiểm độc lập đi và chỉ trong mô phỏng |
| 8 · US6 | T075–T086 | T082 đóng kiểm tra lab. T083–T086 chỉ theo quyền thiết bị tương ứng |
| 9 · Bàn giao | T087–T088 | Công bố nhóm đủ bằng chứng và nhóm còn khóa, cho phép bàn giao lab khi phần cứng còn chờ |

Các thử nghiệm đã làm ở T023, T037, T038 là căn cứ ban đầu. [Bảng đổi mã](migration.md) nối công việc cũ với mã mới. Quy tắc phụ thuộc chi tiết ở [tasks.md](tasks.md).

## Technical Context

| Thành phần | Hiện trạng và hướng xử lý |
|---|---|
| Môi trường | Python theo venv voice trên train, Pipecat, OpenAI Realtime gpt-realtime-2.1, ElevenLabs. Ghi phiên bản thực vào hồ sơ từng lượt chạy. Giữ nguyên phụ thuộc sản phẩm ở mốc đầu |
| Suy luận | Qwen3-VL-4B Q8_0, projector F16, ngữ cảnh 2048, KV F16 theo cấu hình thử. Xác nhận hash và khả năng chứa cả ảnh trước khi so. Đo riêng bộ nhớ có và không nạp projector trên tuyến chỉ nhận dữ kiện. Chưa suy ra khả năng chạy Orin từ GPU train |
| Kiểm thử | pytest, replay, fake OpenAI, bộ chấm router, MuJoCo, đánh giá nghe mù. Không dùng cùng GPU cho hai lần đo tốc độ đồng thời |
| Dữ liệu | Trạng thái lượt trong RAM. Hồ sơ định lượng đã lọc ở ~/workspace/hb-assets. Giữ dữ liệu qua phiên tắt cho đến khi kiểm được danh tính, quyền lưu và xóa |
| Biên hệ thống | Laptop điều phối, train thử nghiệm, Jetson đích. Giao diện kỹ năng và quyền điều khiển giữ nguyên. Không thêm dịch vụ mạng công khai |
| Tải | Một phiên tương tác, một người sở hữu câu trả lời tại một thời điểm. Kiểm cả khi tác vụ trước vẫn chạy, nhiều người nói và khi mạng chập chờn |

## Constitution Check

| Điều | Kiểm trước thiết kế | Kiểm sau thiết kế và bằng chứng bắt buộc khi triển khai |
|---|---|---|
| I | Chỉ run_r1 ghi rt/lowcmd | E1–E3 kiểm quyền, lease, hủy, chiếm quyền và dừng khẩn cấp. Lệnh thoại không thay E-stop |
| II | Một giọng được duyệt, quyền ảnh dùng theo lượt | A2–A3, C1, D1, G4 kiểm phát lại, thu hồi và xóa. Không ghi media, khóa hay dữ liệu trẻ em |
| III | Lab tách khỏi payload | Thử trong test/ai_lab. Thay đổi nguồn VLA qua xuất lại có duyệt. Cấm sửa tay assistant/, controller, policy, teleop, hiệu chuẩn |
| IV | Đo theo cặp và ghi cả thất bại | [Hợp đồng nghiệm thu](contracts/verification.md) giữ lỗi cứng kể cả đề xuất bị chặn. Rà độc lập cả bộ chấm |
| V | Không có quyền thao tác robot trong đợt lập kế hoạch | [H01–H04](contracts/device.md) chờ duyệt riêng. Tách việc đo trên train, thử tĩnh và vận động |

Thiết kế phù hợp cả năm nguyên tắc. Kết quả kiểm tra thiết kế không xác nhận phần mềm hay phần cứng đạt nghiệm thu. Giữ toàn bộ SC-001 đến SC-005 của 001, gồm mốc 200 ms cho âm thanh có sẵn và chặn khoảng cách thật khi D04 còn mở.

## Project Structure

### Documentation (this feature)

Đọc [nghiên cứu](research.md) để hiểu lựa chọn, [mô hình dữ liệu](data-model.md) để xác định ràng buộc, [luồng thoại](contracts/turn.md) và [kỹ năng](contracts/skills.md) để tích hợp. [Danh sách rà soát](checklists/requirements.md) áp dụng cho đặc tả.

### Source Code (repository root)

| Vùng | Chủ trì và giới hạn |
|---|---|
| test/ai_lab/{sense002,cases,router,speed,vision,mujoco_loop,tests} | Nhóm thử nghiệm xây bộ ca độc lập và adapter giả. Thêm thư mục hybrid cho logic thử dùng chung |
| voice/hb_voice/{app,input,gate,output,tts,latency,resilience,config}.py | Nhóm thoại giữ vòng đời lượt. Điều phối viên ghép thay đổi vào app.py và config.py sau khi thử trong lab |
| voice/hb_voice/{camera_consent,vision_tools,vision_reply,approach_tools,gesture_tools}.py | Nhóm kỹ năng kiểm ở biên trước mỗi tác dụng phụ. Không tự mở đường gọi mới |
| assistant/runtime/r1_assistant/service.py, assistant/app/experiments/r1_object_grounding/{p4_search,p6_robot_local}, assistant/app/ai_modules/navigation | Đọc Coordinator, Manager, cấu hình và manifest xuất. Giao đề xuất thay đổi nguồn cho chủ VLA. Không ghi tại đây |
| docs/ai_improvement | Điều phối viên giữ TASK_BOARD, DECISIONS, TEST_RESULTS, PROGRESS và hồ sơ chờ phần cứng. Mỗi worker trả kết quả riêng |


## Complexity Tracking

Tận dụng worker D39, một khung theo phạm vi được cấp và cùng hợp đồng dữ kiện cho mọi nguồn. Chưa thêm tiến trình thường trực cho từng model. Nếu thiếu RAM, dừng chạy ngầm, bỏ xác minh phụ tốn tài nguyên rồi giảm tính năng. Thiếu phép kiểm cần thiết thì phải hỏi lại hoặc báo chưa thể làm. Không hạ tiêu chuẩn kiểm chứng. Khi quay lui, ngừng cấp lượt thử, hủy việc chờ, kiểm tác vụ đã nhận và tạo phiên sạch ở tuyến đủ điều kiện. D37/D39 quay lui theo phiên bản nguyên bộ trong [hợp đồng thiết bị](contracts/device.md).
