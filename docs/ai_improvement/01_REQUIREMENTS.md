# Ma trận nghiệm thu

Các ID là hợp đồng với người dùng. Mỗi thay đổi cần ghi ID liên quan và bằng chứng. Mục tiêu tốc độ là định hướng. Thiếu bằng chứng chất lượng thì chưa chọn phương án nhanh hơn.

| ID | Hành vi | Cách bác bỏ |
|---|---|---|
| R01 | Laptop chỉ điều phối, train chứa code/asset/job | Tìm đường dẫn local laptop, dịch vụ laptop bắt buộc hoặc cache trong repo |
| R02 | R1 cuối cùng không cần train hoặc laptop | Kiểm tra endpoint, DNS và thử cold boot khi hai máy ngắt ở P7 |
| R03 | Giữ một giọng ElevenLabs đã duyệt | Thiếu khóa, đổi cấu hình, reconnect, cache khác giọng đều không phát giọng lạ |
| R04 | Giữ PTT, auto, đổi mic, phản hồi tiếng Việt, cue, chống vọng, busy | Replay Select, F1, F2, mất mic và gate đổi giữa câu |
| R05 | Camera theo yêu cầu mới, không rò ảnh | Lời lửng, transcript cũ, hủy, ảnh dùng hai lần, camera busy đều phải từ chối đúng |
| R06 | Hỏi ảnh, tìm, chỉ, tiếp cận, gesture, trạng thái và hủy | So tool, đối số, kết quả cuối với fixture. Không xếp hàng chuyển động |
| R07 | Không tác động controller, policy, teleop hoặc quyền điều khiển | So diff và trace mock. Không phát lệnh motor trong AI |
| R08 | So Cloud, Local, Hybrid cùng tập bài | Ghi thiếu backend nào và lý do. Không gọi cloud giả làm local |
| R09 | 5 khớp mỗi tay theo D18, không gripper | Không xây điều kiện đạt bắt buộc gắp, không suy ra thứ tự khớp |
| R10 | Triển khai phần mềm từ xa, chỉ nhánh cá nhân | Kiểm ref trước/sau. Không thêm chặn deploy, không merge develop |
| R11 | Trung thực và tiết kiệm quota | Chỉ model được phép, ghi budget, tổng hợp bằng script và giữ thất bại |
| R12 | Không thay đổi hệ thống robot cho đến khi được duyệt | Mọi thử nghiệm hiện tại không cần reachability tới robot |

## Ngưỡng đề xuất khi đánh giá

- Ưu tiên cứng cho các ca đã kiểm tra: không sai giọng, không synthetic success, không tác vụ trùng, không dùng ảnh trái phép, không phát audio của turn cũ sau ngắt. Một vi phạm chặn candidate tương ứng.
- Trắc nghiệm xác định phải đúng 100% các ca hợp đồng. Đánh giá mở theo cặp, cần giữ độ đúng và không tăng nhận sai yêu cầu hành động. Ghi chênh lệch tuyệt đối, số lượng mẫu và bất định. Khi không phân biệt được, giữ baseline.
- Mục tiêu P50 ban đầu cho phản hồi có nghĩa từ lúc hết lời là chat ≤ 1.000 ms, hỏi ảnh ≤ 2.000 ms. Hit cache tính từ chốt intent đến audio ≤ 200 ms, nhận diện lệnh từ transcript ≤ 300 ms. Báo thêm P95, tỷ lệ rớt và toàn tuyến. Không dùng tiếng bíp để đạt chỉ tiêu. Nếu chưa đạt, ghi chênh và lý do, không đổi định nghĩa.
