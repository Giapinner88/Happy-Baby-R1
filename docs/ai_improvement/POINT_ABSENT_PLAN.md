# Kế hoạch thực thi T6 và T7

## 1. Phạm vi và thứ tự tích hợp

Đây là kế hoạch triển khai trên máy train sau khi T5 merge. Các số dòng dẫn chiếu theo snapshot hiện tại. Khi nhận nhánh mới, tìm lại hàm theo tên nếu T5 làm dịch dòng.

| Ký hiệu | Đường dẫn |
|---|---|
| `L` | `test/ai_lab/` |
| `M` | `test/ai_lab/mujoco_loop/` |
| `V` | `test/ai_lab/vla/` |
| `P` | `assistant/app/experiments/r1_target_control/` |
| `G` | `assistant/app/experiments/r1_object_grounding/` |
| `R` | `G/p6_robot_local/` |
| `A` | `assistant/runtime/r1_assistant/` |
| `O` | `assistant/app/ai_modules/vision/openai_grounding.py` |

### Quy tắc chung

1. Coordinator chốt SHA sau T5. Tạo hai worktree riêng từ cùng SHA, nhánh `fix/t6-point` và `fix/t7-verify`. Không push, không sửa `develop`.
2. Chạy bộ test hiện có trước khi sửa. Lưu SHA, phiên bản Python, cấu hình, danh sách test hỏng và traceback. Không chấp nhận lỗi hồi quy mới.
3. **T6 và T7 được chạy song song** theo bảng phân quyền dưới đây. T7 phải merge trước khi W2 bắt đầu sửa `R/runtime.py`. W2 nhận nhánh tích hợp đã có cả hai task.
4. Cấm sửa `assistant/EXPORT.json`, mọi thư mục `object_search/`, controller policy, cấu hình gain, mô-men, giới hạn khớp và logic admission. Không huấn luyện, không chạy robot, không gửi DDS ngoài namespace mô phỏng.
5. Tối đa **7 trial MuJoCo đồng thời trên toàn máy**, kể cả trial của người khác. Mỗi trial dự kiến khoảng 45 giây. Giới hạn này thay cho mức 14 trong `docs/ai_improvement/FIX_TASKS.md:23-29`.
6. Mọi ngưỡng mới dưới đây là tiêu chí triển khai và nghiệm thu đề xuất. Chỉ ghi số đo sau khi chạy.

| Tệp | T6 | T7 |
|---|---|---|
| `P/vision_geometry.py`, `P/control.py`, `P/pipeline.py`, `P/vision_config.json` | Sửa | Đọc |
| `M/trial.py` | Sửa | Cấm |
| `O`, `G/p2_bbox_baseline/{run.py,config.json}` | Đọc | Sửa |
| `G/p4_search/backends.py` | Đọc | Sửa |
| `R/runtime.py`, `R/config.json` | Đọc | Sửa |
| `A/backends.py`, `visual_segments.py`, `M/sim_sensor.py` | Đọc | Đọc |
| `L/tests/test_t6_point.py`, `M/point_matrix.py` | Tạo | Cấm |
| `L/tests/test_t7_verify.py`, `V/replay_t7.py` | Cấm | Tạo |

Giữ D24–D28 tại `docs/ai_improvement/DECISIONS.md:28-32`. Đặc biệt, không mở camera trước khi được phép, không đổi `flat_plus_gait_0917_armfree`, không sửa điều kiện tới nơi hay khoảng dừng 0,80–1,20 m.

---

## 2. T6 — Giảm sai số chỉ tay

**Agent phụ trách: Opus low.** Công việc cần phân biệt sai số hình học, nghiệm IK, sai số bám khớp và chuyển động thân.

### 2.1. Căn cứ và mục tiêu

`docs/ai_improvement/TEST_RESULTS.md:109-121` ghi nhận sai số thực 7,3–19°, sai số bám khớp 5,6–7,4°. Ngưỡng IK hiện tại chỉ đánh giá nghiệm tính toán.

Trong `V/P03_DECISION.md:15-25`, giả định khoảng cách gây ra 91/123 lỗi P02 held-out và 54/59 lỗi P03 thuộc nhóm 120 cảnh. D24 ưu tiên đo khoảng cách rồi dùng hình học hiện có.

Giữ nguyên tay năm khớp, trục X của cổ tay và offset đầu ngón theo `P/control.py:123-157`. Mục tiêu nghiệm thu là trung bình ≤5°, lớn nhất ≤8° trên tám tư thế khả thi, đồng thời giữ nguyên hai trường hợp ngoài tầm.

### 2.2. Giao diện và cấu hình

Thêm các khóa sau vào `P/vision_config.json`, kiểm tra trong `vision_geometry.validate_config` tại `P/vision_geometry.py:7-21`.

| Khóa | Mặc định | Miền hợp lệ |
|---|---:|---|
| `point_use_local_range` | `false` | Boolean |
| `point_range_min_m` | `0.40` | `[0.20,1.00]` |
| `point_range_max_m` | `4.00` | `[2.00,6.00]` |
| `point_range_max_skew_s` | `0.10` | `[0.01,0.30]` |
| `point_range_min_valid_fraction` | `0.60` | `[0.50,1.00]` |
| `point_compensation_enabled` | `false` | Boolean |
| `point_compensation_gain` | `0.80` | `[0,1]` |
| `point_compensation_cap_rad` | `0.12` | `[0,0.15]` |

Tắt mặc định cả hai tính năng vì chưa xác minh chất lượng depth và bù khớp trên phần cứng. Giữ `assumed_range_m=1.5` cùng `max_state_rpc_gap_s=0.1` hiện có tại `P/vision_config.json:1-16`.

Mở rộng tương thích ngược và thêm các hàm sau.

```python
combined_target(ray, capture, urdf, control, vision, *, range_sample=None)
resolve_point_range(ray, capture, vision, range_sample)
point_fk(urdf, side, joints_rad, control)
compensate_point(joints_rad, measured_rad, side, bounds, vision)
```

`range_sample` là dictionary gồm `source`, `value_m`, `kind`, `frame_sha256`, `capture_monotonic_s`, `valid_fraction`. Chấp nhận `source="local_depth"`, `kind="ray_norm"` hoặc `"optical_z"`. `resolve_point_range` trả `(range_m, source, fallback_reason)`.

### 2.3. Trình tự thực hiện

1. **Đo lại baseline.** Chạy nguyên bản `M/cases_point.txt:1-10`, ba seed 1, 2, 3. Giữ nguyên controller, thời gian giữ, khởi tạo và camera. Khóa danh sách khả thi gồm `near`, `mid`, `mid_l`, `mid_r`, `far`, `far_l`, `high`, `floor`. `side_r` và `side_l` phải trả `unreachable_head`.

2. **Bổ sung phép đo trước khi sửa thuật toán.** Tách FK trong `P/control.py:132-141` thành `point_fk`, dùng chung trong `point_arm`. Trong `M/trial.py:265-321`, ghi trạng thái lúc chụp, cuối ramp và 0,5 giây cuối hold. Lấy mẫu mỗi 20 ms. Tính góc bằng cùng công thức `acos(clip(axis·unit(target-origin),-1,1))`, chuyển sang độ. Ghi riêng:
   - Sai số IK đối với mục tiêu planner.
   - Sai số FK của nghiệm IK đối với vật thật tại lúc chụp.
   - Sai số FK của nghiệm IK với tư thế thân cuối hold.
   - Sai số thực từ MuJoCo với tư thế thân cuối hold.
   - Sai lệch có dấu `q_ik-q_actual` của từng khớp tay.

   Dùng cùng trục cổ tay và `ee_offset_m` cho mọi phép tính. Không cộng các sai số góc vô hướng để suy ra thành phần lỗi.

3. **Đo giới hạn lý tưởng.** Thêm `--point-range {assumed,oracle,noisy}` vào `M/trial.py:91-111`, mặc định `assumed`. Với `oracle`, tính `norm(ray)` trước phép chia `ray/ray[2]` tại dòng 286–288. Truyền giá trị qua adapter thử nghiệm, đánh dấu `oracle` trong báo cáo. Không chấp nhận nguồn này trong mã sản phẩm.

4. **Đưa depth cục bộ vào planner.** Trong `P/pipeline.py:173-202`, sau khi xác minh ảnh, bbox và calibration, lấy depth từ chính ảnh đã chụp. Tạo `P/point_depth.py` với hàm `measure_range(image_bgr, bbox_xyxy, capture, config, *, backend=None)`. Dùng lại `Geometry.prepare`, `TensorRT.infer`, `Geometry.restore` theo `R/runtime.py:303-320,357-391` và `R/dac_runtime.py:48-53`. Cho phép inject backend giả. Đọc `model_dir`, `preprocess_backend` từ `R/config.json` chỉ khi bật tính năng. Không mở camera mới, không khởi chạy vòng tiếp cận.

5. **Lọc số đo.** Dùng vùng giữa bbox, bỏ 25% mỗi cạnh. Yêu cầu ít nhất 25 pixel hợp lệ, tỷ lệ hợp lệ đạt cấu hình, median hữu hạn và MAD/median ≤0,15. Kiểm tra SHA ảnh nguồn, kích thước depth và độ lệch timestamp với `rpc_midpoint_proxy_monotonic_s`. Dùng timestamp của frame, không dùng thời điểm kết thúc inference. Xác minh quy ước đầu ra DAC từ mã và metadata trước khi khai báo `kind`. Nếu chưa chứng minh được quy ước, trả lỗi `unknown_depth_convention` và fallback.

6. **Đổi đơn vị đúng một lần.** Chuẩn hóa tia thành `u`. Với depth trục Z, tính `range_m=value_m/u[2]`. Với khoảng cách dọc tia, dùng trực tiếp `value_m`. Kiểm tra miền sau chuyển đổi. Không dùng `hypot(x,y)` của `M/sim_sensor.py:42-43,82-98` vì đây là khoảng cách ngang phục vụ tiếp cận. Thay đúng phép gán khoảng cách tại `P/vision_geometry.py:77-96`. Giữ nguyên kiểm tra trạng thái, `solve_head_point`, lựa chọn tay, seed và điều kiện IK tại dòng 98–122.

7. **Xử lý thiếu depth.** Khi tắt, thiếu engine, ảnh không khớp, timestamp sai, NaN, Inf, số âm, boolean, quá ít pixel hoặc ngoài miền, dùng khoảng cách giả định. Ghi `range_source`, `range_used_m`, `range_fallback_reason`, `range_is_measured` vào `geometry.json` và `target.json`. Không ghi đè `assumed_range_m` bằng số đo. Giữ nguyên lỗi dừng khi calibration, tia hoặc trạng thái khớp không hợp lệ.

8. **Đánh giá bù sai số tĩnh riêng.** Nếu biến thể dùng khoảng cách lý tưởng vẫn trượt ngưỡng, kiểm tra trục FK, offset và độ ổn định. Chỉ bù nếu trong 0,5 giây cuối hold, biên độ mỗi khớp ≤0,5° và sai số tuyệt đối lớn nhất >1°. Lấy median từng khớp. Tính một lần:

   ```text
   delta = clip(gain * (q_ik - q_median), -cap, cap)
   q_cmd = clip(q_ik + delta, lower_with_margin, upper_with_margin)
   ```

   Chỉ sửa năm khớp của tay được chọn. Dùng `limits` và `validate_target` tại `P/control.py:40-60`. Ghi số khớp bị clip. Phát ramp thứ hai bằng `ramp_duration` và `interpolate`, giữ thêm 1 giây. Không lặp tích phân, không thay gain hoặc torque. Thiếu encoder, mẫu không ổn định hay lệnh không hợp lệ thì giữ lệnh ban đầu. Đặt việc đọc phản hồi và phát ramp bổ sung trong harness MuJoCo. Không tự mở rộng sender sản phẩm khi chưa được giao quyền sửa.

9. **Thử depth có sai số.** Với `noisy`, dùng `range_oracle * range_bias * (1 + rng.normal(0, range_noise))`, RNG theo seed, mặc định bias 1 và noise 0,03. Mô phỏng độ trễ 0,25 giây, gắn đúng timestamp frame gốc. Tách kết quả này khỏi depth DAC chạy trên ảnh thật.

### 2.4. Ma trận và lệnh chạy

Tạo `M/point_matrix.py` đọc từng dòng `cases_point.txt`, gọi `M/run.sh` bằng subprocess, dùng tối đa bảy worker và thư mục riêng `<out>/<variant>/<case>/<seed>`. Không ghi đè kết quả cũ. Dùng namespace theo `M/run.sh:1-12`, chuẩn bị môi trường theo `M/README.md:7-18`.

| Biến thể | Khoảng cách | Bù |
|---|---|---|
| A | 1,5 m | Tắt |
| B | Oracle | Tắt |
| C | Noisy | Tắt |
| D | 1,5 m | Bật |
| E | Oracle | Bật |
| F | Noisy | Bật |

Mỗi biến thể 30 trial. Chạy A–C trước. Nếu C đạt toàn bộ ngưỡng, dừng ở C và bỏ tính năng bù khỏi bản đề xuất tích hợp. Nếu C trượt do bám khớp tĩnh, chạy D–F. So sánh A/B/C để đo tác dụng khoảng cách, A/D, B/E và C/F để đo tác dụng bù.

```bash
L=test/ai_lab
python -m pytest -q "$L/vla" "$L/tests/test_t6_point.py"

python "$L/mujoco_loop/point_matrix.py" \
  --sim "$SIM" --controller "$RUN_R1" --project "$PROJECT" \
  --out "$OUT/t6-abc" --variants A B C --seeds 1 2 3 --jobs 7

python "$L/mujoco_loop/point_matrix.py" \
  --sim "$SIM" --controller "$RUN_R1" --project "$PROJECT" \
  --out "$OUT/t6-def" --variants D E F --seeds 1 2 3 --jobs 7
```

`SIM`, `RUN_R1`, `PROJECT` là ba tài nguyên đã chuẩn bị theo README. `OUT` nằm ngoài repo. Giảm `--jobs` nếu máy đang có trial khác.

### 2.5. Test, nghiệm thu và dừng

Tạo `L/tests/test_t6_point.py`.

| Test | Điều phải chứng minh |
|---|---|
| `test_range_is_ray_norm` | Tia `(3,0,4)`, Z bằng 4 m cho norm 5 m với cấu hình max 6 m. |
| `test_invalid_range_fallback` | Từng lỗi dữ liệu ở bước 7 trả đúng khoảng cách cũ và mã lý do. |
| `test_depth_same_frame` | Sai SHA, kích thước hoặc timestamp không được dùng. |
| `test_unreachable_stays_rejected` | Hai tư thế ngoài tầm không tạo lệnh ở mọi biến thể. |
| `test_compensation_sign_and_limits` | Đúng dấu, cap, margin, không đổi đầu hoặc tay còn lại. |
| `test_unstable_feedback_skips_compensation` | Thiếu hoặc dao động encoder không phát ramp thứ hai. |
| `test_disabled_matches_baseline` | Khi tắt, trạng thái và nghiệm khớp trùng baseline trong `1e-9` rad. |

Tính trung bình trên 24 lần chỉ khả thi, lấy max trên cả 24 lần, đồng thời báo cáo trung bình từng tư thế. Không loại trial xấu. Cả sáu lần ngoài tầm phải bị từ chối. Dừng nếu có vượt giới hạn, mất ổn định, lỗi harness chưa giải thích hoặc chỉ oracle đạt. Không tăng cap để ép đạt.

Báo cáo `T6_REPORT.md` ngoài repo gồm ma trận, lỗi từng tư thế và khớp, nguồn khoảng cách, tỷ lệ fallback, số lần clip, thời gian bổ sung, độ nghiêng và độ trôi thân. Chỉ công nhận mức **đạt mô phỏng** cho C hoặc F. MuJoCo thiếu khớp đầu và depth ảnh thật theo `M/README.md:20-22`. Nếu F cần bù, ghi rõ phần sender sản phẩm còn chờ tích hợp.

---

## 3. T7 — Chặn chọn nhầm khi vật vắng mặt

**Agent phụ trách: Sonnet xhigh.** Ưu tiên kiểm tra trực tiếp trên ảnh cục bộ, giữ một lần gọi cloud cho trường hợp rõ ràng.

### 3.1. Căn cứ và hợp đồng

`V/P03_DECISION.md:27-40` ghi nhận 5/24 cảnh vắng vật bị chọn nhầm. Model có thể gọi quả bóng hồng là bóng đỏ theo câu hỏi. `O:155-171` chỉ kiểm tra nhãn, trong khi `_NEAR` tại `O:108-112` còn cho phép cặp đỏ–hồng.

**Giữ nguyên chữ ký, schema và trách nhiệm hiện có** của `build_request`, `query_openai`, `extract_proposal` tại `O:214,229,266-283`. Không thay prompt lần gọi đầu. Không sửa split, đáp án, ảnh chuẩn, thuật toán IK hoặc admission.

Tạo `assistant/app/ai_modules/vision/grounding_verify.py` với giao diện:

```python
verify_selection(query, proposal, image_bgr, config, *,
                 verifier=None, cancel=None) -> tuple[dict, dict]
inspect_crop(query, image_bgr, bbox) -> dict
build_verify_request(query, crop_jpeg, config) -> dict
extract_verdict(response) -> dict
```

Kết quả đầu tiên của `verify_selection` phải qua `validate_proposal`. Kết quả thứ hai là bản ghi chẩn đoán riêng, không thêm trường vào proposal.

Thêm khối `verification` trong `G/p2_bbox_baseline/config.json` và `R/config.json` dưới `grounding`.

| Khóa | Mặc định | Miền |
|---|---:|---|
| `enabled` | `false` | Boolean |
| `allow_cloud_on_doubt` | `false` | Boolean |
| `padding_fraction` | `0.15` | `[0,0.30]` |
| `min_box_px` | `16` | `[8,64]` |
| `min_colour_fraction` | `0.60` | `[0.50,0.90]` |
| `timeout_s` | `1.5` | `[0.5,2.0]` |
| `max_output_tokens` | `128` | `[64,256]` |

Tắt mặc định đến khi hoàn tất replay và kiểm tra hồi quy. Tách quyền gọi cloud lần hai để tránh phát sinh chi phí khi chạy offline.

### 3.2. Trình tự thực hiện

1. **Khôi phục baseline offline.** Tìm `$HOME/workspace/hb-assets/benchmarks/P03/cloud_raw.json`. Snapshot không chứa tệp này. `V/cloud_p03.py:62-81,104-114` lưu `answers[].raw` dưới dạng proposal đã parse trước chốt nhãn. Không giả định đó là toàn bộ HTTP response. Đối chiếu hash `p03_split.json`, 150 ID duy nhất và cấu hình đã lưu. Dựng lại JPEG bằng `cloud_p03.jpeg(spec)` theo dòng 58–64. Không gọi `ask`, không chạy `--freeze`.

2. **Lắp chốt sau kiểm tra nhãn.** Với `ask` hoặc `not_found`, trả nguyên proposal, không crop, không gọi verifier. Với `selected`, chạy `check_label` kể cả đường nạp `--proposal-json`. Nếu mâu thuẫn, giữ quyết định `ask` cũ. Khi tính năng tắt, giữ hành vi cũ của từng đường gọi.

3. **Kiểm tra màu độc lập.** Dùng `pixel_box` tại `O:174-181`, floor cạnh trái/trên, ceil cạnh phải/dưới. Crop ảnh gốc có lề cấu hình và chặn tại biên ảnh. Phân tích phần giữa 60% chiều rộng và cao của bbox chưa thêm lề. Chuyển BGR sang OpenCV HSV. Chỉ giữ pixel có S≥60 và V≥40. Dùng bảng H dưới đây, cố định trước khi đọc kết quả P03.

   | Màu | H |
   |---|---|
   | Đỏ | 0–7 hoặc 174–179 |
   | Cam | 8–20 |
   | Vàng | 21–34 |
   | Xanh lá | 35–84 |
   | Xanh dương | 85–129 |
   | Tím | 130–149 |
   | Hồng | 150–173 |

   Yêu cầu ít nhất 64 pixel hợp lệ và ít nhất 30% diện tích vùng giữa. Mẫu số tỷ lệ màu là tổng pixel hợp lệ. Không dùng bảng RGB của generator, ID vật, mask đáp án hoặc `spec["key"]` trong verifier.

4. **Phân loại quyết định theo thứ tự cố định.**

   - `contradiction` khi câu hỏi chỉ có một màu hỗ trợ, màu khác chiếm ≥70% và màu được hỏi ≤10%. Trả `not_found`, không gọi cloud.
   - `doubtful` nếu một cạnh bbox dưới `min_box_px`, bbox chạm biên ảnh, thiếu pixel hợp lệ, tỷ lệ màu được hỏi dưới `min_colour_fraction`, hoặc câu hỏi không xác định được đúng một màu hỗ trợ.
   - Cũng đánh dấu `doubtful` khi loại vật trong câu hỏi hoặc nhãn không xác định, hai loại khác nhau, hay câu hỏi có thuộc tính ngoài loại và màu. Thuộc tính gồm vị trí, chữ, hoa văn, kích thước, vật sở hữu và quan hệ với vật khác. Dùng `_head_phrase` tại `O:128-155`, chuẩn hóa NFC và casefold. Chỉ cho qua nhanh cụm gồm từ đệm, một tên loại vật đã biết và một màu hỗ trợ.
   - Các trường hợp còn lại là `clear`. Giữ `selected`, không gọi cloud lần hai.

   Nhãn trùng câu hỏi không tự chứng minh đúng loại vật. Chốt nhanh chỉ xác nhận được màu từ pixel. Ghi riêng giới hạn này khi đánh giá vật cùng màu khác loại. Không tuyên bố đã xác minh thị giác độc lập về hình dạng nếu chưa có bằng chứng.

5. **Xác minh trường hợp nghi ngờ.** Khi `doubtful` và được phép, gọi tối đa một lần bằng `query_openai`, cùng model lần đầu, không retry. Gửi crop JPEG và câu hỏi gốc, không gửi nhãn cũ, câu trả lời cũ hoặc đáp án. Yêu cầu JSON nghiêm ngặt gồm `kind`, `colour`, `attributes`, mỗi trường thuộc `match|mismatch|unknown|not_requested`. Với thuộc tính tương đối như trái/phải, gửi kèm ảnh toàn cảnh đã thu nhỏ cạnh dài tối đa 512 px trong cùng request.

6. **Quyết định sau xác minh.** Có bất kỳ `mismatch` thì `not_found`. Mọi thuộc tính được yêu cầu phải là `match` mới giữ `selected`. `unknown`, thiếu trường, schema sai, timeout, lỗi mạng, hết ngân sách hoặc không có verifier thì trả `ask` với câu “Mình chưa xác nhận được vật bạn muốn. Bạn mô tả rõ hơn được không?”. Xóa label, bbox và candidates khi hạ quyết định. Hủy tác vụ thì dừng theo luồng cancellation hiện có. Không tự chọn bbox khác.

7. **Tích hợp cả hai đường.** Trong `G/p2_bbox_baseline/run.py:103-136`, gọi verifier trước khi tạo target, dùng ảnh gốc đã giải mã. Trong `R/runtime.py:532-551`, gọi sau `extract_proposal` và trước `seed_box.publish`. Lưu `verification.json` riêng, giữ nguyên `_test_bbox` dành cho CLI. Không sửa `A/backends.py:196-213`.

8. **Chặn đường vòng qua cache.** `G/p4_search/backends.py:191-239` hiện dựng lại `selected` từ hai ứng viên. Bảo toàn khối `verification` khi sao chép config tại dòng 217. Chạy kiểm tra cục bộ trên ảnh gốc khi resume, không gọi mạng từ `--proposal-json`. Nếu kết quả không còn `selected`, không đọc `geometry.json`, không thêm vào `self.plans`, trả quyết định tương ứng. Giữ nguyên giới hạn tuổi cache 60 giây và sai lệch hướng 5°.

### 3.3. Kiểm thử offline bắt buộc

Tạo `V/replay_t7.py`. Tái sử dụng `analyse_p03.score_cloud` và `recognition_summary` tại `V/analyse_p03.py:123-161`. Sao chép từng answer, giữ nguyên `raw`, chỉ thay `final` bằng kết quả mới. Báo cáo nhánh baseline và nhánh mới trên cùng ID. Không sửa `classify` để biến lỗi nhận dạng thành lỗi hình học.

Tạo `L/tests/test_t7_verify.py`.

| Test | Assertion |
|---|---|
| `test_pink_is_not_red` | Crop hồng, query và nhãn cùng đỏ vẫn bị chặn. |
| `test_uncertain_never_selected` | Thiếu bằng chứng, JSON sai hoặc `unknown` không tạo target. |
| `test_positive_survives` | Vật đúng, màu rõ giữ nguyên bbox và không gọi verifier. |
| `test_verifier_timeout_blocks_action` | Timeout trả `ask`, không publish seed, không phát lệnh. |
| `test_absent_and_ambiguous_skip_verifier` | Hai quyết định ban đầu được giữ nguyên, số gọi thêm bằng 0. |
| `test_independent_crop_request` | Request không chứa nhãn cũ, crop đúng biên và đúng ảnh. |
| `test_cached_selection_cannot_bypass` | Cache bị bác không tạo plan hoặc thực thi. |
| `test_one_extra_call_max` | Chỉ `doubtful` được gọi thêm, tối đa một lần. |
| `test_offline_never_network` | Monkeypatch `urlopen` để mọi truy cập mạng làm test thất bại. |
| `test_public_signatures_unchanged` | `inspect.signature` của ba hàm bằng baseline. |

```bash
unset OPENAI_API_KEY
L=test/ai_lab
P03="$HOME/workspace/hb-assets/benchmarks/P03"
python -m pytest -q "$L/vla" "$L/tests/test_t7_verify.py"

python "$L/vla/replay_t7.py" \
  --raw "$P03/cloud_raw.json" --mode local \
  --out "$OUT/t7-local"

python "$L/vla/replay_t7.py" \
  --raw "$P03/cloud_raw.json" --mode fake \
  --fixtures "$OUT/t7-fixtures" --out "$OUT/t7-fake"
```

`local` bật kiểm tra cục bộ và cấm mạng. `fake` inject phản hồi cố định `match`, `mismatch`, `unknown`, timeout theo fixture kiểm thử, không suy ra từ đáp án P03. Nếu thiếu `cloud_raw.json`, vẫn hoàn thành unit test và fixture tổng hợp, đánh dấu replay `BLOCKED_MISSING_RAW`. Không tạo dữ liệu giả thay cho kết quả cloud đã ghi.

### 3.4. Nghiệm thu và kiểm tra live sau này

Đo **trước IK và admission**. P03 có 102 cảnh có vật, 24 cảnh vắng và 24 cảnh mơ hồ theo `V/scenes3d.py:34-39`.

- Vắng vật phải đạt **0/24 selected**.
- Recall bằng số cảnh chọn đúng vật chia 102. Mức giảm tối đa 2 điểm phần trăm so với baseline cùng tập, tương ứng mất tối đa hai cảnh đúng nếu baseline đúng 102/102.
- Không tăng số chọn sai trong nhóm mơ hồ.
- Trường hợp `clear` phải có 0 lần gọi thêm và P95 xử lý cục bộ tăng ≤20 ms trên máy train. Đo sau 20 lượt warm-up, lặp 30 lần mỗi ảnh với ảnh đã decode.
- Báo riêng tỷ lệ `doubtful`, số lần cần cloud và phân bố lý do. Dừng nếu đạt 0/24 bằng cách từ chối hàng loạt hoặc recall vượt mức giảm cho phép.

**Chưa chạy live trong đợt này.** Khi có credit và được mở lại quyền gọi API, đóng băng cấu hình trước khi chạy. Phát lại 150 câu trả lời đầu đã lưu, chỉ gọi verifier thật cho cảnh nghi ngờ. Chạy thêm 24 cảnh mới có vật thật, dùng ảnh được phép sử dụng, đáp án khóa trước, yêu cầu đúng ≥23/24. Đo P95 toàn luồng tăng ≤2 giây, ghi riêng thời gian và token mỗi lần gọi. Không dùng kết quả fake để chứng nhận độ chính xác hoặc latency cloud.

Báo cáo `T7_REPORT.md` ngoài repo gồm ma trận nhầm lẫn, ID từng cảnh đổi quyết định, recall trước/sau, tỷ lệ từ chối, latency P50/P95, token và chi phí tăng nếu có dữ liệu thật. Phân biệt rõ `OFFLINE_PASS`, `LIVE_NOT_RUN`, `BLOCKED` và `FAIL`. Nếu chốt màu bỏ sót vật cùng màu khác loại hoặc chưa đạt ngưỡng, giữ công tắc tắt và bàn giao các ca sai cụ thể cho coordinator. Không chỉnh ngưỡng theo từng ID của P03.