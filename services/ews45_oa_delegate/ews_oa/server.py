"""Only the OA dispatcher is exposed over MCP/SSE."""

import json
from contextlib import asynccontextmanager

from mcp.server import Server
from mcp.server.sse import SseServerTransport
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import CallToolResult, TextContent, Tool, ToolAnnotations
from starlette.applications import Starlette
from starlette.responses import JSONResponse, Response
from starlette.routing import Mount, Route

from .dispatch import dispatch
from .registry import public_tools, specs


def build_mcp_server(runtime):
    server = Server("ews-oa-delegate")

    @server.list_tools()
    async def list_tools():
        definitions = specs()
        return [
            Tool(
                **row,
                annotations=ToolAnnotations(
                    readOnlyHint=definitions[row["name"]].side_effect_class == "read",
                    destructiveHint=definitions[row["name"]].side_effect_class != "read",
                    idempotentHint=definitions[row["name"]].side_effect_class == "read",
                    openWorldHint=True,
                ),
            )
            for row in public_tools()
        ]

    @server.call_tool(validate_input=False)
    async def call_tool(name, arguments):
        result = await dispatch(runtime, name, arguments)
        return CallToolResult(
            content=[TextContent(type="text", text=json.dumps(result, ensure_ascii=False))],
            structuredContent=result,
            isError=result.get("ok") is False,
        )

    return server


def create_sse_app(runtime):
    settings = runtime.settings
    security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=[x.strip() for x in settings.allowed_hosts.split(",") if x.strip()],
        allowed_origins=[x.strip() for x in settings.allowed_origins.split(",") if x.strip()],
    )
    transport = SseServerTransport(
        "/messages/", security_settings=security, max_request_body_size=1024 * 1024
    )
    server = build_mcp_server(runtime)
    sessions = 0

    async def sse(request):
        nonlocal sessions
        if sessions >= settings.max_sessions:
            return JSONResponse({"code": "BUSY"}, status_code=503)
        sessions += 1
        try:
            async with transport.connect_sse(request.scope, request.receive, request._send) as (
                read,
                write,
            ):
                await server.run(read, write, server.create_initialization_options())
        finally:
            sessions -= 1
        return Response()

    async def health(request):
        return JSONResponse({"status": "ok"})

    @asynccontextmanager
    async def lifespan(app):
        try:
            yield
        finally:
            await runtime.close()

    return Starlette(
        routes=[
            Route("/sse", sse),
            Mount("/messages/", app=transport.handle_post_message),
            Route("/healthz", health),
        ],
        lifespan=lifespan,
    )
