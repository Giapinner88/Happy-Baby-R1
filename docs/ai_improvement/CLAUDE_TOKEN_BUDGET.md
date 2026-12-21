# Cách dùng Claude Code tiết kiệm quota

| Vai trò | Model và effort | Cách dùng |
|---|---|---|
| Điều phối chính | Opus medium | Chốt phạm vi, phụ thuộc, hợp đồng và ghép kết quả |
| Công việc xác định | Sonnet high | Audit, fixture, code có contract, test, thống kê |
| Kiểm tra hẹp | Opus low | Đọc diff ngắn theo checklist có expected rõ |
| Phân tích nhiều module | Opus medium | Backend, lượng tử hóa, tích hợp và tài nguyên |
| Nút thắt khó | Opus high | Tranh chấp quyền, VLA, lỗi đồng thời, quyết định kiến trúc khó đảo ngược |

**Không Haiku. Không Sonnet low hoặc medium.** Effort là mức suy luận, không bảo đảm số token. Không tự tăng model cho mọi thẻ. Khi việc phức tạp, thu nhỏ reproduction, nhờ Opus high giải quyết đúng điểm đó, chuyển implementation đã chốt về Sonnet high.

## Kiểm tra trước phiên

1. Xem phiên bản, help, tài liệu [subagents](https://code.claude.com/docs/en/sub-agents) và [model config](https://code.claude.com/docs/en/model-config). Xác minh model thực của alias sonnet và opus theo provider, quyền tài khoản và hỗ trợ effort. Chỉ hiện tên biến môi trường liên quan, không dump giá trị credential.
2. Xem cấu hình project/user/managed và override như `CLAUDE_CODE_EFFORT_LEVEL`, `CLAUDE_CODE_SUBAGENT_MODEL`, `CLAUDE_CODE_SUBAGENT_MODEL_FORCE` nếu phiên bản hỗ trợ. Kiểm tra cả helper nền, small/fast model, plugin và fallback. Không ép một biến toàn phiên làm mất effort riêng của worker. Không sửa cấu hình người khác.
3. Khởi động ở clone đã tin cậy. Xác minh /model, /agents nhận các hb-* đúng nguồn project, không có trùng tên từ user/plugin. Nếu CLI bỏ qua frontmatter, không gọi worker đó. Dùng phiên trực tiếp đã xác minh. Không gọi Explore mặc định hay tự động chọn worker rẻ. Nếu không xác nhận được cả model chính, báo giới hạn trước khi chạy AI. Markdown không cưỡng chế được lựa chọn model của hệ thống.
4. Chỉ gọi worker được chỉ định bằng tên rõ. Không lồng agent. Ghi model/effort thực vào biên bản thẻ khi có thông tin. Cấu hình này áp dụng Claude Code phát triển, độc lập với model inference trên robot.

## Ngân sách đề xuất mỗi lượt, điều chỉnh theo quota thực

- Một thẻ gồm một đầu ra, tối đa 2–4 file nguồn chính lúc đầu, một file test và hợp đồng liên quan. Dùng rg rồi đọc đoạn ngắn. Không đưa cả cây repo, JSONL, base64 hay stack lặp vào chat.
- Audit hoặc review trả tối đa khoảng 300 từ. Implementation trả 400 từ kèm lệnh và số liệu. Chỉ 1–2 trích đoạn lỗi liên quan, còn lại giữ trong artifact. Không gửi chain-of-thought.
- Một vòng sửa và một vòng kiểm chứng lại cho cùng giả thuyết. Sau hai lần không thu thêm được bằng chứng, chuyển hb-debug kèm reproduction. Không khởi động lại toàn bộ hội thoại hoặc benchmark. Dùng script chấm và lọc lỗi thay vì LLM đọc hàng trăm bản ghi.
- Xem mức sử dụng tài khoản giữa các đợt. Khi ngân sách thấp, hoàn tất thẻ đang mở, lưu checkpoint rồi ưu tiên đường găng. Không tự ý đổi model hoặc mua quota. Mỗi lần mở lại chỉ dùng [tiến độ](PROGRESS.md), thẻ, quyết định liên quan và diff từ SHA đã ghi.
- Quota Claude, chi phí API voice/vision và giờ GPU là ba ngân sách khác nhau. Khi chưa có hạn mức API, dùng mock thay cho phép đo có phí và gắn nhãn rõ.
