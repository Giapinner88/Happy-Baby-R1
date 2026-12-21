# Lệnh giao việc mẫu cho coordinator

Các đoạn sau dành cho phiên Claude Code chính đã kiểm tra đúng host và model. Điền SHA và path thật trước khi giao. Tên hb-* tương ứng trực tiếp với tệp project trong .claude/agents. Không gửi cả trang cho mỗi worker. Lấy đúng đoạn cần thiết và thêm mẫu trả kết quả ở [workflow](MULTI_AGENT_WORKFLOW.md).

## Phiên đầu • chạy hai audit chỉ đọc

```text
Dùng hb-audit, Sonnet high, thẻ A01 tại [root], SHA [base]. Không ghi file.
Đọc 00_CURRENT_ARCHITECTURE và PHASE_00_AUDIT mục A01. Đối chiếu hb, integration/scripts/run_voice.sh, voice/hb_voice/app.py, config.py, assistant/HB.md. Dùng tìm kiếm giới hạn cho các điểm nối khác.
Trả bảng mode, entrypoint, source config, fallback, quyền camera, guard, sink, source sinh và coverage test với file:symbol. Chỉ ra điểm nào chưa biết từ checkout. Không gọi script hoặc service. Tối đa 300 từ.
```

```text
Dùng phiên hb-audit độc lập, Sonnet high, thẻ A02 tại [root], SHA [base].
Chỉ thực hiện phần kiểm kê đọc trong TRAIN_SERVER_SETUP. Không tạo env, không tải, không hỏi mạng, không bật CUDA job. Kiểm OS/arch, CPU/RAM, disk, số GPU, tổng và rảnh từng card, driver, toolchain và quota biết được. Không gửi hostname, UUID, PID hay người dùng. Trả khả năng CPU baseline, GPU unknown/available và blocker.
```

Khi cả hai xong, so SHA, không gộp kết quả nếu source đã đổi. Nếu không đủ hai slot, làm tuần tự. A03 chỉ bắt đầu khi biết phần nào có thể kiểm qua source và phần nào cần fake.

## Bàn giao kỹ thuật • ví dụ A04a

```text
Giao hb-benchmark Sonnet high, A04a, worktree [WT] tại [SHA]. Chỉ tạo replay tối thiểu trong test/ai_lab theo danh sách [files]. Không cập nhật lock, app.py hoặc shared test. Đọc 04_PC_STANDALONE và FIXTURE_COOKBOOK phần RACE01.
Dựng CLI và test CHAT01, RACE01. Clock ảo, CPU, không socket, không thiết bị và không API. Chứng minh oracle bắt được old marker. Chỉ rõ test nào qua hàm nguồn thật. Run dir [unique]. Kết thúc khi chạy hai lần ổn định, input invalid trả khác 0 và không còn worker con. Chưa đóng A04 đến khi đủ 12 ca.
```

## Khi cần Opus high xử lý lỗi khó

```text
Dùng hb-debug Opus high, read-only tại [WT], thẻ [ID]. Lỗi [assertion] tái hiện bằng [command] ở [SHA]. Hai giả thuyết đã loại [evidence]. Chỉ xem [2 đoạn code], [timeline 1 turn] và contract [version]. Phân biệt delay của provider, guard và sink bằng một phép thử nhỏ. Trả bằng chứng đầu tiên vi phạm contract, vị trí sửa nhỏ nhất và test mới. Không viết lại pipeline.
```

## Mẫu review trước ghép

```text
Dùng hb-review Opus low, chỉ xem [diff] ở [SHA] và [summary]. Kiểm các ID [Rxx], phạm vi file, dữ liệu nhạy cảm, đường tắt candidate, số mẫu và giới hạn kết luận. Trả lỗi có vị trí và cách tái hiện, hoặc nêu không có lỗi chặn trong phạm vi đã đọc. Không thực hiện commit.
```

## Truy vết nghiệm thu

| Yêu cầu | Thẻ chính | Bằng chứng cần lấy |
|---|---|---|
| R01, R10 | A01, A02, C04, C05 | Máy thực thi, worktree sạch, ref trước và sau, không asset |
| R02 | C01, C02, H03 | Kiểm dependency tĩnh rồi bằng chứng runtime tách khỏi train |
| R03 | V02, V05, V06 | VOICE01, NET01, RACE01, danh tính qua cache/reconnect |
| R04 | V03, V04, C03 | CHAT01, CHAT02, MIC01, PTT, auto, echo và gate |
| R05 | I01–I04 | PIC01, PIC02, lease, TTL, count capture/upload |
| R06, R07 | S01–S04, C04 | TASK01, STOP01, BUSY01, DEP01, ownership và cancel |
| R08 | V06, L01–L06 | Matched pairs, bytes, quality, baseline và hạn chế |
| R09 | P01–P04 | Schema action, no gripper, simulation, go/no-go |
| R11, R12 | A01–A05, C04, H01–H04 | Agent log đã lọc, trạng thái chưa thử và quyền riêng từng bước |
