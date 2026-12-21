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

## Sau khi hết quota hoặc mất SSH

1. Trước khi dừng nếu có thể, coordinator ghi ID, base SHA, owner, worktree, file dở, lease, mã job, thư mục kết quả, lệnh cuối, bằng chứng và bước kế tiếp theo mẫu PROGRESS. Giữ thông tin máy và lease ngoài Git. Không ghi khóa hoặc raw log.
2. Khi trở lại, kiểm quota và quyền hiện tại. Đối chiếu HEAD, diff, file untracked, lease, tiến trình và artifact theo [GPU_SCHEDULING](../../docs/ai_improvement/GPU_SCHEDULING.md). Job còn chạy thì theo dõi. Đã xong thì kiểm kết quả. Chưa rõ thì giữ nguyên và chuyển thẻ độc lập. Không reset, clean, tạo lại worktree hay chạy trùng.
3. Khi có yêu cầu triển khai, chọn một ID theo TASK_BOARD và điều kiện phase. Không gọi speckit-implement trên cả danh sách vì luồng đó giả định các phase nối tiếp. Tại mốc bàn giao 21/12, L04 đọc lại Q53 trước. S04 và P01 có thể tiếp tục độc lập nếu đủ điều kiện. Mọi file dở thuộc worktree ban đầu.
4. Mỗi milestone, coordinator ghi PROGRESS trước, cập nhật cùng ID trong tasks.md trong cùng commit tài liệu. Khi đổi phụ thuộc, cập nhật DECISIONS, TASK_BOARD, phase, plan và tasks cùng đợt. Đối chiếu 38 ID, điều kiện trước, dấu kiểm và SHA bằng chứng, chạy lại kiểm tra đầu trang và speckit-analyze. Nếu lệch, dùng PROGRESS mới nhất cho trạng thái và xử lý sai lệch trước khi giao thẻ liên quan.

## Cách đọc trạng thái

PASS đánh dấu [X] khi đủ bằng chứng trong phạm vi ghi rõ. Các trạng thái khác để trống. FAIL có bằng chứng sai tiêu chí. PARTIAL còn thiếu phép kiểm. BLOCKED ghi lý do và điều kiện mở lại, BLOCKED_HARDWARE đợi quyền. NOT_RUN chưa thực hiện. DROP đã loại theo quyết định, không xếp lại. WAIT chờ phụ thuộc, CONDITIONAL chờ điều kiện riêng. DỞ DANG chỉ mô tả bàn giao, phải kiểm lại lease trước khi nhận.
