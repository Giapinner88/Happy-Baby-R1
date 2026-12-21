# Dữ liệu và khả năng chạy lại

Đặt ngoài repository theo [train setup](TRAIN_SERVER_SETUP.md). Ví dụ cấu trúc đề xuất:

```text
hb-assets/
  models/<family>/<revision>/<precision>/
  datasets/<suite>/<version>/manifest.json
  checkpoints/<experiment>/<run>/
  benchmarks/<run>/
    resolved.redacted.json
    command.txt
    environment.json
    events.jsonl
    resources.csv
    summary.json
    failures.jsonl
    checksums.sha256
```

Mỗi lượt một thư mục mới, không ghi đè. Run ID gồm UTC, task và short SHA kèm suffix duy nhất. File command đã loại secret, mọi tham số khác tái hiện được. Ghi phiên bản, adapter, clock, display/device, GPU budget, hashes, input split, protocol version, seed, prompt hash, voice settings fingerprint, sample rate và network class. Cấu hình hiệu lực dùng allowlist. Không dump env, token, nội dung mic, đường dẫn cá nhân, IP hay ID riêng tư.

- Khóa cache bằng revision + định dạng + cấu hình. Publisher ghi file tạm trong cùng volume, xác minh checksum rồi rename atomic. Worker khác chỉ đọc bản hoàn tất. Quy định chủ sở hữu và hạn sử dụng trước khi lưu audio.
- Không commit asset/media thật. Nếu repository công khai, chỉ đưa số liệu vô danh và reference artifact nội bộ không cấp quyền truy cập. Đọc `README.md` về nội bộ AiRA. Không xuất bản log cá nhân khi chưa duyệt.
- Dùng `git diff --cached --name-status`, `git diff --cached --stat`, `git diff --cached --check` và kiểm tra secrets/nội dung trước commit. Stage đường dẫn cụ thể. Không `git add .`.
- Chỉ tái sử dụng khi hash source liên quan, config, input, model, runtime, profile và protocol khớp. So sánh mạng khác thời điểm cần ghi điều kiện. Cache hit phải ghi provenance.
- Chưa được duyệt xóa thì không dọn dữ liệu người khác hay checkpoint duy nhất. Nếu thiếu dung lượng, ước tính phần cần và dừng riêng job tải, chạy công việc nhẹ.
