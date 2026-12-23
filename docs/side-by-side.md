# Chạy bản mới cạnh bản gốc trên robot

Mỗi lúc chỉ một bản chạy. Bản gốc (`/home/unitree/HB`, `/etc/hb`, các dịch vụ `hb_*`) không bị ghi đè.

| | Bản gốc | Bản mới |
|---|---|---|
| Mã, Python, mô hình, `run_r1` | `/home/unitree/HB` | `/home/unitree/HB_new` |
| Cấu hình và khóa API | `/etc/hb` | `/etc/hb_new` |
| Dịch vụ | `hb_*`, `r1-p5-agent` | `hbnew_*` |
| Kết quả tìm vật | `~/hb_assistant` | `~/hb_assistant_new` |

Dịch vụ mới nhìn thấy `HB_new` ở đường dẫn `/home/unitree/HB` và `/etc/hb_new` ở `/etc/hb`. Vì vậy các đường dẫn viết
cố định trong mã vẫn đúng. Khởi động lại robot luôn trở về bản gốc. Quest chỉ có ở bản gốc.

**Không dùng `./hb deploy` cho bản mới.** Lệnh đó ghi vào bản gốc và khởi động lại dịch vụ của bản gốc.

## 1. Chép mã (trên `train`, cần đủ repo)

```bash
ROBOT=unitree@<ip> bash integration/scripts/copy_hb_new.sh --dry-run
ROBOT=unitree@<ip> MODELS=<thư mục 4 mô hình> bash integration/scripts/copy_hb_new.sh
```

Thư mục `MODELS` xếp đúng như `assistant/config/models.sha256`. Script chỉ chép mã đã commit.

## 2. Build và chuẩn bị (trên robot, user `unitree`, robot DISARMED)

Đồng hồ robot phải đúng, nếu không các bước tải về sẽ lỗi chứng chỉ. Không dùng `pip install --user`, vì bản gốc dùng
chung thư viện đó.

```bash
N=~/HB_new
bash $N/integration/scripts/build_on_robot.sh all
bash $N/integration/scripts/install_object_search.sh
bash $N/integration/scripts/install_assistant.sh prepare
bash $N/integration/scripts/install_assistant.sh pin

# llama-server b13559 (commit 6a72ead8). Cần CMake 3.18, hệ thống có 3.16. CHƯA thử build trên Jetson.
python3 -m venv $N/tools/cmake && $N/tools/cmake/bin/pip install 'cmake<4'
git clone --depth 1 --branch b13559 https://github.com/ggml-org/llama.cpp $N/tools/llama.cpp
cd $N/tools/llama.cpp
$N/tools/cmake/bin/cmake -B build -DGGML_CUDA=ON -DBUILD_SHARED_LIBS=OFF
$N/tools/cmake/bin/cmake --build build -j4 --target llama-server
cp build/bin/llama-server $N/assistant/models/qwen/
```

## 3. Cài dịch vụ và kiểm tra

```bash
sudo python3 ~/HB_new/integration/scripts/hb_switch.py install --operator-ready   # không khởi động gì
sudo hb-switch check                                                               # bản đang chạy không đổi
```

`install` chép `stack.env` của bản gốc sang `/etc/hb_new` ở lần đầu và không in nội dung. Sau mỗi lần chép mã mới, chạy
lại mục 2 cho phần đã đổi, rồi `install` và `check`.

## 4. Chuyển qua lại

Robot phải DISARMED, được đỡ và có người giữ E-stop. Bộ điều khiển tắt trong lúc chuyển.

```bash
sudo hb-switch new --operator-ready
sudo hb-switch old --operator-ready
hb-switch status
```

- Lệnh từ chối chuyển nếu robot không báo DISARMED hoặc trạng thái đã cũ hơn 2 giây.
- `new` chạy `check` trước khi dừng bản gốc. Nếu bản mới không chạy ổn định, lệnh tự bật lại bản gốc.
- Khi quay về, lệnh bật lại đúng các dịch vụ đã chạy trước lúc chuyển.
- Trong lúc bản mới chạy, mọi lần bật dịch vụ của bản gốc đều bị bỏ qua.
- Nếu `status` báo nhiều hơn một `run_r1`, nhấn E-stop trước rồi mới xử lý.
