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
- Lab giả định vật cách camera 1,5 m (D19). Bản chạy trong `assistant/` vẫn là 2,0 m, theo mô hình thì vật ở 1,0 m làm tay lệch khoảng 17 độ (`range_sensitivity`).
- Góc đầu ngoài `decisions.head_envelope_rad` thì từ chối (D20).
- Ghép khớp theo tên. Thứ tự đầu là yaw, pitch trong gói lệnh nhưng là pitch, yaw trong file cử chỉ.
- `policy_proposal` nối các trường PolicyProposal với nguồn. `evidence_missing` liệt kê bằng chứng còn thiếu theo việc bị chặn.
- D04 chưa chốt. Contract không chọn khoảng cách tiếp cận.

`external_evidence` nằm ngoài repo, mới đọc metadata và không được test kiểm. Bộ dữ liệu chỉ thẻ số ở đó chưa rõ quyền dùng.
