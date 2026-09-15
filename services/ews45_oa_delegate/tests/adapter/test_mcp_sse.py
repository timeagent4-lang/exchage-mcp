import asyncio
import socket

import httpx
import pytest
import uvicorn
from mcp import ClientSession
from mcp.client.sse import sse_client
from test_runtime import config

from ews_oa.errors import AdapterError
from ews_oa.identity import Identity
from ews_oa.runtime import Runtime
from ews_oa.server import create_sse_app


@pytest.mark.asyncio
async def test_real_sse_discovery_oa_failure_and_preview(tmp_path, monkeypatch):
    import ews_oa.dispatch as dispatch

    runtime = Runtime(config(tmp_path, send_enabled=True))
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(
            create_sse_app(runtime),
            host="127.0.0.1",
            port=port,
            log_level="critical",
            access_log=False,
        )
    )
    task = asyncio.create_task(server.serve(sockets=[sock]))
    try:
        for _ in range(100):
            if server.started:
                break
            await asyncio.sleep(0.02)
        assert server.started
        async with httpx.AsyncClient(trust_env=False) as http:
            assert (await http.get(f"http://127.0.0.1:{port}/healthz")).json() == {"status": "ok"}
            async with http.stream(
                "GET", f"http://127.0.0.1:{port}/sse", headers={"Host": "evil.example"}
            ) as response:
                assert response.status_code in (400, 403, 421), response.request.headers
            async with http.stream(
                "GET", f"http://127.0.0.1:{port}/sse", headers={"Origin": "https://evil.example"}
            ) as response:
                assert response.status_code == 403
        async with sse_client(f"http://127.0.0.1:{port}/sse") as streams:
            async with ClientSession(*streams) as client:
                await client.initialize()
                listing = await client.list_tools()
                assert len(listing.tools) == 28

                def reject(*args):
                    raise AdapterError("IDENTITY_NAME_MISMATCH", "identity")

                monkeypatch.setattr(dispatch, "resolve_identity", reject)
                failed = await client.call_tool(
                    "get_message", {"params": {"lanid": "U1", "name": "Test", "id": "raw"}}
                )
                assert (
                    failed.isError and failed.structuredContent["code"] == "IDENTITY_NAME_MISMATCH"
                )
                assert runtime.entries == {}
                monkeypatch.setattr(
                    dispatch, "resolve_identity", lambda *a: Identity("U1", "Test", "a@example.com")
                )

                async def snap(*args):
                    return {"targets": ["draft1"], "versions": {}, "content": {}, "preview": {}}

                monkeypatch.setattr(dispatch, "snapshot", snap)
                preview = await client.call_tool(
                    "send_draft", {"params": {"lanid": "U1", "name": "Test", "draft_id": "draft1"}}
                )
                assert not preview.isError and preview.structuredContent["status"] == "preview"
                assert (
                    runtime.entries[
                        Identity("U1", "Test", "a@example.com").mailbox_key
                    ].context.gateway._account
                    is None
                )
    finally:
        server.should_exit = True
        await asyncio.wait_for(task, 5)
        sock.close()
