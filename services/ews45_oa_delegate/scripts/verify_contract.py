"""Read-only offline delivery manifest. Never loads deployment .env or connects."""

import hashlib
import json
import sys
from importlib.metadata import version
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ews_oa.dispatch import handler_for  # noqa: E402
from ews_oa.registry import public_tools  # noqa: E402


def main():
    tools = public_tools()
    assert len(tools) == 28 and len({t["name"] for t in tools}) == 28
    for tool in tools:
        params = tool["inputSchema"]["properties"]["params"]
        assert {"lanid", "name"} <= set(params["required"])
        assert params["additionalProperties"] is False
        assert handler_for(None, tool["name"]).__module__.startswith("ews_oa.")
    report = {
        "TOOL_COUNT": len(tools),
        "upstream_commit": "d34f69f148c9e67f8324f84add0f803c516fecf6",
        "source_version": "4.5.0a1",
        "versions": {p: version(p) for p in ("exchangelib", "mcp", "starlette", "pydantic")},
        "tools": [t["name"] for t in tools],
        "schema_sha256": hashlib.sha256(json.dumps(tools, sort_keys=True).encode()).hexdigest(),
        "adapter_sha256": {
            str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted((ROOT / "ews_oa").glob("*.py"))
        },
        "verification": {
            "contract": "offline passed",
            "live_OA": "not run",
            "live_Exchange": "not run",
            "production_deployment": "not performed",
        },
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
