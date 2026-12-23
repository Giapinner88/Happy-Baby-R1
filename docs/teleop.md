# Teleop Quest 3 (chạy trên robot)

> **Chỉ dùng khi robot treo/cố định trên giá và có người giữ E-stop.** Lần thử phần cứng gần nhất
> (bounded suspended pilot) chưa đạt; chưa có bằng chứng nào cho phép teleop khi robot đứng trên sàn.

## 1. Đường dữ liệu

```text
Quest Browser (WebXR) --Wi-Fi wlan0:8012--> quest_bridge.py
  -> run_r1_vendor_ik_stream.py   (IK R1_A5_ArmIK của Unitree, pin 845b25b)
  -> run_r1_vendor_targets.py     (giới hạn khớp, contract H4)
  -> teleop.hardware.high_level_sidecar --UDP 127.0.0.1:5560--> run_r1 -> rt/lowcmd
```

Tất cả chạy trong service `hb_teleop_runtime` trên robot; không cần laptop sau khi service khởi động.
Teleop chỉ điều khiển **10 khớp tay + 2 khớp đầu**. Chân và eo luôn do policy (LOCOMOTION) hoặc zero-torque (Mode Z) giữ.
Sidecar không có DDS publisher; `run_r1` là nơi duy nhất ghi `rt/lowcmd`.

## 2. Cài đặt (từ máy trạm)

```bash
./hb deploy teleop      # đồng bộ teleop/, tạo env conda hb_teleop, cert, /etc/hb/teleop/runtime.env, bật 2 service, in Quest URL
./hb ssh ./HB/hb teleop-check   # đọc rt/lowstate, không tạo publisher: phải thấy mode_machine=1, motors=35
```

`./hb field` cũng làm bước cài này.

**Chạy cùng trợ lý tìm vật.** Quest gửi vào `teleop_udp_port` (5560), agent tìm vật (`r1-p5-agent`) gửi vào cổng
riêng `assist_udp_port` (5561, `config/gestures.yaml`); `run_r1` phân xử. Quest đã START và đang bóp cò luôn thắng:
tay của tác vụ tìm vật thu về (`teleop_retract_s`) rồi Quest mới nhận, nên tác vụ đó thất bại và phải ra lệnh lại.
Nhả cò thì Quest thu tay trước khi tìm vật được dùng lại. Trợ lý chỉ nhận tìm/chỉ/đi tới khi START tắt: `run_r1` báo
cờ START qua integration thành `high_teleop` (1/0, `unknown` = controller bản cũ hoặc mất heartbeat, coi như bật) trong
`/run/hb/status.env`; `hb_assistant` từ chối với `teleop_on`, agent tìm vật kiểm tra lại trước mỗi bước. Các tiến trình
teleop chạy nền không còn chặn tìm vật (khi START tắt `run_r1` bỏ qua stream Quest, cần base và H4 zero-torque); agent
vẫn chặn `run_r1_policy_rollout.py`/`run_r1_upstream_ik_stream.py`. Test `integration/tests/test_teleop_start_gate.py`,
`integration_notifier_test`. Logic: `src/app/UpperBodyArbitration.hpp`, test
`upper_body_streams_test`. Robot từng ở chế độ tìm vật kiểu cũ có drop-in chặn Quest; bước cài teleop tự gỡ nó khi
agent trên robot đã dùng cổng 5561 (`./hb deploy object-search` trước). Chưa thử trên phần cứng.

Cấu hình duy nhất: [`teleop/config/teleop.yaml`](../teleop/config/teleop.yaml) (`robot_runtime.*`). Mặc định: chờ Quest và `rt/lowstate` vô hạn sau khi service khởi động (`first_input_timeout_s: 0`, `initial_state_timeout_s: 0`; sidecar chỉ phát STOP cho tới khi có target hợp lệ), `control_hz: 30`, `cpu_affinity: auto` (tách bridge / IK / mapper+sidecar khi có ≥ 4 lõi). Sidecar đọc giới hạn đầu thật của `run_r1` từ `controller/config/tuning.yaml` để không gửi gói bị receiver từ chối.
`elbow_mode: vendor` (mặc định) là IK gốc của vendor: chỉ bám tư thế tay, khuỷu do solver tự đặt. `elbow_mode: swivel` thêm mục tiêu khuỷu ước lượng từ hướng tay cầm (Quest không đo khuỷu), giữ nguyên trọng số vendor và chỉ thêm term khuỷu; chưa thử trên phần cứng. Kiểm tra mode đang chạy: `journalctl -u hb_teleop_runtime | grep elbow_mode`.
Bước cài cũng cấu hình mDNS (Avahi `hb-r1.local` trên `wlan0`) và, nếu UFW đang bật, mở cổng WebXR/mDNS/WebRTC cho subnet của Quest. Restart runtime không cần DISARMED: nếu đang ARMED, tay về tư thế nền như khi nhả deadman và phải bóp lại cò sau khi runtime lên.
Sửa trên máy trạm rồi chạy lại `./hb deploy teleop`. Đặt `enabled: false` để tắt và gỡ hai service.
Chỉ khởi động lại thì `./hb restart teleop` (dùng được cả khi robot đang ARMED).

Phía `run_r1`: `config/gestures.yaml` phải có `teleop_enabled: true`; cổng UDP `teleop_udp_port: 5560`.

## 3. Chạy một phiên

1. Robot treo trên giá, người giữ E-stop sẵn sàng. Bàn giao: `L2+R2` → giữ `R1+R2` ~1 s.
2. Vào trạng thái cho phép: **ZERO TORQUE** (`L2+Y`, chỉ từ IDLE, robot đang treo), hoặc **R2+X**. Mặc định teleop chỉ ở R2+X: START ở R2+A bị từ chối (log `START bi tu choi — teleop chi dung o R2+X`, phát `voice_teleop_refused`) vì R2+A dành cho tìm/chỉ/đi tới bằng giọng nói; `teleop_walk_mode_enabled: true` (`config/gestures.yaml`) cho bật ở R2+A như trước, miễn policy có contract hỗ trợ H4. Mặc định (`teleop_lock_base: false`) được vừa đi vừa teleop; đặt `true` thì phải thả cần về 0 trước START và base bị khóa suốt phiên. `teleop_policy` hiện là U2a (`u2a_seed42`, chỉ điều khiển chân; tay nhận trực tiếp từ Quest hoặc gesture; HB default pose, chưa có số đo đánh giá nào). Bundle `u1_seed42` (U1) còn trong repo để quay lại. Gesture nút tay cầm và gesture gọi bằng voice dùng được ở R2+X khi Quest chưa được cấp quyền H4; voice gesture vẫn chỉ bắt đầu khi không có lệnh di chuyển. Giữ tốc độ chậm (`R2+Xuống`); U1 dùng được tới ~1.1 m/s trong mô phỏng, U2a chưa có số đo đi bộ.
3. Lấy URL: `journalctl -u hb_teleop_runtime -n 50 | grep "Quest URL"` (theo IP hiện tại của `wlan0`).
   Trên Quest: cùng Wi-Fi, mở URL, chấp nhận chứng chỉ, **Enter VR**. Tab cũ phải reload.
4. **Nhấn START một lần** (nút trần, không kèm L1/L2/R1/R2) để cấp quyền teleop trong `run_r1`; nhấn lại để thu quyền ngay. Giữ nút không lặp lại lệnh. Với `teleop_lock_base: true`, START bị từ chối nếu lệnh vận tốc chưa về 0 và base khóa sau khi arm. Đổi policy R2+A ↔ R2+X sẽ tự thu quyền để tay về nền rồi mới swap. Cấp quyền chưa làm robot cử động: còn cần deadman cò Quest (bước 6).
5. Đưa người điều khiển và robot về tư thế neutral; **đỡ đầu robot ngang** (ở ZERO TORQUE đầu rũ xuống).
6. **Giữ cò phải** (deadman). Frame đầu tiên được chốt làm `source_zero`, encoder hiện tại làm `start_q`; target sau đó là độ lệch tương đối, bị chặn trong `max_offset_rad` (mặc định 0.15 rad).
7. Di chuyển chậm. Log `run_r1` in `[Teleop] stream ACTIVE` / `stream INACTIVE reason=...` ở mỗi lần đổi trạng thái.

**Đi bằng cần Quest:** khi stream đã ACTIVE (bước 4 + 6), cần trái Quest = tiến/lùi + sang ngang, cần phải (trục trái/phải) = quay; cần phải trục dọc không dùng. Giá trị chuẩn hóa [-1, 1], `run_r1` nhân với giới hạn slow/fast hiện tại (`R2+Lên/Xuống`) và áp cùng giới hạn tăng/giảm tốc như cần R3; deadzone `teleop_quest_base_deadzone` (0.15). Cần R3 khác 0 luôn được ưu tiên. Nhả cò phải, mất gói, rời LOCOMOTION hoặc thu quyền START → lệnh cần về 0 ngay (rồi giảm tốc theo `cmd_decel_*`). Cần bị bỏ qua khi `teleop_lock_base: true`; tắt hẳn bằng `teleop_quest_base_enabled: false` (`config/gestures.yaml`). Đường dữ liệu: bridge ghi `base_stick` → IK (passthrough) → targets (chỉ trên target enabled) → sidecar gửi gói `UTB1` 20 byte ngay sau frame UTL1 enabled cùng `seq` (xem `teleop/src/teleop/hardware/base_stick.py`); `run_r1` chỉ dùng gói này khi frame UTL1 đi kèm đang ACTIVE. Độ trễ lệnh đi qua tầng IK (tối đa ~`source_timeout_s` 0.3 s trước khi watchdog dừng). Chưa có bằng chứng phần cứng cho việc đi bằng cần Quest; sidecar và `run_r1` cũ/mới vẫn tương thích (UTL1 không đổi, `run_r1` cũ bỏ qua UTB1).

Cò trái không dùng. Nhả cò phải: stream gửi STOP, đầu nhả ngay, tay thu quyền rồi về trạng thái nền. Mặc định `release_debounce_s: 0`: pipeline sống tiếp sau khi nhả cò, bóp lại bất cứ lúc nào mà không khởi động lại. Mất tracking tay cầm trái giữa phiên: tay trái được giữ tại chỗ cho tới khi nhả hẳn cò phải (tay cầm vừa có lại không được tự kéo tay khi cò vẫn giữ). Gói lỗi, timestamp nguồn sai hoặc watchdog nguồn: sidecar gửi STOP và chỉ nhận target mới sau khi nhả hẳn cò.

START chỉ arm teleop; chưa bóp cò Quest thì vẫn dùng gesture tay cầm/voice ở R2+X được. Nếu bóp cò giữa một gesture, controller thu tay theo giới hạn return và đợi handover ổn định trước khi cấp quyền H4. Voice tự bật tool `execute` khi integration báo ARMED + LOCOMOTION + remote còn sống; `gesture_control.mode: off` là trạng thái khởi động. Voice-auto khi đang nói vẫn bật/tắt bằng double-click A.

**Camera robot:** nút **A tay phải** trên Quest đổi giữa passthrough và ảnh camera R1 (WebRTC VP8, phục vụ ngay trên robot ở cổng `camera_media_port` 8013, cùng origin HTTPS). Ở passthrough không đọc/giải mã frame. Tắt bằng `camera_enabled: false`. Camera lỗi không chặn teleop tay/đầu.

**Chẩn đoán nút tay cầm:** mở `https://hb-r1.local:8012/static/teleop/scripts/teleop/quest_input_probe.html` trên Quest (đóng tab teleop trước). Trang chỉ đọc WebXR, không gửi lệnh.

## 4. Dừng

- Bình thường: giữ tư thế → nhả cò phải → nhấn START để thu quyền.
- Bất thường (rung, sai chiều, va chạm, tiếng lạ, mất mạng, target không khớp người điều khiển): **E-stop ngay**, không chờ watchdog.
- Tự nhả quyền khi: mất gói > `teleop_timeout_ms` (300 ms), `enable=0`, nghiêng/gyro vượt ngưỡng, rời LOCOMOTION/ZERO TORQUE, mất tay cầm.
- Trước khi dừng/restart high-level: làm DISARMED theo [safety.md §3](safety.md). Teleop thì dừng/restart lúc nào cũng được (`./hb restart teleop`).

## 5. Mode Z: giữ chân và eo trên giá

Mặc định trong ZERO TORQUE chân/eo mềm. Bật `teleop_lock_others_enabled: true` (`config/gestures.yaml`) để giữ chân (IDL 0–11) và eo (12–13) bằng PD tại encoder chốt lúc teleop bắt đầu (`teleop_lock_kp: 20`, `teleop_lock_kd: 3`, `teleop_lock_max_rate_rad_s: 0.20`).
Chỉ dùng trên giá treo; **không** dùng để đỡ robot đứng trên sàn. Chân rung/kêu → dừng, đánh giá lại `kp/kd`.

## 6. Log

`teleop/logs/robot_runtime/<UTC>_robot_quest3/`: `quest_commands.jsonl`, `vendor_ik_stats.json`, `vendor_targets_diagnostics.jsonl`, `targets.jsonl`, `camera_webrtc.jsonl`, log từng tầng. Mẫu của sidecar ghi `stop_reason`, tuổi input/nguồn và `max_send_gap_s` mỗi khi trạng thái đổi. Log của `run_r1`: `journalctl -u hb_high_level -f`.

## 7. Cổng phần cứng còn mở

Chưa đạt: bám trên phần cứng thật (tầng IK đã đo trên máy trạm, chưa trên robot), giới hạn vận tốc/gia tốc được duyệt cho phần cứng, guard va chạm/mô-men, hành vi khi mất kết nối Quest, đối chiếu dấu/thứ tự khớp FK với robot.
Đã xác nhận trên robot: IDL 29 = head pitch, IDL 30 = head yaw (đo `rt/lowstate` 2026-08-29); `run_r1` là publisher `rt/lowcmd` duy nhất (`./hb test` kiểm tra tĩnh).
Bằng chứng chi tiết và các phép đo nằm ở nhánh `teleop`.
