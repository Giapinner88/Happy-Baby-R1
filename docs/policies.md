# Policy và tích hợp kết quả từ các nhánh

Nhánh này chỉ nhận **kết quả** (ONNX/NPZ, cấu hình, motion) từ các nhánh năng lực. Mã train, mô phỏng và thí nghiệm ở lại nhánh gốc.

| Nguồn | Đưa vào đâu | Trạng thái |
| --- | --- | --- |
| `loco` (đi bộ) | `controller/policies/locomotion/<tên>/` (bundle) + `controller/config/locomotion.yaml` | `teleop_policy` hiện chọn `u5_seed42` (gait FSM + history, chưa có bằng chứng nghiệm thu phần cứng). U1, U2a, U3 và U4 còn trong repo để đối chiếu hoặc rollback; xem README từng bundle. |
| dance / mimic (GMR) | `controller/policies/dance/<tên>/` + `controller/config/dance.yaml` | Đang dùng; xem §4 |
| `teleop` | `teleop/` | Dùng đường chạy trên robot (H4). Mã của nhánh teleop chưa hỗ trợ H4 nên chưa đưa vào |
| `vla` (dataset/LeRobot) | — | Chưa tích hợp |

## 1. Chọn policy đang chạy

- Đi bộ: mỗi policy là một **bundle** `controller/policies/locomotion/<tên>/` gồm `policy.onnx` + `policy.yaml` (`contract`, `sha256`). Chọn trong `controller/config/locomotion.yaml`:
  - `walk_policy: <tên>` — policy chạy khi chọn R2+A;
  - `teleop_policy: <tên>` — policy chạy khi chọn R2+X; bỏ trống = dùng chung `walk_policy`. Hai phím chỉ chọn policy; teleop hành xử như nhau ở cả hai (`teleop_lock_base` trong `gestures.yaml`). Policy có contract hỗ trợ H4 (`flat_plus_gait_h4_v1`, `r1_wb_legs_v1_blind`) là teleop được; contract khác thì START bị từ chối ở phím đó, không chặn khởi động.
  - Hai bundle khác nhau phải trùng `default_joint_pos` của tay; chân + eo được lệch ≤ 0.10 rad (đổi chế độ blend `blend_time_s`), lệch hơn thì run_r1 từ chối khởi động. `./hb policy list` cho biết bundle nào đang được chọn.
- Route cũ `flat_model` + `flat_policy_contract` vẫn chạy được để rollback/so sánh (đọc từ `policies/flat/` hoặc `policies/locomotion/_archive/flat_plus/`); không được khai cùng lúc với `walk_policy`.
- Nhảy: `controller/config/dance.yaml` → `dance_1` … `dance_7` (slot ứng với nút trong [controls.md](controls.md)).
- Gain eo theo bundle: `waist_kp` + `waist_kd` (đi cùng nhau; kp 10–400, kd 0–20) trong `policy.yaml` ghi đè gain metadata của `waist_roll`/`waist_yaw` trên robot, nhân `policy_kp_scale`/`policy_kd_scale`. Chỉ cho policy giữ eo bằng PD (eo không phải action); khớp là action của policy thì `run_r1` từ chối khởi động (eo của U10 vẫn là khớp giữ). Đây là lệch khỏi động lực học lúc train, ghi vào README của bundle. Đổi R2+A ↔ R2+X đổi gain eo ngay (target vẫn blend). Hiện không bundle nào dùng.
- Toàn vẹn: `run_r1` kiểm `sha256` trong `policy.yaml` của cả hai bundle lúc khởi động; test `policy_artifact_manifest_test` kiểm mọi bundle và `_archive/flat_plus/SHA256SUMS`. `integration/config/model_manifest.conf` ghi SHA của walk policy; `./hb policy use` cập nhật file này, `./hb_new_full.sh` chỉ chép nó.

Tên bundle hỗ trợ `nhóm/tên`, ví dụ `walk_policy: armfree/nomirror_d20`; tên phẳng cũ vẫn dùng như trước. Bốn bản ArmFree checkpoint 14999 được gom trong [`controller/policies/locomotion/armfree/`](../controller/policies/locomotion/armfree/README.md): `nomirror_d20`, `nomirror_d25`, `speed20_oldaction_d20`, `speed20_nominal_d20`. `./hb policy list` liệt kê đường dẫn đầy đủ để chép vào config. Việc thêm nhóm này giữ nguyên lựa chọn active và các giá trị tuning.

Bốn bản này yêu cầu FSM `flat_plus_gait_fsm_legs12_stand_recovery_v1`: RMS trên 12 khớp chân, settle 0.5 s; phase `episode_clock_command_gated_v1`: thời gian từ reset, frame đầu t=0, thời gian vẫn chạy ở STAND, sin/cos bằng 0 nếu norm lệnh ba chiều <0.1. Runtime bật từng nhánh bằng metadata; các bundle cũ giữ cách xử lý cũ. Damping/action/default pose lấy từ metadata đúng run, không lấy nhầm của policy khác. Đã có bằng chứng mô phỏng và kiểm tra contract; chưa nghiệm thu trên robot.

## 2. Hợp đồng locomotion

Chu kỳ phase và dwell của FSM **đi theo bundle**, không khai trong
`locomotion.yaml`: mỗi `policy.yaml` có `gait_period_s` (và
`gait_settle_dwell_s` với contract `flat_plus_gait_h4_v1`), là bản sao metadata
ONNX dập lúc `./hb policy add`. Đổi `walk_policy` là chu kỳ tự đổi theo.
`walk_gait_period_s` / `teleop_gait_period_s` vẫn đọc được nhưng chỉ là tripwire:
runtime bắt chúng khớp metadata, đặt lệch là chết lúc khởi động, nên không dùng
để chạy khác lúc train được. `gait_settle_dwell_s` thì **không** như vậy: nó là
tuning runtime của FSM, chỉ bị đối chiếu với metadata ở nhánh phase
command-gated và ở legs12; bundle khác đặt lệch được mà không báo gì (xem
`flat_plus_gait_0917_armfree/policy.yaml`, cố ý để 0.5 trong khi ONNX ghi 1.5).
Mỗi bundle gait còn khai `gait_phase_source` (`command_gated` hoặc
`episode_clock`): hai bundle cùng `gait_fsm_contract` có thể khác nhau ở đây,
nên runtime đòi bundle nói rõ thay vì suy từ sự có mặt của khoá metadata. Khoá trần
`gait_period_s` chỉ thuộc route cũ `flat_model`; đặt nó cùng `walk_policy` là
lỗi config và bị từ chối.
Walk hiện chọn [MJLab T1/checkpoint19999](../controller/policies/locomotion/t1_settle05_iter19999/README.md)
với T=1s; U4 ở route teleop giữ T=0.6s. Đây là tích hợp local, chưa nghiệm thu robot.

| Contract | Input | Quan sát |
|---|---:|---|
| `flat_plus_h4_v1` | 332D | 4 frame 83D chuẩn, term-major, cũ → mới |
| `flat_plus_h5_v1` | 415D | 5 frame 83D (runtime hỗ trợ; chưa có artifact trong repo) |
| `flat_plus_gait_h4_v1` | 335D | H4 + one-hot `STAND,WALK,W2S` hiện tại |
| `legacy_83` | 83D | `policies/flat/`, giữ để rollback |
| `r1_wb_legs_v1_blind` | 71D → **12** | 59 phần tử đầu của frame 83D + 12 raw action; policy chỉ điều khiển chân, eo giữ default, tay thuộc teleop/default (không mask obs tay). Chỉ qua route bundle |
| `r1_wb_legs_gait_h4_v1_blind` | 287D → **12** | 4 frame 71D của contract trên, term-major cũ → mới, + one-hot `STAND,WALK,W2S` của FSM 12 chân (dwell, ngưỡng, push exit lấy từ metadata ONNX). Chỉ qua route bundle (`u4_seed42`, `u11_seed42`, `u12_seed42`, `u13a_seed42`, `u14a_seed42`, `u14c_seed42`) |
| `r1_wb_legs_armres_gait_h4_v1_ref` | 408D → **22** | 12 chân + 10 residual tay. Frame 101D = 59 + `actions[22]` + `arm_q_ref[10]` + `arm_dq_ref[10]`, 4 bước term-major + one-hot + `arm_authority` g. Tham chiếu tay = teleop/gesture (default khi không ai cầm) qua `ArmReferenceFilter` (4 rad/s, 14 rad/s²) ở 50 Hz; target tay = clamp(q_ref + g·0.2·clip(a), soft limit 0.9); overlay không ghi đè tay. g = `armres_authority_idle` / `armres_authority_overlay` (`locomotion.yaml`). Chỉ qua route bundle (`u10_seed42`) |
| `r1_wb_legs_waist_gait_h4_v1_blind` | 295D → **14** | Như trên nhưng frame 73D (`actions[14]`): policy xuất 12 chân + `waist_roll`, `waist_yaw`; eo nhận default + scale × action, tay vẫn thuộc teleop/default. Chỉ qua route bundle (`u7_seed42`, `u8_seed42`) |
| `r1_armfree0917_multigait_h4_v2573` | 355D → **24 + nhịp** | 332 (H4) + 23 conditioning FSM thô; output 25 = 24 khớp + lệnh nhịp (index 24). FSM 8 mode, đồng hồ do policy điều khiển (không có `gait_period_s`), cổng dáng đứng theo FK chân. Chỉ nhận đúng các nguồn v2573/v2574 theo `task_id` + sha nguồn/config. Không gesture, không teleop H4. Chỉ qua route bundle (hiện chạy `multigait/v2573_turnabduct_iter24999`). Nhận lệnh cần thô (bỏ `cmd_accel_*`/`cmd_decel_*`), kẹp về miền train vx [-1, 2.0], vy ±0.6, yaw ±1.5 |

Model nào cũng phải qua kiểm tra shape ONNX, metadata contract, metadata gait FSM và metadata PD trước khi preflight đạt. `r1_wb_legs_v1_blind` còn kiểm `observation_layout`, `joint_names`, `action_joint_names` và `gait_period_s` == `locomotion.yaml`; test `wb_legs_golden_test` so obs/action/target với golden Python (`controller/scripts/make_wb_legs_golden.py`). `r1_wb_legs_gait_h4_v1_blind` kiểm thêm metadata history và mọi hằng số FSM; `wb_legs_gait_golden_test` so mode/obs/action/target 130 bước với FSM gốc của nhánh loco (`controller/scripts/make_wb_legs_gait_golden.py`); `wb_legs_waist_gait_golden_test` (U7) và `wb_legs_waist_gait_u8_golden_test` (U8) làm như vậy cho contract có eo, kiểm thêm `upper_body_reference_joints` chỉ gồm tay. Model `flat_plus_*` không hỗ trợ overlay tay gesture kiểu legacy.

### Bundle ArmFree Mirror 15k (24/10/2026)

`armfree_mirror_d25_15k_20261024` đã đóng gói từ checkpoint cuối Mirror knee/ankle2.5; **chưa được chọn trong config đang chạy**. `walk_policy`, `teleop_policy`, giới hạn tốc độ và model manifest giữ nguyên. Bundle có provenance, exact gains/scales và báo cáo so4checkpoint cuối. FSM mới `flat_plus_gait_fsm_legs12_stand_recovery_v1` chỉ tính RMS12khớp chân; runtime chọn theo metadata và kiểm chính xác tên khớp. Legacy FSM giữ24khớp. Runtime cần build lại trước khi dùng bundle này; chưa deploy hoặc nghiệm thu robot. Chi tiết: [README bundle](../controller/policies/locomotion/armfree_mirror_d25_15k_20261024/README.md).

Bundle bổ sung `armfree_nomirror_d20_15k_20261024` chứa NoMirror damping2.0/checkpoint14999, cùng contract12chân và metadata đúng run riêng. Bundle này cũng **chưa chọn trong config**, chưa deploy. [Provenance và kết quả](../controller/policies/locomotion/armfree_nomirror_d20_15k_20261024/README.md).

### Bốn bundle locomotion theo pha native (26/10/2026)

| Bundle | Checkpoint nguồn | Vai trò |
|---|---|---|
| `armfree_nomirror_d20_nativephase_15k_20261026` | AB_NoMirror_D20 /14999 | Baseline tổng thể, coverage tới1.5m/s |
| `armfree_nomirror_d25_nativephase_15k_20261026` | AB_NoMirror_D25 /14999 | Đối chiếu knee/ankle damping2.5, hip2.0 |
| `armfree_speed20_oldaction_d20_15k_20261026` | Speed20_OldAction /14999 | Coverage2m/s, knee scale.1575/ankle.328125 |
| `armfree_speed20_nominal_d20_15k_20261026` | Speed20_NominalAction /14999 | Coverage2m/s, knee scale.15/ankle.3125 |

Mỗi bundle có `README.md`, `policy.yaml` và `packaging.json` ghi exact PD/action/default/joint order, SHA checkpoint/ONNX và kiểm tra graph không đổi. Bundle dùng đúng actor native, gồm các giới hạn đã thấy: vung chân khi đi nhanh và transient tay lúc dừng chưa được giải quyết hoàn toàn. M1/M2/M3 và hai bản Swing có regression W2S không thuộc nhóm đóng gói này.

Metadata `gait_phase_contract: episode_clock_command_gated_v1` chọn nhánh pha native: thời gian liên tục từ policy reset, observation đầu ởt=0, phase bằng0 khi norm3D command<0.1; STAND không dừng clock. Cần build runtime có nhánh này. Bundle cũ không có metadata trên giữ nhánh phase hiện tại. FSM12chân vẫn giữ dwell0.5s, upright và push-exit. Không thay metadata để giả rằng actor đã train với FSM-reset phase.

Đóng gói chỉ thêm lựa chọn; speed limits, các bundle cũ và integration manifest giữ nguyên. Khi tự chọn sau, kiểm tra đồng thời `walk_policy` và `teleop_policy` trong `locomotion.yaml` rồi chạy preflight với đúng cặp bundle. Đóng gói không tự cấp quyền overlay cho artifact; các bundle mới là locomotion/H4 interface, chưa phải nghiệm thu phần cứng.

Reproduce từ repo training: `python scripts/package_armfree_locomotion_hb.py --variant selected`. Kiểm chứng HB: `command_gated_phase_test` và `armfree_native_phase_inference_test` đối chiếu1200bước phase native qua reset/dừng/đi lại; `armfree_native_bundle_contract_test` kiểm4bundle và từ chối clock/mask/tick/dwell/joint-order sai. Build/test không xuất lệnh động cơ.

### Multigait v2573/v2574 (12/11/2026)

`MultiGaitV2573Controller` chạy họ policy multigait v2573/v2574 (`unitree_rl_mjlab_gait_pro`). FSM và LegFK là bản sao của `simulate_cpp/sim_multigait_v257` (`src/gait/MultiGaitV257Runtime.hpp`, `src/gait/LegFK.*`), parity với env Python qua `multigait_v2573_runtime_parity_test` (trace v2573_push), `multigait_v2572_runtime_parity_test` và `multigait_v2573_turnabduct_runtime_parity_test`. Contract `r1_armfree0917_multigait_h4_v2` (stub V2) vẫn từ chối như cũ. Bundle `multigait/v2574_armtight_c_iter24900`: provenance, bằng chứng mô phỏng và giới hạn trong README của bundle. Export khai `deployable=False`; chưa nghiệm thu phần cứng, lần đầu phải chạy trên giá treo. Đổi nóng sang policy khác chỉ khi multigait đang STAND, hold và không recovery.

Lệnh điều khiển (13/11/2026): lúc train FSM nhận lệnh thô dạng bậc thang rồi tự ramp (0.5 m/s² tăng, 0.8 m/s² giảm). Vì vậy multigait khai `WantsUnshapedCommand()`: Application đưa lệnh cần trước bước làm mượt của `InputManager`, và controller kẹp lệnh về miền train trước khi vào FSM (lệnh thô cũng vào conditioning[18:21]). 6 khoá `cmd_accel_*`/`cmd_decel_*` chỉ còn áp cho các policy khác. Kiểm bằng twin MuJoCo chạy `Application` thật (`~/train_mujoco/robot_r1/hb_twin_20261112` trên máy train): không còn trễ khoảng 0.4 s khi buông cần, dừng gọn hơn khi khớp chân lệch 0.05 rad. Không chữa được trường hợp lệch khớp 0.05 rad kèm trễ 20 ms (policy không chịu được; cần kiểm calibration khớp chân).

## 3. Đưa một policy đi bộ mới vào

1. Xem metadata ONNX (`controller/scripts/dump_onnx_metadata.py`), rồi tạo bundle:
   `./hb policy add <file.onnx> <tên> [--contract C]` (mặc định `flat_plus_gait_h4_v1`). Dòng `teleop_h4` trong `policy.yaml` cũ không còn tác dụng và được bỏ qua. Script chép file thành `policy.onnx`, ghi `sha256`, và dập `gait_period_s` + `gait_settle_dwell_s` đọc từ metadata ONNX qua `run_r1 --policy-meta`. ONNX không có metadata thì khai tay bằng `--gait-period` / `--settle-dwell`, giá trị sai vẫn bị runtime bắt lúc khởi động.
2. Ghi provenance (nhánh, run, checkpoint, đánh giá) vào `README.md` trong bundle.
3. `./hb policy use <tên>` (thêm `--teleop` để đổi route R2+X). Lệnh này kiểm bundle,
   sửa `locomotion.yaml`, sinh lại manifest từ preflight thật, và tự trả lại lựa chọn
   cũ nếu preflight hỏng. Chu kỳ và dwell tự lấy từ bundle, không phải kiểm tay nữa.
   Còn phải kiểm thủ công: trần tốc độ `slow_*` / `fast_*` nằm trong dải lệnh đã train.
4. `./hb test cpp`. Không test nào ghim tên bundle hay số chu kỳ:
   `tuning_include_test.cpp` và `config_reader_test.sh` kiểm cấu trúc (bundle tồn
   tại, sha256 khớp onnx, contract nhận ra được, `gait_period_s` có mặt,
   `locomotion.yaml` không khai chu kỳ), còn `t1_policy_period_test.sh` đọc kỳ
   vọng từ `policy.yaml` của bundle đang chọn.
5. `./hb policy use <tên>` (sinh lại manifest) → `./hb test` → `./hb_new_full.sh` từ máy trạm (code C++ và policy đi cùng một lệnh). Ghi nguồn: nhánh, run, checkpoint, SHA vào log buổi thử.

**Đổi nóng giữa hai policy** (R2+A ↔ R2+X khi đang LOCOMOTION) chỉ xảy ra khi tay đã thu và gait ở STAND ổn định liên tục `policy_swap_dwell_s`; quá `policy_swap_timeout_s` thì huỷ. Policy mới được reset history và blend `blend_time_s` từ target vừa gửi. Đường chuyển policy→policy này **chưa có bằng chứng sim/robot**; lần đầu với hai model khác nhau phải chạy trên giá treo (xem [safety.md](safety.md)).

Mỗi file `locomotion_*.example.yaml` trong `controller/config/` là một bộ giá trị đã kiểm cho từng model trong `_archive/flat_plus/` (route cũ); test `flat_plus_profiles_preflight_test` chạy preflight cho từng bộ.

## 4. Đưa một điệu nhảy mới vào

1. Tạo `controller/policies/dance/<tên>/` gồm `policy.onnx`, file `.npz` chuyển động (`joint_pos`/`joint_vel` `(frames, 24)`, `body_quat_w` `(frames, N, 4)` wxyz, 50 Hz) và nhạc nếu có. Policy thiếu 4 trường metadata (`default_joint_pos`, `action_scale`, `joint_stiffness`, `joint_damping`) thì chép từ policy cùng hợp đồng bằng `controller/scripts/backfill_onnx_metadata.py`.
2. Gán vào slot trong `dance.yaml` (`dance_N`, `dance_speed_N`, `dance_volume_N`, `dance_trim_deg_N`). `dance_start_frame: -1` để tự chọn frame bắt đầu mượt nhất.
3. `./hb build && ./hb preflight` trên máy trạm: phải thấy `Loaded Mimic N`. Cảnh báo `default_joint_pos LECH` nghĩa là điệu được train trên thế hệ policy đi bộ khác.
4. Từ máy trạm: `./hb_new_full.sh`.

MP3/audio là tùy chọn: thiếu nhạc vẫn nạp và chạy dance bằng ONNX + NPZ, log ghi `no audio; dance runs without music`. Khi có nhạc, runtime phát sau warmup như thường. Thiếu ONNX/NPZ hoặc model/motion không hợp lệ vẫn làm dance bị từ chối.

Dance được đánh số 1–7; đổi từ schema 2–8 bằng cách giảm mọi hậu tố slot (dance, speed, volume, trim, voice_mimic) đi 1 và giữ nguyên thứ tự folder. Config active và replay fixture đã được chuyển đổi. Config cũ bên ngoài repo cần migrate trước khi dùng binary mới.

Config hiện tại dùng `state_motion_guard: true`: tất cả dance tự kiểm tra nghiêng
so với **torso reference vừa phát cho actor**, gồm warmup/clip/cooldown. Lệch
`dance_tracking_error_deg: 45` độ liên tục `dance_tracking_debounce_s: 0.10` giây
thì chốt ngắt toàn bộ motor. Góc so sánh dựa trên hướng trọng lực trong cùng torso,
có tính waist và yaw alignment; quay yaw toàn cục không tự gây ngắt.
Locomotion/RETURNING/stand-up/stand-lock dùng nghiêng tuyệt đối và fast-flip theo
`fall_*`. Tư thế ngồi/nằm/getup không áp yêu cầu luôn đứng thẳng; vẫn kiểm tra
dữ liệu, tốc độ khớp và tiến triển LowState. `motion_safety_state_timeout_s: 0.10`
chặn cả mất gói lẫn gói lặp tick cũ. Tốc độ khớp dùng dữ liệu thô, gồm cả đầu.

Không cần `dance_tilt_guard_N` nữa khi mode này bật; parser vẫn nhận khóa cũ cho
cấu hình legacy (`state_motion_guard: false`). Preflight hiện
`mode=state_reference` và `DANCE slot=N tilt_guard=reference`. Guard đưa robot về
IDLE/damping như L2+B, vẫn armed; không tự tiếp tục khi dựng thẳng hoặc có lại
dữ liệu. Nhả điều khiển rồi ra lệnh mới theo trình tự cũ, không cần DISARM hay
restart. Xem [phục hồi sau guard](safety.md#8-guard-theo-trạng-thái-và-reference).

`dance_home_exit_N: on` cho bài có đoạn cuối HOME (tư thế đứng), độc lập với
guard. Mặc định `off`: đường cooldown hiện tại được giữ nguyên.
Khi bật, runtime chỉ bỏ cooldown sau khi clip chạy hết và đã ổn định liên tục
0,15 s trong 25 frame cuối: tham chiếu cách default locomotion tối đa 0,10 rad,
khớp thật cách default tối đa 0,30 rad, nghiêng <=0,15 rad, gyro <=0,5 rad/s,
max |dq| <=0,6 rad/s. Sau đó reset history locomotion, blend từ target vừa gửi
trong `mimic_home_exit_blend_s` (mặc định 0,25 s, cho phép 0,05–1 s).
Không đạt gate hoặc hủy giữa bài vẫn dùng cooldown; không cắt ngắn clip.
Khi thay ONNX/NPZ cần kiểm lại cả bài và đoạn trả locomotion trước khi bật cờ.
Kết quả MuJoCo và test ứng dụng chưa phải nghiệm thu trên robot thật.
