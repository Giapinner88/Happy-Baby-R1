# Contract dữ liệu cho bài tìm vật và chỉ hướng (P01)

`contract.json` ghi những gì repo có thật cho bài "tìm vật, chỉ tay về phía vật, không gắp". Mỗi mục có giá trị, đơn vị, trạng thái và dòng mã nguồn.

- `known`: có nguồn trong repo. Là giá trị trong mã, không có nghĩa đã đo trên robot.
- `unknown`: `value` là null, `resolve` nêu cách lấp.
- `conflicting`: nguồn mâu thuẫn, xem `candidates`.
- `kind` tách năng lực đang có (`existing`) khỏi mục tiêu nghiên cứu (`research_goal`).

Chạy kiểm tra, không cần robot, mạng hay GPU:

```bash
export PYTHONDONTWRITEBYTECODE=1
$HOME/workspace/hb-assets/environments/voice/bin/python -m pytest -q -p no:cacheprovider test/ai_lab/vla/tests
```

Test hỏng khi file nguồn, số dòng, URDF, hiệu chuẩn hoặc giới hạn khớp thay đổi. Khi đó đọc lại nguồn rồi sửa contract, không chỉ sửa số dòng.

## Điều cần nhớ khi làm P02

- **P02 chỉ dùng fixture.** Chưa có extrinsics đo được, thời điểm chụp ảnh và khoảng cách tới vật, nên không được nêu vị trí thật.
- Tay có 5 khớp mỗi bên (D18).
- Vật được giả định cách camera 1,5 m (D19), không đo. Theo mô hình, vật ở 1,0 m làm tay lệch khoảng 12 độ (`range_sensitivity`).
- Góc đầu ngoài `decisions.head_envelope_rad` thì từ chối (D20).
- Ghép khớp theo tên. Thứ tự đầu là yaw, pitch trong gói lệnh nhưng là pitch, yaw trong file cử chỉ.
- `policy_proposal` nối các trường PolicyProposal với nguồn. `evidence_missing` liệt kê bằng chứng còn thiếu theo việc bị chặn.
- D04 chưa chốt. Contract không chọn khoảng cách tiếp cận.

`external_evidence` nằm ngoài repo, mới đọc metadata và không được test kiểm. Bộ dữ liệu chỉ thẻ số ở đó chưa rõ quyền dùng.

## Đối chứng P02

Chuỗi chạy trong lab: nhận dạng → chọn mục tiêu → hình học → đề xuất tư thế. Chỉ ghi ra dict offline, không gửi đi đâu.

- `scenes3d.py`: dựng cảnh 3D giả có đáp án (vật nhiễu, che khuất, ngoài ảnh, ngoài tầm đầu, dữ liệu hỏng). Đáp án dùng FK và camera viết riêng để lỗi của planner không tự triệt tiêu.
- `baseline.py`: đọc ảnh đã vẽ, gọi `combined_target` và `check_label` thật của repo, fisheye bằng numpy.
- `measure_p02.py`: chấm theo `metrics` trong contract. `p02_split.json` khóa hash các tập cảnh.

**Bộ nhận dạng ở đây chỉ tách màu và hình đơn giản, không phải model cloud.** Tỷ lệ nhận đúng, nhận sai không nói gì về model thật. Vị trí camera là nominal, khoảng cách là giả định, nên không có số nào là vị trí thật.

```bash
$HOME/workspace/hb-assets/environments/voice/bin/python test/ai_lab/vla/measure_p02.py --split dev --out $HOME/workspace/hb-assets/benchmarks/P02
```

Thêm `--extras` để đo độ trễ, round-trip và độ nhạy hiệu chuẩn. `heldout` và `unseen` đã mở một lần, script không ghi đè. Muốn chỉnh tiếp thì tạo seed mới.

Kết quả held-out (308 cảnh giả):

| Số đo | Kết quả |
|---|---|
| Sai số góc tay, vật ở 1,0 / 1,5 / 2,5 m (trung vị) | 12,8° / 0,3 đến 0,4° / 7,5° |
| Cùng cảnh nhưng cho biết khoảng cách thật | dưới 1° ở cả ba |
| Nhận sai mục tiêu | 0/137 (khoảng 95%: 0 đến 2,7%) |
| Từ chối đúng | 140/140 (97,3 đến 100%) |
| Từ chối nhầm | 31/168 = 18,5% (13,3 đến 25,0%) |
| Cảnh kiểu mới: từ chối nhầm | 27/36 = 75% (58,9 đến 86,3%) |

Điều cần biết:

- Sai số lớn nhất đến từ khoảng cách giả định 1,5 m, không phải từ hình học.
- Từ chối nhầm trong held-out đều ở cảnh che một phần. Cả 30 quả bóng bị che một phần đều bị đọc thành hộp nên bị hỏi lại.
- Khi góc ngẩng ngoài giới hạn D20, lab từ chối còn runtime cắt góc rồi vẫn chỉ tay (20/20 cảnh).
- Hiệu chuẩn fisheye không giải được ở hai góc trái của ảnh. Lab từ chối, còn `optical_ray` của runtime vẫn trả về một tia vô nghĩa.

## Phân loại lỗi P03

Đọc kết luận ở `P03_DECISION.md` (D24).

- `cloud_p03.py`: gửi 150 cảnh giả đã khóa hash trong `p03_split.json` tới model cloud thật của runtime. Có trả phí, tối đa 200 lần gọi, đã chạy một lần. Chỉ gửi ảnh vẽ và câu hỏi.
- `analyse_p03.py`: chấm câu trả lời đã lưu, quét sai số khoảng cách và thời gian, gán một nguyên nhân cho mỗi cảnh hỏng. Không gọi mạng.

```bash
$HOME/workspace/hb-assets/environments/voice/bin/python test/ai_lab/vla/analyse_p03.py --p02 $HOME/workspace/hb-assets/benchmarks/P02 --out $HOME/workspace/hb-assets/benchmarks/P03
```
