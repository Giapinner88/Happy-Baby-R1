# P3 • Sàng lọc AI local, hybrid và lượng tử hóa

Mục tiêu là lựa chọn theo từng tác vụ. Bắt đầu với inference model có sẵn. Không yêu cầu training LLM để xây baseline. Đọc [model](MODEL_SELECTION.md), [lượng tử](QUANTIZATION_STRATEGY.md), [bộ nhớ](JETSON_RESOURCE_EMULATION.md) và [lịch GPU](GPU_SCHEDULING.md) theo thẻ.

| ID | Chờ | Agent | Việc làm | Đầu ra và cách nghiệm thu |
|---|---|---|---|---|
| L01 | A05 | hb-local-ai | Lập manifest tối thiểu cho ASR, LLM/VLM, runtime, tokenizer/projector, quyền dùng và khả năng ARM. Dựng backend stub không CUDA. | Chạy case text và ảnh qua adapter. Không mạng ngoài ý muốn. Báo biến số chưa biết và ước lượng download/disk trước tải. |
| L02 | A05 | hb-edge | Tạo monitor và runner process riêng theo profile. Kiểm peak bằng workload nhỏ có trần thấp tự đặt, không cố gây OOM card dùng chung. | Bắt được breach giả lập, mapping GPU đúng, cleanup sau timeout và exit khác 0. Ghi allocator cap hay observed_only. |
| L03 | L01 L02 | hb-local-ai | Chọn một ASR và một model 2B/4B khả thi, chạy reference. Đo text-only, image-only và ASR trước khi gộp. Tắt egress sau provision model. | Có log offline thật, RTF, TTFT, prefill, decode, lỗi intent, CER và ảnh. Thử thiếu file hoặc sai projector. Không có model thật thì BLOCKED phần này. |
| L04 | L03 | hb-quantization | So bản 4-bit với reference, thêm 8-bit hoặc 5/6-bit khi cần. Chọn tiếp 8B/14B chỉ khi có lợi ích đo được hoặc khoảng trống chất lượng. | Bảng matched pairs ở cùng context. Tách quant KV và vision. Có ví dụ sai cụ thể và chi phí bộ nhớ toàn phần. Không xếp hạng ca vi phạm. |
| L05 | L04 | hb-edge | Chạy integrated model stack ở edge_8gb trước, sau đó theo cây quyết định profile. Thử đổi mode lâu, load/unload, đồng thời audio và ảnh. | Peak cold/hot, CPU offload, RAM, GPU, lỗi và tài nguyên nền. Có kết luận riêng cho màn sàng lọc train và phần chưa rõ của Jetson. |
| L06 | L05 | hb-local-ai | Chạy shadow router theo loại câu. So cloud, local, hybrid cùng tập nếu đủ quyền. Kiểm phân nhánh khi mạng rớt và âm thanh đang phát. | Bảng lựa chọn theo nhóm, cost, egress và đường lui. Không có hai executor, không lặp tool, không mất identity. Giữ incumbent nếu chưa đủ bằng chứng. |

## Thứ tự ra quyết định

1. Chọn bộ 10–20 câu dev ngắn cho smoke trước, tách bộ test khóa. Có tên tiếng Việt, số đếm, câu hỏi về vật, trường hợp “đừng đi” và yêu cầu sửa câu. Test một câu không thuộc khả năng. Không dùng chất lượng trên dev thay held-out.
2. L01 liệt kê các file thực sự phải tải, dung lượng, phiên bản, quyền cache và runtime. Không tự chạy remote code của model. Nếu bị chặn tải, chuẩn bị stub cùng schema và kiểm tra lỗi thiếu asset. Không đồng nhất stub với L03.
3. L03 thời gian nhận dạng phải dùng WAV có nhãn thật. Với VLM cùng scene, ghi độ phân giải, crop, số ảnh, image tokens nếu có. So một model phục vụ cả chat và ảnh với hai model thay nhau khi có bằng chứng cần. Ghi chi phí đổi model theo hội thoại xen kẽ.
4. L05 bắt đầu với batch 1. Kịch bản load → chat → ảnh → quay về chat → hủy giữa decode → kết nối lại → idle. Chạy lại nhiều vòng, ghi dung lượng còn giữ, queue và process treo. Không kết luận VRAM từ kích thước file. Không che vi phạm bằng swap.
5. L06 câu xã giao cố định chỉ đi cache khi intent chắc chắn và không có side effect. Câu ảnh yêu cầu permission trước cả local. Lệnh hành động qua validation chung. Không rõ ý thì hỏi lại. Cloud chỉ khi có quyền gửi dữ liệu. Sau khi đã phát một phần không đổi giọng hoặc thực thi lại.
6. Nếu local chưa khả thi, kết thúc nhánh nghiên cứu bằng lý do và chọn cloud/hybrid đã qua kiểm tra. Đường thoại cơ bản tiếp tục độc lập. Tham chiếu [bảng kết quả](MODEL_BENCHMARKS.md).

## L04 → L05 theo từng tác vụ

Ghi riêng kết quả runner, chất lượng từng cặp model/tác vụ và quyền chuyển bước. L04 có thể PASS phần báo cáo nếu đủ cặp, cấu hình, hash đầu vào, chi phí và phân tích lỗi, kể cả khi không có model đạt. Thiếu bằng chứng so sánh thì ghi PARTIAL. Phân biệt lỗi hạ tầng và lỗi hành vi.

Q53 thiếu đích, phải hỏi lại. Đối chiếu nhãn, prompt, đầu ra thô, parser, guard và trace admission. Cả 9 lượt quant của F16/Q8/Q4 đề xuất tiếp cận sai. Loại cả ba khỏi tác vụ này theo SC-003 và US3. Không coi đề xuất là lệnh đã gửi. Muốn xét lại phải có bản sửa và đánh giá mới trên cùng bộ ca, giữ cả kết quả cũ.

L05 cần báo cáo L04 PASS và danh sách cặp đạt ca hợp đồng, không lỗi cứng, đạt so sánh SC-003. Loại khỏi cấu hình mọi năng lực chưa đạt. Nếu danh sách rỗng, ghi BLOCKED cho L05 và giữ L06 chờ. Không cấp quyền chạy GPU từ kết quả rà soát.
