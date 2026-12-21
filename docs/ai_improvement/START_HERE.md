# Bắt đầu từ laptop, làm việc trên train

## 1. Chỉ chạy lệnh này trên laptop

```bash
ssh train
```

Nếu bí danh chưa cấu hình, dùng địa chỉ SSH do chủ máy cung cấp. Không cài Claude Code, Python env, Docker hoặc clone dự án trên laptop. Nếu dùng VS Code Remote SSH, mở thư mục từ xa, kiểm tra terminal và Claude chạy trên cùng máy. Có thể dùng tmux trên train nếu đã cài. Mất SSH không phải lý do chạy lại một job chưa rõ trạng thái.

## 2. Trong phiên SSH

```bash
hostname
uname -m
nvidia-smi --query-gpu=index,name,memory.total,driver_version --format=csv
git --version
claude --version
mkdir -p "$HOME/workspace"
cd "$HOME/workspace"
```

Kiểm tra đây là máy train. Nếu thư mục đã tồn tại, bỏ lệnh clone, đọc [quy trình Git](GIT_WORKTREE_WORKFLOW.md) trước khi thay đổi. Clone đầy đủ lịch sử nhánh cá nhân, không cần tải lịch sử mọi nhánh.

```bash
git clone --single-branch --branch personal/r1-improvements https://github.com/Giapinner88/Happy-Baby-R1.git
cd Happy-Baby-R1
git status --short --branch
git branch --show-current
git rev-parse HEAD
test -s CLAUDE.md && test -s PLAN.md && ls .claude/agents
```

Dùng credential manager đã cấu hình nếu cần. Không nhúng token vào URL. Nếu có LFS, kiểm tra local trước khi tải đối tượng lớn. Không chép ZIP đè lên clone đã có commit này.

## 3. Khởi chạy Claude Code

Đọc [chính sách model](CLAUDE_TOKEN_BUDGET.md) trước. Kiểm tra `claude --help`. Nếu CLI hỗ trợ, dùng `claude --model opus --effort medium` sau khi xác minh alias, biến môi trường, công cụ nền và chính sách tài khoản. Kiểm tra `/model`, `/agents`. Tệp agent là hướng dẫn dự án, không tự khởi chạy. Nếu alias không khớp, chọn ID hợp lệ đã kiểm chứng. Không bỏ qua yêu cầu quyền hệ thống.

## 4. Dán nguyên khối này vào phiên đầu

```text
Bạn là coordinator của Happy Baby R1 trên máy train. Trả lời tiếng Việt. Đọc CLAUDE.md, AGENTS.md, PLAN.md, docs/ai_improvement/{PROGRESS,TASK_BOARD,MULTI_AGENT_WORKFLOW,PHASE_00_AUDIT}.md. Không nạp toàn bộ docs hay log. Xác nhận đang ở máy train, đúng remote và personal/r1-improvements. Kiểm tra model/effort, không dùng Haiku kể cả Explore. Chỉ dùng Sonnet high hoặc Opus low/medium/high. Không liên lạc với robot.
Bắt đầu A01 và A02, tối đa hai worker độc lập. Nếu không xác minh được worker thì làm tuần tự trong session hợp lệ. Lập baseline và fixture offline, chứng minh lỗi trước khi tối ưu. Không đổi controller hay sửa tay thư mục export. Không gửi media, gọi API mất phí, tải model quá ngân sách hoặc kích hoạt cơ cấu khi chưa có quyền tương ứng. Tiếp tục các việc độc lập nếu bị chặn. Dùng checklist và tiêu chí nghiệm thu của từng phase. Chỉ commit cục bộ phần kiểm chứng được, coordinator mới được push sau cổng công bố. Không deploy. Kết thúc mỗi đợt bằng trạng thái, phép đo, lỗi, SHA, lệnh tái hiện và bước kế tiếp. Bắt đầu làm ngay, không chỉ mô tả lại kế hoạch.
```

## 5. Khi mở phiên mới

```text
Tiếp tục theo CLAUDE.md và PROGRESS.md. So trạng thái Git, worktree, GPU lease và kết quả cuối với TASK_BOARD. Chọn đúng một nhóm việc READY. Chỉ đọc phase cần thiết. Không lặp job đã đạt khi input không đổi. Giữ robot ở trạng thái chưa kết nối.
```

Nếu chỉ muốn xem tiến độ từ laptop, đọc báo cáo text qua SSH. Khi một bản đã đạt mới fetch/pull từ laptop nếu muốn giữ code. Không cần kéo về để robot hoạt động.
