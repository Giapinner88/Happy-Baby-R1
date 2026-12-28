# Vận hành giọng nói trên Unitree R1

## 1. Luồng âm thanh

Runtime `HB` chạy headless, không cần mở Chromium:

```text
Giữ Select
  -> mic ngoài cắm vào PC2, đọc qua ALSA
  -> OpenAI Realtime chép lời
  -> KB002 (trên robot) trả lời, hoặc chuyển câu đó cho OpenAI Realtime trả lời và gọi công cụ
  -> mô hình Nano trên robot đọc câu trả lời (giong_doc = truc_ly, mặc định), không cần mạng
  -> UnitreeSpeakerBridge
  -> loa robot
```

Dòng `giong_doc` trong `voice/config/giong_noi.conf` chọn ai đọc: Nano trên robot, OpenAI, hoặc ElevenLabs với giọng clone.
Khi `giong_doc = happybaby`, ElevenLabs đọc và OpenAI chỉ tạo giọng nếu ElevenLabs hỏng (xem mục "Giọng dự phòng"). Vì vậy giọng miền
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
- "Thu tay lại", "hạ tay xuống" và mọi lệnh dừng khi robot đang làm việc gọi thẳng công cụ dừng, không qua mô hình. Luật nằm ở
  `movement.stops`. Log: `The words lower the arm` hoặc `The words stop the movement`.
- Robot nói "Thấy rồi" ngay lúc tay bắt đầu đưa lên và giữ tay tới khi nói xong.
- Trong 60 giây sau khi chưa tìm thấy vật, câu chỉ có vị trí như "bên phải bạn đấy" hoặc "ở sau lưng" là lệnh tìm lại vật đó ở
  phía đó. "Bên phải mình" là phía của người nói nên không được dùng làm hướng nhìn.
- Để Realtime trả lời mọi câu như bản cũ: đặt `tro_chuyen = openai` trong `giong_noi.conf`.
- Log mỗi lượt: `KB002 answers after ...ms: <lý do>` hoặc `KB002 hands over after ...ms: <lý do>`.

### Câu nói trong lúc làm và lúc nghĩ

Câu nhận lời, câu chờ và câu báo kết quả đi qua một hệ thống duy nhất:

- `voice/hb_voice/sayings.py`: các câu robot tự nói khi làm việc, xếp theo tình huống, và một hàm chọn ngẫu nhiên có trí nhớ chung để không
  lặp. Muốn thêm câu thì thêm vào nhóm ở đây, rồi thêm câu tiếng Nghệ tương ứng vào `voice/config/lines/nghe_an.json`.
- Câu hỏi robot là ai, tên gì, của ai, làm được gì, "giới thiệu về bản thân đi", lời chào, "alo" và tạm biệt được trả lời ngay bằng câu có sẵn trong
  `INTRO`, `GREETING`, `CHECK_IN`, `GOODBYE` của file này, không hỏi mô hình. Mỗi câu một ý vì tiếng được giữ theo từng câu. Không đưa thông tin sự kiện vào đây.
- Câu ở nơi khác: câu trả lời của KB002 trong `voice/hb_voice/kb002/`, câu hỏi trước khi đi hoặc quay vòng trong `voice/hb_voice/movement.py`.
  Các câu này cũng cần câu tiếng Nghệ trong cùng file đó.
- `voice/hb_voice/waiting.py`: khi nào nói câu đầu, bao lâu nói thêm, khi nào thôi. `Search` cho lúc tìm, `Thinking` cho lúc nghĩ.
- Nơi khác chỉ báo việc đang diễn ra. Câu chờ chỉ ra loa qua `aside()` trong `turn_wire.py`.

Khi câu hỏi chắc chắn cần mô hình (Qwen, OpenAI hoặc Realtime) và 0,3 giây sau vẫn chưa có câu trả lời, robot nói một câu ngắn. Câu hỏi về toán
và chuyện trò có nhóm câu riêng. Quá 5 giây tính từ lúc hết lượt thì nói thêm một câu, rồi thôi. Câu này không làm chậm yêu cầu gửi tới mô hình. Người nói chen vào thì câu bị cắt.

- Không nói câu này cho phép tính đơn, lời chào, cảm ơn, tạm biệt, lệnh dừng, việc cần làm, cử chỉ và truyện có sẵn.
- Không nói câu này khi `tro_chuyen = openai`, vì khi đó KB002 tắt.
- Tắt bằng `cau_cho_khi_nghi = 0`. Đổi mốc 5 giây bằng `cau_cho_nghi_lau_s`.
- Khi chữ OpenAI về muộn, câu lúc nghĩ dựa trên chữ robot tự nghe.
- Câu chờ không được nhắc tới mô hình, máy chủ hay việc xử lý. `test/ai_lab/tests/test_thinking.py` kiểm tra điều này cho cả hai bộ câu.
- Mỗi lượt có một dòng log `Turn times, ms after the speech`: lúc nhận được chữ và đã im lặng bao lâu, lúc chốt lượt, từng bước của mô hình
  kèm tên mô hình, lúc có câu chờ, lúc có tiếng và lúc có câu trả lời.

### Robot chờ bao lâu mới coi là nói xong

Mô hình âm thanh DuplexTurn nghe đoạn vừa nói sau 0,5 giây im lặng và cho điểm từ 0 đến 1, ngưỡng nói xong là 0,52. Mốc nào tới trước thì dùng:

- 0,6 giây im lặng khi mô hình âm thanh chắc chắn người nói đã xong (từ 0,72 điểm).
- 0,85 giây sau một câu hỏi rõ ràng và đủ ý, hoặc khi chưa có điểm của mô hình âm thanh.
- 1,1 giây sau một phép tính trơn hoặc một lệnh không có từ kết thúc, vì người nói có thể nói tiếp.
- 1,3 giây trong các trường hợp còn lại.

Khi trong cùng một lượt robot đã soạn câu trả lời từ ba lần trở lên vì người nói cứ dừng rồi nói tiếp, chữ không còn rút ngắn thời gian chờ:
1,65 giây khi điểm từ 0,42 tới dưới 0,72, và 2,4 giây khi điểm dưới 0,42. Từ 0,72 điểm vẫn là 0,6 giây.

Quy tắc nằm trong `voice/hb_voice/turn_taking.py` và `voice/hb_voice/request_end.py`.

### Chữ robot tự nghe (Zipformer)

Sau 0,2 giây im lặng, `voice/hb_voice/local_words.py` đọc âm thanh của lượt nói ngay trên robot, trong một tiến trình riêng, 2 luồng CPU, ưu
tiên thấp. Khi có OpenAI, chữ của OpenAI là chữ chính cho KB002, công cụ và mọi mệnh lệnh. Khi không có, chữ này thay vào đúng chỗ đó (mục
"Khi không tới được OpenAI"). Lúc đọc, robot nghiêng nhẹ về các từ trong lệnh (`EXPECTED` trong `local_words.py`: dừng, đi tới, tên đồ vật).

- Chữ tự nghe chỉ giúp biết câu đã đủ ý chưa, với đúng các mốc chờ ở trên. Khi chữ của OpenAI về và cho thấy câu còn có thể nói tiếp thì
  robot chờ tiếp, miễn là chưa nói gì.
- Quá 2 giây mà OpenAI chưa trả chữ: KB002 trả lời câu trò chuyện bằng chữ tự nghe. Câu một từ, câu có số, lệnh và câu đáp cho câu hỏi của
  robot thì không dùng chữ này, mà chuyển cho Realtime như trước. Khi robot đang làm việc, lệnh dừng và "hạ tay
  xuống" đọc được trên robot có tác dụng ngay, không chờ 2 giây. Khi OpenAI vẫn còn đó mà chỉ chậm, chữ tự nghe không làm robot đi, chỉ hay cử động tay, và không được tính là lời đồng ý. Chữ của OpenAI về sau đó không tạo thêm câu trả lời hay lệnh thứ hai.
- Tiếng rất nhỏ ngay sau một lệnh cử động hoặc trong lúc cử động chỉ được xem có phải lời dừng hay rút lệnh không, mọi lời khác bị bỏ.
  Log: `A faint sound is a stop` hoặc `A faint sound counts for nothing`.
- Bấm nút để nói thì không dùng chữ tự nghe.
- Dòng `Turn times` có thêm `local` (lúc có chữ tự nghe) và số lần hai bên cùng ý (`local text agrees, 12 of 14`), không ghi thêm lời nói nào.
- Thiếu mô hình, sai mã SHA-256 hoặc tiến trình hỏng: log `No local words` hoặc `Local words ... not used any more`, robot chạy như trước.

### Khi không tới được OpenAI

Mất mạng không làm robot dừng việc. Phiên giọng nói, việc đang làm và micro vẫn như cũ, không có gì khởi động lại. Robot cũng khởi động và nghe
được khi chưa có mạng (chờ OpenAI tối đa 3 giây).

- `voice/hb_voice/link.py` là nơi duy nhất biết OpenAI còn đó hay không. Phần còn lại của giọng nói luôn thấy cùng một loại tin.
- Trong lúc không có OpenAI: Zipformer chép lời, luật trong code quyết định lệnh, KB002 với Qwen trên robot trả lời câu trò chuyện, Qwen xem hình
  khi khách hỏi robot thấy gì (`voice/hb_voice/offline.py`).
- Lệnh đi, tìm, chỉ, quay và cử chỉ vẫn chạy, qua cùng bước xin phép như khi có mạng. Tên đồ vật lạ thì robot hỏi lại, và một tiếng "ừ" là bắt đầu.
- Câu đang dở lúc mất kết nối được làm nốt trên robot. Câu trả lời đã nói quá 25 chữ thì dừng ở đó.
- Robot tự nối lại ở phía sau (0,5 giây, chậm dần tới 10 giây). Nối được thì 12 câu gần nhất và phần âm thanh chưa gửi đi theo sang phiên mới.
- Robot không nói câu nào về mạng.
- Log: `The connection to OpenAI is lost`, `OpenAI cannot be reached`, `The robot decides by itself`, `OpenAI is there`.
- Chế độ để server tự ngắt lượt (không dùng `turn_taking`) thì không có phần này.

Mô hình là `zzasdf/viet_iter3_pseudo_label` trên Hugging Face, bản `e827965a37aab92a4455566fac49c0e80a23afef`, giấy phép Apache-2.0. Chỉ cần
`onnxruntime` và `numpy` đã có sẵn. Đặt bốn tệp ghi trong `voice/config/models.sha256` vào `voice/models/zipformer-vi/` của thư mục dự án
(khoảng 77 MB, git bỏ qua) rồi chạy `./hb_new.sh`. Robot không cần internet.

### Robot chỉ nói điều có thật

- `voice/hb_voice/deeds.py` ghi lại công cụ nào thật sự đã chạy. Mô hình nói "mình quay rồi nha" mà không có công cụ nào
  chạy thì câu đó không được phát. Lời người dùng là một lệnh rõ ràng thì robot làm lệnh đó, còn không thì nói một câu thật.
- Khi đang đi, tìm hoặc chỉ, câu "đã tới", "đã thấy", "xong rồi" chỉ đến từ chính tác vụ đó.
- `deeds.ABILITIES` nói cơ thể làm được gì và không làm được gì. Đoạn này được gửi cho Realtime và cho mọi mô hình trong KB002.
- Một lệnh rõ ràng đang chờ người nói im lặng thì không mất vì một tiếng động. Lệnh mới, "dừng" hoặc lời từ chối mới bỏ nó.
- Cử chỉ chạy theo luật (`social_gesture.py`) hoặc theo công cụ, mỗi lượt chỉ một lần. Chữ chỉ cử chỉ nằm trong lệnh đi,
  tìm hoặc quay thì không làm tay robot cử động.

### Robot tự đếm ngón tay và đọc số

"Đây là mấy ngón tay?", "đây là số mấy?", "còn bây giờ?" được trả lời ngay trên robot. Ảnh không gửi đi đâu. Đường đi của một câu hỏi:

1. KB002 đọc nghĩa câu hỏi (`voice/hb_voice/kb002/looking.py`). "Một bàn tay có mấy ngón?" là câu trò chuyện, không mở camera.
2. Khi lượt nói đã chốt, robot chụp một ảnh mới (`voice/hb_voice/local_look.py`). Quy tắc đồng ý và khóa camera vẫn như cũ. Robot không tự đếm
   khi đang có tác vụ hoặc trong 10 giây sau một động tác, vì tay của nó có thể nằm trong ảnh.
3. Một tiến trình riêng (`voice/hb_voice/kb002/counting.py`) đọc ảnh:
   - Mô hình bàn tay của MediaPipe tìm trong cả ảnh và trong từng ô ảnh. Kết quả rõ thì trả lời ngay, không hỏi YOLOE.
   - Chỉ khi không thấy tay, tay quá nhỏ, hoặc chưa rõ tay của ai, `people.py` mới hỏi YOLOE đang chạy sẵn trên GPU xem người và tờ giấy ở
     đâu, rồi MediaPipe nhìn gần vào từng người.
   - Mỗi bàn tay được đếm hai lần, trong ảnh và trong ảnh lật gương. Hai lần khác nhau thì không có số.
   - Hai tay của người đứng trước được cộng lại. Tay nhỏ hơn hẳn là của người phía sau và không được tính.
   - Ngón cái nằm dọc theo nắm tay, hoặc chạm ngón trỏ thành vòng tròn, không phải ngón đang giơ.
   - Chỉ thấy một bàn tay thì câu trả lời nói rõ "một bàn tay", vì bàn tay thứ hai có thể đã bị bỏ sót.
   - `digits.py` đọc số có 1 đến 4 chữ số trên giấy, thẻ hoặc màn hình, chỉ khi số nằm trên tờ giấy hoặc cạnh bàn tay.
4. Nhìn chưa rõ ngón tay: chụp lại một lần, vẫn chưa rõ thì mời người nói xòe tay ra. Không thấy tay, tay đang cầm vật, không chắc về số, camera
   hoặc mô hình hỏng: chuyển cho Realtime với `inspect_camera` như trước, dùng luôn ảnh vừa chụp. Lý do chỉ nằm trong log, dòng `The robot looked itself for`.

Tiến trình này chạy suốt thời gian dịch vụ giọng nói chạy, kể cả khi kết nối lại. YOLOE cũng luôn chạy sẵn. Vì vậy câu hỏi đầu tiên không phải
chờ nạp mô hình. Trong vài giây đầu sau khi khởi động dịch vụ, câu hỏi được chuyển cho Realtime. RAM khoảng 260 MB, lúc nạp tới 390 MB.

Quá 1,8 giây chưa đọc xong một ảnh thì câu hỏi được chuyển cho Realtime. Tiến trình vẫn chạy và giữ mô hình, kết quả tới muộn bị bỏ. Câu hỏi đến
khi nó còn bận với ảnh cũ cũng được chuyển ngay, không phải chờ. Tiến trình chỉ được khởi động lại khi đã chết, hoặc khi còn việc mà im lặng quá
15 giây (`HUNG_S`); việc này được kiểm tra ở câu hỏi về ngón tay hoặc số tiếp theo.

Mô hình đặt trong `voice/models/` (khoảng 47 MB, git bỏ qua, mã SHA-256 trong `voice/config/models.sha256`). Không cần thêm gói Python.
Thiếu mô hình hoặc sai mã SHA-256 thì robot làm như trước. Mã được kiểm mỗi khi tiến trình nạp mô hình.

| Tệp | Nguồn | Giấy phép |
|---|---|---|
| `hands/palm_detection_full.onnx`, `hands/hand_landmark_full.onnx` | MediaPipe 0.10.18, đổi bằng `python -m tf2onnx.convert --tflite X.tflite --opset 13` | Apache-2.0 |
| `digits/PP-OCRv6_det_small.onnx`, `digits/PP-OCRv6_rec_small.onnx` | PaddleOCR, bản ONNX của RapidOCR 3.10.0 | Apache-2.0 |

YOLOE không đọc được chữ số: với các từ "digit 0" đến "digit 9" nó đúng 4 trên 36 ảnh có một chữ số. Vì vậy nó chỉ tìm người và tờ giấy.

Riêng câu hỏi về số, khi MediaPipe chỉ thấy ngón tay thì YOLOE vẫn được hỏi thêm, vì bàn tay có thể đang cầm một tờ giấy.

Kết quả ngày 2026-12-25 (đúng / sai / không trả lời):

| Bộ ảnh | Kết quả |
|---|---|
| Video thật, một người ngồi trước, ba người phía sau, 116 khung có tay | 108 / 0 / 8, thu nhỏ 0,6 lần 108 / 1 / 7, 0,4 lần 92 / 1 / 23 |
| Ảnh ghép không dùng để chỉnh, một bàn tay từ 0,7 đến 2 m | 144 / 8 / 40 |
| Cùng bộ đó, 3 m | 16 / 2 / 30 |

Quy tắc về ngón cái và người phía sau được viết sau khi xem video này, nên con số của video không phải là phép thử độc lập. Còn sai khi hai bàn tay
bắt chéo ở xa. "Mấy ngón tay?" khi tay đang cầm tờ giấy có thể nhận một số sai (9 trên 156 ảnh ghép). Chưa đo trên camera của robot.
Đo lại: `python -m hybrid.hand_bench` trong `test/ai_lab`.

### Đổi bộ câu và các cài đặt giọng nói

Mọi cài đặt về cách nói, nghe và trò chuyện nằm trong một file của dự án: `voice/config/giong_noi.conf`. Mỗi dòng có ghi chú: nhận
giá trị nào, có hiệu lực ngay hay phải khởi động lại, có tốn tiền làm lại tiếng hay không. Sửa file rồi chạy ở thư mục dự án:

```bash
python3 voice/hb_voice/settings.py changed voice/config/giong_noi.conf voice/config/giong_noi.conf   # kiểm file, sai thì ghi rõ dòng nào
./hb_new.sh
```

- File được chép thành `/etc/hb_new/giong_noi.conf`. Dịch vụ giọng nói chỉ khởi động lại khi có cài đặt cần tới.
- Có file thì file quyết định, dòng để trống là giá trị mặc định trong mã, có thể khác số đang ghi trong file; các biến `HB_*` cùng nghĩa trong `stack.env` chỉ còn tác dụng khi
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
  Với `truc_ly`, `be_trai` thì thiếu tiếng không phải là lý do: câu nào chưa có tiếng thì Nano đọc ngay lúc nói, không tốn tiền.
- Tiếng làm sẵn của mỗi bộ có thư mục riêng: `own_lines` và `own_lines_nghe_an`. Robot chỉ làm thêm câu cho bộ đang dùng.
- `am_luong` (một mức cho mọi âm thanh: mọi giọng, giọng mẫu, câu của bộ điều khiển, nhạc nhảy), `am_luong_canh_bao` (riêng cảnh báo pin, dừng an toàn, nhả lực và xung đột, thấp nhất 50), `nho_vat_s` và `cau_cho_*` cũng đổi ngay khi robot rảnh. Các cài đặt khác cần khởi động lại `hbnew_voice`. Khởi động lại dịch vụ này không dừng và không khởi động lại bộ điều khiển đang chạy.

### Giọng đọc ngay trên robot (truc_ly, be_trai)

Đổi giọng: sửa một từ ở dòng `giong_doc` đầu file `voice/config/giong_noi.conf` rồi chạy `./hb_new.sh`. Phần giọng nói khởi động lại, khoảng
20 giây. Bộ câu, chỗ giữ tiếng làm sẵn và cách đọc tự theo giọng đó.

- `truc_ly` (mặc định) là giọng nữ có sẵn của VieNeu-TTS v3 Nano. `be_trai` là giọng bé trai do VoxCPM2 tạo từ lời mô tả, không lấy từ em bé nào
  có thật. Robot chỉ có số liệu của hai giọng, không có phần dùng để bắt chước giọng khác.
- Câu cố định và câu trả lời tự do đều do một giọng đọc, cho cả hai bộ câu. Không tốn tiền và không cần mạng để đọc.
- `voice/hb_voice/nano_voice.py` chạy mô hình trong tiến trình riêng, 4 luồng CPU, 8 bước. Nếu `onnxruntime` trên robot có GPU thì tự dùng GPU.
  `voice/hb_voice/nano_reader.py` cắt câu dài ở chỗ ngắt hơi theo tốc độ máy đo được, để có tiếng sớm và không hở giữa chừng.
- Câu cố định còn thiếu tiếng được làm dần khi robot rảnh và không có việc nào đang chạy.
- Từ nào đọc sai thì thêm cách đọc vào mục `doc` của `voice/config/doc_nano.json`. Câu hiển thị và câu robot nhớ không đổi. Mục `lan` ghi lần đọc
  rõ nhất của từng câu cố định, chọn bằng hai mô hình nhận dạng. Sửa file này thì robot làm lại tiếng các câu cố định, không tốn tiền.
- Hỏng thì đổi sang `giong_du_phong` (OpenAI, tốn phí) tới hết phiên: không nạp được, một đoạn quá 8 giây chưa xong, hoặc ba đoạn liền chậm
  hơn 3 giây và chậm hơn chính tiếng của nó. Phần câu chưa đọc được đọc tiếp, không lặp lại từ đã nói. Khi đó bộ câu giữ nguyên và robot không
  tự trả tiền làm sẵn câu nào. Câu cố định chưa có tiếng của giọng dự phòng chỉ được đọc, và trả tiền, khi robot nói câu đó. Sau khi đã sang
  giọng dự phòng, đổi sang bộ còn thiếu tiếng của giọng này thì bị từ chối.
- `giong_du_phong = khong`: chậm thì Nano vẫn đọc tiếp và chỉ ghi log. Hỏng thật thì phần còn lại của câu đó mất tiếng, câu
  sau nạp lại mô hình. Nạp ba lần liền mà chưa đọc được đoạn nào thì mỗi phút chỉ thử một lần.
- Xem giọng nào đang nói: tìm `GIỌNG ĐANG DÙNG` trong log của `hbnew_voice`.

Mô hình là `pnnbao-ump/VieNeu-TTS-v3-Nano` bản `58743fbdfbc6675cfdbe7b6f6d75489660cb16d9`, phần đổi chữ sang âm là `sea-g2p` 0.13.0, đều theo
giấy phép Apache-2.0. Không cần cài thêm gói Python. Đặt các tệp `nano-vi/` ghi trong `voice/config/models.sha256` vào `voice/models/nano-vi/` của
thư mục dự án (khoảng 352 MB, git bỏ qua) rồi chạy `./hb_new.sh`.

### Giọng dự phòng

Mô hình `gpt-realtime-2.1-mini` đọc nguyên văn câu đã có, qua kết nối riêng. Mô hình này không thấy cuộc trò chuyện và
không tự trả lời.

| `giong_doc` | Ai nói | KB002 |
| --- | --- | --- |
| `truc_ly` (mặc định), `be_trai` | Mô hình Nano trên robot. Khi hỏng thì OpenAI đọc thay | Bật |
| `happybaby` | ElevenLabs. Khi ElevenLabs hỏng thì OpenAI đọc thay | Bật |
| `marin`, `cedar`, `sage`... | OpenAI đọc nguyên văn, không cần key ElevenLabs | Bật |
| `realtime` | Realtime tự nói | Tắt |

- Tự đổi khi ElevenLabs từ chối vì chưa trả tiền, hết quota, sai quyền, kết thúc câu mà không có tiếng, hoặc khi không kết nối được sau các lần thử lại.
  Câu đang nói dở được đọc tiếp từ chỗ dừng.
- Đã đổi thì giữ giọng đó tới hết phiên. Khi phiên mở lại, ElevenLabs được thử lại từ đầu.
- Khi có người ngắt lời, câu đang đọc bị hủy và âm thanh tới muộn bị bỏ.
- Giọng nói thay: `giong_du_phong`, đặt `khong` để tắt việc tự đổi. Mô hình đọc: `mo_hinh_doc`. File `assistant/config/tts_voice.json`
  chỉ dùng cho thử nghiệm, khi đặt `HB_TTS_CONFIG`.
- Với `happybaby`, giọng dự phòng được nối sẵn khi `hb_voice` khởi động, nên lúc đổi giọng không mất thêm khoảng 1,4 giây để kết nối.
- Log khi đổi: `ElevenLabs is out (<lý do>): the OpenAI reader ... speaks for the rest of this session`.
- Log khi mô hình đọc khác câu đã cho: `OpenAI reader said something else`.

### Câu có sẵn của robot

Khoảng 300 câu cố định (giới thiệu, chào, xác nhận, câu chờ, câu lúc nghĩ, đã thấy, nhờ tránh đường, dừng) được đọc sẵn một lần rồi giữ trên đĩa, nên phát ra
ngay, không phải chờ giọng đọc 0,8 đến 1,2 giây.

- Chỗ giữ: `/var/lib/hbnew_voice/own_lines` của HB_new. Systemd tạo thư mục này từ `StateDirectory=hbnew_voice`. Bản HB gốc không
  có thư mục này. Gỡ hay quay lại bản cũ cũng không xóa nó, vì âm thanh đã trả tiền.
- Mỗi giọng có một bộ riêng, tên theo giọng, mô hình đọc và `INSTRUCTIONS` trong `voice/hb_voice/openai_reader.py`. Với giọng tốn phí, đổi một trong các
  thứ đó thì khoảng 300 câu phải trả tiền làm lại; đổi về giá trị cũ thì dùng lại tiếng cũ. Bộ của ElevenLabs chỉ được làm sau khi ElevenLabs đã nói trong phiên đó.
- Với giọng tốn phí, các câu còn thiếu được làm lúc yên tĩnh, từng câu một, sau khi robot đã nói câu đầu tiên. Mỗi phiên tối đa 300 lần gọi, mỗi câu
  tối đa 3 lần gọi tính qua mọi phiên. Khi hết tiền thì dừng sau một lần gọi.
- `chuan_bi_cau = none` tắt việc làm sẵn. Mặc định `auto`: chỉ làm sẵn khi có thư mục cố định.
- Câu trả lời tự do và lời người nói không bao giờ được giữ.

### Nhớ mặt người quen

Robot gọi tên người đã đăng ký khi người đó chào. Ảnh chỉ được xem trên robot, không gửi đi đâu và không được lưu. Robot chỉ giữ tên,
đặc trưng khuôn mặt (512 số) và thời điểm gặp gần nhất trong `/var/lib/hbnew_voice/people.json`, quyền 0600. Tên thì nằm trong câu robot nói, nên giọng đọc và mô hình
trò chuyện trên mạng có thể nhận được tên.

- **Tự đăng ký:** đứng một mình trước robot và giới thiệu "Mình là Nam". Robot hỏi lại tên và xin nhìn mặt để lần sau nhận ra, mỗi tên một lần
  trong cuộc trò chuyện. Đồng ý bằng lời nào cũng được ("ừ", "đúng rồi, mình là Nam", "Nam đây") trong 30 giây thì robot mới chụp. Từ chối hoặc
  nói sang chuyện khác thì không chụp và không lưu. Trẻ em phải do người lớn đăng ký bằng ảnh.
- **Cách chào:** tên gọi có "anh", "chị" thì robot chào "Em chào anh Khánh ạ!", có "cô", "chú", "bác", "ông", "bà" thì xưng "cháu". Chỉ câu chào đổi,
  các câu sau vẫn "mình" và "bạn". Câu nói nằm ở mục `KNOWN` và `FACE_...` trong `voice/hb_voice/sayings.py`.
- **"Bạn có nhận ra ai không?":** robot đáp như người quen ("Ui giời, anh Khánh chứ ai!"), lấy từ mục `YES_KNOWN`, không nhờ mô hình viết.
- **Chỉ mới biết tên:** người vừa nói tên trong cuộc trò chuyện mà robot chưa có mặt ai trong danh sách thì được chào bằng tên (mục `NAMED`).
  Im lặng từ 90 giây thì robot thôi dùng tên đó, vì có thể đã là người khác.
- **Lâu ngày mới gặp:** robot nhớ lần gần nhất nhận ra mỗi người, không giữ lịch sử các lần trước. Từ 12 giờ đến 1 ngày thì chào "hôm nay lại gặp
  anh", từ 1 ngày trở đi thì "lâu ngày quá". Đổi mốc ở `TODAY_S`, `LONG_S` trong `sayings.py`. Đồng hồ robot chưa đúng giờ thì robot chào như thường.
- **Tắt máy không mất:** danh sách nằm trên ổ đĩa, còn nguyên khi khởi động lại robot, dịch vụ hoặc cài bản mới.
- **Đăng ký bằng ảnh**, chạy trên robot bằng người dùng `unitree`:

```bash
cd /home/unitree/HB_new/voice
.venv/bin/python tools/nguoi_quen.py them --ma khanh --ten "Khánh" --goi "anh Khánh" anh1.jpg anh2.jpg
.venv/bin/python tools/nguoi_quen.py xem
.venv/bin/python tools/nguoi_quen.py thu anh3.jpg
.venv/bin/python tools/nguoi_quen.py xoa --ma khanh
```

- Nên dùng 3 đến 5 ảnh nhìn thẳng, khác ánh sáng. Voice đang chạy tự đọc lại danh sách, không cần khởi động lại.
- Robot chỉ chụp khi có người chào, hỏi "bạn có nhận ra mình không" hoặc đồng ý đăng ký. Danh sách trống thì lời chào không chụp gì.
- Khi nhận ra, mặt quay nghiêng vừa phải vẫn được. Khi khách tự đăng ký thì phải nhìn thẳng.
- Không chắc thì robot chào chung: mặt quay đi quá nhiều, ảnh mờ, mặt nhỏ hơn 24 pixel, có hai người đứng ngang nhau, hoặc quá 0,9 giây.
- Ngưỡng giống nhau là 0,45 (`MATCH` trong `voice/hb_voice/faces.py`). Đo trên 1.000 cặp ảnh LFW: người khác nhau cao nhất 0,265, cùng một
  người đạt ngưỡng 91 đến 93 %. LFW có ít người Việt và trẻ em, nên cần đo lại bằng người thật trước robot.
- Đây không phải khóa bảo mật: ảnh in của một người cũng có thể được nhận là người đó.

Mô hình là `buffalo_sc` của InsightFace (SCRFD-500M và MobileFaceNet), **chỉ được dùng phi thương mại**. Đặt hai tệp `faces/` ghi trong
`voice/config/models.sha256` vào `voice/models/faces/` rồi chạy `./hb_new.sh`. Thiếu tệp thì robot không nhận mặt, mọi thứ khác vẫn như cũ.

## 2. Yêu cầu trước khi chạy

- Robot có Internet và phân giải được `api.openai.com`.
- Mic ngoài xuất hiện trong `arecord -l` trên PC2.
- Có OpenAI API key còn quota.
- Với giọng mặc định `truc_ly` hoặc `be_trai`: có các tệp mô hình trong `voice/models/nano-vi/`.

Chỉ khi `giong_doc = happybaby`:

- Phân giải được `api.elevenlabs.io`.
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
# Chỉ cần khi giong_doc = happybaby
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
- Status có `openai_ready=1`, `mic_ready=1` và `mic_source=alsa_usb`. Không có mạng thì là `state=ready_offline`, `openai_ready=0`: robot
  vẫn nghe và làm việc.
  `mic_source=r1_multicast` nghĩa là đang chạy mic thân robot — vẫn nói chuyện
  được, nhưng phải đi cắm/sạc lại mic ngoài rồi **nhấn `F2`** để chuyển về; nó
  không tự nhảy về.
- Log có `tts=nano/truc_ly` với giọng mặc định, hoặc `tts=elevenlabs/eleven_flash_v2_5 clone_configured=1` với `happybaby`.
- Log có `OpenAI Realtime session is ready`, hoặc `The voice is ready without OpenAI` khi chưa có mạng.
- Không có lỗi thiếu key, quota, DNS hoặc WebSocket.

Theo dõi trực tiếp trong lúc thử:

```bash
sudo journalctl -u hb_voice.service -f
```

Giữ `Select`, nói một câu, rồi nhả nút. Một lượt đúng sẽ có
transcript của user, text assistant và âm thanh ở
loa robot. Không nhấn nhanh hai lần; đây là push-to-talk kiểu giữ để nói, nhả
để gửi.

## 7. Điều chỉnh giọng và độ trễ

Sửa trong `voice/config/giong_noi.conf` rồi chạy `./hb_new.sh` ở thư mục dự án:

- Giọng thay đổi giữa các câu: tăng `happybaby_on_dinh` từng bước `0.05`.
- Giọng không giống mẫu: tăng nhẹ `happybaby_giong_mau`. Bị noise hoặc rè thì giảm, hoặc làm lại voice từ mẫu thu tốt hơn.
- Nói quá nhanh/chậm: `toc_do`, từ `0.8` đến `1.2`, cho mọi giọng.
- Loa nhỏ: đặt `am_luong = 100` trước, sau đó mới tăng `audio.response_gain` trong `tuning.yaml` (mặc định `2.5`, tối đa `3.0`; trên `1.0` là khuếch đại có nén đỉnh). Rè
  hoặc robot tự trả lời tiếng loa của mình khi rảnh tay thì giảm lại.
- Trễ trước khi nói với `happybaby`: dùng `eleven_flash_v2_5` (`tts.model` trong `tuning.yaml`), trả lời ngắn trong
  `voice/config/prompt.txt`, đồng thời kiểm tra độ trễ mạng tới cả OpenAI và ElevenLabs.

## 8. Về giọng OpenAI

Đặt `giong_doc = marin` (OpenAI đọc nguyên văn, KB002 vẫn chạy) hoặc `giong_doc = realtime` (Realtime tự nói bằng `openai.voice`,
`openai.speed` trong `tuning.yaml`, KB002 tắt). `ELEVENLABS_API_KEY` và `ELEVENLABS_VOICE_ID` khi đó không bắt buộc.

## 9. Chẩn đoán nhanh

### Thiếu key hoặc voice ID

Chỉ gặp khi `giong_doc = happybaby`. Log báo `ELEVENLABS_API_KEY` hoặc
`ELEVENLABS_VOICE_ID` kèm `missing/placeholder`: sửa `/etc/hb/stack.env`, đặt mode `600` rồi
restart service.

### Robot nghe nhưng không nói

```bash
getent hosts api.openai.com
getent hosts api.elevenlabs.io    # chỉ khi giong_doc = happybaby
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
  giọng đã chọn (Nano, OpenAI hoặc ElevenLabs) trước bridge loa.
- `voice/hb_voice/tts.py`: giọng ElevenLabs, nối lại và đổi sang giọng dự phòng.
- `voice/hb_voice/nano_reader.py`, `voice/hb_voice/nano_voice.py`: giọng đọc ngay trên robot, mặc định.
- `voice/hb_voice/openai_reader.py`: giọng OpenAI đọc nguyên văn.
- `voice/hb_voice/local_talk.py`, `voice/hb_voice/kb002/`: KB002, trả lời hoặc chuyển cho Realtime.
- `voice/hb_voice/local_look.py`, `voice/hb_voice/kb002/counting.py`: robot tự đếm ngón tay và đọc số.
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
