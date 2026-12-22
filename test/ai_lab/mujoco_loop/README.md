# Đi tới vật và chỉ tay trong MuJoCo

Chạy khép kín trên máy train: `run_r1` thật với policy đi bộ đang chọn, vòng điều khiển thật của `assistant/` (`p6_robot_local/runtime.py`, `RollingApproach`, APV1, UTL1), robot là MuJoCo. Chỉ phần camera và depth được thay bằng khoảng cách lấy từ mô phỏng, thêm sai số và độ trễ (`sim_sensor.py`).

`run.sh` đặt mọi tiến trình vào một vùng mạng riêng chỉ có loopback, `trial.py` từ chối chạy nếu thấy card mạng khác. Không có đường nào tới robot.

## Chuẩn bị

1. Chép `r1_sim_standalone/unitree_mujoco/{common,simulate,unitree_robots}` ra thư mục riêng, trỏ `third_party` về bản gốc, `patch -p1 < simulator_bridge.patch` trong `unitree_mujoco/`, build đích `unitree_mujoco`. Bản vá thêm byte tay cầm, giá đỡ lúc arm, vị trí vật và ghi trạng thái vật lý.
2. Build `run_r1` từ `controller/`.
3. Tạo thư mục project: chép `controller/config`, liên kết `policies`, `motions`, `src`. Trong bản chép đặt `arm_no_builtin_timeout_s: 2` (mô phỏng không có bộ điều khiển hãng để bàn giao) và `voice_enabled: false`.

```bash
PYTHON=<python có mujoco, cv2> bash run.sh --sim <cây mô phỏng> --controller <run_r1> \
  --project <thư mục project> --out <thư mục mới> --distance 2 --bearing-deg 15
```

Với `--loop`, ca đi tới nơi sẽ chỉ tay tiếp bằng đúng luồng sản phẩm; sai số thật nằm ở `real_pointing_error_deg`, thử lỗi giữa chừng bằng `--pointing-fault cancel|takeover|stick|estop` (tay bắt đầu nhấc thì đếm 4 s). Loa được giả bằng tệp dấu: trễ 1,5 s, nói 2 s, thời gian là giả định.

Một ca mất khoảng 30 đến 60 giây, dùng một nhân CPU. Các ca chạy song song được. Danh sách ca: `cases_approach.txt`, `cases_point.txt`, dòng nào cũng là tên rồi tới tham số.

## Không mô phỏng

Ảnh, tracker, sai số depth thật, độ lệch gắn camera, khớp đầu (model không có), tìm vật và xoay mặt, giọng nói, sàn không phẳng, người hay vật cản. Vì vậy kết quả không thay cho H03 và H04.

## Đi nhanh (W2): khung có dấu thời gian chụp, lỗi cảm biến và ma trận 115 ca

Camera giả là `StampedSensor` và `perception_stamped`. Cảm biến lấy tư thế thật ngay lúc chụp, ghi cùng thời điểm yêu cầu chụp vào tiêu đề khung (`local_requested_monotonic_s`, `sim_snapshot`). Worker chỉ đọc khung đó, tính tầm và hướng từ tư thế của khung, rồi mới cộng độ trễ `--delay-s`. Không ai đọc lại `Truth()` lúc phát để gán cho dấu thời gian cũ. Không mô phỏng odometry.

"Tiến thực" là quãng phẳng từ chỗ robot bắt đầu ca, tính theo tư thế của chính khung đang xét.

| Cờ | Tác dụng |
|---|---|
| `--speed-mps`, `--accel-mps2` | giới hạn vận tốc và gia tốc (không đặt thì giữ giá trị trong profile) |
| `--drop-frames 1|2` | cứ mười hai khung chụp thì rớt một khung hoặc hai khung liền nhau |
| `--loss-mode` `--loss-after-m` | tracker mất khi tiến thực đạt 0,10 đến 0,40 m. Mềm (hình học): `weak_recover` (recovering rồi tracked lại), `weak_latched` (recovering, lost `geometry_gate`, lost_latched). Cứng: `appearance_mismatch`, `gone` (`object_outside_image`), `identity_change` (đổi `target_id`). Khung đã mất không còn tầm hay điểm thân. Sau mất mềm, worker được mô hình hóa là gieo lại tại chỗ: khi robot đã đứng yên 1,5 s và vật còn trong ảnh, hai khung xác nhận rồi tracker báo tracked trở lại (một lần mỗi ca); mất cứng thì không bao giờ |
| `--verdict-gap-s` `--verdict-gap-after-m` | không có verdict mới cho đến khi verdict cuối đã cũ đủ số giây này (0,45 / 1,5, robot được đi tiếp tối đa 1,0 s từ lúc chụp khung tracked cuối). Khung ảnh vẫn đến, không phát lại verdict cũ |
| `--camera-gap-s` `--camera-gap-after-m` | không có khung mới cho đến khi khung cuối đã cũ đủ số giây này, tức là tuổi camera lớn nhất planner thấy. `inf`: tiến trình camera chết, phải dừng ngay |
| `--worker-fault death|hang` `--worker-fault-after-m` `--worker-hang-s` | tiến trình perception thoát đột ngột (`os._exit`) hoặc đứng `--worker-hang-s` giây, không phát gì |
| `--depth-map compressed` | tầm xa đọc ngắn: thật 1,5 m đọc 1,3 m, thật 2,0 m đọc 1,4 m, tuyến tính giữa và sau đó, giữ nguyên dưới 1,2 m. Chỉ hai điểm 1,5 và 2,0 là số đo thước, góc 1,2 m và độ dốc sau 2,0 m là giả định. Áp trước `--range-bias` và nhiễu |
| `--control-jitter-ms` | một lệnh APV1 trong năm bị gửi muộn tới chừng này (host chậm); `jitter_max_s` ghi trong kết quả. Hợp đồng quyền sống 100 ms: tick 50 ms cộng trễ quá khoảng 45 ms thì bộ nhận tự ngắt phiên (ACK `status=12`), đó là hành vi an toàn chứ không phải lỗi cảm biến |
| `--limit-s` | thời gian tối đa chờ ca (mặc định 200 với `--loop`, 110 nếu không) |

Mỗi lỗi chỉ xảy ra một lần mỗi ca: vòng tìm lại sau đó (tiến trình cảm biến mới) bắt đầu khỏe, dựa vào dấu mốc đã ghi. Dấu mốc lỗi (`marks.jsonl`) ghi lúc verdict mang lỗi được phát, kèm thời điểm chụp và vị trí của khung tốt cuối (`last_good_capture_s`, `last_good_pelvis`).

Thêm vào kết quả: `yaw_reversals_gt_1deg` (đảo chiều yaw quá 1 độ so với cực trị trước, yaw làm mượt 1 s, chỉ đếm khi thật sự đi, cộng các chặng) bên cạnh `yaw_rate_reversals` cũ; `arrival_reported`, `arrival_ground_truth` (0,75 đến 1,20 m từ khung chậu tới mặt vật và lệch không quá 8 độ, đo trong mô phỏng khi robot đã đứng yên) và `false_arrival`; `after_fault_first_stop_travel_m`; `stop_reasons` (lý do dừng của từng chặng); lệnh đã được ACK (`max_forward_command_mps`, `max_forward_slew_mps2`, `reverse_commands`, `yaw_commands`, `leg_commanded_m`, `total_commanded_m`, `motion_s`), `after_zero_travel_m` và `after_zero_stop_s` sau lệnh zero cuối, `fault_to_zero_s`, `capture_to_zero_s`, `capture_to_stop_travel_m`, `forward_after_fault_s`, `max_forward_tracked_age_s`, `ack_16_count`.

### Ma trận

```bash
PYTHON=<python có mujoco, cv2> python run_w2_matrix.py --sim <cây mô phỏng> --controller <run_r1> --project <thư mục project> \
  --out <thư mục mới> --workers 7
python run_w2_matrix.py --out <thư mục> --rerun infra   # chỉ chạy lại ca hạ tầng
python run_w2_matrix.py --out <thư mục> --summary
```

115 ca: 58 danh định (3 khoảng cách x 3 hệ số tầm x 6 seed, cộng 4 ca 3 m không lệch), 3 ca 1,5 m, 6 góc lệch ban đầu (5, 10, 25 độ mỗi bên), 6 rớt khung (2 ca rớt một, 4 ca rớt hai khung liền), 6 bậc tốc độ thấp, 8 mất mềm hoặc cứng x 4 vị trí, 4 mất hẳn hoặc đổi định danh, 3 verdict gap (0,45 s đi tiếp, 1,5 s phải dừng rồi nhìn lại, 1,5 s ở cuối chặng), 7 camera và worker (hụt 0,45 s và đứng 0,3 s đi tiếp, hụt hoặc đứng 1,5 s dừng rồi nhìn lại, chết thì dừng ngay), 4 depth nén, 6 hủy hoặc tay cầm hoặc dừng khẩn, 4 host jitter. Seed nghiệm thu 2000 đến 2999, seed lỗi 3000 đến 3999, seed hiệu chỉnh 1000 đến 1099 không dùng ở đây. Tối đa 14 ca song song, mỗi ca một thư mục mới, `manifest.jsonl` để chạy tiếp.

Mỗi ca ra PASS, FAIL, INFRA_FAILURE (mô phỏng hoặc controller không lên, ACK quá hạn, hệ số thời gian thực dưới 0,9 trừ nhóm jitter, thiếu kết quả), TIMEOUT hoặc NOT_RUN. ACK `status=16`, bị từ chối quyền, ngã hay chạm vật luôn là FAIL ngay lần đầu. Ca hạ tầng chạy lại một lần cùng seed, lần đầu vẫn nằm trong manifest và bản tóm tắt liệt kê mọi lần chạy lại. Ca chưa có PASS hoặc FAIL tính là chưa đạt.

Khi mất khung, tuổi khung tracked cuối tối đa 1,0 s cộng một tick, quãng từ khung tốt cuối tới lúc đứng yên tối đa 0,64 m (0,40 m/s × 1,05 s + 0,196 m phanh = 0,616 m). Mất khung ngắn phải tới nơi mà không dừng vì thiếu khung, mất khung dài phải dừng, nhìn lại rồi tới nơi.
