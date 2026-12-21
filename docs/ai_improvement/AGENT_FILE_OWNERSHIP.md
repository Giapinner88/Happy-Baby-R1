# Phân quyền theo file

Phạm vi dưới là trần mặc định. Mỗi thẻ thu hẹp đến file hoặc thư mục con. Tất cả đường dẫn mới là gợi ý cần đối chiếu với cây nguồn. Không tự tạo package ở root. Tách test theo tên, không để hai người thêm vào cùng conftest.

| Agent | Effort | Phạm vi tối đa |
|---|---|---|
| [hb-audit](../../.claude/agents/hb-audit.md) | sonnet high | Không ghi repo. Đọc hb, cấu hình hoặc host theo thẻ |
| [hb-architecture](../../.claude/agents/hb-architecture.md) | opus high | Chỉ đề xuất hợp đồng cho coordinator |
| [hb-benchmark](../../.claude/agents/hb-benchmark.md) | sonnet high | test/ai_lab/replay*, fixtures, metrics, config offline và test tương ứng |
| [hb-voice](../../.claude/agents/hb-voice.md) | sonnet high | voice/hb_voice/{tts,gesture_response,latency,input,gate,output}.py và voice/tests/test_hb_voice_* theo thẻ |
| [hb-vision](../../.claude/agents/hb-vision.md) | sonnet high | voice/hb_voice/vision_tools.py, voice/tests/test_hb_vision_*, test/ai_lab/vision/ |
| [hb-local-ai](../../.claude/agents/hb-local-ai.md) | opus medium | test/ai_lab/local/ cho adapter thử. Model và env ngoài repo |
| [hb-quantization](../../.claude/agents/hb-quantization.md) | opus medium | test/ai_lab/quant/ cho runner đánh giá. Chuyển model ngoài repo |
| [hb-edge](../../.claude/agents/hb-edge.md) | opus medium | test/ai_lab/resources/ và artifact của job |
| [hb-skills](../../.claude/agents/hb-skills.md) | opus medium | test/ai_lab/skills/ và test hợp đồng mock |
| [hb-vla](../../.claude/agents/hb-vla.md) | opus high | Workspace nghiên cứu riêng trên train. Chỉ giao manifest đã lọc |
| [hb-integration](../../.claude/agents/hb-integration.md) | opus medium | Chỉ file chung coordinator giao độc quyền như voice/hb_voice/app.py hoặc config.py |
| [hb-validation](../../.claude/agents/hb-validation.md) | sonnet high | Chỉ đọc repo, báo cáo ngoài repo ở run dir |
| [hb-review](../../.claude/agents/hb-review.md) | opus low | Chỉ đọc diff và bằng chứng |
| [hb-debug](../../.claude/agents/hb-debug.md) | opus high | Chỉ đọc reproduction đã rút gọn và nguồn liên quan |

## Quy tắc khóa

- Coordinator sở hữu CLAUDE.md, PLAN.md, docs/ai_improvement, .claude/agents, contract, manifest chung, dependency lock, cấu hình, app.py và integration. Chỉ giao một phần cụ thể qua thẻ độc quyền. Worker không tự thay đổi owner.
- Ví dụ voice cần móc tại app.py thì gửi tên hàm, input, output, test dự kiến. Coordinator giao một lần cho integration ở base ổn định. Khi còn mâu thuẫn contract, dùng adapter giả trong test.
- Không agent nào sửa tay assistant/, controller/, policy, firmware, SDK, calibration, CI hay thêm daemon. Nếu cần nguồn sinh, ghi revision, đường dẫn exporter và test chờ xác nhận.
- Ghi lease cục bộ theo session, task, base, worktree, exact paths, GPU, start UTC, deadline, owner, trạng thái. Kiểm tra tiến trình trước khi thu hồi lease hết hạn. Trả lease khi đã lưu output và xác minh tiến trình kết thúc.
- Khi phát hiện sửa ngoài phạm vi, dừng ghi, báo diff, giữ nguyên thay đổi để chủ xem xét. Không reset file của người khác. Không coi frontmatter tools là sandbox file.
