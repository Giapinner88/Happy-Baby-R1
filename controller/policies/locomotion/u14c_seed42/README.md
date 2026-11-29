# u14c_seed42 — U14c: fine-tune U14a cho dừng mượt hơn và tay teleop nhanh hơn

Thêm vào 2026-11-29 theo yêu cầu thử trên robot của người vận hành. **U14c KHÔNG đạt tiêu chí mô phỏng đã chốt trước
khi train** (tiêu chí 1 và 2, xem dưới). Chưa chọn cho R2+A/R2+X; U14a vẫn là `teleop_policy`.

## Nguồn

| Mục | Giá trị |
|---|---|
| Nhánh / repo | `Happy-Baby-R1-loco` (cây làm việc chưa commit; `provenance.json` ghi commit và sha256 từng file nguồn) |
| Run | `experiments/r1_loco/u14c/runs/isaac/u14c_seed42` — `scripts/loco/run.py train --config config/train/r1_u14c.json`; thiết kế, tiêu chí và kết quả trong `experiments/r1_loco/u14c/experiment.md` |
| Train | Isaac Lab, seed 42, 4096 env, 1500 vòng từ `u14a_seed42/model_4999.pt` (2026-11-25), push 1.0 từ đầu |
| `model_1499.pt`, `policy.onnx`, yaml, json | khớp `artifact_manifest.json` của run (kiểm 2026-11-29); ONNX = `model_1499.pt` (lệch tối đa 2.7e-5 trên 8 đầu vào ngẫu nhiên) |

## So với U14a

Contract `r1_wb_legs_gait_h4_v1_blind`, obs 287 → 12 action. Metadata ONNX giống hệt U14a ở cả 38 khoá (FSM, gain
`vendor_bm`, action scale), `run_r1 --policy-meta` in ra như U14a; controller không cần đổi. Khác biệt chỉ nằm ở lúc train:

- thưởng dừng theo tham chiếu hãm (1.2 m/s², 1.5 rad/s²) thay vì về 0 ngay;
- lệnh train đi qua slew như cần gạt (accel 2.5/2.0/3.0, decel 1.2/1.2/1.5), 20 % lần dừng vẫn nhảy về 0;
- một nửa episode có tay tới 5 rad/s, 40 rad/s²;
- nhiều lần dừng và lệnh nhảy hơn.

## Kiểm chứng runtime

`wb_legs_gait_u14c_golden_test` (trace `controller/tests/data/wb_legs_gait_u14c_golden_trace.txt`, sinh bằng
`controller/scripts/make_wb_legs_gait_golden.py` với `loco/r1/gait_fsm.py` trùng sha256 lúc train): pass; toàn bộ ctest 63/63.

## Bằng chứng hành vi (mô phỏng, một seed, 2026-11-25)

| | U14a | U14c | tiêu chí |
|---|---|---|---|
| Dừng lùi -0.6, tay yên / tay 4/14: giảm tốc đỉnh p50 (m/s²) | 2.27 / 2.21 | 1.66 / 1.88 | thấp hơn 10 %: đạt |
| Dừng lùi -0.8, tay yên / tay 4/14 | 2.46 / 2.60 | 2.69 / 2.71 | **không đạt** |
| Nghiêng đỉnh p95 khi dừng, tay 5/40 + Quest | 6.51° | 7.05° | thấp hơn 10 %: **không đạt** |
| Nghiêng p95 khi đi, tay 5/40 | 4.67° | 5.45° | **không đạt** |
| Dừng nhảy lệnh -0.8, tay 4/14: nghiêng p95 / giảm tốc p50 | 9.55° / 5.28 | 7.28° / 4.55 | (chẩn đoán) |
| Đẩy 1.0 (1024 env): ngã, hồi phục trong 2 s | 0.49 %, 97 % | 0.59 %, 92 % | ngã ≤ 1 %: đạt |
| Đi lùi chậm hơn lệnh | 0.05–0.06 m/s | 0.11–0.15 m/s | (chẩn đoán) |

Không ngã trong mọi bài dừng/đi. Kỳ vọng trên robot (chưa kiểm): dừng đột ngột và dừng lùi -0.6 êm hơn; đi kèm tay nhanh,
dừng ngang khi tay chuyển động và hồi phục sau đẩy có thể kém hơn U14a; đi lùi chậm hơn lệnh. **Chưa chạy trên robot**;
lần đầu theo `docs/safety.md` (giá treo, E-stop), ghi log (`./hb record`) để so với U14a.
