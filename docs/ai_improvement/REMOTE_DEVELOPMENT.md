# Phát triển qua SSH

Đọc [khởi động](START_HERE.md). Máy train là workstation theo quy ước HB. Chỉ thao tác shell sau khi xác nhận host. Dùng SSH key/agent đã cài và host verification bình thường. Không copy private key, token hay stack.env vào repo. Không mở endpoint cloud/local AI ra Internet. Không yêu cầu mount laptop.

- Trước khi làm, chạy `pwd`, `hostname`, `git status --short --branch`, `git worktree list`. Không dán URL có token. Tách source, env, cache và output. Hostname thực có thể khác alias SSH.
- Dùng phiên tmux có tên riêng nếu cần. Mỗi job ghi PID, start, command đã bỏ secret, GPU UUID cục bộ, log và kết quả trong run dir. Khi reconnect kiểm tra PID + start time + output. Không suy luận job chết từ việc mất cửa sổ.
- Tách stdout dài khỏi context. Đọc summary và khoảng lỗi hẹp. Muốn xem dashboard thì ưu tiên báo cáo file text trong SSH. Không tải model, WAV hay video về laptop mặc định.
- Môi trường headless dùng fixture từ train. Tránh phụ thuộc laptop mic. Dữ liệu thật chỉ khi được phép riêng. Không gọi robot kể cả kiểm tra ping trong P0–P6.
- Khi nghiệm thu, người dùng có thể fetch đúng nhánh trên laptop, kiểm tra working tree và dùng fast-forward only. Nếu nhánh laptop có thay đổi, không reset. Chưa có yêu cầu tải kết quả về máy cá nhân tự động.
