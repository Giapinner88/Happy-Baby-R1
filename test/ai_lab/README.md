# ai_lab: phát lại offline

Chạy kịch bản hội thoại, ảnh và tác vụ qua code thật của `voice/` và `assistant/`. Chỉ giả lập ranh giới I/O.
Không chạm robot, mạng, GPU hay khóa API. Thời gian là đồng hồ ảo nên kết quả **không phải** số đo độ trễ.

```bash
PY=$HOME/workspace/hb-assets/environments/voice/bin/python   # env dựng từ voice/uv.lock, kèm pytest
$PY test/ai_lab/replay.py --out "$HB_RUN"                    # mọi ca, mỗi ca 2 lần để kiểm tính tất định
$PY test/ai_lab/replay.py --case RACE01 --out "$HB_RUN"
$PY -m pytest test/ai_lab/tests -q -p no:cacheprovider
```

- Gọi theo đường dẫn, không dùng `python -m test.ai_lab.replay`: `test` trùng gói thư viện chuẩn.
- `tests/test_harness.py` kiểm bộ chấm bằng lỗi cài cố ý. `tests/test_product.py` chạy code sản phẩm.
- `KNOWN_GAP` là lỗi sản phẩm đã ghi nhận. Sai khác đi hoặc đã hết lỗi đều báo FAIL để buộc cập nhật ca.
- Thoát: 0 đạt, 1 sai kỳ vọng, 2 đầu vào sai hoặc rỗng, 3 thiếu dependency. `HB_REPLAY_DEBUG=1` để xem log.
