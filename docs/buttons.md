# Phím bấm R1 — thẻ tra nhanh

Chỉ gồm phím bấm. Cổng, lệnh `./hb` và giải thích chi tiết: [controls.md](controls.md). An toàn: [safety.md](safety.md).
Nguồn sự thật: `controller/src/input/GamepadR3.hpp`, `controller/config/gestures.yaml`, `controller/config/dance.yaml`. Nếu bảng này lệch với mã thì sửa bảng.

**Quy ước:** `A+B` = giữ A rồi bấm B. "Giữ" = giữ đến khi lệnh chạy. "Double" = bấm hai lần nhanh (≤ 0.4 s), không kèm L1/L2/R1/R2.
Các nhóm phím: **L2** = an toàn/tư thế, **R2** = di chuyển, **R1** = nhảy, **nút trần** = tay/teleop/voice.

## 0. Bàn giao tay cầm (mỗi lần bật máy)

| Bước | Phím |
| --- | --- |
| 1. Vào dev mode của hãng | **L2+R2** (một lần) |
| 2. Arm `run_r1` | giữ **R1+R2** ~1 s |

## 1. L2 — an toàn / tư thế

| Việc | R3 | Bàn phím |
| --- | --- | --- |
| **DỪNG KHẨN CẤP** (damping) | giữ **L2+B** | ESC |
| Khóa đứng / huỷ điệu / huỷ về đi bộ | **L2+Lên** | 0 |
| Ngồi ghế (43 cm) | giữ **L2+Trái** | 9 |
| Nằm xuống | giữ **L2+X** | — |
| Đứng dậy | **L2+Lên**, rồi giữ **L2+X** | — |
| Zero-torque (chỉ từ IDLE, robot đang nằm hoặc treo) | **L2+Y** | — |

## 2. R2 — di chuyển

| Việc | R3 | Bàn phím |
| --- | --- | --- |
| Đi bộ thường (`walk_policy`), dùng cho tìm vật | **R2+A** | 1 |
| Đi bộ teleop (`teleop_policy`) | **R2+X** | T |
| Nhanh / chậm | **R2+Lên** / **R2+Xuống** | Tab |
| Tiến–lùi | stick trái ↑↓ | W / S |
| Sang ngang | stick trái ←→ | A / D |
| Xoay | stick phải ←→ | Q / E |
| Reset policy | — | R |

Đang đi mà bấm chế độ kia: robot dừng chân, thu tay rồi mới đổi. Bấm lại chế độ đang chạy để huỷ việc đổi.

## 3. R1 — nhảy (từ R2+A hoặc R2+X; xong tự về chế độ cũ)

| Slot | R3 | Bàn phím | Điệu hiện tại |
| --- | --- | --- | --- |
| 1 | **R1+Lên** | 2 | xexe |
| 2 | **R1+Phải** | 3 | pokemon |
| 3 | **R1+Xuống** | 4 | doremon |
| 4 | **R1+Trái** | 5 | nhảy ngắn |
| 5 | **R1+Y** | 6 | moonwalk (meta) |
| 6 | **R1+B** | 7 | moonwalk (gốc) |
| 7 | **R1+A** | 8 | roll xexe |

Huỷ điệu: **L2+Lên**.

## 4. Nút trần — động tác tay (double, bấm lại để thu tay)

| Double | Động tác |
| --- | --- |
| **Lên** | vẫy tay |
| **Xuống** | bắt tay |
| **Trái** | nắm tay ăn mừng |
| **Phải** | đưa quà |
| **A** | bật/tắt voice rảnh tay (không phải động tác) |
| **B** | trái tim |
| **X** | chéo tay ngẩu lời (giữ 7 s) |
| **Y** | đấm tay lên trời |

## 5. Nút trần — teleop

| Việc | Phím |
| --- | --- |
| Cấp / thu quyền teleop | **START** (một lần, ở R2+X hoặc zero-torque; ở R2+A bị từ chối, nghe âm "tắt teleop") |
| Quest: tay + đầu chạy theo | giữ **cò phải** Quest (deadman) |
| Quest: đi bằng cần | cần trái = tiến/lùi + ngang, cần phải ←→ = xoay (khi đang giữ cò) |
| Quest: đổi passthrough ↔ camera robot | **A** trên tay cầm phải Quest |
| Kết thúc bình thường | nhả cò phải → **START** |

Thứ tự ưu tiên tay: **Quest (START + cò) > tìm vật (R2+A, không cần START) > động tác tay**.

**START bật thì tìm/chỉ và đi tới bằng giọng nói bị từ chối** (robot nói "nhấn START để tắt điều khiển bằng kính").
Nhấn START lần nữa để tắt là dùng lại được ngay; service teleop cứ chạy nền, không cần dừng.

## 6. Voice

| Việc | Phím |
| --- | --- |
| Nói (push-to-talk) | giữ **SELECT**, nói, nhả |
| Ngắt lượt robot đang nói | double **SELECT** |
| Rảnh tay (auto) bật/tắt | double **F1** (tắt giữa câu thì robot chốt và trả lời phần đã nghe). Double **A** không phải phím này: nó bật/tắt cử chỉ tay tự động khi robot nói |
| Đổi mic (mic ngoài ↔ mic thân robot) | **F2** (một lần) |
| Bật/tắt chế độ preset | giữ riêng **L1** 3 s |
| Phát preset | giữ **L1** + Lên / Phải / Xuống / Trái |

## Trình tự chuẩn

Treo/đỡ robot → bật nguồn → **L2+R2** → giữ **R1+R2** → **L2+Lên** → đặt xuống đất → **R2+A** (tìm vật) hoặc **R2+X** → (**START** nếu dùng teleop, chỉ ở R2+X) → điệu / động tác / tìm vật → **L2+Trái** khi xong.
Luôn có người giữ E-stop (**L2+B**).
