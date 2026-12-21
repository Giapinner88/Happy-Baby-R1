# Đi tới vật và chỉ tay trong MuJoCo

Chạy khép kín trên máy train: `run_r1` thật với policy đi bộ đang chọn, vòng điều khiển thật của `assistant/` (`p6_robot_local/runtime.py`, `VisualSegments`, APV1, UTL1), robot là MuJoCo. Chỉ phần camera và depth được thay bằng khoảng cách lấy từ mô phỏng, thêm sai số và độ trễ (`sim_sensor.py`).

`run.sh` đặt mọi tiến trình vào một vùng mạng riêng chỉ có loopback, `trial.py` từ chối chạy nếu thấy card mạng khác. Không có đường nào tới robot.

## Chuẩn bị

1. Chép `r1_sim_standalone/unitree_mujoco/{common,simulate,unitree_robots}` ra thư mục riêng, trỏ `third_party` về bản gốc, `patch -p1 < simulator_bridge.patch` trong `unitree_mujoco/`, build đích `unitree_mujoco`. Bản vá thêm byte tay cầm, giá đỡ lúc arm, vị trí vật và ghi trạng thái vật lý.
2. Build `run_r1` từ `controller/`.
3. Tạo thư mục project: chép `controller/config`, liên kết `policies`, `motions`, `src`. Trong bản chép đặt `arm_no_builtin_timeout_s: 2` (mô phỏng không có bộ điều khiển hãng để bàn giao) và `voice_enabled: false`.

```bash
PYTHON=<python có mujoco, cv2> bash run.sh --sim <cây mô phỏng> --controller <run_r1> \
  --project <thư mục project> --out <thư mục mới> --distance 2 --bearing-deg 15
```

Một ca mất khoảng 30 đến 60 giây, dùng một nhân CPU. Các ca chạy song song được. Danh sách ca: `cases_approach.txt`, `cases_point.txt`, dòng nào cũng là tên rồi tới tham số.

## Không mô phỏng

Ảnh, tracker, sai số depth thật, độ lệch gắn camera, khớp đầu (model không có), tìm vật và xoay mặt, giọng nói, sàn không phẳng, người hay vật cản. Vì vậy kết quả không thay cho H03 và H04.
