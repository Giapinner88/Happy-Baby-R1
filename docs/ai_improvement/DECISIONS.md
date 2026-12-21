# Nhật ký quyết định

| ID | Trạng thái | Quyết định hoặc câu hỏi | Khi xem lại |
|---|---|---|---|
| D01 | Yêu cầu | Phát triển trên train. Laptop là terminal. Đích là R1 tự vận hành không cần PC bên ngoài | H03 kiểm chứng không có endpoint train |
| D02 | Yêu cầu | Một giọng ElevenLabs. Không tự đổi speaker, kể cả fallback | Khi đổi voice, quyền sử dụng, model hay cache |
| D03 | Giả định | Orin NX 16 GB dùng chung. Sàng lọc trên Ada theo profile, không quy đổi tốc độ | H01 và H02 có inventory và số đo |
| D04 | Chủ dự án, 2026-12-21 | Dừng cách vật 1 m, thay mức 0,55 m (mép thân 30 cm) trong `assistant/config/approach.json` và lời mô tả tool. Tính từ tâm thân tới mặt vật nhìn thấy (Astra 6.3 chọn cách hiểu này). Không liên quan khoảng cách giả định khi chỉ tay của D19 | Khi đo được khoảng dừng trên robot, trước H04 |
| D05 | Theo repo | assistant/ sinh từ exporter. Không chỉnh file sinh bằng tay | Khi có đúng revision nguồn, quyền và quy trình export |
| D06 | Đề xuất | Đo trước, trích adapter, thay từng phần. Có thể tái cấu trúc rộng khi chứng minh tương đương | Sau A05 hoặc khi adapter không còn đủ |
| D07 | Đề xuất | Ưu tiên inference có sẵn, so quant, baseline hình học trước học VLA | Khi lỗi có dữ liệu cho thấy cần học |
| D08 | Yêu cầu | Chỉ nhánh cá nhân, giữ develop. Không thêm chặn deploy. Không triển khai trong giai đoạn thiếu robot | Khi chủ dự án yêu cầu thay đổi phạm vi |
| D09 | Yêu cầu | Không Haiku. Sonnet high, Opus low/medium/high theo loại việc | Mỗi lần đổi CLI hoặc provider |
| D10 | Chưa xác nhận | Chưa biết ngân sách paid API, quyền lưu audio, quyền tải và giấy phép từng model | Trước thao tác tương ứng. Làm mock trước |
| D11 | Chưa xác nhận | Mode overlay thực, thiết bị mic, độ trễ, tải nền và version trên R1 | Chờ inventory được phép |
| D12 | Đã duyệt 2026-12-21 | Nhánh cá nhân không tự đổi giọng. Thiếu khóa ElevenLabs thì hb_voice báo lỗi và im lặng, thay hành vi của b1780e5. Giọng OpenAI chỉ dùng khi đặt rõ `provider: "openai"`. run_voice.sh ép HB_TTS_STRICT=1 để chặn cả overlay | Khi export lại assistant/ hoặc ghép với develop |
| D13 | Chủ dự án giao coordinator tự xử lý, 2026-12-21 | Cổng đồng ý camera đặt trong voice/, bọc ngoài tool của cả hai mode, không sửa assistant/. Câu lạ thì hỏi lại thay vì chụp. Chụp sẵn chỉ khi có transcript hoàn chỉnh | Khi có lời nói thật cho thấy hỏi lại quá nhiều, hoặc khi đổi nguồn assistant/ |
| D14 | Chờ nghe thử | Đọc từ vế đầu (`tts.first_chunk: clause`) để tắt. Repo từng ghi nhận giọng lệch giữa các câu, tách câu có thể làm nặng thêm | Khi có khóa ElevenLabs và người chấm giọng |
| D15 | Coordinator, 2026-12-21 | Mỗi lượt đúng một yêu cầu trả lời ở cả hai chế độ. Context đầu phiên được coi là bản cập nhật, không phải lượt mới | Khi nâng Pipecat hoặc nạp sẵn lịch sử hội thoại vào phiên |
| D16 | Chủ dự án, 2026-12-21 | Tạm bỏ đo ElevenLabs. Lab thay bằng sink im lặng, sản phẩm vẫn giữ một giọng ElevenLabs theo D02 | Khi tài khoản ElevenLabs dùng lại được |
| D17 | Coordinator, 2026-12-21, kế hoạch tại a73dffa | Đợt không cache theo V05 DROP trong PROGRESS. V06 cần V04 PASS đúng phạm vi thay cho V05. Kiểm tra cấu hình thực và chứng minh cache không hoạt động. Không tính DROP là PASS. D14, D16 giữ nguyên | Nếu mở lại cache, khôi phục phụ thuộc V05 trên bảng, phase và tasks trước khi thử, yêu cầu lại bằng chứng V05 và V06 |
| D18 | Chủ dự án, 2026-12-21 | Tay 5 khớp mỗi bên, thay yêu cầu 7 DOF của R09. Khớp với URDF và bộ điều khiển trong repo | Khi H01a cho thấy robot thật là bản khác |
| D19 | Chủ dự án, 2026-12-21 | Khoảng cách giả định tới vật khi chỉ tay là 1,5 m, thay 2,0 m (ban đầu chọn 1,0 m, đổi cùng ngày để giảm lệch ở cả hai phía). Đây là giả định khi chưa đo, không phải khoảng cách dừng của D04. Áp dụng cho lab và assistant/. Gói object_search/ cũ vẫn là 2,0 m | Khi có khoảng cách đo được |
| D20 | Chủ dự án giao coordinator, 2026-12-21 | Góc đầu lấy giao của giới hạn planner và tầng gửi lệnh: pitch -0,14 tới 0,608 rad, yaw -0,63 tới 0,44 rad. Trong assistant/: vật lệch ngang quá tầm đầu thì robot xoay người, vật quá cao thì đầu dừng ở giới hạn và tay vẫn chỉ. Lab từ chối ngoài vùng | Khi đổi giới hạn trong RobotSpec.hpp |
| D21 | Coordinator, 2026-12-21 | Không xuất lại toàn bộ assistant/. Bốn file đã được sửa tay sau lần xuất trước, trong đó có chốt chặn khi Quest START đang bật; xuất lại sẽ xóa chốt này và đổi policy cùng cổng UDP. Hai file của D19, D20 sửa ở nhánh cục bộ của nguồn VLA rồi chép sang, cập nhật hash trong EXPORT.json | Khi nguồn VLA đã nhận lại bốn sửa đó |
| D22 | Chủ dự án duyệt sửa, Astra 6.3 chọn cách làm, 2026-12-21 | Nhãn vật trái màu hoặc trái loại với yêu cầu thì đổi thành câu hỏi lại; từ lạ hoặc không rõ thì cho qua. Đặt trong extract_proposal để cả chỉ vật và đi tới đều qua. Khác đề xuất của Astra một điểm: vật người dùng tự chọn sau khi được hỏi lại thì không kiểm nữa, để không hỏi vòng. Tìm và đi tới bị từ chối ngay khi robot chưa armed. |
| D23 | Astra 6.3 theo ủy quyền, 2026-12-21 | L06: giữ cloud là đường chính, không nhận hybrid, theo SC-003. Local chỉ là ứng viên dự phòng câu trò chuyện khi mất mạng và chưa nối vào runtime | Có bộ câu mới chưa mở, đo bằng tiếng nói hoặc trên Jetson |
| D24 | Astra 6.3 theo ủy quyền, 2026-12-21 | P03: không huấn luyện cho chỉ tay, P04 NOT_RUN. Hướng tiếp theo là đo khoảng cách rồi dùng hình học đang có. Lỗi model chọn vật gần giống khi vật vắng mặt (5/24 cảnh giả) là vấn đề riêng, chưa sửa | Có khoảng cách đo được trên robot mà tay vẫn lệch, hoặc có dữ liệu đủ quyền kèm tọa độ vật |
| D25 | Coordinator, 2026-12-21, sau bốn vòng rà soát của Astra | Camera chỉ mở khi model đã gọi tool và lời nói của lượt cho phép. Bỏ chụp đón trước theo transcript, vì danh sách từ không biết hết cách từ chối. Trên develop đường này vốn chưa từng chạy. Giá phải trả: câu hỏi nhìn chờ thêm thời gian chụp | Đo trên robot thấy thời gian chụp chiếm phần lớn độ trễ, và có cách nhận lời từ chối tốt hơn danh sách từ |
| D26 | Chủ dự án, 2026-12-21 | Policy là bản đang chọn trong code: `flat_plus_gait_0917_armfree` ở `controller/config/locomotion.yaml`. Hai cấu hình target-control của `assistant/` trước ghim `v2574_armtight_c`, nay ghim theo cùng bản. Lệnh `install_assistant.sh pin` vốn cũng tự làm việc này | Khi đổi `walk_policy` |
| D27 | Astra 6.3 theo ủy quyền, 2026-12-21 | Sửa `visual_segments.py` trong `assistant/`: đã ở trong khoảng dừng thì tính là tới nơi, dù người robot lệch hướng. Trước đó robot tới đúng chỗ nhưng báo "chưa đi tới được". Giữ phần bù 0,24 m, nên có lúc dừng sớm tới 1,26 m | Khi có phân bố khoảng dừng trên robot thật. Đưa bản sửa về nguồn VLA trước lần xuất sau |
| D28 | Chủ robot, 2026-12-22 | Khoảng dừng khi tiếp cận chấp nhận 1 m ± 20 cm (0,80–1,20 m, từ tâm hông tới mặt vật). Bỏ task T8, W2 dùng ngưỡng này. Giữ mục tiêu 1 m và mọi giới hạn an toàn | Robot thật dừng quá gần hoặc chạm vật |

## Ghi quyết định mới

Giữ ID ổn định. Ghi ngày, chủ quyết định theo vai trò, giả thuyết, các phương án cùng tiêu chí, source SHA, bằng chứng run, tác động, cách quay lui và điều kiện mở lại. Thêm dòng supersedes nếu thay đổi. Không chọn phương án từ một số đo đơn hoặc vì worker thích một thư viện.
