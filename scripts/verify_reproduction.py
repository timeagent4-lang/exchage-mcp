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
FORBIDDEN_IDENTITY_FIELDS = {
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
        properties = tool.parameters.get("properties", {})
        if set(properties) != {"params"}:
            raise RuntimeError(
                f"{name} must expose only params: {sorted(properties)}"
            )

        params_schema = properties["params"]
        if params_schema.get("type") != "object":
            raise RuntimeError(f"{name}.params must be an object")

        required = set(params_schema.get("required", []))
        if not {"lanid", "user_name"}.issubset(required):
            raise RuntimeError(
                f"{name}.params must require lanid and user_name"
            )

        nested_properties = set(params_schema.get("properties", {}))
        leaked = nested_properties & FORBIDDEN_IDENTITY_FIELDS
        if leaked:
            raise RuntimeError(
                f"{name}.params exposes forbidden fields: {sorted(leaked)}"
            )

    print("REPRODUCTION_OK")
    print("PARAMS_SCHEMA_OK")
    print("TOOL_COUNT=7")
    print("TOOLS=" + ",".join(sorted(actual_tools)))


if __name__ == "__main__":
    asyncio.run(verify())
