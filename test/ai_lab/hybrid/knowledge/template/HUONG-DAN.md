# Điền thông tin sự kiện cho robot

Dành cho người phụ trách sự kiện. Robot chỉ nói những gì có trong bảng này. Ô nào chưa chắc thì xóa cả dòng, robot sẽ trả lời là chưa có thông tin.

## 1. Điền bảng

Mở `mau-su-kien.csv` bằng Excel hoặc Google Sheets. Mỗi dòng là một thông tin.

| Cột | Cách điền |
|---|---|
| `key` | Tên ngắn không dấu, không trùng nhau, ví dụ `price-milk`. Có thể thêm dòng `price-2`, `promo-2`. |
| `topic` | Giữ nguyên. Dòng mới chọn một trong: name, organizers, place, time, price, promotion, products, programme, contact, rules. |
| `questions` | Vài cách khách hay hỏi, cách nhau bằng dấu `\|`. Thay chỗ trong ngoặc bằng tên thật. |
| `text` | Câu robot sẽ nói nguyên văn. Một hoặc hai câu ngắn, tối đa 240 ký tự. Ghi rõ đơn vị, ví dụ "199.000 đồng", "9 giờ sáng". |
| `source` | Ai xác nhận và ngày nào, ví dụ "Chị Lan, ban tổ chức, 05/01". |
| `ends` | Để trống nếu thông tin đúng tới hết sự kiện. Nếu hết hạn sớm hơn, ghi dạng `2027-01-20T21:00:00+07:00`. |

Cần có thêm ngoài bảng: tên sự kiện, giờ bắt đầu và giờ kết thúc của cả sự kiện.

Xóa các dòng chưa có thông tin. Lưu dạng **CSV UTF-8**. Dòng còn để trống sẽ bị từ chối và báo số dòng.

## 2. Nạp vào kho

Chạy trên `train`, trong thư mục `test/ai_lab/hybrid` của nhánh `local/hb-KB002`:

```bash
python knowledge_import.py mau-su-kien.csv --event ten-su-kien --name "Tên đầy đủ của sự kiện" \
    --starts 2027-01-10T08:00:00+07:00 --ends 2027-01-20T21:00:00+07:00 \
    --out knowledge/events/ten-su-kien.json
```

Tệp tạo ra ở trạng thái `draft`, robot chưa dùng được.

## 3. Duyệt

1. Đọc lại từng câu trong tệp `.json`.
2. Thêm tên gọi khác khách hay dùng vào `aliases`, ví dụ `["hội sách"]`.
3. Đổi `"status": "draft"` thành `"status": "approved"`.

## 4. Bật sự kiện

```python
store = Knowledge(Library(), ledger, time.time)
store.activate(["ten-su-kien"])                   # có thể bật nhiều sự kiện cùng lúc
store.deactivate()                                # tắt, robot không nói về sự kiện nữa
```

Sự kiện chưa duyệt, chưa tới ngày hoặc đã hết hạn sẽ không bật được. Khi sửa thông tin, tăng số `version`.

Hiện việc bật nằm trong mã của bản lab. Bản robot chưa nối với kho này.
