# Quy trình Git trên train

## Bảo vệ code gốc

Coordinator dùng clone đầy đủ nhánh cá nhân theo [START_HERE](START_HERE.md). Mọi lệnh sau dùng trong clone trên train. Kiểm tra URL origin tại chỗ, không đưa URL chứa token vào báo cáo.

```bash
git rev-parse --show-toplevel
git branch --show-current
git status --porcelain=v1 --branch
git worktree list --porcelain
git log -1 --format='%h %s'
git ls-remote --heads origin refs/heads/personal/r1-improvements refs/heads/develop
```

Dừng riêng thao tác ghi nếu nhầm clone, đang merge, thiếu ref, dirty không rõ chủ hoặc remote không đúng. Không reset, clean, auto-stash, checkout đè hoặc đổi remote. Không dùng main làm baseline. Trước mỗi đợt ghi mã nguồn gốc, đầu nhánh đã công bố và SHA tích hợp cục bộ riêng. Nếu remote đã đi tiếp, fetch nhánh cá nhân và rà soát chênh lệch trước. Không thao tác trên develop.

## Một thẻ ghi, một worktree

Ví dụ cho A04 sau khi đủ điều kiện. Coordinator tạo và giữ quyền tích hợp. Kiểm tra dung lượng, LFS, branch và path chưa dùng. Hai audit chỉ đọc có thể ở cùng clone. Không checkout hai nhánh trong cùng thư mục.

```bash
ROOT=$(git rev-parse --show-toplevel)
BASE=$(git rev-parse HEAD)
WT="$HOME/workspace/hb-worktrees/A04"
git worktree add -b local/hb-A04 "$WT" "$BASE"
git -C "$WT" status --short --branch
git -C "$WT" rev-parse HEAD
```

Giao đường dẫn tuyệt đối, base và phạm vi. Worker xác nhận cwd bằng git trước mỗi loạt sửa. Nếu Claude Code không được truy cập worktree ngoài cwd, dùng session riêng khởi chạy tại đó hoặc làm tuần tự. Không cấp quyền toàn máy để tránh giới hạn. Worker để diff và danh sách file mới. Coordinator kiểm tra nội dung, chạy test rồi stage từng file bằng `git -C "$WT" add -- <path>`, kiểm tra cached diff, commit tại worktree và ghi SHA. Không stage model, env hay báo cáo thô. Dùng git diff và git status vì git diff không hiển thị untracked.

## Ghép một thẻ

- Kiểm tra `git merge-base --is-ancestor "$BASE" HEAD` và hợp đồng không đổi. Xem `git diff --stat "$BASE" "$TASK_SHA"`. Xác nhận đúng một commit dự kiến hoặc liệt kê từng SHA theo thứ tự.
- Từ clone chính sạch, coordinator cherry-pick từng SHA đã duyệt bằng `git cherry-pick -x "$TASK_SHA"`. Nếu xung đột, đọc cả hai intent. Chỉ abort giao dịch của chính mình nếu không thể ghép. Ghi BLOCKED, gửi lại thẻ với base mới. Không tự chọn ours/theirs.
- Chạy test sau ghép trên HEAD mới. Lưu mapping task SHA → integrated SHA. Nếu hồi quy, tạo revert commit riêng cho thay đổi lỗi đã xác định và chạy lại. Không viết lại lịch sử. Không tự hủy worktree chứa thay đổi chưa lưu. Dọn worktree sạch sau khi xác minh toàn bộ kết quả đã được giữ.

## Công bố bản đã kiểm chứng

Đọc [P6](PHASE_06_INTEGRATION.md). Xem workflow CI hiện tại có chạy triển khai theo push hay không. Nếu có nguy cơ tác động robot, để bản cục bộ và báo chủ dự án trước thao tác đó. Không thêm hook, chỉnh workflow hoặc cờ ngăn deploy. Thay đổi chỉ tài liệu không đồng nghĩa xác nhận runtime.

```bash
git fetch origin refs/heads/personal/r1-improvements:refs/remotes/origin/personal/r1-improvements
UP=refs/remotes/origin/personal/r1-improvements
git merge-base --is-ancestor "$UP" HEAD
git status --porcelain
git diff --name-status "$UP" HEAD
git diff --check "$UP" HEAD
git log --oneline "$UP"..HEAD
```

Nếu ref khác mốc đã review, điều tra drift và kiểm lại. Khi đúng nhánh, trạng thái sạch, nội dung/secret đã soát, test tương ứng qua và trong phạm vi duyệt, coordinator mới dùng lệnh sau. Push thường từ chối non-fast-forward. Không push hàng loạt.

```bash
git push origin HEAD:refs/heads/personal/r1-improvements
git rev-parse HEAD
git ls-remote --heads origin refs/heads/personal/r1-improvements
```

So hai SHA. Sau khi chủ dự án muốn nhận bản đạt, laptop có thể lấy riêng nhánh cá nhân vào clone sạch bằng fetch rồi fast-forward đúng SHA đã kiểm. Giữ bản code ban đầu nếu có thay đổi cục bộ. Không đồng bộ thư mục hb-assets.
