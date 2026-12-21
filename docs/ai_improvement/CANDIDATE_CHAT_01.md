# Bản ứng viên hội thoại, đợt 1

Phạm vi: tài liệu, bộ kiểm thử lab và mã `voice/`, `assistant/` trên nhánh cá nhân. **Chưa deploy, chưa chạy trên robot.** So với develop `b1780e5`. Mã runtime chốt ở `bf01990`.

## Có gì trong bản này

| Phần | Trạng thái | Bằng chứng | Tắt hoặc quay lui |
|---|---|---|---|
| Không tự đổi giọng khi thiếu khóa ElevenLabs (V02) | Bật | Test, `candidate.py check` | Đặt `tts.provider: openai` nếu muốn giọng OpenAI |
| Ghi mốc thời gian từng lượt (V01) | Bật | Test | Quay về develop |
| Lượt đầu chỉ gửi một yêu cầu trả lời (D15) | Bật | Chạy thật với OpenAI | Quay về develop |
| Camera chỉ mở khi có lời yêu cầu (I01, I02, D25) | Bật | Test, replay, rà soát C04 | Quay về develop |
| Đọc từ vế đầu, `tts.first_chunk: clause` (V04) | **Tắt** | Không mất chữ trên 240 câu trả lời thật, chưa nghe thử (D14) | Giữ `sentence` |
| Khoảng cách giả định 1,5 m, giới hạn góc đầu (D19, D20) | Bật trong `assistant/` | Test, cảnh giả P02 | Quay về develop |
| Hỏi lại khi nhãn trái yêu cầu, từ chối khi chưa armed (D22) | Bật trong `assistant/` | Test, S04 | Quay về develop |
| Cache câu nói (V05) | Không có, đã DROP | Cùng câu đọc hai lần thì gửi TTS hai lần | — |
| Model local, hybrid (L05, L06) | Không ghép (D23) | MODEL_BENCHMARKS | — |
| VLA, học chỉ tay (P02, P03) | Không ghép (D24) | `test/ai_lab/vla/P03_DECISION.md` | — |

`assistant/` là mã sinh ra từ nguồn VLA. Không xuất lại từ đó khi chưa đưa các sửa đổi D19, D20, D22 về nguồn (D21).

## Kiểm so với develop

`test/ai_lab/candidate.py` tự kiểm các mục này:

- 17 file runtime đổi. Không file runtime nào dùng mã lab. Không thêm model, ảnh, âm thanh hay file khóa.
- Dependency của `voice/` không đổi.
- Cấu hình chỉ thêm một khóa, `first_chunk`, mặc định bằng hành vi cũ.
- Thiếu khóa giọng: develop tự đổi sang giọng OpenAI, bản này báo lỗi và không nói. **Trước khi deploy phải có `ELEVENLABS_API_KEY` và `ELEVENLABS_VOICE_ID` trong `/etc/hb/stack.env`, nếu không robot sẽ im lặng.**
- Quay lui: mã cũ đọc được cấu hình mới và ngược lại. Test `voice/` của develop đạt trên cùng môi trường.
- 100 lượt với server giả: đúng cả 100, socket đóng hết, bộ nhớ, file và tác vụ không tăng.
- Chạy thật qua OpenAI, tiếng nói thay bằng im lặng: PTT và hands-free mỗi loại 3 lượt, đạt cả 6.

Bốn test integration vẫn lỗi như trên develop, cùng assertion. Develop có thêm hai lỗi nữa mà bản này đã sửa.

## Ảnh hưởng khi deploy

`voice/` đổi nên `hb_voice` phải khởi động lại. `assistant/` đổi nên phải cài lại qua `install_assistant.sh`. Bộ điều khiển cấp cao và policy không đổi. `assistant/` nay ghim cùng policy với bộ điều khiển, `flat_plus_gait_0917_armfree` (D26). Đi tới vật dừng ở khoảng 1 m thay cho 0,55 m (D04).

## Chưa kiểm

- Âm thanh ElevenLabs, nghe giọng, mic, loa, vọng.
- Camera, depth và bộ điều khiển thật. RAM và tốc độ trên Jetson.
- S04-G1: việc đi tới vật được nhận trước khi biết có depth hay không. Di chuyển vẫn bị chặn sau đó.
- Khoảng dừng 1 m (D04) mới thử trong MuJoCo, chưa đo trên robot. Xem [TEST_RESULTS](TEST_RESULTS.md).

## Rà soát C04

Astra 6.3 rà soát độc lập nhiều vòng. Các lỗi tìm thấy đều nằm trong phần camera của `voice/` và đã sửa: chụp khi bị từ chối, chụp hoặc gửi ảnh sau khi đã dừng, chụp trước khi model gọi tool.

Kết luận: coordinator đóng C04 ở phạm vi lab. Vòng cuối của Astra còn chặn một điểm, là lệnh dừng có thể chờ lâu nếu hệ điều hành kẹt khi mở camera. Điểm đó sửa ở `bf01990`, có test, nhưng Astra chưa xem lại bản sửa này. Lần chạy thật qua OpenAI là ở `88cd842`, ngay trước đó.

Đo trên 120 câu lạ do Astra viết mà không xem mã, với model cloud thật, ở `68a0e35`:

| Nhóm, mỗi nhóm 40 câu | Model gọi camera | Riêng luật chữ cho phép | Camera thực sự mở |
|---|---|---|---|
| Nhờ nhìn | 40 | 29 | 29 |
| Từ chối | 0 | 2 | 0 |
| Không liên quan | 0 | 8 | 0 |

Sau khi đo mới thêm từ "coi", "dòm", "ngó" và sửa câu có đuôi "nào không?". Riêng luật chữ nay cho phép 34/40 yêu cầu nhìn, nhưng số này không còn khách quan vì đã xem bộ câu.

Giới hạn đã biết:

- Khoảng 15 đến 27% yêu cầu nhìn hợp lệ bị hỏi lại "Bạn muốn mình nhìn thử không?", hay gặp ở tiếng địa phương.
- Luật chữ còn cho lọt một số câu. Nếu model cũng gọi nhầm tool ở đúng câu đó thì camera sẽ mở. 0/40 chưa loại trừ được tỷ lệ tới khoảng 9%.
- Bấm dừng khi camera đã bắt đầu mở thì ảnh có thể được chụp nhưng không được gửi. Ảnh đã gửi thì không thu hồi được.
- Câu hỏi nhìn chờ thêm thời gian chụp, vì không còn chụp đón trước.

## Chạy lại

```bash
git worktree add --detach ../base b1780e5
PY=$HOME/workspace/hb-assets/environments/voice/bin/python
$PY test/ai_lab/candidate.py check ../base
$PY test/ai_lab/candidate.py soak
```
