# Sổ kiểm thử

Chưa chạy trên train hoặc R1. Mẫu dưới chưa phải kết quả. Mỗi dòng chỉ báo một loại bằng chứng. Nếu có lỗi ghi thêm dòng mới khi thử lại cùng seed.

| Run ID | Thẻ | SHA | Lớp | Suite | Collected / pass / fail / skip | Kết luận | Lý do |
|---|---|---|---|---|---|---|---|
| — | A05 | — | CPU | baseline | — | NOT_RUN | Chưa khởi động phiên train |
| — | H03 | — | R1 | audio thực | — | BLOCKED | Chưa có robot |

## Bằng chứng tối thiểu cho mỗi run

```text
ID / UTC / card / base SHA / candidate SHA / resolved config hash
Class = harness | source+mock | local-real | provider-live | simulation | hardware
Command + cwd relative / version / artifact ID / seed / dataset hash / clock
Case set / scheduled / attempted / success / timeout / interrupted / missing / wrong
Exit / collected / passed / failed / skipped and reasons / expected vs actual
P50, P95, P99 (ms, n) / success fraction / paired delta / quality and uncertainty
Warm-up / cold / network / CPU RSS / GPU peak / enforcement type
Known gap or new regression / first bad event / reproduction / rollback result
Reviewer / verdict / excluded claims / next action
```

### Đối chiếu trước khi chốt

- [ ] Phân biệt test không chạy, không thu được test và test fail. Không thay null bằng zero.
- [ ] Cùng dữ liệu và điều kiện. Báo số lượt không khớp giữa A/B. Không gộp cache hit với cache miss nếu chưa có tỷ lệ thực.
- [ ] Báo cả lỗi cũ và lỗi mới. Không sửa test gốc chỉ để xanh. Đối chiếu evidence từ assistant/VALIDATION.md ở SHA tương ứng.
- [ ] Nếu có đổi behavior, link ID yêu cầu, kiểm mock, rollback và mức chưa thử. Định nghĩa trong [giao thức](03_BENCHMARK_PROTOCOL.md).
- [ ] Rà soát secret và quyền dữ liệu trước khi đưa summary vào Git.
