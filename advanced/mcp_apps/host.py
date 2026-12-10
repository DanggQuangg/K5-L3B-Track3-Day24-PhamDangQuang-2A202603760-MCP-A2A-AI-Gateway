"""Local MCP Apps host for a reproducible browser demo."""

from pathlib import Path

from mcp import Client
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse
from starlette.routing import Route

from .server import UI_URI, build_server

server = build_server(Path.cwd())


async def index(request: Request) -> FileResponse:
    return FileResponse(Path(__file__).with_name("host.html"))


async def app_resource(request: Request) -> HTMLResponse:
    async with Client(server) as client:
        resource = (await client.read_resource(UI_URI)).contents[0]
    return HTMLResponse(resource.text, headers={"Cache-Control": "no-store"})


async def call_tool(request: Request) -> JSONResponse:
    tool = request.path_params["tool"]
    if tool not in {"review_case", "list_cases", "flag_case"}:
        return JSONResponse({"error": "Unsupported host tool"}, status_code=404)
    if request.headers.get("content-type") != "application/json":
        return JSONResponse({"error": "Expected JSON"}, status_code=415)
    async with Client(server) as client:
        response = await client.call_tool(tool, arguments=await request.json())
    if response.is_error:
        return JSONResponse({"error": response.content[0].text}, status_code=400)
    return JSONResponse(
        {
            "structuredContent": response.structured_content,
            "content": [item.model_dump(mode="json") for item in response.content],
        }
    )


app = Starlette(
    routes=[
        Route("/", index),
        Route("/app", app_resource),
        Route("/tools/{tool}", call_tool, methods=["POST"]),
    ]
)
