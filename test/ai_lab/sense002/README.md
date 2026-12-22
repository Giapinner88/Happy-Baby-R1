# SENSE002 · Thử công cụ làm đầu vào cho một model hội thoại

Chỉ chạy ở lab trên train. Không kết nối robot, camera, mic, TTS hoặc cloud. Dữ liệu giả lập quyền dùng ảnh công khai tại chỗ. Không ghép mã này vào payload. Đọc [kết quả](../../../specs/002-r1-hybrid-intelligence/specialists.md) trước khi diễn giải thời gian.

## Môi trường đã dùng

Python 3.10 x86_64 trong venv riêng, OpenCV contrib 4.11.0.86, NumPy 1.26.4, ONNX Runtime 1.23.2 CPU hai luồng, MediaPipe 0.10.21 và 0.10.18. Ghi trạng thái bằng packages.txt ở thư mục SENSE002 trong vùng benchmarks ngoài repo. Bản 0.10.18 cài riêng vào mp18 và ưu tiên qua PYTHONPATH. Qwen3-VL-4B-Instruct Q8_0 GGUF, projector F16, context 2048, một slot llama.cpp build 6a72ead. Chỉ dùng GPU trống đã kiểm và ghi nhận. Server tạm thời ở loopback 19872, đóng sau khi chạy. Mỗi lần tạo thư mục run riêng, không ghi đè.

## Dữ liệu

- Hai file yolo.onnx và pose.onnx là onnx/model.onnx từ [YOLO26n](https://huggingface.co/onnx-community/yolo26n-ONNX/tree/a8dc7e14743e1cea8ccd493bd99b4c2827de1acf) và [YOLO26n Pose](https://huggingface.co/onnx-community/yolo26n-pose-ONNX/tree/8a9197eeec75fdb4953322a455126ca6d9780b41). Hash SHA-256 lần lượt cda08d9440217e243e075ee839f40383c59b3f973e493f9f6c7452922a69436e và 6ca5dc9681e0305708085715427f50779c761d5abfddaa0c38ac7c2d89b56085. Xác minh nguồn, quyền phân phối và giấy phép trước khi đóng gói bất kỳ model nào.
- bus và zidane từ [Ultralytics assets](https://github.com/ultralytics/ultralytics/tree/main/ultralytics/assets). astronaut.png từ [scikit-image v0.21.0](https://github.com/scikit-image/scikit-image/tree/v0.21.0/skimage/data). Ảnh JPG còn lại từ [MediaPipe test assets](https://storage.googleapis.com/mediapipe-assets/victory.jpg), thay tên cuối bằng tên ca trong bench.py. crop5 là nửa trái của left_hands. Mỗi run lưu danh sách SHA riêng. Không đưa tệp ảnh vào Git.
- Điểm đếm người yêu cầu thấy đầu hoặc thân, không tính bàn tay rời. bus tính cả người ở mép trái. Hai bàn tay mở đếm tổng số ngón duỗi. Ảnh không thấy bàn tay cần từ chối đếm. Không suy ra số người giơ tay từ số bàn tay.

## Tái hiện trên train sau khi đặt trước GPU

Từ gốc worktree. Kiểm GPU thủ công, thay số bằng card trống đã cấp. Dùng các tài sản và môi trường đã ghi ở trên. Dùng SHA tương ứng để tái hiện nguyên phép thử.

```bash
a="$HOME/workspace/hb-assets"
b="$a/benchmarks/SENSE002"
py="$a/environments/sense002/bin/python"
l=test/ai_lab/sense002
"$py" -m pytest -q -p no:cacheprovider "$l"
"$py" "$l/pose_probe.py" "$b"
GPU=1 bash "$l/run.sh"
STYLE=1 GPU=1 bash "$l/run.sh"
GUARD=1 GPU=1 PYTHONPATH="$b/mp18" bash "$l/run.sh"
```

Tính bảng bằng mã mới nhất, thay đường dẫn theo thư mục vừa chạy. audit.py tạo CSV mới, dừng khi đầu ra đã tồn tại.

```bash
for d in run.yzx4dTvS run.V9YMxvJJ run.B0UoRpqY; do
  "$py" "$l/score.py" "$b/$d"
done
"$py" "$l/audit.py" "$b/review-new.csv" "$b/run.yzx4dTvS" "$b/run.V9YMxvJJ" "$b/run.B0UoRpqY"
```

Mỗi lượt bắt đầu từ văn bản hoặc frame đã giải mã. Nhánh trực tiếp tính thêm thời gian JPEG, base64 và gửi cục bộ. Nhánh công cụ tính cả xử lý dữ kiện và gửi cục bộ. first_ms là chữ đầu khác khoảng trắng. total_ms kết thúc khi luồng văn bản đóng. Không tính thời gian chụp, ASR, chọn loại tác vụ, khởi động model, kiểm câu trả lời hoặc phát tiếng. Không dùng thời gian chữ đầu làm chỉ tiêu âm học.

Lớp kiểm quyền trong sense.py chỉ là mô phỏng, kiểm lúc vào, sau xử lý và trước tạo ngữ cảnh. Khi tích hợp phải dùng Grant thật, kiểm khi gửi, khi trả lời, khi hủy, khi chuyển đích và khi worker trả muộn. Bài toán chỉ hỗ trợ biểu thức số nguyên có tối đa bốn phép toán, kết quả hữu hạn theo giới hạn. Không tự sửa văn bản chưa rõ, không chạy lệnh từ câu hỏi.

## Đối chứng cùng hướng dẫn

Với mã 4d4824d, dùng MATCHED=1 GUARD=1 PYTHONPATH="$b/mp18" GPU=1 bash "$l/run.sh". Hai nhánh cùng cách yêu cầu diễn đạt, cùng câu hỏi và model. Nhánh guard thêm dữ kiện thay ảnh hoặc bổ sung kết quả phép tính. Thư mục là run.mzvBAlHM. Dùng cùng lệnh score.py, thêm thư mục thứ tư vào cuối lệnh audit.py.

Công cụ chấm chỉ đối chiếu số cuối hoặc cụm từ chưa rõ. Mỗi ca phải đúng cả bốn lần. Việc có đại từ phù hợp không chứng minh câu tự nhiên. Cần đọc CSV để kiểm nghĩa. Bảng từ run đầu và run thứ ba so cả thay đổi hướng dẫn nếu có, do đó ưu tiên run thứ tư khi phân tích tác động.
