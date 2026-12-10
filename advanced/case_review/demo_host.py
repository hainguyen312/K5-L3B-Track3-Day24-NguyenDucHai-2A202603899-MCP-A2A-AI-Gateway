"""Minimal MCP Apps host for the demo (stands in for ext-apps `examples/basic-host`).

The browser page plays the host: it renders the `ui://` resource in a sandboxed iframe
(`sandbox="allow-scripts"`, no same-origin), answers `ui/initialize`, pushes
`ui/notifications/tool-input` / `tool-result`, proxies the view's `tools/call` and resizes the
iframe on `ui/notifications/size-changed`. The Python side is a thin bridge to the
`case-review` MCP server through an in-process `mcp.Client`.

Run (from `advanced/`): ``python -m case_review.demo_host --root .. --port 8030``
"""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from mcp import Client
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse
from starlette.routing import Route

from .server import UI_URI, build_server

HOST_HTML = Path(__file__).with_name("demo_host.html")


def build_app(root: Path) -> Starlette:
    server = build_server(root)
    visibility: dict[str, list[str]] = {}

    async def tools_visibility() -> dict[str, list[str]]:
        if not visibility:
            async with Client(server) as client:
                for tool in (await client.list_tools()).tools:
                    ui = (tool.meta or {}).get("ui", {})
                    visibility[tool.name] = ui.get("visibility", ["model", "app"])
        return visibility

    async def index(_: Request) -> HTMLResponse:
        return HTMLResponse(HOST_HTML.read_text(encoding="utf-8"))

    async def resource(_: Request) -> JSONResponse:
        async with Client(server) as client:
            contents = (await client.read_resource(UI_URI)).contents[0]
        return JSONResponse({"uri": UI_URI, "mimeType": contents.mime_type, "text": contents.text})

    async def call(request: Request) -> JSONResponse:
        body: dict[str, Any] = await request.json()
        name, caller = body.get("name"), body.get("caller", "model")
        allowed = (await tools_visibility()).get(name)
        if allowed is None or caller not in allowed:
            # e.g. the model may not call flag_case; only the human, through the view, can.
            message = f"{name!r} is not visible to {caller!r}"
            return JSONResponse({"error": message}, status_code=403)
        async with Client(server) as client:
            result = await client.call_tool(name, body.get("arguments") or {})
        return JSONResponse(result.model_dump(by_alias=True, mode="json", exclude_none=True))

    return Starlette(routes=[
        Route("/", index),
        Route("/api/resource", resource),
        Route("/api/call", call, methods=["POST"]),
    ])


def main() -> None:
    parser = argparse.ArgumentParser(description="demo MCP Apps host for case-review")
    parser.add_argument("--root", default="..", help="day24 repository root")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8030)
    args = parser.parse_args()
    import uvicorn

    print(f"Demo host: http://{args.host}:{args.port}/")
    uvicorn.run(build_app(Path(args.root)), host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
