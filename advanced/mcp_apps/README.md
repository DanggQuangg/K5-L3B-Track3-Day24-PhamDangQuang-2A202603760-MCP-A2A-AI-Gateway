# MCP Apps · Case review

Từ gốc repo, sau khi có `outputs/` và `traces/trace.jsonl`:

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[dev,advanced]"
.\.venv\Scripts\python.exe -m advanced.mcp_apps.server
```

Lệnh cuối khởi động MCP server qua stdio cho host hỗ trợ MCP Apps. Server đăng ký
`ui://case-review/review.html` và dùng metadata MCP của SDK 2.3.0. Host mẫu chạy trên loopback:

```powershell
.\.venv\Scripts\python.exe -m uvicorn advanced.mcp_apps.host:app --port 8027
```

Mở `http://127.0.0.1:8027/`, duyệt các case 007, 021 và 045, rồi chọn **Flag case** trên case cần xem lại.
Các cờ được lưu cục bộ trong `review/flags.jsonl`. Host gọi tool qua MCP client in-process. Iframe
thực hiện bắt tay và trao đổi JSON-RPC với host. Tiến trình demo dùng một worker.

Kiểm thử:

```powershell
.\.venv\Scripts\python.exe -m pytest -q advanced/mcp_apps
```

![Case review](demo.png)
