# Điều phối theo thẻ việc

Phiên chính là coordinator Opus medium. Chỉ phiên này quyết định hợp đồng, lịch, branch, tích hợp và cập nhật sổ. [Bảng việc](TASK_BOARD.md) là thứ tự mặc định. [Quyền file](AGENT_FILE_OWNERSHIP.md) và [ngân sách](CLAUDE_TOKEN_BUDGET.md) áp dụng cho từng thẻ.

## Vòng điều phối

1. Đọc checkpoint và xác nhận host, HEAD, nhánh, worktree và lease thực. Ghi ID phiên. Tính các thẻ có dependencies đạt và không có blocker. Mỗi thẻ có một người chịu trách nhiệm.
2. Khởi động A01 và A02 chỉ đọc. Tổng hợp kết quả thay vì cho hai worker đọc chéo toàn bộ. Khi đủ bằng chứng, chốt interface A03. Sau đó tạo fixture A04 rồi baseline A05.
3. Mặc định hai worker. Có thể ba nếu tách file, không tranh tài nguyên và quota đủ. Ưu tiên V01 + I01, tiếp theo local hoặc skills khi trống. Không cần chờ VLA để nghiệm thu voice. Không nhân bản model nặng chỉ để tăng số job.
4. Giao một thẻ ở worktree riêng khi ghi. Worker xác nhận cwd và đường dẫn. Mọi file cần đổi ngoài danh sách đều trả đề xuất cho coordinator. Worker không sửa task board, không commit hay push. Khi cùng header/API cần đổi, dừng riêng nhánh phụ thuộc, cập nhật phiên bản contract rồi kiểm lại consumer.
5. Coordinator đọc diff và bằng chứng, chạy lại test trọng yếu, ghép một thẻ rồi mới ghép thẻ kế. Xác nhận cùng HEAD khi đo kết hợp. Làm mới thẻ đang mở nếu contract thay đổi. Ghi checkpoint theo milestone.
6. Khi mất SSH, kiểm tra tiến trình, scheduler, log cuối và output hợp lệ. Không chạy lần hai khi chưa biết trạng thái, không dùng output dở dang. Khi blocker ảnh hưởng một thẻ, giữ các lane khác làm việc.

## Mẫu giao việc thay các phần trong ngoặc

```text
Gọi duy nhất [hb-name] ở [model/effort đã kiểm]. Trả lời tiếng Việt.
Thẻ [ID] tại [path tuyệt đối] base [SHA]. Chỉ làm [một kết quả].
Đọc [phase/section], [interface phiên bản] và [source:test]. Đầu vào [fixture/hash].
Chỉ ghi [paths cụ thể] và [run dir]. Cấm [shared files, hardware, network ngoài phạm vi].
Budget [CPU/GPU lease, deadline, API cap]. Reproduce [lỗi]. Đạt nếu [assertions].
Chạy [lệnh kiểm tra]. Nếu [điều kiện], trả BLOCKED và bằng chứng. Không tự mở rộng.
Trả theo mẫu handoff. Không chỉnh Git refs, không gọi agent khác.
```

## Mẫu trả kết quả

```text
ID / status / base / contract / model-effort
Changed paths + untracked / summary / behavior kept
Repro command + inputs / test command / expected vs actual / exit / counts
Run ID + metric and unit / fixture or real / confidence and missing evidence
Remaining risk / blocker / smallest next action / suggested reviewer
```

## Tình huống cụ thể

Ví dụ V02 gặp callback TTS muộn. Giao hb-voice đúng fixture RACE01, đường dẫn tts và test mới. Không giao cùng lúc một worker khác sửa app. Nếu nghi lỗi ở quyền generation dùng chung, giữ trace 2 turn, giao hb-debug phân tích read-only. Coordinator quyết định đổi contract hay sửa adapter. Người thực hiện viết test thất bại trước rồi kiểm chứng packet sau hủy không đến sink. Không thử bằng loa thật trên train.

Nếu audit phát hiện API, flag hoặc tool khác tài liệu, source đang checkout và test có thẩm quyền hơn suy đoán. Ghi khác biệt và cập nhật kế hoạch khi có bằng chứng. Không biến yêu cầu đề xuất thành feature sẵn có.
