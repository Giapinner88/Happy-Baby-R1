# Kiểm kê train • A02

Đã biết từ chủ máy: 2 NVIDIA RTX 4500 Ada Generation, mỗi card nvidia-smi báo 24.570 MiB, driver 580.196.07. Linux là giả định. Không cộng thành một GPU 48 GiB. Không đồng nhất CUDA driver support với toolkit hoặc phiên bản framework.

```bash
uname -srm
cat /etc/os-release
lscpu | head -25
free -h
df -h "$HOME"
nvidia-smi --query-gpu=index,name,memory.total,memory.used,utilization.gpu,driver_version --format=csv
nvidia-smi --query-compute-apps=gpu_uuid,pid,used_gpu_memory --format=csv
command -v nvcc && nvcc --version
command -v uv && uv --version
python3 --version
command -v git-lfs && git lfs version
command -v cmake && cmake --version
```

Chỉ ghi thông tin tổng hợp vào Git. Không công bố UUID, hostname, tên tài khoản, PID bên thứ ba. Nếu GPU đang bận, làm test CPU trước. Không thay driver, CUDA hệ thống, Docker daemon hay quyền nhóm. Nếu không có Linux, dừng riêng phần phụ thuộc Linux và lưu tình trạng.

### Tạo workspace cá nhân sau khi xem quota

```bash
umask 077
export HB_ASSETS="$HOME/workspace/hb-assets"
mkdir -p "$HOME/workspace/hb-worktrees" "$HB_ASSETS"/{models,datasets,checkpoints,environments,simulation,benchmarks,logs,cache}
export HF_HOME="$HB_ASSETS/cache/huggingface"
export UV_CACHE_DIR="$HB_ASSETS/cache/uv"
export HB_RUN="$(mktemp -d "$HB_ASSETS/benchmarks/run.XXXXXXXX")"
```

Dùng Bash trên train. Lưu cấu hình shell không chứa secrets ở ngoài repo nếu cần. Tách env voice theo lockfile, env inference, env simulation và env training. Đặt env uv bên ngoài Git, mỗi worktree một env khi dependency khác. Xác minh `UV` mà `hb` thực sự gọi. Không chạy lệnh nâng cấp toàn bộ. Kiểm tra deps và test scripts trước khi chạy. Nếu cài bổ sung, chỉ trong env cô lập, pin phiên bản, ghi manifest và cách tạo lại.

### Kiểm tra tối thiểu

Với env có PyTorch, ghi torch version, torch.version.cuda, cuda availability, số GPU visible và phép tensor nhỏ trên GPU đã cấp. Nếu không có torch, không cần tải để chạy baseline CPU. Một env hoạt động trên train chưa xác nhận wheel aarch64. Đánh dấu riêng C++ toolchain, ROS/DDS, Pipecat, numpy, TensorRT, khả năng tải model có quyền và dung lượng trống.
