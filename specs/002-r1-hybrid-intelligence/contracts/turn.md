# Hợp đồng lượt, tuyến và tiếng nói

## Biên vào và ra

Nhận sự kiện mic, PTT, VAD, transcript, phản hồi model, kết quả tool và tín hiệu ngắt. Mỗi callback phải truy ra thế hệ phiên, lượt và revision theo [mô hình](../data-model.md). Đầu ra riêng gồm quyết định có lý do, yêu cầu kỹ năng đã kiểm, đoạn phát đúng giọng và số đo. Không nối trực tiếp callback model với loa hoặc kỹ năng.

- PTT giữ hàng rào xả audio ở input.py trước UserStoppedSpeakingFrame. Quá 3 giây thì hủy phiên theo cơ chế hiện có. Loại lượt quá ngắn, âm yếu và mất mic giữa lúc giữ. Đếm riêng lượt bị loại.
- Rảnh tay đo VAD theo độ dài quãng nghỉ, tiếng vọng và sửa ý. Chỉ xử lý ngắt khi có tín hiệu hợp lệ, kiểm double-tap Select và trường hợp người khác nói chen. Câu mơ hồ không tự cấp quyền.
- Ngắt làm mất hiệu lực lượt trước mọi thao tác mạng. Chặn cả TTSStartedFrame muộn, xả loa, hủy lời đệm, local và TTS, thu hồi ảnh, gửi clear/cancel/interrupt phù hợp. Thử lỗi riêng từng thao tác. Khi quyền loa được trả, chỉ phát tiếp nếu lượt còn hiệu lực. Hủy lời nói và hủy chuyển động là hai sự kiện độc lập.

## Dữ kiện trước lời chính

Áp dụng [hợp đồng dữ kiện](evidence.md) ngay sau chốt lượt và trước khi tạo phản hồi chủ động. A giữ đối chứng trực tiếp. B chỉ đo ngầm trên dữ liệu được phép, không tạo thêm lượt chụp. C chọn nguồn thông tin rồi chọn chủ lời đáp. Không dùng tên ca thử để chọn nguồn. Mỗi phiên phải xác minh đường tạo phản hồi tự động đã được kiểm soát trước khi mở C. Kết quả đến sau lúc nói không được ghi đè lời đã phát.

## Ba chế độ thử

| Chế độ | Quyền đáp | Điều phải chứng minh |
|---|---|---|
| A | Giữ Realtime hiện tại trên đúng mốc | Đếm response.create cả từ SDK và server, đo thứ tự transcript và tool |
| B | A có Qwen chạy ngầm | Kết quả ngầm không ghi lịch sử, không gọi tool, phát lời hoặc dùng ảnh ngoài quyền. Đo tải thêm |
| C | Tắt tự tạo phản hồi trước lượt, xác nhận cấu hình và kiểm đường PTT | Chỉ một chủ lời chính. Phản hồi sau tool thuộc cùng chủ. Không kích hoạt C nếu không xác minh được quyền tạo phản hồi |

C phải đo thời gian chờ transcript cuối. Nếu quá hạn khi chưa đủ thông tin, cho OpenAI xử lý âm thanh đã commit nếu được phép, khóa tuyến local đến muộn. Nếu chưa có đầu vào hợp lệ thì hỏi lại. Với tác vụ đơn giản thử ngân sách local 100, 200, 350 ms trên tập phát triển, tính cả chờ hàng đợi. Khóa ngân sách trước tập kín. Chuyển tối đa một lần khi chưa phát lời chính và chưa nhận việc. Khi mất mạng sau nhận việc, truy vấn trạng thái trước, không tạo lại. Chọn local trong phiên đang stream lên cloud không tạo chế độ riêng tư ngoại tuyến.

## Tuyến dự kiến cho C

| Ý định | Xử lý ban đầu | Khi thiếu dữ liệu hoặc có xung đột |
|---|---|---|
| Chào, cảm ơn, tạm biệt | Quy tắc hoặc Qwen văn bản nếu qua kiểm | Tên chưa chắc thì bỏ tên. Không phát cử chỉ |
| Giới hạn, trạng thái, dừng | Tra danh sách kỹ năng và trạng thái đang chạy. Kiểm phủ định, câu hỏi và sửa ý | Hỏi đúng việc còn thiếu. Không khẳng định đã dừng khi chỉ mới gửi yêu cầu |
| Tính toán, giờ, nhiều bước | Biểu thức rõ dùng bộ tính trước, đề văn cần model diễn giải rồi xác minh đơn vị và đáp số | Thiếu mốc thì hỏi. Cấm chạy mã do model viết |
| Tâm sự, giải thích, theo ngữ cảnh dài | OpenAI dùng ngữ cảnh tối thiểu được phép | Phản hồi ngắn, không suy diễn cảm xúc và không tạo hành động |
| Đếm người hoặc ngón | Lấy dữ kiện qua worker có quyền, so Qwen và OpenAI trên cùng giá trị | Phân biệt 0 và chưa rõ. Không dùng số đếm để tự gọi kỹ năng |
| Ảnh đơn giản | So Qwen và cloud trên cùng ảnh hợp lệ trong lab | Sai quyền thì dừng. Mơ hồ thì hỏi. Không tự gửi ảnh sang đích khác |
| Tìm, chỉ, đi | Phân tích yêu cầu rồi qua [hợp đồng kỹ năng](skills.md) | Hỏi lại nếu có hai vật hoặc nhiều ý xung đột. Lời đề nghị chưa phải lệnh |

## Cách nói và nhớ

Dùng bạn–mình. Ví dụ “Mình nghe đây. Bạn muốn kể thêm cho mình nghe không?” hoặc “Bạn muốn mình tìm cái cốc nào nhỉ?”. Thử im lặng, đệm sau 1,2 giây và đệm thích ứng theo thời gian còn lại dự kiến. Ước lượng theo nhóm từ tập phát triển, chỉ phát nếu đủ thời gian nói trọn câu. “Để mình tính lại cho chắc nhé.” phù hợp phép tính nhiều bước. Không đệm với dừng, phủ định, câu ngắn, trạng thái lỗi hoặc yêu cầu quyền. Không mô tả thao tác máy móc. Nếu đáp án đến giữa câu đệm thì nối ngay sau câu, đo độ trễ tăng thêm. Nếu người dùng ngắt thì dừng ngay.

Lịch sử chỉ ghi phần đã phát và kết quả đã xác nhận. Khi sửa hoặc quên, bỏ bản nháp, tóm tắt, cache và thông tin chờ đưa vào lượt sau. Nếu dịch vụ phiên cũ không thể loại ngữ cảnh, lập phiên sạch và chỉ đưa lại dữ liệu còn quyền. Không hứa xóa dữ liệu ngoài phạm vi hệ thống quản lý.
