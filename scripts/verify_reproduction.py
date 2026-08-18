"""Verify the real FastMCP registry without connecting to external services."""

import asyncio
import sys
from pathlib import Path


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPOSITORY_ROOT))

import mcp_server  # noqa: E402


EXPECTED_TOOLS = {
    "create_mail_draft",
    "create_meeting",
    "list_emails",
    "list_meetings",
    "search_mail",
    "summary_yesterday",
    "todo_emails",
}
FORBIDDEN_ARGUMENTS = {
    "ctx",
    "landid",
    "mailbox",
    "password",
    "x_email",
    "x_encrypted_password",
    "x_lanid",
}


async def verify() -> None:
    tools = await mcp_server.mcp.get_tools()
    actual_tools = set(tools)
    if actual_tools != EXPECTED_TOOLS:
        raise RuntimeError(
            f"Unexpected MCP tools: expected={sorted(EXPECTED_TOOLS)}, "
            f"actual={sorted(actual_tools)}"
        )

    for name, tool in tools.items():
        properties = set(tool.parameters.get("properties", {}))
        leaked = properties & FORBIDDEN_ARGUMENTS
        if leaked:
            raise RuntimeError(f"{name} exposes forbidden arguments: {sorted(leaked)}")

    print("REPRODUCTION_OK")
    print("TOOL_COUNT=7")
    print("TOOLS=" + ",".join(sorted(actual_tools)))


if __name__ == "__main__":
    asyncio.run(verify())
