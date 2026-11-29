# multigait/v2573_turnabduct_iter24999

Contract HB: `r1_armfree0917_multigait_h4_v2573` (`MultiGaitV2573Controller`, `turn_abduct=true`, `anisotropic=false`).
Chưa nghiệm thu trên robot. Export tự khai `deployable=False`.

## Nguồn

| | |
|---|---|
| Repo train | `unitree_rl_mjlab_gait_pro` (máy `train`) |
| Experiment | `experiments/armfree0917_multigait_run25_v2573_turnabduct_smoothstand19_2048` |
| Checkpoint | `logs/armfree0917_multigait_run25_v2573_turnabduct_smoothstand19_2048/seed42_2048env_20k/model_24999` |
| task_id | `Unitree-R1-ArmFree0917-MultiGait-Run25-v2573-TurnAbduct-SmoothStand19-2048` |
| ONNX sha256 | `0e4de0dc2f16d99e375aae48d9627ce3f997c88450cf09514abdfe4913900d20` (trùng `model_24999.onnx`) |
| Lineage | resume từ `v2572_narrowstand19_run20_2048/model_19999`, train 20000 tới 25000 |

Ghi chú train: `HANDOFF_ARMFREE0917_V23_V2574.md`, `ANALYSIS_V2575_ARM_STOP_RECOVERY.md` trong repo train.

## Bằng chứng (mô phỏng)

1. Parity runtime C++ với env Python: `multigait_v2573_turnabduct_runtime_parity_test`, 9800 tick, 7 env (đi, quay, chạy, dừng, đẩy 80 N).
2. Env Python (`ANALYSIS_V2575`, mục 6.2): dừng về STAND 6/6 trong 1.6 đến 2.8 s; tay ổn; chống đẩy yếu nhất trong họ v2573
   (xung 1.5 m/s ngã 5/8, lực 150 N ngã 4/4).
3. Twin MuJoCo chạy `Application` thật (`~/train_mujoco/robot_r1/hb_twin_20261112`, 13/11/2026):
   dừng từ 0.24 / 0.42 / 0.6 m/s về STAND sau 1.6 đến 1.9 s, 3 đến 4 bước; đứng yên vững.

## Giới hạn đã biết

- Rất nhạy với lệch khớp: lệch khoảng 0.05 rad ở hip_roll/hip_pitch/knee làm robot bước liên tục, có mẫu không đứng yên được;
  thêm trễ 20 ms thì không vào được STAND, lực chạm đất 4 đến 5 lần trọng lượng, có ca ngã. Lệch 0.02 rad không sao.
  Kiểm calibration khớp chân trước khi chạy.
- Train không có trễ action/observation, không ngẫu nhiên hoá kp/kd/khối lượng, không phạt lực chạm đất.
- Tay khép sát hông theo thiết kế tham chiếu (shoulder_roll 0.13 rad, yaw 3° vào trong): khoảng hở capsule tay và hông 1.6 đến 3.3 cm trong sim.
- Không hỗ trợ gesture và teleop H4.

## Lần thử đầu trên robot

Giá treo, có người giữ E-stop, tốc độ `slow_*`. Log `[MultiGaitV2573] mode=...` in mỗi giây.
Nếu thấy `mode=W2S sub=1 hold=0` lặp lại sau khi dừng: kiểm calibration khớp chân.
