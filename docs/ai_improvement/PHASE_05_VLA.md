# P5 • Nghiên cứu VLA độc lập trên train

Không nằm trên đường găng của hội thoại. Đầu tiên kiểm chứng liệu perception + skill hiện có đủ cho mục tiêu hay chưa. Đích nghiên cứu ban đầu là tìm vật và chỉ hướng bằng tay 5 khớp, không gắp. Đầu ra chỉ được ghi vào offline sink hoặc simulator được phép.

| ID | Chờ | Agent | Việc làm | Đầu ra và cách nghiệm thu |
|---|---|---|---|---|
| P01 | S01 I04 | hb-vla | Kiểm kê robot description, extrinsics, timestamp, frame, action representation, dữ liệu hợp lệ và metric thành công. Tách năng lực hiện có khỏi mục tiêu nghiên cứu. | Bản đồ contract có trường unknown rõ. Thiếu joint order hoặc calibration thì giới hạn ở fixture, không gán vị trí thật. |
| P02 | P01 | hb-vla | Dựng đối chứng nhận dạng → chọn mục tiêu → hình học → đề xuất skill trong lab riêng. Tạo scene có đáp án, distractor, che khuất và out-of-view. | Sai số góc, nhận sai mục tiêu, từ chối đúng, độ trễ và lỗi transform. Test đảo trục, mirror, NaN và scene chưa thấy. |
| P03 | P02 | hb-vla | Phân loại lỗi do perception, grounding, calibration hay hành vi theo thời gian. Quyết định có cần học. Nếu có, so baseline học bắt chước và VLA theo cùng schema. | Decision record gồm lý do không train hoặc dataset, compute, license, expected gain và điều kiện dừng. Chưa được duyệt không chạy training. |
| P04 | P03 | hb-vla | Chỉ khi có nhu cầu, dữ liệu và budget được duyệt mới thử overfit một tập nhỏ, train dev, đánh giá held-out và rollout mô phỏng. | Run reproducible hoặc NOT_RUN có lý do. Không xuất checkpoint sang runtime. Không tính pass PC là phê duyệt robot. |

## Hợp đồng dữ liệu nghiên cứu

Mỗi episode cần source và quyền, scene, camera intrinsics, extrinsics có chiều biến đổi và revision, hình và depth đồng bộ kèm mask hợp lệ, joint_names đúng thứ tự, q/dq có đơn vị, trạng thái owner, câu lệnh, target, outcome và lý do kết thúc. Lưu khoảng lệch đồng hồ camera–state–action. Nếu thiếu action label, dữ liệu chỉ phù hợp đánh giá perception hoặc grounding. Không thu giọng hay hình trẻ để lấp dữ liệu.

- Tay 5 khớp mỗi bên theo D18, kiểm theo nguồn robot đúng revision. Không suy ra số output mặc định. Chọn tay, frame và representation theo hợp đồng. Tách joint absolute, delta, velocity và pose. Ghi tần số, horizon và normalizer. Không dùng kênh gripper giả làm khớp khác.
- Baseline hình học dùng tọa độ pixel đã khôi phục crop/resize, intrinsics và depth có đơn vị để kiểm vector nhìn trong scene mô phỏng. Với điểm 3D chỉ định có đáp án, chiếu thuận rồi kiểm round-trip. Kiểm hướng camera → base, trái/phải và sai trục. Nếu thiếu depth chỉ chấm hướng 2D có bằng chứng.
- Chia dữ liệu theo episode, người điều khiển và scene trước khi trích cửa sổ. Không để frame gần nhau lọt qua split. Fit normalization chỉ trên train. Kiểm timestamp tăng, mất frame, duplicate, unit và lệch nhãn bằng replay. Lưu hash split và seed.
- Khi cần học, chọn mô hình có adapter action phù hợp. Thử freeze backbone hoặc fine-tune nhẹ nếu backend hỗ trợ, ghi số tham số học, effective batch, thời gian, peak và checkpoint tốt nhất theo dev. Nếu không overfit được tập nhỏ, kiểm pipeline trước khi tăng compute. Không chạy hai GPU chỉ vì có sẵn.
- So offline error và rollout nhiều seed, tính success theo nhiệm vụ, sai số hướng, thời gian đạt, độ mượt, vi phạm mô phỏng, tỷ lệ abstain và độ trễ suy luận ở batch 1. Ghi khoảng bất định và failure theo nhóm. Không tối ưu theo tập held-out.
- Quyết định dừng khi baseline đã đáp ứng, thiếu dữ liệu/quyền, không có đường inference edge, hoặc model học không cải thiện đáng tin cậy. Mọi đường chuyển từ simulation sang robot thuộc một review khác, không tự deploy.
