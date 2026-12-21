# Checkpoint cho coordinator

**Mốc bàn giao tài liệu**. Nguồn đối chiếu `b1780e50cfe4bad711595c3e8c606ca920defcb6`. Lấy SHA commit tài liệu từ clone. Chưa xác nhận host train, GPU trống, quyền API, model hay robot. Chưa có phép đo nào thuộc kế hoạch này. A01 và A02 sẵn sàng để khảo sát khi vào phiên SSH hợp lệ. H01–H04 chờ phần cứng.

## Phiên đầu

- [x] Xác nhận branch, origin, tree sạch, HEAD (model/effort của worker chưa xác minh được, nên làm tuần tự) bằng [START_HERE](START_HERE.md).
- [x] Nhận A01 và A02 theo [bảng việc](TASK_BOARD.md). Chưa tải model.
- [x] Tạo run dir riêng sau khi kiểm dung lượng. Ghi dependencies thiếu và nhóm test không bị chặn.
- [x] Chốt contract A03, sau đó làm A04 và A05. Cập nhật sổ theo mẫu.

## Lịch sử đợt

Chỉ coordinator cập nhật. Dòng mới nhất cho cùng đợt và ID thay trạng thái cũ. Không ghi địa chỉ máy, tên người, PID hoặc secret. Sổ lease live nằm ngoài Git. Cập nhật cục bộ trong đợt, gom các thay đổi tài liệu thành checkpoint riêng để không trộn với patch.

| UTC | Đợt / ID | Trạng thái | Worker / model | Base → integrated | Contract | Run / kết quả | Tiếp theo |
|---|---|---|---|---|---|---|---|
| — | Bàn giao | DOCS_ONLY | — | b1780e5 → xem Git | v1 đề xuất | NOT_RUN | A01 + A02 |
| 2026-12-21 | P0 / A01 | PASS | coordinator | 45b1a91 | — | Bảng ánh xạ ở INTERFACES | A03 |
| 2026-12-21 | P0 / A02 | PASS | coordinator | 45b1a91 | — | Ubuntu 22.04 x86_64, 32 luồng, 60 GiB RAM, 2 GPU rảnh, còn 61 GB đĩa. Thiếu nvcc, rg, cross-compiler aarch64, gói onnx. Không có khóa API | A03 |
| 2026-12-21 | P0 / A03 | PASS | coordinator | 45b1a91 | v1 ánh xạ | Xem INTERFACES | A04 |
| 2026-12-21 | P0 / A04 | PASS | coordinator | 45b1a91 → f18a7bb | v1 | 18 ca: 14 PASS, 4 KNOWN_GAP; 6 lỗi cài cố ý đều bị bắt | A05 |
| 2026-12-21 | P0 / A05 | PASS | coordinator | f18a7bb | v1 | Lỗi có trước đã phân loại ở TEST_RESULTS. Độ trễ thật: null | V01, I01, L01, L02, S01 |
| 2026-12-21 | P1 / V01 | PASS | coordinator | f18a7bb → ca5efab | v1 | Marker nhả nút → PCM đầu, sửa p95. Chế độ auto chưa có mốc cuối lời | V02 |
| 2026-12-21 | P1 / V02 | PASS | coordinator | 772329c → xem Git | v1 | Chặn đổi giọng ở config, launcher (overlay) và lúc đang chạy. HB.md và README trong assistant/ còn mô tả hành vi cũ, chờ export | V03, I01, S01 |

## Mẫu chuyển phiên

```text
Milestone / branch / published SHA / integration SHA / dirty paths and owner
Cards accepted + evidence / running + lease file / blocked + exact reason
Model, effort, remaining quota if known / GPU slots and job recovery reference
Last reproducible command / first difference / next single action
Current contract and decision IDs / files not to touch / pending approvals
```

Khi quay lại, đối chiếu Git và job thật trước khi tiếp tục. Không tin tuyệt đối trạng thái đã ghi nếu checkout khác. Nếu đã có source mới, xác định test nào cần chạy lại. Không nạp mọi log vào prompt.
