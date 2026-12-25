# Vận hành OpenAI + ElevenLabs trên Unitree R1

## 1. Luồng âm thanh

Runtime `HB` chạy headless, không cần mở Chromium:

```text
Giữ Select
  -> mic ngoài cắm vào PC2, đọc qua ALSA
  -> OpenAI Realtime chép lời
  -> KB002 (trên robot) trả lời, hoặc chuyển câu đó cho OpenAI Realtime trả lời và gọi công cụ
  -> ElevenLabs biến văn bản thành giọng clone
  -> UnitreeSpeakerBridge
  -> loa robot
```

Khi `giong_doc = happybaby` (`voice/config/giong_noi.conf`), OpenAI chỉ tạo giọng nếu ElevenLabs hỏng (xem mục "Giọng dự phòng"). Vì vậy giọng miền
Nam, âm sắc và độ ổn định phụ thuộc chủ yếu vào mẫu clone, `voice_id` và các
cài đặt `happybaby_*`.

### KB002 trả lời, mô hình nằm bên trong

KB002 (`voice/hb_voice/local_talk.py`, lõi ở `voice/hb_voice/kb002/`) chạy khi có assistant và `tro_chuyen` trong
`voice/config/giong_noi.conf` là `kb002`. Realtime chỉ nghe, chép lời và gọi công cụ. KB002 trả lời mọi câu trò
chuyện bằng luật, bằng dữ kiện đã duyệt, rồi mới tới mô hình.

| Ai trả lời | Loại câu |
| --- | --- |
| KB002 | Chào hỏi, phép tính, tên người nói, trẻ lạc, sự kiện, kiến thức chung, kể chuyện, tâm sự |
| Realtime | Tìm, đi tới, chỉ, cử chỉ, nhìn, dừng, có người bị đau, câu đáp ngắn cho câu hỏi của chính Realtime |

Mô hình bên trong KB002 chọn bằng `mo_hinh` trong `giong_noi.conf`:

| `mo_hinh` | Mô hình chính | Dự phòng |
| --- | --- | --- |
| `openai_only` | OpenAI | không có |
| `qwen_only` | Qwen | không có |
| `qwen_fallback` (mặc định) | OpenAI | Qwen |
| `openai_fallback` | Qwen | OpenAI |

- Tên mô hình OpenAI: `ten_mo_hinh` (mặc định `gpt-6-luna`), mức suy nghĩ: `suy_nghi`.
- Với OpenAI, ba câu hỏi được gửi cùng lúc: miền của câu, kiểu trò chuyện và câu trả lời nháp. Câu nháp chỉ được dùng khi
  đúng là trò chuyện và đã qua bước kiểm tra. Qwen chỉ có một chỗ chạy nên vẫn làm lần lượt.
- Lần gọi OpenAI quá 0,9 giây được hỏi lại một lần, câu nào về trước thì dùng. Kết nối được mở sẵn khi khách vừa nói xong.
- Cả lượt có tối đa 6 giây, sau đó KB002 nói một câu soạn sẵn.
- Robot đang làm việc và trong 20 giây sau đó, mọi câu đi thẳng tới Realtime để lệnh dừng không phải chờ.
- Khi người nói yêu cầu quên, KB002 xóa trí nhớ của nó và xóa cả cuộc trò chuyện trên máy chủ.
- KB002 chạy với mọi `giong_doc` trừ `realtime`. Với `realtime`, Realtime tự nói nên KB002 tắt.
- Dữ kiện sự kiện đặt ở `voice/config/events/`, chỉ file `approved` và đang trong thời gian diễn ra được dùng. Khi chưa có
  file nào, KB002 chỉ biết đoạn "Thông tin bối cảnh" trong `voice/config/prompt.txt`.
- Chuyện cười và truyện ngắn nằm trong `voice/config/stories.json`, KB002 kể nguyên văn và không lặp cho tới khi hết. Khách
  xin một chủ đề không có trong kho thì mô hình tự kể.
- Nhận lệnh tìm, đi tới hoặc nhìn thì robot nói ngay một câu nhận lời ngắn, chọn ngẫu nhiên và không nhắc lại yêu cầu. Phải tìm lâu
  thì cứ khoảng 5 giây nói thêm một câu, cả lượt nhiều nhất năm câu. Có người đang nói thì robot im. Xem mục "Câu nói trong lúc làm và lúc nghĩ".
- Khi tác vụ có kết quả, câu đệm đang chờ hoặc đang phát bị cắt ngay để nói kết quả. Log: `the waiting sentence is cut`.
- Lệnh tìm, chỉ hoặc đi rõ ràng thay việc tìm hoặc đi đang chạy: assistant hủy việc cũ, chờ việc cũ kết thúc và tay được thả
  (tối đa 12 giây) rồi mới bắt đầu. Quá hạn thì không bắt đầu và robot nói rõ. Cử chỉ và chụp ảnh vẫn phải chờ nhau như cũ.
- "Thu tay lại", "hạ tay xuống" và câu tương tự gọi thẳng công cụ dừng, không qua mô hình. Log: `The words lower the arm`.
- Robot nói "Thấy rồi" ngay lúc tay bắt đầu đưa lên và giữ tay tới khi nói xong.
- Trong 60 giây sau khi chưa tìm thấy vật, câu chỉ có vị trí như "bên phải bạn đấy" hoặc "ở sau lưng" là lệnh tìm lại vật đó ở
  phía đó. "Bên phải mình" là phía của người nói nên không được dùng làm hướng nhìn.
- Để Realtime trả lời mọi câu như bản cũ: đặt `tro_chuyen = openai` trong `giong_noi.conf`.
- Log mỗi lượt: `KB002 answers after ...ms: <lý do>` hoặc `KB002 hands over after ...ms: <lý do>`.

### Câu nói trong lúc làm và lúc nghĩ

Mọi câu soạn sẵn đi qua một hệ thống duy nhất:

- `voice/hb_voice/sayings.py`: toàn bộ câu, xếp theo tình huống, và một hàm chọn ngẫu nhiên có trí nhớ chung để không lặp. Muốn thêm câu thì
  thêm vào nhóm ở đây, rồi thêm câu tiếng Nghệ tương ứng vào `voice/config/lines/nghe_an.json`.
- `voice/hb_voice/waiting.py`: khi nào nói câu đầu, bao lâu nói thêm, khi nào thôi. `Search` cho lúc tìm, `Thinking` cho lúc nghĩ.
- Nơi khác chỉ báo việc đang diễn ra. Câu chờ chỉ ra loa qua `aside()` trong `turn_wire.py`.

Khi câu hỏi chắc chắn cần mô hình (Qwen, OpenAI hoặc Realtime) và 0,3 giây sau vẫn chưa có câu trả lời, robot nói một câu ngắn. Câu hỏi về toán
và chuyện trò có nhóm câu riêng. Quá 5 giây tính từ lúc hết lượt thì nói thêm một câu, rồi thôi. Câu này không làm chậm yêu cầu gửi tới mô hình. Người nói chen vào thì câu bị cắt.

- Không nói câu này cho phép tính đơn, lời chào, cảm ơn, tạm biệt, lệnh dừng, việc cần làm, cử chỉ và truyện có sẵn.
- Không nói câu này khi `tro_chuyen = openai`, vì khi đó KB002 tắt.
- Tắt bằng `cau_cho_khi_nghi = 0`. Đổi mốc 5 giây bằng `cau_cho_nghi_lau_s`.
- Câu chờ không được nhắc tới mô hình, máy chủ hay việc xử lý. `test/ai_lab/tests/test_thinking.py` kiểm tra điều này cho cả hai bộ câu.
- Mỗi lượt có một dòng log `Turn times, ms after the speech`: lúc nhận được chữ và đã im lặng bao lâu, lúc chốt lượt, từng bước của mô hình
  kèm tên mô hình, lúc có câu chờ, lúc có tiếng và lúc có câu trả lời.

### Robot chờ bao lâu mới coi là nói xong

- 0,85 giây im lặng sau một câu hỏi rõ ràng và đủ ý.
- 1,1 giây sau một phép tính trơn hoặc một lệnh không có từ kết thúc, vì người nói có thể nói tiếp.
- 1,3 giây trong các trường hợp còn lại.

Quy tắc nằm trong `voice/hb_voice/turn_taking.py` và `voice/hb_voice/request_end.py`.

### Robot chỉ nói điều có thật

- `voice/hb_voice/deeds.py` ghi lại công cụ nào thật sự đã chạy. Mô hình nói "mình quay rồi nha" mà không có công cụ nào
  chạy thì câu đó không được phát. Lời người dùng là một lệnh rõ ràng thì robot làm lệnh đó, còn không thì nói một câu thật.
- Khi đang đi, tìm hoặc chỉ, câu "đã tới", "đã thấy", "xong rồi" chỉ đến từ chính tác vụ đó.
- `deeds.ABILITIES` nói cơ thể làm được gì và không làm được gì. Đoạn này được gửi cho Realtime và cho mọi mô hình trong KB002.
- Một lệnh rõ ràng đang chờ người nói im lặng thì không mất vì một tiếng động. Lệnh mới, "dừng" hoặc lời từ chối mới bỏ nó.
- Cử chỉ chạy theo luật (`social_gesture.py`) hoặc theo công cụ, mỗi lượt chỉ một lần. Chữ chỉ cử chỉ nằm trong lệnh đi,
  tìm hoặc quay thì không làm tay robot cử động.

### Đổi bộ câu và các cài đặt giọng nói

Mọi cài đặt về cách nói, nghe và trò chuyện nằm trong một file của dự án: `voice/config/giong_noi.conf`. Mỗi dòng có ghi chú: nhận
giá trị nào, có hiệu lực ngay hay phải khởi động lại, có tốn tiền làm lại tiếng hay không. Sửa file rồi chạy ở thư mục dự án:

```bash
python3 voice/hb_voice/settings.py changed voice/config/giong_noi.conf voice/config/giong_noi.conf   # kiểm file, sai thì ghi rõ dòng nào
./hb_new.sh
```

- File được chép thành `/etc/hb_new/giong_noi.conf`. Dịch vụ giọng nói chỉ khởi động lại khi có cài đặt cần tới.
- Có file thì file quyết định, dòng để trống là giá trị mặc định; các biến `HB_*` cùng nghĩa trong `stack.env` chỉ còn tác dụng khi
  không có file. Giá trị sai được ghi vào log và robot dùng mặc định. File không chứa khóa API và không có giá trị an toàn.
- Tính cách và lời dặn ở `voice/config/prompt.txt`, truyện ở `voice/config/stories.json`, phần kỹ thuật ở `voice/config/tuning.yaml`.

Thử nhanh ngay trên robot, lần chạy `./hb_new.sh` sau sẽ ghi đè:

```bash
python3 ~/HB_new/integration/scripts/giong_noi.py xem
sudo python3 ~/HB_new/integration/scripts/giong_noi.py dat bo_cau nghe_an     # hoặc mac_dinh
```

- `bo_cau` đổi ngay khi robot đang chạy, kể cả khi robot đang đứng và đã arm. Không có dịch vụ nào khởi động lại, micro không tắt.
  Robot đợi tới khi không ai nói và không có việc đi, tìm, chỉ hay cử chỉ nào đang chạy rồi mới đổi.
- Mã nguồn chỉ giữ câu chuẩn. Bộ Nghệ An nằm trong `voice/config/lines/nghe_an.json`, thay từng câu ở chỗ câu đi ra
  (`voice/hb_voice/lines.py`). Thiếu một câu hoặc thiếu tiếng làm sẵn thì robot giữ bộ cũ và ghi rõ lý do, không trộn hai bộ.
- Tiếng làm sẵn của mỗi bộ có thư mục riêng: `own_lines` và `own_lines_nghe_an`. Robot chỉ làm thêm câu cho bộ đang dùng.
- `am_luong` (một mức cho mọi âm thanh: mọi giọng, giọng mẫu, câu của bộ điều khiển, nhạc nhảy), `am_luong_canh_bao` (riêng cảnh báo pin, dừng an toàn, nhả lực và xung đột, thấp nhất 50), `nho_vat_s` và `cau_cho_*` cũng đổi ngay khi robot rảnh. Các cài đặt khác cần khởi động lại `hbnew_voice`. Khởi động lại dịch vụ này không dừng và không khởi động lại bộ điều khiển đang chạy.

### Giọng dự phòng

Mô hình `gpt-realtime-2.1-mini` đọc nguyên văn câu đã có, qua kết nối riêng. Mô hình này không thấy cuộc trò chuyện và
không tự trả lời.

| `giong_doc` | Ai nói | KB002 |
| --- | --- | --- |
| `happybaby` | ElevenLabs. Khi ElevenLabs hỏng thì OpenAI đọc thay | Bật |
| `marin` (mặc định), `cedar`, `sage`... | OpenAI đọc nguyên văn, không cần key ElevenLabs | Bật |
| `realtime` | Realtime tự nói | Tắt |

- Tự đổi khi ElevenLabs từ chối vì chưa trả tiền, hết quota, sai quyền, kết thúc câu mà không có tiếng, hoặc khi không kết nối được sau các lần thử lại.
  Câu đang nói dở được đọc tiếp từ chỗ dừng.
- Đã đổi thì giữ giọng đó tới hết phiên. Khi phiên mở lại, ElevenLabs được thử lại từ đầu.
- Khi có người ngắt lời, câu đang đọc bị hủy và âm thanh tới muộn bị bỏ.
- Giọng nói thay: `giong_du_phong`, đặt `khong` để tắt việc tự đổi. Mô hình đọc: `mo_hinh_doc`. File `assistant/config/tts_voice.json`
  chỉ dùng cho thử nghiệm, khi đặt `HB_TTS_CONFIG`.
- Giọng dự phòng được nối sẵn khi `hb_voice` khởi động, nên lúc đổi giọng không mất thêm khoảng 1,4 giây để kết nối.
- Log khi đổi: `ElevenLabs is out (<lý do>): the OpenAI reader ... speaks for the rest of this session`.
- Log khi mô hình đọc khác câu đã cho: `OpenAI reader said something else`.

### Câu có sẵn của robot

Khoảng 260 câu cố định (xác nhận, câu chờ, câu lúc nghĩ, đã thấy, nhờ tránh đường, dừng) được đọc sẵn một lần rồi giữ trên đĩa, nên phát ra
ngay, không phải chờ giọng đọc 0,8 đến 1,2 giây.

- Chỗ giữ: `/var/lib/hbnew_voice/own_lines` của HB_new. Systemd tạo thư mục này từ `StateDirectory=hbnew_voice`. Bản HB gốc không
  có thư mục này. Gỡ hay quay lại bản cũ cũng không xóa nó, vì âm thanh đã trả tiền.
- Mỗi giọng có một bộ riêng, tên theo giọng, mô hình đọc và `INSTRUCTIONS` trong `voice/hb_voice/openai_reader.py`. Đổi một trong các
  thứ đó thì khoảng 260 câu phải trả tiền làm lại; đổi về giá trị cũ thì dùng lại tiếng cũ. Bộ của ElevenLabs chỉ được làm sau khi ElevenLabs đã nói trong phiên đó.
- Các câu còn thiếu được làm lúc yên tĩnh, từng câu một, sau khi robot đã nói câu đầu tiên. Mỗi phiên tối đa 300 lần gọi, mỗi câu
  tối đa 3 lần gọi tính qua mọi phiên. Khi hết tiền thì dừng sau một lần gọi.
- `chuan_bi_cau = none` tắt việc làm sẵn. Mặc định `auto`: chỉ làm sẵn khi có thư mục cố định.
- Câu trả lời tự do và lời người nói không bao giờ được giữ.

## 2. Yêu cầu trước khi chạy

- Robot có Internet và phân giải được `api.openai.com`,
  `api.elevenlabs.io`.
- Mic ngoài xuất hiện trong `arecord -l` trên PC2.
- Có OpenAI API key còn quota.
- Có ElevenLabs API key được phép dùng Text to Speech và còn quota.
- Có giọng clone hợp lệ, được chủ giọng đồng ý sử dụng.
- Biết `voice_id` của giọng clone. Đây không phải tên hiển thị của voice.

## 3. Cấu hình secret một lần trên robot

Mở file bằng `sudoedit`:

```bash
sudoedit /etc/hb/stack.env
```

Đảm bảo file có các dòng sau:

```env
OPENAI_API_KEY=sk-...
ELEVENLABS_API_KEY=...
ELEVENLABS_VOICE_ID=...
UNITREE_NETWORK_INTERFACE=eth10
ALSA_SAMPLE_RATE=48000
# ALSA_DEVICE chỉ đặt khi có nhiều mic USB cùng lúc; để trống thì runtime tự dò card
```

Không gửi nội dung file này lên Git và không dùng `cat` để chụp/log toàn bộ
secret. Sau khi lưu:

```bash
sudo chmod 600 /etc/hb/stack.env
```

## 4. Chọn giọng ElevenLabs

Trong `voice/config/giong_noi.conf` đặt `giong_doc = happybaby`. Tốc độ, độ ổn định và độ giống mẫu là các dòng `happybaby_*` cùng file.
Đổi các dòng này thì các câu cố định phải trả tiền làm lại, xem ghi chú trong file.

Không ghi `voice_id` vào file cấu hình. Runtime luôn đọc nó từ
`ELEVENLABS_VOICE_ID`.

## 5. Deploy từ laptop

Chạy từ **thư mục gốc repo trên máy trạm** (script tự suy ra đường dẫn; lệnh
đồng bộ sang robot qua SSH):

```bash
cd <thư-mục-repo>
./hb_new.sh --dry-run
./hb_new.sh
```

Địa chỉ robot được giải theo thứ tự: biến `ROBOT` -> file riêng của máy
`~/.config/hb/robot.env` -> tự dò ping. Mỗi máy khai địa chỉ của mình **một lần**:

```bash
mkdir -p ~/.config/hb
cp integration/config/robot.env.example ~/.config/hb/robot.env
# sửa dòng ROBOT trong file cho đúng máy này, ví dụ ROBOT=unitree@10.42.0.33
```

File nằm NGOÀI repo nên copy folder qua lại không đụng tới nó. Muốn ép
nhanh một lần: `ROBOT=unitree@<ip> ./hb ...`.
Deploy tạo môi trường Python và cài dependency ngay trên ARM64; không copy `.venv` từ
laptop.

## 6. Kiểm tra trên robot

```bash
sudo systemctl restart hb_voice.service
sudo systemctl status hb_voice.service --no-pager
cat /run/hb/voice_status.env
sudo journalctl -u hb_voice.service -n 120 --no-pager
```

Kết quả mong đợi:

- Service là `active (running)`.
- Status có `openai_ready=1`, `mic_ready=1` và `mic_source=alsa_usb`.
  `mic_source=r1_multicast` nghĩa là đang chạy mic thân robot — vẫn nói chuyện
  được, nhưng phải đi cắm/sạc lại mic ngoài rồi **nhấn `F2`** để chuyển về; nó
  không tự nhảy về.
- Log có `tts=elevenlabs/eleven_flash_v2_5 clone_configured=1`.
- Log có `OpenAI Realtime session is ready`.
- Không có lỗi thiếu key, quota, DNS hoặc WebSocket.

Theo dõi trực tiếp trong lúc thử:

```bash
sudo journalctl -u hb_voice.service -f
```

Giữ `Select`, nói một câu, rồi nhả nút. Một lượt đúng sẽ có
transcript của user, text assistant, hoạt động ElevenLabs TTS và âm thanh ở
loa robot. Không nhấn nhanh hai lần; đây là push-to-talk kiểu giữ để nói, nhả
để gửi.

## 7. Điều chỉnh giọng và độ trễ

Sửa trong `voice/config/giong_noi.conf` rồi chạy `./hb_new.sh` ở thư mục dự án:

- Giọng thay đổi giữa các câu: tăng `happybaby_on_dinh` từng bước `0.05`.
- Giọng không giống mẫu: tăng nhẹ `happybaby_giong_mau`. Bị noise hoặc rè thì giảm, hoặc làm lại voice từ mẫu thu tốt hơn.
- Nói quá nhanh/chậm: `toc_do`, từ `0.8` đến `1.2`, cho mọi giọng.
- Loa nhỏ: đặt `am_luong = 100` trước, sau đó mới tăng `audio.response_gain` trong `tuning.yaml` (mặc định `2.5`, tối đa `3.0`; trên `1.0` là khuếch đại có nén đỉnh). Rè
  hoặc robot tự trả lời tiếng loa của mình khi rảnh tay thì giảm lại.
- Trễ trước khi nói: dùng `eleven_flash_v2_5` (`tts.model` trong `tuning.yaml`), trả lời ngắn trong
  `voice/config/prompt.txt`, đồng thời kiểm tra độ trễ mạng tới cả OpenAI và ElevenLabs.

## 8. Về giọng OpenAI

Đặt `giong_doc = marin` (OpenAI đọc nguyên văn, KB002 vẫn chạy) hoặc `giong_doc = realtime` (Realtime tự nói bằng `openai.voice`,
`openai.speed` trong `tuning.yaml`, KB002 tắt). `ELEVENLABS_API_KEY` và `ELEVENLABS_VOICE_ID` khi đó không bắt buộc.

## 9. Chẩn đoán nhanh

### Thiếu key hoặc voice ID

Log báo `ELEVENLABS_API_KEY is missing` hoặc
`ELEVENLABS_VOICE_ID is missing`: sửa `/etc/hb/stack.env`, đặt mode `600` rồi
restart service.

### Robot nghe nhưng không nói

```bash
getent hosts api.openai.com
getent hosts api.elevenlabs.io
sudo journalctl -u hb_voice.service -n 150 --no-pager
```

Tìm lỗi quota, HTTP 401/403, voice không thuộc workspace, WebSocket hoặc DNS.

### Không có audio mic

Nếu preflight báo mic không tồn tại, ElevenLabs chưa liên quan. Runtime tự dò
card USB nên đây là chuyện phần cứng: chạy `arecord -l`, nếu không có card USB
nào thì xem `journalctl -k | tail` ngay lúc cắm (không có `new high-speed USB
device` = dây/cổng/dongle chưa lên bus). Có card thì ghi thử bằng tên card đó:

```bash
arecord -D plughw:CARD=BOYALINK,DEV=0 -f S16_LE -r 48000 -c 1 -d 5 /tmp/mic-pc2.wav
```

### Robot vẫn nói được nhưng không trả lời (điếc)

Đọc `mic_source` trong `/run/hb/voice_status.env` trước:

- `mic_source=r1_multicast` → đang chạy mic thân robot. Sạc/cắm lại mic ngoài rồi
  **nhấn `F2` một lần** để chuyển về (nghe nốt cao là đã sang mic ngoài). Mặc định
  `input.mic_switch: manual` nên **service KHÔNG tự nhảy về** — cứ chờ 20 giây như
  hướng dẫn cũ là chờ mãi.
- `mic_source=alsa_usb` mà `mic_ready=0` → mic ngoài còn trên bus nhưng không ra
  tiếng: kiểm tra mức Capture bằng `alsamixer -c Audio`. Cần nói ngay thì nhấn
  `F2` để mượn tạm mic thân robot.
- Log lặp `has been dead silent for ...s ... press F2 to switch to the robot mic`
  → mic ngoài câm hẳn. Đây là trạng thái CỐ Ý: nguồn mic chỉ đổi khi người vận
  hành bấm, vì tự đổi giữa sự kiện gây nhảy qua lại (2026-08-06: 3 lần/3 phút).

Phân biệt hỏng phần cứng với hỏng phần mềm bằng **log kernel**, đây là bằng chứng
dứt điểm — ALSA/arecord chỉ báo hậu quả:

```bash
journalctl -k --since -6h | grep -i 'usb 1-3'
```

`USB disconnect` + `cannot submit urb (err = -19)` = thiết bị rời bus thật (hết
pin, tuột dây, sụt nguồn), không phải lỗi cấu hình.

### Process bridge tự xuất hiện lại

`hb_voice.service` là supervisor. Kill riêng `r1_bridge` sẽ làm nó được tạo
lại. Dừng đúng cách:

```bash
sudo systemctl stop hb_voice.service
pgrep -af 'hb_voice|r1_bridge'
```

### Hai câu trả lời cho một lượt

Chế độ giữ nút dùng `turn_detection=False` và chỉ commit khi nhả Select. Khi
double-click F1 vào chế độ auto, service chuyển sang Semantic VAD và input bridge
không được tự gửi `UserStoppedSpeakingFrame`; chỉ OpenAI chốt lượt. Nếu vẫn có
hai câu trả lời, trước hết double-click F1 để về chế độ giữ nút và xác nhận không
có hai `hb_voice`, `bot.py` hoặc runtime thử nghiệm cùng chạy:

```bash
pgrep -af 'hb_voice|bot.py|r1_bridge'
```

### Robot tự nói một mình, giọng đổi giữa câu

Nghe như robot đổi người nói giữa chừng thì **không phải** đổi voice ID: chỉ có
một giọng được tổng hợp, `openai.voice` chỉ dùng khi `giong_doc = realtime`.
Thật ra là **hai câu trả lời phát chồng lên nhau** — Semantic VAD chốt một lượt
không ai nói, OpenAI đáp lại lượt rỗng bằng câu chào xã giao, mà
`interrupt_response=False` nên lượt cũ không bị hủy.

Xác nhận bằng log — tìm lượt assistant mà **không có** user transcript trước đó:

```bash
journalctl -u hb_voice --since "-30 min" | grep -E "Transcript:|active response in progress|unable to append audio"
```

Thấy `Conversation already has an active response in progress` hoặc
`unable to append audio to context` là đúng bệnh này.

Nguồn kích thường là tiếng servo hoặc đuôi tiếng loa lọt vào mic — hay gặp nhất
khi đang chạy **mic thân robot** (`mic_source=r1_multicast` trong
`/run/hb/voice_status.env`) vì mic đó nằm ngay cạnh loa.

Xử lý theo thứ tự:

1. Sạc/cắm lại mic ngoài — mic thân robot chỉ là lưới cứu, không phải cấu hình chạy.
2. Nâng `audio.echo_tail_s` (`0.6` -> `0.9-1.2`) nếu robot hay nói nối đuôi ngay
   sau khi vừa dứt câu.
3. Nâng `nguong_nghe` trong `giong_noi.conf` nếu nó đáp cả tiếng ồn xung quanh.
4. Giọng lệch giữa các câu (chứ không chồng tiếng) thì nâng `happybaby_on_dinh`.

### Vừa cắm mic ngoài vào thì loạn, một lúc mới ổn

Kiểm bằng:

```bash
journalctl -u hb_voice --since "-15 min" | grep "Microphone source is now"
```

Thấy `alsa_usb` ↔ `r1_multicast` đổi qua lại đều đặn mỗi ~20 giây là **cắm cục thu
rồi nhưng mic đeo chưa bật / chưa bắt sóng**. Card có mặt nên bộ dò hồi phục nhảy
về mic ngoài, nhưng tín hiệu là im lặng số nên bộ dò câm lại tụt xuống.

Từ 2026-08-05 nhịp dò tự giãn (20 → 40 → 80 → 160 → 300 giây) nên nó chỉ giật một
hai lần rồi ngồi yên, và log ghi rõ:

```text
The external mic is on the bus but produced no sound; next recovery check in 40s (was 20s)
```

**Bật mic đeo lên là xong** — có tiếng thật thì nhịp dò về lại 20 giây ngay và
robot tự nhảy về mic ngoài. Muốn nhanh hơn nữa thì `sudo systemctl restart hb_voice`.

Thứ tự cắm đúng: **bật mic đeo trước, rồi mới cắm cục thu vào PC2.**

## 10. Cách code được tổ chức

- `voice/hb_voice/config.py`: đọc provider/model/voice setting và bắt buộc hai biến
  ElevenLabs khi chọn clone.
- `voice/hb_voice/app.py`: đặt OpenAI Realtime ở chế độ output text, chèn
  `ElevenLabsTTSService` trước bridge loa và giữ đường rollback OpenAI.
- `voice/hb_voice/tts.py`: giọng ElevenLabs, nối lại và đổi sang giọng dự phòng.
- `voice/hb_voice/openai_reader.py`: giọng OpenAI đọc nguyên văn.
- `voice/hb_voice/local_talk.py`, `voice/hb_voice/kb002/`: KB002, trả lời hoặc chuyển cho Realtime.
- `voice/hb_voice/talk_models.py`: mô hình bên trong KB002, Qwen hoặc OpenAI.
- `voice/hb_voice/turn_wire.py`: giữ câu hỏi lại cho KB002 rồi đưa câu trả lời của nó vào cùng đường với OpenAI.
- `voice/hb_voice/sayings.py`, `voice/hb_voice/waiting.py`: câu soạn sẵn, cách chọn và nhịp nói trong lúc làm và lúc nghĩ.
- `voice/config/giong_noi.conf`, `voice/hb_voice/settings.py`: giọng, âm lượng, micro, câu chờ, mô hình; không chứa secret.
- `voice/config/tuning.yaml`: phần kỹ thuật, không chứa secret.
- `integration/scripts/preflight.sh`: kiểm tra integration ElevenLabs và
  DNS trước khi chạy.
- `integration/config/stack.env.example`: khai báo tên các secret cần có.

PTT/hands-free, audio gate, quyền ưu tiên high-level, systemd supervisor và
bridge loa Unitree vẫn được giữ nguyên. Mic multicast PC1 chỉ còn là đường
rollback khi đặt `micro = robot`.
