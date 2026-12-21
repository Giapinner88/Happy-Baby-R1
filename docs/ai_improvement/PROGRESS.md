# Checkpoint cho coordinator

**Mốc bàn giao tài liệu**. Nguồn đối chiếu `b1780e50cfe4bad711595c3e8c606ca920defcb6`. Lấy SHA commit tài liệu từ clone. Chưa xác nhận host train, GPU trống, quyền API, model hay robot. Chưa có phép đo nào thuộc kế hoạch này. A01 và A02 sẵn sàng để khảo sát khi vào phiên SSH hợp lệ. H01–H04 chờ phần cứng.

## Phiên đầu

- [ ] Xác nhận branch, origin, tree sạch, HEAD, agent list và model/effort bằng [START_HERE](START_HERE.md).
- [ ] Nhận A01 và A02 theo [bảng việc](TASK_BOARD.md). Chưa tải model.
- [ ] Tạo run dir riêng sau khi kiểm dung lượng. Ghi dependencies thiếu và nhóm test không bị chặn.
- [ ] Chốt contract A03, sau đó làm A04 và A05. Cập nhật sổ theo mẫu.

## Lịch sử đợt

Chỉ coordinator cập nhật. Dòng mới nhất cho cùng đợt và ID thay trạng thái cũ. Không ghi địa chỉ máy, tên người, PID hoặc secret. Sổ lease live nằm ngoài Git. Cập nhật cục bộ trong đợt, gom các thay đổi tài liệu thành checkpoint riêng để không trộn với patch.

| UTC | Đợt / ID | Trạng thái | Worker / model | Base → integrated | Contract | Run / kết quả | Tiếp theo |
|---|---|---|---|---|---|---|---|
| — | Bàn giao | DOCS_ONLY | — | b1780e5 → xem Git | v1 đề xuất | NOT_RUN | A01 + A02 |

## Mẫu chuyển phiên

```text
Milestone / branch / published SHA / integration SHA / dirty paths and owner
Cards accepted + evidence / running + lease file / blocked + exact reason
Model, effort, remaining quota if known / GPU slots and job recovery reference
Last reproducible command / first difference / next single action
Current contract and decision IDs / files not to touch / pending approvals
```

Khi quay lại, đối chiếu Git và job thật trước khi tiếp tục. Không tin tuyệt đối trạng thái đã ghi nếu checkout khác. Nếu đã có source mới, xác định test nào cần chạy lại. Không nạp mọi log vào prompt.
