# Hợp đồng kỹ năng

Áp dụng [hợp đồng dữ kiện](evidence.md) cho phép đo và trạng thái. Đếm người, tay hay ngón là phép đọc. Không suy ra người cần tiếp cận, không tạo mục tiêu hoặc quyền đi từ kết quả đếm. Kiểm riêng ca câu hỏi “có mấy người đang đi” để tránh kích hoạt lệnh đi.

## Nhận và theo dõi

Kiểm ý định cuối, khả năng hiện có, mục tiêu, phạm vi, chủ đang điều khiển, hạn quyền, trạng thái dừng và khóa chống trùng trước khi tiếp nhận. Nếu không rõ, không gửi. Khi mất ACK, tra task_id đã biết hoặc báo chưa xác định. Nếu không thể xác minh đã nhận hay chưa, khóa việc gửi lại. Kiểm /status/wait với task_id, wait_ms, hủy giữa lúc chờ, tác vụ không tồn tại, timeout và thay phiên. Không hồi sinh vòng hỏi 200 ms trên D39. Lệnh dừng được ưu tiên hơn lời đệm và đường hỏi trạng thái.

## Ảnh và tìm vật

1. Worker sẵn sàng không đồng nghĩa có quyền chụp. Giữ khóa camera duy nhất. Chỉ chụp khi lượt hiện tại cho phép và có tool hợp lệ. Tách quyền hỏi ảnh đơn, tìm theo chuỗi và theo dõi khi thực hiện kỹ năng.
2. Kiểm lại quyền khi gửi yêu cầu, nhận JPEG, gửi ảnh và phát kết quả. D39 kiểm tuổi từ end của khung theo đồng hồ đơn điệu. Thử 999, 1.000, 1.001 ms tại cấu hình hiện thấy. Đúng ngưỡng chỉ qua phép kiểm tuổi, vẫn phải đạt deadline, mã yêu cầu, kích thước và quyền. Cấm dùng ảnh lượt trước dù còn mới.
3. Chờ phản hồi gọi tool kết thúc rồi gửi liền ảnh, kết quả tool và yêu cầu đáp tiếp, giữ thứ tự và kiểm hủy giữa từng bước. Cùng call_id chỉ hoàn tất một lần. Kiểm nhánh nhiều tool của Pipecat và timeout. Không gửi lại ảnh sau lỗi không rõ đã nhận.
4. Hai worker tìm vật chia công việc theo phạm vi đã cấp. Chỉ thay worker trước khi giao ảnh trong ngân sách. Nếu chết sau khi nhận ảnh thì báo lỗi, bỏ kết quả muộn. Kiểm bbox ngay trong tiến trình, nhãn, góc, hai vật cùng loại, vật bị di chuyển, nhận sai thuộc tính và camera bận. Không tự chuyển quyền sang cloud.

## Đi rồi chỉ theo D37 và PT1

- Tách chấp nhận yêu cầu, tới đích, đủ điều kiện chỉ và kết quả chỉ. Rà logic trong rolling_approach.py, rolling_tracker.py, runtime/r1_assistant/backends.py và test_arrival_pointing.py theo đúng SHA. Không sửa tay bản xuất. D04 còn mở thì chặn dùng khoảng cách thật.
- Khi đi, thử tuổi số đo quanh 0,60 giây và tuổi khung bám quanh 1,00 giây ở hai phía và bằng ngưỡng. Kiểm cả metric_stamp cũ dù tracker vẫn chạy. Quá 0,60 giây không tăng tốc. Quá 1,00 giây không tiếp tục tiến. Ghi có dừng rồi nhìn lại hay kết thúc vì lỗi. Không suy rộng cửa sổ này cho mất mục tiêu rõ ràng, sai vật, chết tiến trình, ACK cũ, dữ liệu sai, mất quyền, cần dừng hoặc E-stop.
- Khi đứng, thử riêng mốc 0,30 và 0,45 giây theo bản ghép. Ghi thời điểm chụp, nhận, mẫu được chấp nhận, bắt đầu chặng, lý do bỏ, lệnh cuối, ACK, dừng và xác nhận đứng yên. Tách dừng sớm khỏi tới nơi. Đối chiếu ground truth độc lập với số đo dùng lập kế hoạch.
- Sau xác nhận và nhả quyền đi, kiểm mục tiêu còn đúng, tầm, quyền tay và hủy. Không chụp bổ sung trái phép. Nếu được phép, dùng vị trí lần nhìn cuối, kiểm bù encoder và thời điểm bắt đầu nói. Bị từ chối chỉ vẫn giữ kết quả đi đúng. Đo trả quyền, tay về trung tính và quyền còn giữ riêng. Khi E-stop, cấm tự chạy động tác về trung tính.
- Sau ghép kiểm lại 115 ca và các ca cũ còn ý nghĩa. Thử thay người điều khiển, hủy, mất ảnh, sai độ sâu, lệch ngang, nhiễu thời gian, vật đổi chỗ và lỗi đồng thời. Không cho model quyền ghi lệnh mức thấp.
