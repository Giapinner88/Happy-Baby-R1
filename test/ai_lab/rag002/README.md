# RAG002 · Kiến thức theo lượt và system prompt cho R1

Bản thử độc lập trên train, nhánh local/hb-RAG002 từ 043427a. Đây là mã lab cho Spec Kit 002, chưa đưa vào robot. [Số đo và giới hạn](report.md) · [Prompt lõi](system.txt) · [Kho dữ kiện](facts.json)

## Cách sử dụng

Từ gốc worktree trên train, chạy thử với câu sự kiện, câu nối và câu thiếu thông tin.

~~~bash
cd ~/workspace/hb-worktrees/RAG002
l=test/ai_lab/rag002
py="$HOME/workspace/hb-assets/environments/sense002/bin/python"
"$py" "$l/demo.py" --demo-event 'Sự kiện này tên gì?' 'Ai tổ chức?' 'Giá vé sự kiện này bao nhiêu?'
"$py" "$l/demo.py" 'Sự kiện này tên gì?' 'Có mấy người?'
"$py" -m pytest -q -p no:cacheprovider "$l"
~~~

Không có model thì demo chỉ trả lời FAQ, hiển thị dữ kiện phù hợp hoặc thông báo chuyển luồng. Thêm --model để thử sinh câu trên llama-server có sẵn của chính phiên lab ở 127.0.0.1:19873. Không mở cổng public. Chế độ demo không có quyền chụp hoặc thực hiện lệnh. Các câu hỏi truyền dưới dạng tham số chỉ nên dùng dữ liệu mẫu công khai.

## Thiết kế

1. Nạp Library một lần khi khởi tạo dịch vụ. Chỉ mục BM25 trong RAM dùng chữ thường, chuẩn hóa tiếng Việt có dấu và không dấu. Cụm từ và nhóm ý định lọc ứng viên trước khi xếp hạng, tối đa một mẩu mỗi lượt. Bốn mẩu hiện có lấy từ bản mã đã chốt. Không cần embedding, tiến trình vector hay thêm model. Kho rất nhỏ nên nhiều lượt chỉ có một ứng viên.
2. Tạo Session riêng cho mỗi phiên. Dùng configure khi thay quyền công cụ hoặc bật hồ sơ sự kiện đã được xác nhận. Cấu hình mặc định không bật sự kiện. Demo 60 giây chỉ dùng để kiểm hết hạn. Không coi sự kiện trong prompt cũ là lịch đang diễn ra. Tên R1, cách xưng hô, giới hạn, quyền camera và quy tắc điều khiển nằm ngoài kho tra cứu.
3. Gọi begin sau khi có ý cuối. Chủ lượt có thể dùng local_faq cho câu khớp chính xác và lời từ chối khi thiếu dữ kiện. Nếu trả None, dùng prepare cho model giữ lượt. Tách dữ kiện khỏi system, giữ prefix ổn định. Khi prepare trả danh sách rỗng, gọi finish với chuỗi rỗng để lấy câu chưa đủ căn cứ. Không chuyển dữ kiện được lấy sang lịch sử lâu dài.
4. Gọi finish trước khi phát lời. Với dữ liệu đã khóa trong kho FAQ, dùng câu chuẩn nếu model thêm chi tiết. Câu tự do không được cơ chế này kiểm chứng. cancel vô hiệu hóa yêu cầu cũ, trả muộn hoặc trả lặp bị từ chối. Luồng thật phải chặn cả khi gửi, khi đang stream và tại loa. Session là adapter đồng bộ, chưa phải cơ chế đồng bộ hóa nhiều thread.
5. Chỉ dùng chat cho đường không thể gọi công cụ. Trên nhánh rag, giữ phần camera và tác vụ cố định. Nhánh gesture thêm quy tắc khi được cấp khả năng cử chỉ. Không cho model tự chọn quyền. Profile trong prompts.py đọc hằng chuỗi từ mã dự án bằng AST phục vụ so sánh offline, không import các dịch vụ robot. Khi tích hợp phải dùng cấu hình công cụ thực tế gồm mọi phần bổ sung theo mode.

## Cập nhật thông tin

Sửa nội dung đã duyệt, nguồn và cụm từ ở facts.json. Bản này giới hạn bốn khóa event, organizers, gestures và search được liệt kê trong rag.py. Khi thêm chủ đề, cần đăng ký khóa, phạm vi, kiểm ý định, câu từ chối và ca kiểm độc lập. Không tự quét log người dùng, trang web hoặc tài liệu chưa duyệt. Nạp lại Library, tạo phiên sạch sau cập nhật. Không cache cả câu trả lời giữa các người dùng. Không đưa trạng thái đang chạy, số người, ảnh, phép tính hoặc bộ nhớ cá nhân vào kho này.

## Điểm nối với Spec Kit 002 V2

| Mốc | Việc cần xác minh trước khi tích hợp |
|---|---|
| T011–T013 | Ghi nguồn, phiên bản và hạn dữ kiện theo Evidence. Phân tách chờ transcript, tra cứu, thời gian model, TTS và loa |
| T014–T022 | Khi ngắt, đổi mic, đổi mode hoặc nối lại, hủy yêu cầu và loại câu cũ. Cấm tác vụ FAQ làm chậm hủy |
| T044–T049 | Chỉ hỏi kho tri thức cho câu đủ điều kiện. Chuyển toán, quan sát, trạng thái và hành động sang đúng nguồn. Kiểm ý định trước, không tra RAG trên đường dừng |
| T050–T054 | Thử ngầm rồi so OpenAI trực tiếp, prompt gọn không RAG, prompt gọn có RAG và FAQ có kiểm soát. Chỉ đưa dữ kiện vào lượt trước khi model bắt đầu sinh câu. Không thay system hay gửi lại session.update cho từng câu |
| T055–T063 | Xóa chủ đề khi đổi người hoặc quên. Kiểm câu nối, câu nhiều ý, cách nói tự nhiên và câu đệm |
| T075–T085 | Kiểm tải đồng thời, thời gian tới âm hữu ích, mất mạng, khôi phục và quay lui theo quyền thiết bị |

Ở 043427a, app.py nạp prompt khi dựng phiên, ghép quy tắc camera và thay hướng dẫn theo công cụ cử chỉ. Realtime auto có thể tạo phản hồi trước transcript cuối. Chỉ dùng tra cứu ngầm ở đường này cho đến khi kiểm được quyền tạo phản hồi. Khi chủ động điều phối, tránh gửi thêm câu trả lời nếu phản hồi đã bắt đầu. Với câu đã dùng công cụ, giữ đúng thứ tự dữ kiện và kết quả. Nếu bị lỗi kho thì giữ đường thoại an toàn đã kiểm, không tự bật hồ sơ sự kiện.

## Tái hiện benchmark

Sau khi kiểm card trống và ghi nhận quyền tài nguyên, dùng GPU thực tế đã chọn. Mỗi lần tạo thư mục riêng, đóng server sau khi xong. Lệnh cuối chấm lại kết quả có sẵn và tạo lại audit.csv trong thư mục chạy.

~~~bash
GPU=1 bash "$l/run.sh"
"$py" "$l/report.py" "$HOME/workspace/hb-assets/benchmarks/RAG002/run.RG7HDALs"
~~~
