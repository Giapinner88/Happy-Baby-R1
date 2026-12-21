# Tiếp tục trên train

Từ laptop dùng `ssh train`. Trong phiên từ xa kiểm tra trước khi nhận việc.

```bash
cd ~/train_mujoco/Happy-Baby-R1
git status -sb
git rev-parse HEAD
git worktree list
~/.local/bin/specify integration status
bash .specify/scripts/bash/check-prerequisites.sh --json --require-spec --require-tasks --include-tasks
for id in L04 S04 P01; do git -C "$HOME/workspace/hb-worktrees/$id" status -sb; done
```

Nếu mở checkout mới đã chứa bộ tài liệu nhưng chưa có .specify/feature.json, dùng `export SPECIFY_FEATURE_DIRECTORY="$PWD/specs/001-r1-ai-improvement"` từ gốc repo trước khi kiểm tra.

Xác nhận personal/r1-improvements và 001-r1-ai-improvement. Đọc CLAUDE.md, AGENTS.md, [tiến độ](../../docs/ai_improvement/PROGRESS.md), [thẻ](tasks.md), phase liên quan và bàn giao ở ~/workspace/hb-assets/handoff-20261221/. Kiểm tra job, lease, file chưa commit và SHA trước khi dùng lại kết quả. Trong Claude Code gọi `/speckit-analyze`, trong Codex gọi `$speckit-analyze` để rà soát mà không sửa file.

Khi được giao kiểm thử offline, chạy từ worktree đúng thẻ theo [ai_lab](../../test/ai_lab/README.md).

```bash
PY="$HOME/workspace/hb-assets/environments/voice/bin/python"
HB_RUN=$(mktemp -d "$HOME/workspace/hb-assets/replay.XXXXXXXX") || exit 1
"$PY" -m pytest test/ai_lab/tests -q -p no:cacheprovider &&
"$PY" test/ai_lab/replay.py --out "$HB_RUN"
```

Đối chiếu số ca và KNOWN_GAP với cùng SHA. Ghi lệnh và lỗi vào hồ sơ thẻ. Nếu thiếu dependency, dừng và báo NOT_RUN. Không tự chạy lại GPU, gọi dịch vụ hoặc kết nối robot.
