# Happy Baby R1 — Kiểm tra lỗi và kế hoạch cải thiện

Ngày 2026-12-21. Astra 6.3 (medium) kiểm tra mã và lập kế hoạch, coordinator đối chiếu lại các dẫn chứng chính và thử thêm lỗi micro với OpenAI thật. Đây là kế hoạch, chưa sửa lỗi nào trong danh sách.

**Mốc kiểm tra `ad6a435`.** Hai việc đáng làm trước để chủ robot cảm nhận được sự khác biệt là giảm tình trạng chờ lâu, cắt lời khi trò chuyện và giúp robot đi tới vật đúng hướng hơn. Cả hai đều có thể thử ngay khi chưa có robot.

## 1. Xếp hạng vấn đề

| Vấn đề | Kết luận | Chủ robot nhận thấy gì | Ưu tiên |
|---|---|---|---|
| Micro ngừng gửi quá sớm | Đã xác nhận trong lab | Chế độ tự nghe: thỉnh thoảng nói xong robot im luôn, không trả lời | **P0, làm đầu tiên** |
| Trả lời chậm, cắt ngang câu | Đã xác nhận | Nói xong phải đợi, đang nghĩ thì robot trả lời | P0 |
| Đi thẳng bị lệch | Đã xác nhận | Tới gần nhưng quay mặt lệch khỏi vật | P0 |
| Chỉ tay sai hướng | Đã xác nhận | Tay chỉ sang bên cạnh hoặc cao thấp sai | P1 |
| Chọn nhầm vật gần giống | Đã xác nhận | Hỏi vật không có mà robot vẫn chỉ hoặc định đi tới | P1 |
| Nhận lệnh đi khi chưa biết đủ dữ liệu | Đã xác nhận | Nhận lời rồi mới báo không đi được | P1 |
| Mất dấu vẫn đi tiếp | Đã xác nhận | Không còn thấy vật nhưng vẫn bước | P1 |
| Dừng quá xa vì trừ 24 cm | Đúng một phần | Cùng khoảng xuất phát nhưng vị trí dừng khác nhau | P2 |
| Chưa có hội thoại dự phòng khi mất mạng | Đã xác nhận | Mất mạng thì không trò chuyện được | P2 |
| Chưa thử phần cứng | Đúng một phần | Chưa biết các cải tiến này có hiệu quả trên R1 thật | Bắt buộc trước triển khai |

P0–P2 xếp theo mức cải thiện dễ nhận thấy. Các lỗi liên quan đến chuyển động phải xử lý trước khi cho robot tự đi ngoài thực tế.

## 2. Trả lời nhanh hơn, ít cắt lời hơn — L

### Đã đo được

`docs/ai_improvement/TEST_RESULTS.md:36–53,85–86` ghi kết quả gọi OpenAI thật trong lab.

| Chế độ | Số lượt tính thời gian | P50 | P95 |
|---|---:|---:|---:|
| Nhấn giữ để nói, gom đủ câu | 24 | 986 ms | 1.468 ms |
| Nhấn giữ, gửi sớm vế đầu | 24 | 767 ms | 1.360 ms |
| Rảnh tay, VAD medium | 17 | 1.852 ms | 4.657 ms |

Mốc cuối là **gửi chữ sang TTS**. Chưa đo lúc có âm thanh hay lúc người nghe được tiếng. Nhấn giữ tính từ khi nhả nút, rảnh tay tính từ khi hết tiếng nói.

Server mất khoảng 0,9–1,1 giây để chốt lượt rảnh tay. Có 6–7/24 câu bị cắt, sáu câu chung đều có khoảng nghỉ từ 0,96 giây. Những lượt bị cắt bị loại khỏi bảng thời gian.

### Các chỗ phải chờ trong mã

Đường dẫn dưới đây tính từ `voice/hb_voice/`. Các giới hạn chờ khi lỗi không cộng thẳng vào độ trễ mỗi câu.

| Khâu | Thời gian và vị trí |
|---|---|
| Nhận trạng thái nút, quyền dùng mic | `gate.py:72,274–284` chờ socket tối đa 200 ms, trạng thái hết hạn sau 600 ms. Có dữ liệu thì nhận ngay |
| Thu mic, đổi tần số, xếp hàng | `input.py:66,114–116,558–584` đọc tối đa 4.096 byte, khoảng 85–128 ms nếu đầy khối |
| Lọc tiếng nhỏ | `input.py:63–67,274–293` giữ trước ba khối, khoảng 0,3–0,4 giây, mở tiếp 1,5 giây sau tiếng đủ lớn. Không phải chờ đủ hai khoảng này mới gửi |
| Nhấn giữ | `input.py:125,335–354,598–613` cần tối thiểu 100 ms âm thanh. Khi nhả nút, `app.py:644–653` chờ gửi hết hàng đợi, tối đa 3 giây |
| Rảnh tay | `app.py:94–101`, `voice/config/tuning.yaml:199–203` giao quyền chốt câu cho OpenAI Semantic VAD, medium hoặc low với mic dự phòng |
| Mạng và sinh chữ | `app.py:266–291`, `gesture_response.py:38–70` chờ chữ đầu tiên. Nếu bật bảo vệ lượt cử chỉ, có thể giữ chữ tới khi model trả lời xong |
| Gọi công cụ | `camera_consent.py:172,280–289` chờ bản ghi lời nói tối đa 3 giây. `vision_tools.py:72,335–351` thử khóa mỗi 50 ms, chụp 0,5 giây/lần, ba lần, tiến trình tối đa 5 giây. `gesture_tools.py:315–319` tối đa 1 giây mỗi bước kết nối, gửi, nhận. `approach_tools.py:27` tối đa 2 giây. Sau đó còn lượt model trả lời |
| Gom chữ và tổng hợp tiếng | `tts.py:15–39,67–69,111–116`, `tuning.yaml:41` mặc định đợi câu, tùy chọn gửi vế đầu từ ba từ. Thời gian ElevenLabs trả PCM chưa đo |
| Phát loa | `output.py:163–165,216–225,362–425` chờ quyền loa, hàng đợi tối đa 4 MiB, khởi động tiến trình, đổi tần số và ghi âm thanh. Chưa biết trễ loa thật |
| Mở lại mic | `output.py:235–274`, `tuning.yaml:160–161` chờ phát hết cộng 350 ms với mic ngoài hoặc 800 ms với mic thân, cập nhật mỗi 250 ms |
| Phục hồi lỗi | `input.py:527–540,633–655,989,1086` kiểm tra mất âm mỗi 3 giây, khởi động lại sau 0,5–5 giây, dò mic tự động 20–300 giây nếu bật. `tts.py:60–61,137–158` thử lại ba lần, nghỉ 0,5 rồi 1 giây. `app.py:808–821`, `__main__.py:110`, `tuning.yaml:207–210` kiểm tra mỗi giây, kết nối tối đa 12 giây, nối lại sau 2–30 giây |

### Lỗi mới xác nhận: robot im luôn vì micro ngừng gửi — S

Ở chế độ tự nghe, `input.py:63,274–293` ngừng gửi âm thanh sau 1,5 giây không có tiếng đủ lớn. OpenAI cần nghe tiếp khoảng lặng mới chốt được lượt nói. Bài đo cũ luôn gửi im lặng liên tục nên không thấy lỗi này.

Thử cùng 24 câu với OpenAI thật, chỉ đổi thời gian gửi im lặng sau tiếng cuối:

| Gửi im lặng | Câu 1772 | Câu 1929 |
|---|---|---|
| Tới 8 giây | Chốt sau 3,5 giây, có trả lời | Chốt sau 4,0 giây, có trả lời |
| 1,5 giây, như micro hiện nay | Không chốt, không trả lời | Không chốt, không trả lời |

- Vậy 2/24 câu bị bỏ rơi. Các lượt quá giờ hoặc chạm trần âm thanh khác là do bài thử hoặc do câu bị chốt sớm, không tính vào lỗi này.
- Trên robot, tiếng ồn sau đó có thể mở lại micro nên lượt nói được chốt muộn thay vì mất hẳn. Chưa thử với micro thật.
- **Sửa:** sau khi có tiếng nói, tiếp tục gửi khoảng lặng cho tới khi server chốt lượt, có giới hạn 6 giây. Gửi số 0 thay cho tiếng ồn nhỏ, để giữ tác dụng của bộ lọc: chống robot tự trả lời tiếng động cơ.
- **Đạt:** cả 24 câu đều được chốt, và khi chỉ có tiếng ồn nhỏ thì không phát sinh lượt trả lời nào.
- Bản sửa này chữa lỗi im luôn. Hai câu trên vẫn phải chờ khoảng 4 giây, muốn nhanh hơn thì cần phần dưới.

### Giảm chờ và giảm cắt lời

**Cách sửa và đo.** Thử tự nhận biết điểm hết câu ngay trên máy, dựa vào khoảng lặng và câu đã trọn ý hay chưa, so với cách OpenAI tự chốt. Dùng cùng bộ câu, thêm câu ngắn tiếng Việt và câu có khoảng nghỉ. Đo từng mốc từ tiếng cuối tới lúc chốt, chữ đầu, gửi TTS. Chạy xen kẽ bản cũ và mới bằng API thật.

**Ngưỡng đề xuất:** rảnh tay P50 ≤1,4 giây, P95 ≤3 giây tới TTS, cắt tối đa 1/24 câu cũ, không phát sinh lượt trả lời giả. Bỏ phương án nếu nhanh hơn nhưng cắt lời nhiều hơn. Gửi sớm vế đầu chỉ tiết kiệm trung vị 47 ms ở riêng khâu gom chữ, chưa đáng ưu tiên.

## 3. Đi thẳng và giữ vật trước mặt — M

Tính lại từ kết quả MuJoCo, các lượt `S/*`, mỗi cấu hình sáu lượt.

| Cấu hình | Góc lệch vật trung bình tuyệt đối | Góc thân xoay trung bình tuyệt đối |
|---|---:|---:|
| Hiện tại | 18,0° | 8,3° |
| hold1 | 15,8° | 11,6° |
| **hold2** | **7,9°** | 7,1° |
| imu | 9,2° | 6,9° |
| bias | 15,5° | 10,4° |

`controller/src/app/ApplicationPolicy.cpp:58–89` đặt lại hướng chuẩn khi gyro vượt ngưỡng, khi đi chậm hoặc có lệnh lái. `controller/config/locomotion.yaml:37–41` đang dùng ngưỡng 0,3 rad/s, Kp 0,9 và tốc độ tối thiểu 0,15.

`visual_segments.py:174,239` đi từng đoạn theo tích phân lệnh, không sửa theo góc vật trong đoạn đi mù.

**Suy luận:** hold2 giảm nhiều góc lệch vật nhưng chỉ giảm 1,2° góc xoay thân. Có dấu hiệu đường đi lệch ngang hoặc các sai số bù nhau. Chưa thể kết luận nguyên nhân chỉ từ góc cuối.

**Làm:** thử hold2 với ngưỡng 3, Kp 2, tốc độ tối thiểu 0,05. Chỉ bật cho lúc đi tới vật, chưa đổi mặc định chung vì tham số này cũng tác động khi lái tay và tới policy khác. Ghi quỹ đạo ngang, yaw, số lần đặt lại hướng và góc vật từng bước. Tách riêng ba thay đổi để tìm yếu tố có ích.

**Đạt:** ít nhất 30 lượt ghép cặp, góc vật trung bình ≤8°, yaw ≤7°, lệch ngang giảm, không tăng ngã hay dao động. Bỏ nếu chỉ đẹp góc cuối hoặc gây giật khi chuyển sang lái tay.

## 4. Chỉ tay và chọn đúng vật — M

**Chỉ tay.** Tám lượt `P/*` thực sự chỉ lệch 7,3–19°, hai lượt ngoài tầm bị từ chối. `vision_config.json:2`, `vision_geometry.py:82–92` giả định 1,5 m. `test/ai_lab/mujoco_loop/trial.py`, hàm `point`, đo sai số khớp lớn nhất 5,6–7,4°. Đây là hai đại lượng khác nhau, không thể trừ trực tiếp.

Thử cấp khoảng cách thật trong mô phỏng, sau đó tách sai số hình học và bám khớp. Đạt nếu trung bình ≤5°, tối đa 8° trên cùng tư thế. Nếu cấp đúng khoảng cách vẫn lệch, chuyển sang kiểm tra điều khiển tay. Không tăng lực khớp tùy tiện.

**Chọn nhầm.** `test/ai_lab/vla/P03_DECISION.md:38` xác nhận 5/24 cảnh thiếu vật. `openai_grounding.py:155–170,283` đã chặn nhãn mâu thuẫn nhưng model có thể gọi bóng hồng là bóng đỏ.

Thử kiểm tra lại vùng ảnh được chọn trước khi hành động. Đạt 0/24 chọn sai và kiểm tra thêm cảnh mới có vật thật. Bỏ nếu chỉ đạt bằng cách từ chối hàng loạt hoặc làm phản hồi quá chậm.

## 5. Nhận lệnh và khoảng dừng — M

- **S04-G1.** `service.py:149–180` nhận việc trước khi `runtime.py:225–279` có kết quả đo. Chuyển sang trạng thái đang kiểm tra, chỉ xác nhận đi khi đủ dữ liệu và hiệu chuẩn. Hai ca G1 phải hết lỗi, không phát lệnh chuyển động khi thiếu dữ liệu. Giữ chế độ quan sát.
- **Mất dấu.** `visual_segments.py:113–121,218–225` có thể đi tiếp theo ước lượng. Ca `C/vision_lost` xác nhận. Đây là lựa chọn có chủ ý từ 2026-11-19, ghi trong chú thích của mã, để robot không bỏ dở giữa chừng. Đề xuất đổi thành dừng và tìm lại trước khi bước tiếp. Đạt khi không có đoạn tiến mới lúc mất dấu. Kiểm tra nguy cơ dừng quá thường xuyên.
- **Khoảng dừng.** 14 ca thông thường thực tế là 0,979–1,255 m từ tâm thân tới mặt vật. `approach.json:30–31,246–251` và `visual_segments.py:101–127` trừ 0,24 m, bỏ đoạn dưới 0,02 m nên có thể báo xong ngay dưới 1,26 m. Depth báo xa hơn 40% từng khiến robot tới 0,82 m. Thử điều chỉnh theo quãng trôi đo được. Mục tiêu 0,90–1,10 m ở điều kiện chuẩn. Bỏ nếu khoảng hở nhỏ nhất giảm trong ca depth sai.

## 6. Mất mạng — để sau, L

`MODEL_BENCHMARKS.md:80–108` xác nhận local đúng 140/232. Có 62/92 lượt sai thuộc nhóm hành động vốn bị hạn chế công cụ. Loại nhóm này còn **108/138**, riêng trò chuyện 44/50. Đường thoại hiện tại chưa nối model local.

Chỉ thử dự phòng trò chuyện khi mất mạng. Giữ khóa hành động, không trả lời trùng, vượt lại 21 ca ngắt mạng. Dừng nếu Jetson thiếu tài nguyên hoặc không có đường phát tiếng khi ngoại tuyến.

## 7. Thứ tự thực hiện

1. Sửa lỗi micro ngừng gửi quá sớm. Việc nhỏ, lợi rõ nhất.
2. Chạy song song: giảm chờ và cắt lời, giữ hướng khi đi, sửa G1 và mất dấu.
3. Tiếp tục tách sai số tay, kiểm tra chọn nhầm vật và hiệu chỉnh khoảng dừng sau khi ổn định đường đi.
4. Có robot mới đo tiếng thực phát ra, tiếng vọng, độ trễ mic, độ trượt chân, IMU, camera, depth, sai số tay và tải Jetson. MuJoCo chưa thay thế được các phép thử này.

Các ngưỡng đạt trong file là đề xuất, có thể chỉnh sau lần đo đầu. Mục nào không cải thiện rõ so với bản cũ thì bỏ.

**Không làm lúc này:** huấn luyện VLA, đổi toàn bộ model, bù lái cố định, bỏ thẳng 24 cm dự phòng hoặc coi gửi chữ sớm là robot đã nói nhanh hơn. Giữ nguyên việc bỏ qua thử âm thanh ElevenLabs theo yêu cầu chủ robot.

Mọi thay đổi sau kiểm tra chỉ thực hiện trên nhánh cá nhân. `assistant/` là bản xuất, khi sửa phải cập nhật hash trong `EXPORT.json` và đồng bộ nguồn xuất để tránh mất sửa đổi.
