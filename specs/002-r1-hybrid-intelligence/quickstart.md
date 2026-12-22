# Kiểm tra và bàn giao

## Đọc tài liệu trên train

```bash
cd ~/workspace/hb-worktrees/SENSE002
git status --short --branch
bash .specify/scripts/bash/check-prerequisites.sh --json --require-spec --require-tasks --include-tasks
git worktree list
git -C ~/train_mujoco/Happy-Baby-R1 log -1 --oneline
for d in FW3 PT1; do
  git -C "../$d" log -1 --oneline
  git -C "../$d" status --short --branch
done
```

Nếu tạo worktree khác, đặt đúng đường dẫn feature theo cấu hình Spec Kit của worktree đó. Không thay con trỏ 001 trong cây đang chạy.

## Kiểm tra công cụ trong lab

Từ worktree ở trên, kiểm bộ thử offline hiện có. Không cần GPU hoặc kết nối robot cho bước này.

~~~bash
PY="$HOME/workspace/hb-assets/environments/sense002/bin/python"
PYTHONDONTWRITEBYTECODE=1 "$PY" -m pytest -q -p no:cacheprovider test/ai_lab/sense002
"$PY" test/ai_lab/sense002/score.py "$HOME/workspace/hb-assets/benchmarks/SENSE002/run.mzvBAlHM"
~~~

Đối chiếu [báo cáo](specialists.md) với [từng câu](cases.csv). Sau khi triển khai các task liên quan, thử theo chuỗi hỏi hiện tại, giả định, hỏi lại quá khứ và thu hồi. So số liệu từng tầng theo [hợp đồng](contracts/evidence.md). Các phép thử đã có chỉ bao phủ pilot, chưa xác minh đường tích hợp mới.

## Đếm lại khoảng dừng từ dữ liệu đã có

```bash
python3 - <<'PY'
from pathlib import Path
import json
p=Path.home()/'workspace/hb-assets/benchmarks/FIX/W3/on115/manifest.jsonl'
rows=[json.loads(line) for line in p.read_text().splitlines()]
nom=[r for r in rows if r['group']=='nominal']
assert len(nom)==len({r['id'] for r in nom})==58
d=[r['result']['settled_range_m'] for r in nom]
print(len(rows),min(d),max(d),sum(.75<x<=1.2 for x in d),sum(.8<=x<=1.2 for x in d))
PY
```

Mốc lúc lập kế hoạch có 115 dòng, 58 và 42 lượt trong hai khoảng. Nếu khác, kiểm manifest và lần thử cuối.

## Khi bắt đầu thực hiện trên worktree lab đã chốt

Chạy từ gốc phiên bản cần đo trên train sau khi kiểm worktree sạch và đã dành tài nguyên. Các lệnh dưới đây là phép thử offline hiện có, chưa phải lệnh chạy ma trận A/B/C mới.

```bash
git rev-parse HEAD
git status --porcelain
PY="$HOME/workspace/hb-assets/environments/voice/bin/python"
HB_RUN=$(mktemp -d "$HOME/workspace/hb-assets/replay.XXXXXXXX")
export PYTHONDONTWRITEBYTECODE=1
"$PY" -V
"$PY" test/ai_lab/replay.py --out "$HB_RUN" --repeat 2
"$PY" -m pytest test/ai_lab/tests -q -p no:cacheprovider
```

Ghi mã thoát riêng. Replay trả 0 vẫn phải đọc KNOWN_GAP, 1 là lỗi kiểm, 2 là đầu vào sai hoặc trống, 3 là thiếu phụ thuộc. Kiểm lại bốn lỗi tích hợp từng ghi nhận trước khi phân loại hồi quy. Xem test/ai_lab/mujoco_loop/README.md của đúng phiên bản để chọn ma trận. Không chạy script cũ trên nhánh đang ghép.

## Hồ sơ giao lại

Mỗi đợt có manifest đã lọc, bảng từng ca, bảng nhóm và quyết định bật, giữ hoặc loại. Kèm SHA, nguồn xuất, cấu hình, lệnh, seed, mẫu thiếu, lỗi nền, chi phí và giới hạn. Đưa dữ liệu thô vào vùng tài sản đã duyệt ngoài Git. Chỉ điều phối viên ghi tài liệu dùng chung. [Công việc](tasks.md) xác định thứ tự và [nghiệm thu](contracts/verification.md) xác định cách chấm.
