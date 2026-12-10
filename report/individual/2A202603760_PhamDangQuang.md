# Báo cáo Day 24 · Track 3 · Phạm Đăng Quang · 2A202603760

Fork: https://github.com/DanggQuangg/K5-L3B-Track3-Day24-PhamDangQuang-2A202603760-MCP-A2A-AI-Gateway

## 0. Dự đoán trước thí nghiệm

Giả thiết mỗi case thực hiện trung bình khoảng 4 lời gọi MCP và gateway có tối đa 3 lần thử. Với xác suất lỗi độc lập `p`, số retry kỳ vọng trên mỗi yêu cầu là `p + p²`, còn xác suất hết lượt là `p³`. Một case có thể dừng sớm khi nguồn bắt buộc hết lượt.

| Điều kiện | Dự đoán retries | Dự đoán fallback cases | Cơ chế |
|---|---:|---:|---|
| `fault=0` | 0 | 0 | Gateway không gặp lỗi 503 được tiêm. |
| `fault=0.05` | 21 | 0 | Khoảng 400 × (0,05 + 0,05²) lượt retry và xác suất cạn lượt thấp. |
| `fault=0.2` | 96 | 3 | Khoảng 400 × (0,2 + 0,2²) lượt retry. Một vài case có nguồn lỗi đủ 3 lần. |
