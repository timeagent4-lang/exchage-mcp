"""Verify the real FastMCP registry without connecting to external services."""

import asyncio
import sys
from pathlib import Path


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPOSITORY_ROOT))

import mcp_server  # noqa: E402


EXPECTED_TOOLS = {
    "cancel_event",
    "create_mail_draft",
    "create_meeting",
    "delete_draft",
    "delete_messages",
    "get_attachment",
    "get_event",
    "get_mailbox_overview",
    "get_message",
    "get_thread",
    "list_emails",
    "list_folders",
    "list_meetings",
    "move_messages",
    "respond_to_event",
    "search_mail",
    "send_draft",
    "update_draft",
    "update_event",
    "update_messages",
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


def _verify_tool_schemas(tools) -> None:
    for name, tool in tools.items():
        parameters = tool.parameters
        properties = parameters.get("properties", {})
        if set(properties) != {"params"}:
            raise RuntimeError(
                f"{name} top-level properties must be only params: "
                f"{sorted(properties)}"
            )
        if parameters.get("required") != ["params"]:
            raise RuntimeError(f"{name} must require params")

        params_schema = properties["params"]
        params_properties = params_schema.get("properties", {})
        required = set(params_schema.get("required", []))
        if not {"lanid", "name"}.issubset(required):
            raise RuntimeError(
                f"{name} must require params.lanid and params.name"
            )

        leaked = FORBIDDEN_ARGUMENTS & set(params_properties)
        if leaked:
            raise RuntimeError(
                f"{name} exposes forbidden nested parameters: {sorted(leaked)}"
            )


async def verify() -> None:
    tools = await mcp_server.mcp.get_tools()
    actual_tools = set(tools)
    if actual_tools != EXPECTED_TOOLS:
        raise RuntimeError(
            f"Unexpected MCP tools: expected={sorted(EXPECTED_TOOLS)}, "
            f"actual={sorted(actual_tools)}"
        )

    _verify_tool_schemas(tools)

    print("REPRODUCTION_OK")
    print(f"TOOL_COUNT={len(actual_tools)}")
    print("TOOLS=" + ",".join(sorted(actual_tools)))


if __name__ == "__main__":
    asyncio.run(verify())
