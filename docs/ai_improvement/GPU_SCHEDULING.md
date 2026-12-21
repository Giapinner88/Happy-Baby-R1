# Lập lịch GPU dùng chung

Ưu tiên scheduler của chủ máy. Không tự ý đặt lại GPU, kill tiến trình, bật persistence, thay power limit/MIG hoặc giữ VRAM bằng tensor rỗng. GPU UUID cục bộ đáng tin hơn index khi chạy trong container.

| Loại job | Cách cấp | Hạn chế |
|---|---|---|
| Audit, fixture, unit test | CPU | Không khởi tạo CUDA |
| Inference latency batch 1 | Một card nhàn | Đo đối chứng tuần tự, tránh I/O và CPU bị job khác chiếm |
| Quant, reference | Card còn lại khi chủ máy cho phép | Hoãn khi gây nhiễu benchmark |
| Training/simulation | Job đặt trước | Chỉ dual khi có lý do và đủ quyền cả hai |
| So cloud | Không chiếm GPU nếu không cần | Có hạn mức request, retry và chi phí |

1. Coordinator ghi lease vào sổ cục bộ chung ngoài worktree. Nếu dùng flock, lock bao quanh toàn bộ tiến trình, kiểm tra free utilization trước và sau khi nhận. Lock tự quản không bao phủ user ngoài dự án. Với dual lấy lock theo thứ tự cố định.
2. Ví dụ chỉ khi GPU 0 khả dụng: `CUDA_VISIBLE_DEVICES=0 python3 <runner> ...`. Trong tiến trình thường thấy cuda:0 ngay cả khi card vật lý chọn là 1. Ghi mapping trước launch. Visibility không giới hạn dung lượng.
3. Poll theo chu kỳ đã ghi, đề xuất 200 ms giai đoạn smoke. Kết hợp bộ đếm peak của framework vì lấy mẫu có thể bỏ sót spike. Theo dõi CPU, RAM, disk, nhiệt độ, clock và tiến trình con. Dừng job của chính mình nếu vượt ngân sách hoặc tranh chấp. Không đánh dấu OOM là PASS.
4. Các job lớn chia sẻ bus, nguồn, RAM và CPU. Nếu kết quả dao động, chạy lại với tải nền thấp, xen kẽ A/B trên cùng card. Quarantine lượt nhiễu theo tiêu chí định trước và giữ log.
5. Hết job, thu peak, exit code, xác minh worker con đã dừng và VRAM trở về gần baseline. Nếu chưa rõ ai sở hữu tiến trình, báo người quản lý. Không xoá cache dùng chung.
