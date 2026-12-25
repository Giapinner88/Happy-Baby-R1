# An toàn vận hành R1

Áp dụng cho mọi buổi chạy robot thật. Nếu tài liệu khác mâu thuẫn với trang này, dừng lại và hỏi; không suy đoán quy trình an toàn.

## 1. Quy tắc bất biến

1. **Một chủ `rt/lowcmd` duy nhất:** `hb_high_level` (`run_r1`). Không chạy hai bản `run_r1` (`pgrep -a run_r1` phải ra đúng 1 dòng). Teleop, voice, integration không bao giờ publish lệnh động cơ.
2. **Có người giữ E-stop**, không vận hành một mình. Mỗi buổi xác định rõ người vận hành và người giám sát an toàn.
3. **Bàn giao từ controller của hãng** đúng thứ tự: `L2+R2` (một lần) → giữ `R1+R2` ~1 s. `run_r1` từ chối arm nếu không thấy controller hãng (chống arm mù khi DDS lỗi).
4. **Teleop chỉ khi robot treo/cố định trên giá.** Chưa có bằng chứng cho phép teleop khi robot đứng trên sàn (xem [teleop.md](teleop.md)).
5. **Không đặt secret trong repo.** API key và cấu hình riêng robot nằm ở `/etc/hb/stack.env`; deploy không ghi đè file này.
6. **Ghi log mỗi buổi** theo [test_log_template.md](test_log_template.md).

## 2. Trước khi chạm vào robot

- Robot đã ở trạng thái an toàn và cô lập khỏi lệnh điều khiển đang chạy.
- Không đứng trong vùng quét hoặc vùng rơi của robot khi chưa có tín hiệu an toàn.
- Không ép khớp bằng tay khi robot có điện; không giữ các khớp đang chuyển động.
- Pin: không dùng pin phồng/nóng/hư hỏng; không để pin, dây nguồn, cáp mạng nằm lỏng trên lối đi. Không cắm/rút cáp khi robot đang chạy nếu chưa được cho phép.

## 3. DISARMED trước khi dừng, restart hoặc calib

`IDLE` và `ZERO TORQUE` **vẫn phát gói lệnh động cơ** — không phải DISARMED.

1. Đỡ/treo robot trước khi vào ZERO TORQUE (Mode Z).
2. Nhả deadman Quest và mọi nút R3. Chờ teleop thu tay hết.
3. Robot đứng yên, giữ đúng `R1+R2` trong `arm_hold_s` (hiện 1 s).
4. Chờ `DISARMED` / `high_armed=0`, rồi mới `./hb stop high` (trước auto-calib) hoặc `./hb restart all`.

`./hb stop all`, `./hb stop high`, `./hb restart all` tự từ chối khi chưa DISARMED. Không dùng `systemctl stop hb_high_level` trực tiếp khi robot còn armed.

Release bị chặn nếu: còn lệnh UDP mới trong hàng đợi, teleop đang active/thu tay, LowState hỏng/cũ, gyro > 0.15 rad/s, hoặc tốc độ khớp > 0.10 rad/s (kể cả khớp đầu). Phần mềm **không** biết robot có đang được đỡ hay không. Arm lại cần nhả hết nút, giữ lại từ đầu và thỏa lại cổng quan sát controller hãng.

E-stop (`L2+B`) là damping, vẫn armed. `L2+B+Y` đồng thời kết thúc ở ZERO TORQUE; vào trạng thái mềm hoàn toàn vẫn cần đỡ robot.

## 4. Giới hạn đầu (tạm thời)

| Trục | Min | Max |
|---|---:|---:|
| Pitch (IDL 29) | −0.14 rad | +0.64 rad |
| Yaw (IDL 30) | −0.65 rad | +0.44 rad |

Làm tròn vào trong từ 66 774 frame encoder đã ghi; **chưa** phải giới hạn cơ khí/nhiệt/tải đã chứng nhận. Mọi nguồn lệnh đầu (gesture, teleop, tìm vật, Mode Z) đi qua cùng bộ giới hạn trong `LowCmdSender`.

## 5. Dừng ngay khi

- Robot mất thăng bằng, có dấu hiệu ngã, va chạm cơ khí, tiếng rít, rung, mùi khét hoặc nhiệt bất thường.
- Pin tụt nhanh bất thường, các khớp phản ứng không đồng nhất.
- Mất ổn định mạng/DDS, hoặc log báo lỗi/timeout/restart liên tục.
- Target teleop lệch với chuyển động người vận hành.
- Có người đi vào vùng test.
- Phát hiện cấu hình hoặc binary không khớp phiên bản đã kiểm tra (`./hb preflight` báo lỗi).

## 6. Thay đổi phần mềm

- Mã mới phải qua `./hb test` và `./hb preflight` trước khi chạy trên robot.
- Không đổi đồng thời logic điều khiển và cấu hình mạng trong cùng một lần thử nếu chưa có kế hoạch quay lại (cài lại commit cũ hoặc về bản gốc, xem [deploy.md](deploy.md)).
- Đổi policy theo [policies.md](policies.md); không chạy policy chưa có checksum trong manifest/`policy.yaml`.
- Khi `walk_policy` và `teleop_policy` là hai model **khác nhau**, lần đầu đổi chế độ R2+A ↔ R2+X phải làm trên giá treo, có người giữ E-stop.
- Tác vụ tìm vật cử động đầu/tay qua `assist_udp_port` **không cần START** (chỉ cần ARMED, R2+A hoặc R2+X, R3 sống, robot ổn định). Lần đầu chạy bản có hai cổng (tìm vật + Quest) phải thử trên giá treo, có E-stop: tìm vật một mình, rồi bóp cò Quest giữa lúc tìm vật đang chỉ tay (tay phải thu về rồi Quest mới nhận). Tắt luồng này: `assist_enabled: false`.
- Tìm/chỉ/đi tới ở **R2+X** (`assist_teleop_mode_enabled: true`) quay eo tới ±95° và đi bằng `teleop_policy`. Policy này **chưa được kiểm** với eo quay hay với đi tới, cả trong mô phỏng lẫn trên robot. Lần đầu phải trên giá treo, có người giữ E-stop. Tắt riêng R2+X: `assist_teleop_mode_enabled: false`.
- "Quay một vòng" (`turn_circle`) quay cả người 360° tại chỗ. Robot hỏi xung quanh có trống không và chỉ quay sau khi được đồng ý. Camera chỉ thấy phía trước, **không thấy hai bên và sau lưng**. Trên robot, lệnh bị từ chối khi watcher không trả lời được câu hỏi về vật ở gần. Chỉ mô phỏng (`HB_SIM_NETNS=1`) được quay khi không có câu trả lời đó: **không đặt biến này trên robot**. Mới thử trong mô phỏng: lần đầu trên robot phải treo giá, có E-stop. E-stop giữa vòng làm robot mềm người và ngã như mọi lúc đang bước.

## 7. Chưa được nghiệm thu trên phần cứng

Kiểm thử local (CTest, test hợp đồng) chỉ bao phủ hợp đồng phần mềm, không phải thăng bằng vật lý hay firmware động cơ. Còn mở: thời gian thực trên PC2, bàn giao khi robot được đỡ, tầm/tải khớp đầu, nghiệm thu E-stop phần cứng, hành vi mất tay cầm khi đứng dậy/nằm xuống (Mimic: bài chạy tới hết, chỉ guard tư thế bảo vệ; mất tay cầm lúc đọc tên bài/RETURNING thì hủy vào bài, chỉ có test với plant lý tưởng), đổi nóng giữa hai policy đi bộ khác nhau (chỉ có test hợp đồng với plant lý tưởng).

## 8. Guard theo trạng thái và reference

`controller/config/dance.yaml` bật chung `state_motion_guard: true`. Dance so
torso thực với reference đang phát (warmup, clip, cooldown); mặc định lệch trên
45° liên tục 100 ms thì ngắt. Locomotion/RETURNING/stand-up/stand-lock kiểm tra
nghiêng so với đứng thẳng theo `fall_*`. Không cần bật/tắt nghiêng theo từng bài.

Guard dữ liệu dùng mốc `steady_clock` do DDS callback ghi khi `LowState.tick`
thay đổi; mốc được chụp cùng gói dưới mutex. Tick đứng hoặc ngừng nhận quá
`motion_safety_state_timeout_s` (100 ms) vẫn dừng, kể cả gói lặp liên tục.
Vòng điều khiển đọc chậm rồi nhận một mẫu còn mới không gây `stale_state`, vì
đó không phải lỗi dữ liệu. Nhưng vòng lặp đứt quá cùng ngưỡng 100 ms thì dừng
dưới tên riêng `loop_overrun`: suốt khoảng đó không có khung PD nào được gửi và
lịch sử observation bị thủng, cảm biến tươi trở lại cũng không bù được. Hai lý
do tách nhau để log nói đúng nguyên nhân, không phải để nới lỏng mức bảo vệ.
Đây là tuổi tiến triển quan sát tại callback, không phải phép đo độ trễ vật lý
đầu cuối. Watchdog tuổi gói `state_timeout_ms` vẫn độc lập. Log STOP thêm
`progress_age_ms`, `observation_gap_ms`, `tick_advance`, `loop_gaps`,
`loop_gap_max_ms` để phân biệt dữ liệu cũ với consumer bị trễ.

Ngoài ra mỗi chu kỳ dài hơn 10 ms (bỏ lỡ từ 5 khung PD) được ghi thành dòng
`[LoopTiming] gap_ms=... state_age_ms=... progress_age_ms=... state=...`, gom
theo cửa sổ 1 giây, KHÔNG dừng robot. Dùng các dòng này để biết máy có bị trễ
lập lịch hay không trước khi bàn tới chuyện đổi ngưỡng. `stdout` nay đệm theo
dòng nên mốc thời gian trong journal đúng với thứ tự sự việc.

Đoạn cuối đã về đứng được nhận diện tự động từ NPZ: phần reference liên tục
đến hết bài có torso nghiêng ≤10°, tốc độ chân/waist ≤0.6 rad/s, tốc độ đổi
hướng nghiêng ≤0.5 rad/s và dài ít nhất 0.3 s. Chỉ đoạn cuối này được thêm
kiểm tra upright theo `fall_*` (mặc định nghiêng >50°/30 ms, hoặc >30° kèm
gyro >4 rad/s/30 ms), bên cạnh kiểm tra lệch reference. Giữ kiểm tra nhanh
qua cooldown nếu bắt đầu từ đoạn đó; cooldown từ tư thế khác chỉ thêm kiểm
tra này sau khi reference hoàn tất về đứng và đạt điều kiện tĩnh.
Log mới: `dance_upright_tilt`, `dance_upright_fast_flip`. Không áp luật upright
cho đoạn roll/flip chủ động hoặc khoảng đứng nghỉ trước động tác lộn tiếp theo;
không cần bật/tắt theo từng policy. Các ca đẩy đã thử dừng trước tiếp xúc sàn
ngoài bàn chân; đó là bằng chứng trong sim, không bảo đảm mọi kiểu ngã hoặc
hành vi firmware trên robot.

Khi lỗi: log `[MotionSafety] STOP reason=...`, về **IDLE/damping đúng như L2+B**,
vẫn armed; dùng nguyên gói damping hiện tại (`mode=0`, `q=dq=kp=kd=tau=0`), không
thêm Kd/gain mới. Hủy bài và các yêu cầu đang chờ, không tự tiếp tục bài vừa ngắt.
Dữ liệu thô NaN/Inf/quaternion hỏng, tốc độ khớp quá mức và LowState không tiến
triển quá 100 ms được kiểm độc lập với góc nghiêng. Lệnh mục tiêu/observation
không hữu hạn hoặc lỗi inference cũng chốt ngắt.

**Không cần DISARM/restart để hoạt động lại.** Khi robot đã được đỡ/ổn định,
nhả điều khiển rồi ra lệnh mới theo trình tự có sẵn: L2+Lên để chuẩn bị đứng;
STAND LOCK → R2+A/R2+X để vào locomotion → chọn dance. Đang nằm thì lệnh đứng
vẫn vào trình tự GET UP cũ nếu có clip hợp lệ, không ép thẳng về thế đứng.
Từ IDLE không nhảy thẳng vào locomotion/dance.

Trước khi nhận lại lệnh, phải có LowState hợp lệ và tick vật lý tiến triển;
gyro/tốc độ khớp (kể cả đầu) phải qua ngưỡng tĩnh hiện có `mimic_entry_gyro_max`
và `mimic_entry_dq_max`. Chỉ nhận lệnh mới sau khi đã nhả điều khiển; lệnh bị
từ chối không xếp hàng chờ robot tự ổn định để chạy. Dựng thẳng, nối lại cảm
biến hoặc nhả nút đơn thuần đều không tự khởi động policy. Guard vẫn hoạt động
ở lần chạy tiếp theo. Nếu muốn DISARM/dừng service, giữ quy trình mục 3 như cũ;
không còn đường DISARM đặc biệt từ guard-IDLE.

Ngắt lệnh không bảo đảm hạ người an toàn. Guard chỉ bắt sai lệch vượt ngưỡng;
robot vẫn có thể chạm sàn hoặc rơi khi bám đúng reference. Process điều khiển
chết/treo hoàn toàn cần watchdog riêng ở bên nhận lệnh. Bằng chứng 19/19 ca
fault-response trong MuJoCo và kiểm thử packet-sink runtime không phải nghiệm
thu firmware hay robot thật. Tích hợp này không đổi policy, gains hoặc logic
nội suy/thoát bài.
