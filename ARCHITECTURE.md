# Kiến trúc Day 24 · Track 3

## 1. Luồng hệ thống

```text
Case CLI → Coordinator → Agent chuyên trách → ResilientGateway → MCP
                ↑              │                                  │
                └── handoff ───┴── evidence_ref ──────────────────┘
                ↓
             Verifier → Output JSON
                ↓
              Trace → day24 package → submission.zip
```

CLI xử lý 100 case của bộ phát hành `olist-v2` theo schema L3A. Coordinator dùng nội dung khiếu nại để chọn miền cần kiểm tra. Kết luận nghiệp vụ lấy từ dữ liệu và chính sách trả về qua MCP.

## 2. Quyền gọi tool theo vai trò

| Vai trò | Đầu vào | Tool được gọi | Kết quả bàn giao |
|---|---|---|---|
| Coordinator | Case và ID đơn được tham chiếu | — | Chọn nhánh điều tra và ghép kết quả cho verifier |
| Order/item | ID đơn hoặc seller trong phạm vi case | `get_order`, `get_order_items`, `get_seller` | Đơn tồn tại hoặc vắng mặt, trạng thái, item, seller, giá và phí giao |
| Payment | ID đơn đã tìm được | `get_payments` | Các capture, authorization, payment reference và số tiền thực thu |
| Shipment | ID đơn đã tìm được | `get_shipment` | Tracking, thời gian bàn giao, thời gian giao và hãng vận chuyển |
| Refund | ID đơn có khiếu nại về trạng thái hoàn tiền | `get_refunds` | Mã hoàn tiền, số tiền, trạng thái, hạn xử lý |
| Policy | Chủ đề từ nhánh điều tra hoặc xung đột | `get_policy` | Quy tắc tính hoàn, SLA và nguồn ưu tiên |
| Verifier | Bản nháp và các ref đã dùng | — | Chấp nhận hoặc chuyển sang xem xét thủ công |

## 3. Giao tiếp giữa các agent

Mỗi yêu cầu có `case_id`, tool và ID thực thể hoặc chủ đề. Kết quả có miền dữ liệu, dữ liệu và ref. Coordinator ghi `task_assigned` trước lời gọi. Agent ghi `tool_result_consumed` khi tiếp nhận evidence hợp lệ và `handoff` khi có kết quả, khi thực thể vắng mặt hoặc khi nguồn lỗi. Verifier ghi `verification_completed`. CLI ghi `case_received` và `case_finalized`.

Workflow duyệt các ID được tham chiếu để tìm một đơn duy nhất. Sau đó, trạng thái đơn và lời khiếu nại dẫn tới một nhánh kiểm tra. Ví dụ, hồ sơ hoàn tiền đang xử lý hoặc đã thất bại được phân tích trước khi áp dụng quy tắc hoàn tiền do hủy đơn. Mỗi nhánh chỉ gọi các nguồn cần để kết luận và kết thúc sau bước kiểm tra. Gateway quản lý thời gian chờ và số lần thử. Trace giữ mã quyết định và ref.

## 4. Vòng đời bằng chứng

MCP client kiểm schema của evidence. Agent đối chiếu domain và trường tương ứng với tham số truy vấn. Bản ghi `found=false` từ `get_order` chứng minh nguồn không tìm thấy đơn trong phạm vi case. Mỗi case có danh sách ref và tập thực thể riêng. Verifier kiểm các ID bị ảnh hưởng có liên kết với các bằng chứng đã nhận. Lệnh đóng gói đối chiếu ref với audit do server tạo. Cache định danh theo `case_id`, tool và arguments, sau đó được giải phóng khi CLI xử lý xong case.

## 5. Xử lý lỗi và xung đột

| Tình huống | Retry | Kết quả |
|---|---|---|
| Timeout, 429, 5xx và lỗi kết nối tạm thời | Tối đa 3 lần thử với backoff 0,5 giây, jitter 25% và timeout 60 giây mỗi lần | Lỗi `503 service unavailable, try again` cạn lượt tạo `GatewayError(transient)`. Agent ghi `SOURCE_UNAVAILABLE`, CLI tạo output thiếu bằng chứng và ghi `FALLBACK_TOOL_TRANSIENT`. |
| Entity vắng mặt | Không | Giữ ref do server cấp khi có `found=false`. Nếu MCP trả tool error `not_found`, gateway cache lỗi và CLI xử lý fallback. |
| MCP response sai schema hoặc dữ liệu sai phạm vi | Không | Gateway hạ cấp lỗi envelope. Agent bác dữ liệu sai domain hoặc sai ID với `INVALID_SOURCE_SCOPE`. |
| Ngày giao giữa order và tracking lệch nhau | Không | Agent policy truy vấn `data_sources`. Workflow dùng ngày giao từ shipment và ghi `PREFER_CARRIER_TRACKING` trong `data_conflicts`. |
| Dữ liệu chuyên trách chưa đủ hoặc bản nháp sai | Không | Verifier ghi lý do hạ cấp, giữ ref hợp lệ, đưa confidence về 0,2, đề xuất hoàn 0 BRL và chuyển xem xét thủ công. |
| LLM | Không dùng | Coordinator định tuyến bằng trạng thái nguồn và mẫu từ khóa. |

## 6. Invariant của verifier

Verifier kiểm schema và ràng buộc confidence, đối chiếu tập ref và thực thể với dữ liệu của case, xác minh seller chịu trách nhiệm thuộc danh sách seller bị ảnh hưởng, kiểm trạng thái yêu cầu hành động có hành động cụ thể, và kiểm `no_action` có số tiền hoàn bằng 0. Các khoản tiền dùng `Decimal` và làm tròn tới cent. Tổng dòng hoàn phải khớp `recommended_refund_brl`. Kết luận thiếu evidence dùng `needs_investigation`, confidence 0,2 và hoàn 0 BRL.

Với shipment, mốc giao đến khách được so theo ngày lịch. Mốc bàn giao dùng cả ngày, giờ và hạn muộn nhất của item. Với thanh toán, capture trùng phải cùng authorization và cùng số tiền. Capture hợp lệ được đối chiếu với giá hàng cộng freight. Với refund pending, thời điểm nhận khiếu nại được so với hạn của hồ sơ hoặc SLA từ policy.

## 7. Tái lập

Lần nộp dùng Python 3.11, MCP 2.3.0, httpx2 2.18.1, jsonschema 4.26.0 và AG-UI 1.0.0 cho bonus. Cài `.[dev,advanced]` trên CPU. CLI chạy tuần tự từng case và workflow gọi tuần tự trong từng case. Mock server lấy mẫu lỗi mỗi lần gọi. CLI không nhận tham số seed cho mock server nên các lần đo có thể khác nhau.

Khi kiểm tra lại gói trên Windows, dùng `git -c core.autocrlf=false clone` để giữ nguyên byte của `workflow.py`. Bộ kiểm đối chiếu SHA từ byte thực tế, gồm cả ký tự xuống dòng.

1. Chuẩn bị bộ Olist và release `day26-cases-v2.zip`, chạy `day24 build-world` và `day24 validate-inputs`.
2. Chạy `pytest -q` và `day24 simulate`.
3. Khởi động lại mock server cho mỗi mức 0, 0.05 và 0.2. Chạy `day24 run --note "fault=F"` với mức tương ứng.
4. Khởi động lại server với mức 0, chạy `day24 run --note "final"`, `day24 validate`, `day24 package` và `day24 verify --mssv 2A202603760`.
