import subprocess
import sys
from pathlib import Path


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]


def test_real_fastmcp_schema_nests_every_input_under_params():
    probe = """
import asyncio
import mcp_server

async def main():
    tools = await mcp_server.mcp.get_tools()
    for tool in tools.values():
        properties = tool.parameters["properties"]
        assert set(properties) == {"params"}
        params_schema = properties["params"]
        assert params_schema["type"] == "object"
        assert set(params_schema["required"]) >= {"lanid", "user_name"}

asyncio.run(main())
"""
    completed = subprocess.run(
        [sys.executable, "-c", probe],
        cwd=REPOSITORY_ROOT,
        text=True,
        capture_output=True,
    )

    assert completed.returncode == 0, completed.stdout + completed.stderr
