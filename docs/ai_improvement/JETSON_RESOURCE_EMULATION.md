# Sàng lọc trong ngân sách Jetson, không giả lập hiệu năng

Giả định thiết kế là Orin NX 16 GB DRAM dùng chung. Chưa biết RAM khả dụng, JetPack, clocks, băng thông, nhiệt độ, model depth và tải điều khiển thật. Ghi số byte đo được và quy đổi GiB = byte / 2^30. Không khẳng định 16 GB danh nghĩa là 16 GiB khả dụng.

| Profile | Hạn mức thử GPU trên train | Cách đọc |
|---|---:|---|
| edge_4gb | 4 GiB | Mức tối thiểu, không chạy trên laptop |
| edge_6gb | 6 GiB | Kiểm tra tải nhẹ |
| edge_8gb | 8 GiB | Ưu tiên có khoảng trống |
| edge_10gb | 10 GiB | Ứng viên chính nếu tổng hệ thống đủ |
| edge_12gb | 12 GiB | Stress, chưa chứng minh vừa robot |
| full_24gb | Tối đa khả dụng của một card | Reference, trừ VRAM đã dùng và dự phòng |
| dual_gpu | Hai card độc lập | Chỉ training/reference, không dùng để nghiệm thu inference |

Giả thuyết ban đầu quy hoạch 16 đơn vị gồm OS 2, controller và DDS 1, audio/vision khác 1,5, AI 9,5 và dự phòng 2. Tại P7 thay từng số bằng số đo. Nếu 10 GiB chỉ riêng GPU thì có thể đã vượt tổng ngân sách. Tính thêm RSS host phụ thuộc AI, đặc biệt offload. Tránh cộng hai lần vùng map chung. Theo dõi cả peak lúc load hoặc chuyển model và lúc chạy ổn định.

## Cách đo và giới hạn

1. Tạo process mới cho mỗi tổ hợp thiết bị, model, profile. Kiểm tra ánh xạ thiết bị sau remap, snapshot idle, pin batch 1 và device. Đếm cả worker con. Bật đo trước khi load. Nếu thiếu tài nguyên, trả SKIP_RESOURCE.
2. Với PyTorch, trong tiến trình đã chọn card, trước cấp phát lớn dùng ví dụ sau. `budget_bytes` là phần cho allocator sau khi trừ dự phòng runtime ngoài allocator.
```python
total = torch.cuda.get_device_properties(0).total_memory
assert 0 < budget_bytes <= total
torch.cuda.set_per_process_memory_fraction(budget_bytes / total, device=0)
torch.cuda.reset_peak_memory_stats(0)
# load, warm-up, generate, synchronize at measurement boundaries
torch.cuda.synchronize(0)
peak_reserved = torch.cuda.max_memory_reserved(0)
peak_allocated = torch.cuda.max_memory_allocated(0)
```
3. Hàm trên chỉ giới hạn caching allocator trong process. Với llama.cpp, TRT, workspace, codec, CUDA context, process khác, ghi VRAM qua NVML/nvidia-smi và số liệu backend. Đặt giới hạn context, batch, workspace và offload rõ ràng. Không coi Docker memory limit hoặc CUDA_VISIBLE_DEVICES là VRAM cap. Không gọi profile này là hard isolation.
4. Nếu chia nhiều process, tổng budget không vượt profile. Đo combined peak bằng timeline cùng clock. Khi không thể áp cap cứng, ghi `observed_only`, budget breach → FAIL, dừng job của mình. Không nâng trần rồi báo cùng profile. Ghi CPU offload, mmap và swap. Thử cold, hot, hội thoại dài và ảnh đồng thời.
5. Rerun bộ lọc theo 8 → 10 → 12 nếu quá bộ nhớ, 8 → 6 → 4 nếu có dư. Không sweep mọi tổ hợp vô ích. Tách model-only khỏi integrated. Chỉ báo EDGE_SCREEN_PASS nếu vượt qua tải đồng thời trong giới hạn đã khai và chưa có dấu hiệu swap/offload giấu bộ nhớ. Nhãn này không cho phép deploy.

Đọc lại [bộ nhớ Tegra](https://docs.nvidia.com/cuda/cuda-for-tegra-appnote/index.html) và [allocator PyTorch](https://docs.pytorch.org/docs/stable/generated/torch.cuda.memory.set_per_process_memory_fraction.html) theo version cài. Engine đã build trên Ada không đem nạp thẳng vào Orin. Xác nhận hỗ trợ, chuyển checkpoint/đồ thị phù hợp và build hoặc kiểm chứng engine trên target khi được phép.
