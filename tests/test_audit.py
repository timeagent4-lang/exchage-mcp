import asyncio
import json
from types import SimpleNamespace

import pytest
from fastmcp.tools.tool import ToolResult

from utils.audit import ToolAuditMiddleware, summarize_arguments


def test_search_summary_keeps_full_query():
    requester, summary = summarize_arguments(
        "search_mail",
        {
            "params": {
                "lanid": "user01",
                "name": "张三",
                "query": "项目验收\n第二行",
                "limit": 10,
            }
        },
    )
    assert requester == {"lanid": "user01", "name": "张三"}
    assert summary == {"query": "项目验收\n第二行", "limit": 10}


def test_draft_summary_does_not_include_content_or_addresses():
    _, summary = summarize_arguments(
        "create_mail_draft",
        {
            "params": {
                "lanid": "user01",
                "name": "张三",
                "subject": "secret subject",
                "body": "secret body",
                "to_emails": "one@example.com;two@example.com",
            }
        },
    )
    assert summary == {
        "subject_length": 14,
        "body_length": 11,
        "recipient_count": 2,
    }
    assert "secret" not in json.dumps(summary)
    assert "@example.com" not in json.dumps(summary)


def _middleware_context(tool_name, arguments):
    state = {}
    fastmcp_context = SimpleNamespace(
        set_state=lambda key, value: state.__setitem__(key, value),
        get_state=lambda key: state.get(key),
    )
    context = SimpleNamespace(
        message=SimpleNamespace(name=tool_name, arguments=arguments),
        fastmcp_context=fastmcp_context,
    )
    return context, fastmcp_context


def test_middleware_emits_one_terminal_json_record():
    messages = []

    class ListLogger:
        def info(self, message):
            messages.append(message)

    context, fastmcp_context = _middleware_context(
        "list_emails",
        {"params": {"lanid": "user01", "name": "张三"}},
    )

    async def call_next(_context):
        fastmcp_context.set_state(
            "mail_mcp.identity_assurance",
            "oa_name_match",
        )
        return ToolResult(structured_content={"results": []})

    async def run_case():
        middleware = ToolAuditMiddleware(logger=ListLogger())
        await middleware.on_call_tool(context, call_next)

    asyncio.run(run_case())

    assert len(messages) == 1
    record = json.loads(messages[0])
    assert record["tool"] == "list_emails"
    assert record["identity_assurance"] == "oa_name_match"
    assert record["status"] == "success"
    assert record["result_count"] == 0


def test_middleware_classifies_identity_rejection_without_logging_result_text():
    messages = []

    class ListLogger:
        def info(self, message):
            messages.append(message)

    context, fastmcp_context = _middleware_context(
        "list_emails",
        {"params": {"lanid": "user01", "name": "张三"}},
    )

    async def call_next(_context):
        fastmcp_context.set_state(
            "mail_mcp.identity_assurance",
            "oa_name_mismatch",
        )
        return ToolResult(
            structured_content={
                "ok": False,
                "error_code": "IDENTITY_NAME_MISMATCH",
                "message": "secret OA response",
            }
        )

    async def run_case():
        middleware = ToolAuditMiddleware(logger=ListLogger())
        await middleware.on_call_tool(context, call_next)

    asyncio.run(run_case())

    assert len(messages) == 1
    record = json.loads(messages[0])
    assert record["status"] == "rejected"
    assert record["error_code"] == "IDENTITY_NAME_MISMATCH"
    assert "secret OA response" not in messages[0]


def test_middleware_logs_sanitized_terminal_record_when_tool_raises():
    messages = []

    class ListLogger:
        def info(self, message):
            messages.append(message)

    context, _ = _middleware_context(
        "list_emails",
        {"params": {"lanid": "user01", "name": "张三"}},
    )

    async def call_next(_context):
        raise RuntimeError("secret token value")

    async def run_case():
        middleware = ToolAuditMiddleware(logger=ListLogger())
        with pytest.raises(RuntimeError, match="secret token value"):
            await middleware.on_call_tool(context, call_next)

    asyncio.run(run_case())

    assert len(messages) == 1
    record = json.loads(messages[0])
    assert record["status"] == "error"
    assert record["error_code"] == "TOOL_CALL_ERROR"
    assert "secret token value" not in messages[0]


@pytest.mark.parametrize(
    ("tool_name", "arguments"),
    [
        (
            "unknown\u0085tool\u2028name\u2029end",
            {
                "params": {
                    "lanid": "user\u008501\u2028x\u2029y",
                    "name": "张\u0085三\u2028甲\u2029乙",
                }
            },
        ),
        (
            "search_mail",
            {
                "params": {
                    "lanid": "user01",
                    "name": "张三",
                    "query": "项目\u0085验收\u2028第二\u2029行",
                    "limit": 10,
                }
            },
        ),
    ],
)
def test_middleware_escapes_unicode_line_separators(tool_name, arguments):
    messages = []

    class ListLogger:
        def info(self, message):
            messages.append(message)

    context, _ = _middleware_context(tool_name, arguments)

    async def call_next(_context):
        return ToolResult(structured_content={"results": []})

    async def run_case():
        middleware = ToolAuditMiddleware(logger=ListLogger())
        await middleware.on_call_tool(context, call_next)

    asyncio.run(run_case())

    assert len(messages) == 1
    assert len(messages[0].splitlines()) == 1
    record = json.loads(messages[0])
    assert record["tool"] == tool_name
    assert record["lanid"] == arguments["params"]["lanid"]
    assert record["name"] == arguments["params"]["name"]
    if tool_name == "search_mail":
        assert record["input_summary"]["query"] == arguments["params"]["query"]
