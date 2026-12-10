# Báo cáo Day 24 · Track 3 · Phạm Đăng Quang · 2A202603760

Fork: https://github.com/DanggQuangg/K5-L3B-Track3-Day24-PhamDangQuang-2A202603760-MCP-A2A-AI-Gateway

## 0. Dự đoán trước thí nghiệm

Giả thiết mỗi case thực hiện trung bình khoảng 4 lời gọi MCP và gateway có tối đa 3 lần thử. Với xác suất lỗi độc lập `p`, số retry kỳ vọng trên mỗi yêu cầu là `p + p²`, còn xác suất hết lượt là `p³`. Một case có thể dừng sớm khi nguồn bắt buộc hết lượt.

| Điều kiện | Dự đoán retries | Dự đoán fallback cases | Cơ chế |
|---|---:|---:|---|
| `fault=0` | 0 | 0 | Gateway không gặp lỗi 503 được tiêm. |
| `fault=0.05` | 21 | 0 | Khoảng 400 × (0,05 + 0,05²) lượt retry và xác suất cạn lượt thấp. |
| `fault=0.2` | 96 | 3 | Khoảng 400 × (0,2 + 0,2²) lượt retry. Một vài case có nguồn lỗi đủ 3 lần. |

Commit dự đoán `4cebad9` lúc 22:45:50 (UTC+7). Dòng `fault=0` được ghi lúc 22:50:38 cùng ngày.

Ở `fault=0`, cả hai dự đoán đúng. Ở `fault=0.05`, dự đoán cao hơn thực tế 4 retry và đúng 0 fallback. Ở `fault=0.2`, dự đoán cao hơn thực tế 16 retry và thấp hơn 1 fallback. Baseline có 333 yêu cầu thay vì khoảng 400, do mỗi nhánh chỉ gọi các tool cần thiết. Với 333 yêu cầu, mô hình xác suất dự đoán khoảng 17,5 retry khi `p=0.05` và 79,9 retry khi `p=0.2`. Ca cạn lượt có thể làm workflow dừng sớm, và số ca cạn lượt thay đổi theo mẫu lỗi ngẫu nhiên.

## 1. Thí nghiệm độ bền

| Điều kiện | Workflow SHA | Requests | Server calls | Retries | Failures | Fallback cases |
|---|---|---:|---:|---:|---:|---:|
| `fault=0` | `da674812e782` | 333 | 333 | 0 | 0 | 0 |
| `fault=0.05` | `da674812e782` | 333 | 350 | 17 | 0 | 0 |
| `fault=0.2` | `da674812e782` | 328 | 408 | 80 | 4 | 4 |

Các số lấy từ [results/runs.csv](../../results/runs.csv). Hai dòng `dev` được dùng để kiểm schema rồi sửa ánh xạ timestamp của bản ghi order trong nhánh shipment. Ba lần chạy thí nghiệm dùng cùng mã workflow. Ở `fault=0.05`, 17 lượt thử lại khôi phục toàn bộ các yêu cầu gặp lỗi tạm thời. Ở `fault=0.2`, tổng số retry tăng lên 80 và 4 yêu cầu thất bại sau 3 lần thử. Mỗi retry phát sinh một lời gọi server. Chênh lệch giữa `server_calls` và `requests` lần lượt là 0, 17 và 80 ở ba mức lỗi. Cả ba lần chạy có 0 cache hit vì các nhánh tránh gọi trùng.

| Case fallback tại `fault=0.2` | Nguồn cạn lượt | Kết luận khi nguồn hoạt động ở `final` |
|---|---|---|
| `L3A_MOCK_016` | `get_order_items` | `payment_mismatch`, hoàn 26,88 BRL |
| `L3A_MOCK_079` | `get_order` | `insufficient_evidence`, có ref xác nhận đơn vắng mặt |
| `L3A_MOCK_084` | `get_order` | `unsupported_claim`, tracking cho thấy giao đúng hạn |
| `L3A_MOCK_090` | `get_order` | `refund_pending`, còn hạn SLA |

Ở `fault=0.2`, cả 4 case trên ra `insufficient_evidence`, confidence 0,2, hoàn 0 BRL và được chuyển xem xét thủ công. Lần `final` được chạy lại ở `fault=0` để đóng gói theo yêu cầu của đề. Lần này ghi 333 request, 0 retry và 0 fallback do lỗi gateway.

## 2. Naive so với resilient

Số liệu từ `day24 simulate` trên Python 3.11:

| Kịch bản | Naive | Lời gọi naive | Resilient | Lời gọi resilient | Retry | Dedup | Provider |
|---|---|---:|---|---:|---:|---:|---|
| `happy_path` | OK | 4 | OK | 4 | 0 | 0 | — |
| `transient_timeout` | CRASH | 2 | OK | 3 | 1 | 0 | — |
| `server_503_twice` | CRASH | 1 | OK | 4 | 2 | 0 | — |
| `hung_call` | OK | 2 | OK | 3 | 1 | 0 | — |
| `full_outage` | CRASH | 2 | FALLBACK | 4 | 2 | 0 | — |
| `not_found` | CRASH | 1 | FALLBACK | 1 | 0 | 0 | — |
| `bad_response` | CRASH | 2 | FALLBACK | 2 | 0 | 0 | — |
| `duplicate_calls` | OK | 5 | OK | 2 | 0 | 3 | — |
| `llm_primary_down` | CRASH | 1 | OK | 1 | 0 | 0 | secondary |
| `llm_bad_json` | CRASH | 1 | OK | 1 | 0 | 0 | secondary |
| `llm_all_down` | CRASH | 1 | FALLBACK | 1 | 0 | 0 | rule_fallback |

Trong `server_503_twice`, naive dừng ở lần gọi thứ nhất. Gateway nhận diện 503 là lỗi tạm thời và thử lại 2 lần. Kịch bản hoàn tất với 4 lời gọi tính cả bước sau khi nguồn khôi phục. Trong `duplicate_calls`, cache theo `case_id`, tool và arguments, cùng cơ chế gộp yêu cầu đang chạy, giảm số lời gọi từ 5 xuống 2.

## 3. Phân tích ba case

### 3.1 `L3A_MOCK_007` · Thiếu evidence

Khách nói đã trả tiền và chưa có phản hồi. Order agent gọi `get_order` với ID có trong input. Ref `ev_MOCK_8CfB7BoONMxSO2-_wHku8fw-xmTgdwKv` xác nhận `found=false`. Không có đơn để liên kết với khoản thanh toán. Verifier ghi `ORDER_NOT_FOUND`. Output là `insufficient_evidence`, confidence 0,20, hoàn 0 BRL và chuyển xem xét thủ công.

### 3.2 `L3A_MOCK_021` · Xung đột ngày giao

Khách báo trễ 22 ngày. Order agent lấy `get_order` (`ev_MOCK_pCXHX82tYvd7apogXFwuz6vKwemiSoAP`), ghi ngày giao 08/01/2018 và ngày hẹn 18/12/2017. Shipment agent dùng `get_shipment` (`ev_MOCK_lpCfhw53TyxePFQ8GDuduhSCf1HHciki`), ghi ngày giao 09/01/2018. Policy agent gọi `get_policy(data_sources)` (`ev_MOCK_WeaIcy6N5UblD9FSMA25q68f5Lbl9Mb8`) và chọn tracking của hãng vận chuyển. Khoảng trễ là 22 ngày theo ngày lịch.

Order agent gọi `get_order_items` (`ev_MOCK_1kUC2da0jT8HbaxsILUGUDhMDn7n-r_M`). Thời điểm bàn giao 29/11/2017 18:59:01 sớm hơn hạn 04/12/2017 03:31:44. Policy agent dùng `get_policy(late_delivery)` (`ev_MOCK_Q0p9vk6kvbAozrM8X19vekUmAEIiqHml`) để xác định hãng Loggi chịu trách nhiệm và hoàn toàn bộ 14,10 BRL phí giao. Output ghi `late_delivery_logistics`, confidence 0,98 và `data_conflicts` chọn shipment.

### 3.3 `L3A_MOCK_045` · Giới hạn của kết luận tracking

Khách nói chưa nhận hàng và yêu cầu hoàn tiền. Order agent dùng `get_order` (`ev_MOCK_VURstum9kZlCTQ2vm3GBPIW3C9ZM5072`), shipment agent dùng `get_shipment` (`ev_MOCK_pQUxFkbKojEggjqEWmzGKQQqU5qPlFaH`) và policy agent dùng `get_policy(late_delivery)` (`ev_MOCK_Llgu9OkclXh08MAySrouHanY6LCF5M1i`). Hai bản ghi đều ghi nhận giao ngày 16/03/2018, trước ngày hẹn 11/04/2018. Output trong lab là `unsupported_claim`, confidence 0,94, hoàn 0 BRL.

Điểm chưa chắc là trạng thái giao thành công không xác định danh tính người nhận. Với dữ liệu vận hành có nguồn xác nhận người nhận hoặc điểm giao, nên đối chiếu bằng chứng đó hoặc yêu cầu người vận hành xem xét khi trạng thái tracking và lời khách mâu thuẫn.

## 4. Giới hạn của mô phỏng

| Thành phần mô phỏng | Hệ quả |
|---|---|
| Dữ liệu Olist có bổ sung capture trùng, refund và xung đột | Kết luận kiểm tra được các mẫu bổ sung của bài. Tần suất 9 case capture trùng trên 100 case không dùng để ước lượng tỷ lệ lỗi thực tế. |
| Lời khiếu nại tiếng Anh sinh theo mẫu | Regex định tuyến bao phủ các mẫu đã phát hành. Khi câu chứa nhiều đòi hỏi hoặc dùng tiếng Việt, độ chính xác định tuyến cần được đo riêng. |
| Gateway local tiêm lỗi ngẫu nhiên theo lời gọi | 4 fallback trên 100 case ở `fault=0.2` chỉ phản ánh lần chạy này. Một sự cố theo cụm trên nhiều dịch vụ có thể tạo nhiều lần cạn retry liên tiếp. |
| Scorer so với ràng buộc của bộ case | Kết quả schema và provenance xác nhận khả năng nộp. Điểm nghiệp vụ cần scorer chính thức. Mức confidence là quy tắc kinh nghiệm, chưa được hiệu chỉnh trên dữ liệu độc lập. |

## 5. Ghi nhận hỗ trợ

OpenAI Codex hỗ trợ đọc đề, triển khai workflow và hai demo, chạy test/thí nghiệm, phân tích kết quả và soạn báo cáo. Tài liệu sử dụng gồm README, GUIDE, RULES, RUBRIC, contract công khai và tài liệu bonus của repo. Không có trao đổi với học viên khác trong quá trình này. Bản phát hành và bộ kiểm chỉ định L3A cho dữ liệu `olist-v2`; tên fork giữ nhãn lớp L3B.

## 6. Bonus

- **MCP Apps** có server và host mẫu tại [advanced/mcp_apps](../../advanced/mcp_apps/README.md). Demo duyệt 007, 045 và 021, rồi gắn cờ cho 021. Test client in-process kiểm tra metadata, ref thiếu liên kết, xác thực đầu vào và thao tác gắn cờ idempotent. [Ảnh demo MCP Apps](../../advanced/mcp_apps/demo.png).
- **AG-UI** tại [advanced/ag_ui](../../advanced/ag_ui/README.md). Demo dùng gateway ở `fault=0.05`, điều tra case 021, hiển thị 2 retry trên 5 yêu cầu MCP và trả lời câu hỏi số tiền hoàn với 14,10 BRL. Test kiểm thứ tự SSE, áp dụng state delta, hội thoại theo thread và luồng lỗi của solver. [Ảnh demo AG-UI](../../advanced/ag_ui/demo.png).
