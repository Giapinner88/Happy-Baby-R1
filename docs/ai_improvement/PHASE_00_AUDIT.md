# P0 • Lấy mốc đối chứng và dựng đường chạy độc lập

**Đầu vào** là clone trên train. Chưa cần robot, GPU, model hay key. Mục đích là có cách phát lại một lỗi trong một lệnh và biết phạm vi kết luận.

| ID | Chờ | Agent | Việc làm | Đầu ra và cách nghiệm thu |
|---|---|---|---|---|
| A01 | - | hb-audit | Đọc [bản đồ nguồn](00_CURRENT_ARCHITECTURE.md), AGENTS, hb, deploy_stack và entry point voice. Lần ngược launch → config → tool → guard → TTS cho cả hai mode assistant. | Bảng file:symbol, default và override, test nào cover, file sinh, khoảng trống. Không suy cấu hình chạy từ YAML. |
| A02 | - | hb-audit | Theo [train setup](TRAIN_SERVER_SETUP.md) kiểm tra host, quyền, toolchain, GPU, disk, môi trường, giấy phép và phạm vi mạng. Chỉ đọc. | Bảng available/missing/unknown, không cần truy cập robot hoặc đăng ký dịch vụ. Thiếu CUDA vẫn cho phép lane CPU. |
| A03 | A01 A02 | hb-architecture | Đối chiếu [adapter](05_HARDWARE_ABSTRACTION.md) và [schema](INTERFACES.md) với code. Chốt ID phiên, generation, deadline, nguồn quyền, nơi hủy và terminal. | Coordinator ghi version và mapping. Có trace bình thường, late PCM, tool trước transcript, busy và hủy ACK trễ. Mỗi tài nguyên có một owner. |
| A04 | A03 | hb-benchmark | Dựng replay tối thiểu theo [standalone](04_PC_STANDALONE.md). Bắt đầu CHAT01, thêm clock, sink, transport cấm mạng rồi bổ sung 11 ca còn lại. | Chạy lặp seed cho cùng thứ tự event logic. Ca rỗng, sai schema và gọi mạng phải fail. Đường test stub tách biệt test qua code nguồn thật. |
| A05 | A04 | hb-validation | Kiểm tra unit test gốc, chạy replay qua phần code thật có thể import, lập baseline theo [giao thức](03_BENCHMARK_PROTOCOL.md). Ghi riêng test lịch sử và KNOWN_GAP. | Biên bản test chạy được, lỗi có trước, dependency thiếu, case hash và timeline. Qua khi có ít nhất một lượt qua logic thật, một negative control và số liệu fixture tái hiện được. |

## Hướng dẫn triển khai thẻ

- A01 có thể dùng các lệnh tìm kiếm sau tại gốc. Nếu rg không có, dùng git grep. Không đọc file env chứa khóa.
```bash
git grep -nE 'HB_TTS_STRICT|turn_stopped|first_audio|_create_external_tts' -- voice assistant/runtime
git grep -nE 'assistant_enabled|overlay|voice_presets' -- integration/scripts
git ls-files '*/AGENTS.md' '*/CLAUDE.md' 'voice/tests/*' 'integration/tests/*'
```
- A03 chốt format fixture với [ví dụ](FIXTURE_COOKBOOK.md). A04 chưa được viết lại pipeline thật để chỉ test bản clone logic của chính mình. Gắn spy vào hàm hiện tại. Dùng hai loại proof khác tên suite, một loại kiểm tra harness, một loại kiểm tra sản phẩm.
- A05 kiểm tra script test trước khi chạy. `./hb test py` ở mốc gốc có teleop, voice_presets và voice/tests cùng integration/tests qua uv. Không tự bao gồm lab mới hoặc toàn bộ assistant. Ghi exit code mỗi suite, dependency và số collected. Nếu uv cần mạng khi chưa được phép, dùng env đã có hoặc ghi BLOCKED riêng. `./hb test cpp` cần toolchain/build phù hợp, kiểm tra lỗi cũ t1_policy_period_test trong assistant/VALIDATION.md trước khi kết luận.
- Chưa có cảm biến thì mốc acoustic và robot để null. Không khóa các thẻ offline vì chưa benchmark API thật. Nếu không hook được bất kỳ logic thật nào, ưu tiên trích một seam nhỏ có test trước, chưa tối ưu.
- Quay lui bằng cách bỏ runner lab khỏi lệnh gọi. Không thay entry point production, profile hoặc dịch vụ để đạt P0.
