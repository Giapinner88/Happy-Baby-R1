# Chép bản mới lên robot

Chạy từ thư mục dự án trên máy bất kỳ tới được robot (Linux, hoặc Git Bash trên Windows; cần `git`, `ssh`, Python 3.9 trở lên).
Thư mục trên máy là bản đúng, kể cả thay đổi chưa commit. Hai lệnh này chỉ ghi vào bản mới (`/home/unitree/HB_new`, `/etc/hb_new`,
dịch vụ `hbnew_*`), không đụng tới bản gốc ([side-by-side.md](side-by-side.md)).

Bản gốc `/home/unitree/HB` được cài từ nhánh `develop` bằng `./hb deploy` của nhánh đó.

| Đổi gì | Lệnh | Trạng thái robot |
| --- | --- | --- |
| Cài đặt giọng nói, hội thoại, tìm vật, nhìn, chỉ, tính đường đi, giọng mẫu, integration | `./hb_new.sh` | đang đứng không người đỡ cũng được, miễn không có việc đang chạy |
| Bộ điều khiển, policy, động tác, bài nhảy, Quest, dịch vụ systemd | `./hb_new_full.sh` | DISARMED và đang được treo hoặc đỡ |
| Chỉ xem sẽ đổi gì | thêm `--dry-run` | bất kỳ |

`./hb_new.sh` không tắt, bật hay khởi động lại bộ điều khiển (`hbnew_high_level`). Nếu phần của bộ điều khiển cũng khác, lệnh để
nguyên phần đó và nói ra. Nếu mã mới không qua kiểm tra với bộ điều khiển cũ, lệnh trả lại bản trước.

## Lệnh làm gì

1. So nội dung từng tệp với robot, chỉ gửi tệp khác. In thay đổi, dịch vụ sẽ khởi động lại và giới hạn đi nếu nó đổi.
2. Dừng lại, chưa đổi gì, nếu robot đang làm một việc hoặc (với `./hb_new_full.sh`) chưa DISARMED.
3. Hỏi mật khẩu sudo ở màn hình, rồi mới ghi. Mật khẩu đi qua kết nối ssh, không được lưu.
4. Lưu bản cũ, ghi tệp, build phần C++ đã đổi, kiểm tra, khởi động lại đúng dịch vụ có đổi, rồi xem chúng có chạy ổn không.
5. Có lỗi ở bước 4 thì tự trả lại bản trước.

Chỉ đổi `voice/config/giong_noi.conf` thì không build, không kiểm tra lại từ đầu. Có mục robot tự đọc lại, có mục cần khởi động lại
`hbnew_voice`; lệnh tự biết. Đổi sang giọng OpenAI hoặc ElevenLabs, hay đổi mô hình đọc của chúng, thì câu cố định phải làm lại tiếng và tốn tiền: lệnh báo trước khi gửi.

`giong_noi.conf` được ưu tiên hơn các dòng `HB_...` cùng loại trong `/etc/hb_new/stack.env`. Lệnh in ra những dòng không còn tác dụng, và hỏi
một lần cho mỗi giá trị như vậy. Khóa API vẫn chỉ nằm trong `stack.env` và không bao giờ được in.

Bản mới đang tắt thì lệnh chỉ chép và build, không khởi động gì. Bật bằng `~/HB_new/hb_new_start` trên robot.

## Khi lệnh hỏi lại

| Câu hỏi | Nghĩa | Khi chạy không có người |
| --- | --- | --- |
| Lần đầu | robot chưa có bản ghi phiên bản của lệnh này | `--old-ok` |
| Máy này đang ở bản CŨ hơn robot, hoặc robot có commit lạ | có thể ghi đè việc mới hơn. Nên `git fetch` và gộp trước | `--old-ok` |
| Dùng các giá trị trong giong_noi.conf? | có giá trị khác trong `stack.env` sẽ mất tác dụng | `--settings-ok` |
| Robot đang được đỡ? | chỉ ở `./hb_new_full.sh` | `--operator-ready` |

Không có người trả lời và không có cờ thì lệnh dừng.

## Tệp nào đi, tệp nào ở lại

- Chỉ có trên robot thì được giữ: `build/`, `.venv/`, mô hình, nhật ký, khóa trong `/etc/hb_new/stack.env`, âm thanh trong `/var/lib`.
- Mô hình của giọng nói (`voice/models/`) không nằm trong git. Lệnh gửi tệp nào đúng mã trong `voice/config/models.sha256` và in ra ở `--dry-run`.
  Máy không có mô hình thì lệnh báo và giữ nguyên mô hình đang có trên robot.
- Tệp bị xóa khỏi thư mục dự án chỉ bị xóa trên robot nếu một lần cài trước đã chép nó lên. Tệp bị ẩn bởi sparse checkout không tính là xóa.
- Không gửi: `.git`, test, khóa, tệp lạ. Tệp mã mới chưa vào git vẫn được gửi. Lệnh in cả hai loại.
- `/etc/hb_new/assistant/approach.json` và `robot.json` được viết lại từ `assistant/config/`, nên sửa giới hạn đi ở đó.
- Đổi policy đi bộ thì dùng `./hb policy use <tên>` trước, để `integration/config/model_manifest.conf` đi cùng.

Bản lưu nằm ở `~/HB_new_backups/hbdeploy_<ngày giờ>` trên robot, giữ 5 bản gần nhất, có nhật ký trong `nhat-ky.txt`. Quay lại bản cũ:
checkout commit cũ rồi chạy lại lệnh. Bỏ hẳn bản mới: `~/HB_new/hb_new_stop`.

## Xem và điều khiển dịch vụ

| Việc | Lệnh |
| --- | --- |
| Bản nào đang chạy | `./hb ssh hb-switch status` |
| Nhật ký của bản mới | `./hb ssh journalctl -f -u hbnew_voice` |
| Bật bản mới / về bản gốc | `~/HB_new/hb_new_start` / `~/HB_new/hb_new_stop` trên robot |
| Bản gốc: trạng thái / nhật ký | `./hb status` · `./hb logs [all\|high\|voice\|teleop\|…]` |
| Bản gốc: bật, tắt, khởi động lại | `./hb start\|stop\|restart <all\|high\|integration\|voice\|presets\|teleop>` (high và all cần DISARMED) |
| Shell trên robot | `./hb ssh [lệnh]` |
| Build / test trên máy | `./hb build` · `./hb test` · `./hb preflight` |

## Kết nối

Địa chỉ robot: `ROBOT=unitree@<ip>`, rồi `~/.config/hb/robot.env`, rồi dò trong mạng, rồi Tailscale `100.82.165.36`
(`HB_ROBOT_TAILSCALE`). Dò trong mạng chỉ dùng khóa ssh. Nếu robot hỏi mật khẩu ssh thì ghi rõ `ROBOT=`. `SSH_OPTS` thêm tùy chọn cho ssh.
Tailscale SSH có thể in một đường dẫn `login.tailscale.com`: mở ra, xác nhận, lệnh tự chạy tiếp.
