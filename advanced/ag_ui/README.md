# AG-UI · Live investigation

Từ gốc repo, dùng hai terminal:

```powershell
.\.venv\Scripts\day24.exe mock-server --port 8025 --fault-rate 0.05 --audit mock-data/agui-audit.jsonl
```

```powershell
$env:MCP_ENDPOINT = "http://127.0.0.1:8025/mcp"
.\.venv\Scripts\python.exe -m uvicorn advanced.ag_ui.server:app --port 8026
```

Mở `http://127.0.0.1:8026/`, điều tra một case rồi hỏi **How much is the refund?**. Khi mock server
tiêm lỗi có thể retry, timeline cập nhật số retry cạnh tool tương ứng và trên bộ đếm. Vì lỗi được
lấy mẫu ngẫu nhiên, có thể cần điều tra lại vài lần để quan sát retry. Mỗi lần điều tra ghi một
trace riêng trong `traces/agui/`. Chat đọc output của thread đang mở và lưu trong bộ nhớ tiến
trình. SSE dùng EventEncoder của AG-UI SDK.

Kiểm thử:

```powershell
.\.venv\Scripts\python.exe -m pytest -q advanced/ag_ui
```

![Timeline, retry và chat](demo.png)
