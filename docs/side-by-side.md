# Chạy bản mới cạnh bản gốc trên robot

Mỗi lúc chỉ một bản chạy. Bản gốc (`/home/unitree/HB`, `/etc/hb`, các dịch vụ `hb_*`) không bị ghi đè.

| | Bản gốc | Bản mới |
|---|---|---|
| Mã, Python, mô hình, `run_r1` | `/home/unitree/HB` | `/home/unitree/HB_new` |
| Cấu hình và khóa API | `/etc/hb` | `/etc/hb_new` |
| Dịch vụ | `hb_*`, `r1-p5-agent` | `hbnew_*` |
| Kết quả tìm vật | `~/hb_assistant` | `~/hb_assistant_new` |

Dịch vụ mới nhìn thấy `HB_new` ở đường dẫn `/home/unitree/HB` và `/etc/hb_new` ở `/etc/hb`. Vì vậy các đường dẫn viết
cố định trong mã vẫn đúng. Khởi động lại robot luôn vào bản gốc trước; muốn tự
chuyển sang bản mới thì bật mục 5.

Cập nhật bản mới bằng `./hb_new.sh` hoặc `./hb_new_full.sh` từ thư mục dự án ([deploy.md](deploy.md)). Mục 1 đến 3 chỉ dành cho robot chưa có `HB_new`.

## 1. Chép mã lần đầu (từ thư mục dự án)

```bash
ssh unitree@<ip> mkdir -p HB_new/assistant/models
ROBOT=unitree@<ip> ./hb_new_full.sh          # robot DISARMED và được đỡ; chép, cài dịch vụ, build C++; không khởi động gì
scp -r <thư mục 4 mô hình>/* unitree@<ip>:HB_new/assistant/models/
ssh unitree@<ip> 'cd HB_new/assistant/models && sha256sum -c ../config/models.sha256'
```

Thư mục mô hình xếp đúng như `assistant/config/models.sha256`. Lệnh cài không chép và không xóa mô hình.

## 2. Build và chuẩn bị (trên robot, user `unitree`, robot DISARMED)

Đồng hồ robot phải đúng, nếu không các bước tải về sẽ lỗi chứng chỉ. Không dùng `pip install --user`, vì bản gốc dùng
chung thư viện đó.

```bash
N=~/HB_new
bash $N/integration/scripts/build_on_robot.sh all      # mục 1 đã build rồi thì lệnh này xong ngay
bash $N/integration/scripts/install_object_search.sh
bash $N/integration/scripts/install_assistant.sh prepare
bash $N/integration/scripts/install_assistant.sh pin

# llama-server b13559 (commit 6a72ead8). Cần CMake 3.18, hệ thống có 3.16. nvcc 11.4 không đọc được một dòng `if constexpr`,
# nên đổi dòng đó thành `if`. Chỉ build cho GPU của Orin (87), nếu không sẽ build thừa 6 loại GPU khác.
python3 -m venv $N/tools/cmake && $N/tools/cmake/bin/pip install 'cmake<4'
git clone --depth 1 --branch b13559 https://github.com/ggml-org/llama.cpp $N/tools/llama.cpp
cd $N/tools/llama.cpp
sed -i '808s/if constexpr (unaligned)/if (unaligned)/' ggml/src/ggml-cuda/mmq-few.cu
$N/tools/cmake/bin/cmake -B build -DGGML_CUDA=ON -DBUILD_SHARED_LIBS=OFF \
    -DCMAKE_CUDA_ARCHITECTURES=87 -DLLAMA_BUILD_TESTS=OFF -DLLAMA_BUILD_EXAMPLES=OFF
$N/tools/cmake/bin/cmake --build build -j7 --target llama-server
cp build/bin/llama-server $N/assistant/models/qwen/

# YOLO trên GPU (không bắt buộc, thiếu thì YOLO tự chạy trên CPU). Bước convert chạy trên máy có gói onnx, rồi chép
# yolo_trt.onnx sang robot. Bước build tạo yolo.engine cạnh yolo.onnx và phải chạy trên chính robot.
#   python3 yolo_engine.py convert yolo.onnx yolo_trt.onnx
/usr/bin/python3 $N/assistant/app/experiments/r1_object_grounding/p4_search/yolo_engine.py build \
    yolo_trt.onnx $N/assistant/models/yolo26n/yolo.onnx
# Đo tốc độ từng mô hình: integration/scripts/bench_models.py
```

## 3. Cài dịch vụ và kiểm tra

```bash
sudo python3 ~/HB_new/integration/scripts/hb_switch.py install --operator-ready   # không khởi động gì
sudo hb-switch check                                                               # bản đang chạy không đổi
```

`install` chép `stack.env` của bản gốc sang `/etc/hb_new` ở lần đầu và không in nội dung. Từ đó về sau
`./hb_new_full.sh` tự build, cài dịch vụ và kiểm tra phần đã đổi.

## Teleop Quest ở bản mới

`install` cài thêm `hbnew_teleop_cert` và `hbnew_teleop_runtime` khi bản gốc đã cài Quest (`/etc/hb/teleop/runtime.env`)
và `HB_new` có `teleop/`. Nếu không, lệnh in `Quest is NOT installed` kèm lý do và bản mới chạy không có Quest.

- Mã teleop lấy từ `~/HB_new/teleop` (khoảng 12 MB, chép bằng `./hb_new_full.sh`). Không cần build.
- Python dùng chung env `hb_teleop` của bản gốc (`~/.local/share/hb/teleop`). Dịch vụ mới chỉ đọc được env này.
- `runtime.env`, chứng chỉ và khóa được chép một lần sang `/etc/hb_new/teleop`, nên Quest không phải chấp nhận lại
  chứng chỉ. File đã có thì giữ nguyên. Đổi cấu hình Quest của bản mới thì sửa `/etc/hb_new/teleop/runtime.env`.
- Log nằm ở `~/HB_new/teleop/logs`.
- `check` dừng lại, không chuyển bản, nếu thiếu Python của Quest, `wlan0` chưa có IPv4 hoặc import lỗi.
- Nếu dịch vụ Quest không chạy ổn định lúc chuyển, lệnh tự quay về bản gốc như mọi dịch vụ khác. Camera lỗi thì vẫn
  chạy, chỉ mất hình camera.
- **`HB_new` không sửa được bản gốc bằng các lệnh cài đặt cũ.** `./hb install`, `start`, `stop`, `restart`
  và các script phía sau (`install_services.sh`, `bootstrap_robot_runtime.sh`, ...) tự từ chối khi chạy từ `~/HB_new`, vì
  chúng sửa env Python, `/etc/hb` và dịch vụ của bản gốc. Chỉ dùng `hb-switch`.

Cách dùng trên Quest như [teleop.md](teleop.md). Xem log bằng `journalctl -u hbnew_teleop_runtime`.

## 4. Chuyển qua lại

Robot phải DISARMED, được đỡ và có người giữ E-stop. Bộ điều khiển tắt trong lúc chuyển.

```bash
sudo hb-switch new --operator-ready
sudo hb-switch old --operator-ready
hb-switch status
```

Một dòng trên robot: `~/HB_new/hb_new_start` bật bản mới, `~/HB_new/hb_new_stop` quay về bản gốc. Hai file gọi đúng
hai lệnh `sudo hb-switch` ở trên, nên chạy chúng là xác nhận robot đang được đỡ và có người giữ E-stop.

- Lệnh từ chối chuyển nếu robot không báo DISARMED hoặc trạng thái đã cũ hơn 2 giây.
- `new` chạy `check` trước khi dừng bản gốc. Nếu bản mới không chạy ổn định, lệnh tự bật lại bản gốc.
- Khi quay về, lệnh bật lại đúng các dịch vụ đã chạy trước lúc chuyển.
- Trong lúc bản mới chạy, mọi lần bật dịch vụ của bản gốc đều bị bỏ qua.
- Nếu `status` báo nhiều hơn một `run_r1`, nhấn E-stop trước rồi mới xử lý.

## 5. Tự chạy bản mới khi bật máy

Chỉ bật sau khi đã chạy thử bản mới bằng tay (mục 4) và thấy ổn:

```bash
sudo hb-switch boot-on --operator-ready    # từ nay mỗi lần bật máy đều chuyển sang bản mới
sudo hb-switch boot-off                    # trở lại: bật máy là chạy bản gốc
```

- **Robot phải được treo hoặc đỡ mỗi khi bật nguồn**, vì lúc này không còn ai xác nhận. Bộ điều khiển tắt trong lúc chuyển.
- Bản gốc lên trước rồi mới chuyển. Đừng ARM trước khi chuyển xong (`hb-switch status` báo `selected: NEW`). Đã ARM thì lệnh từ chối và
  robot ở lại bản gốc.
- Bản mới lỗi, hoặc Quest không có mạng `wlan0` sau 60 giây, thì robot chạy bản gốc. Xem lý do: `journalctl -u hbnew_boot`.
- `~/HB_new/hb_new_stop` ngừng bản mới và chạy bản gốc tới lần bật máy sau. Lần bật máy sau lại vào bản mới.

## 6. Nhật ký nguồn điện

Khi bản mới chạy, `hbnew_power_log` ghi điện áp, dòng, số lần quá dòng, xung GPU, nhiệt độ, RAM trống và pin (25 dòng mỗi
giây) vào `~/HB_new/integration/logs/power`. Nó chỉ đọc. Nếu nó lỗi, việc chuyển bản và các dịch vụ khác không đổi. Nó chỉ
xóa file cũ của chính nó khi tổng vượt 256 MB. Sau khi máy tính tự khởi động lại, xem 5 giây cuối:

```bash
python3 ~/HB_new/integration/scripts/power_log.py --last
```
