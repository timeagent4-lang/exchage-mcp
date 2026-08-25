import asyncio
from types import SimpleNamespace

import pytest


def test_reproduction_schema_requires_nested_requester_identity():
    from scripts.verify_reproduction import _verify_tool_schemas

    bad_tool = SimpleNamespace(
        parameters={
            "properties": {
                "params": {
                    "properties": {"lanid": {"type": "string"}},
                    "required": ["lanid"],
                    "type": "object",
                }
            },
            "required": ["params"],
            "type": "object",
        }
    )

    with pytest.raises(RuntimeError, match="params.lanid and params.name"):
        _verify_tool_schemas({"list_emails": bad_tool})


def test_task_augmented_tool_rejection_is_audited():
    from mcp import types
    from mcp.server.experimental.request_context import Experimental
    from mcp.server.lowlevel.server import request_ctx
    from mcp.shared.context import RequestContext

    import mcp_server

    messages = []

    class ListLogger:
        def info(self, message):
            messages.append(message)

    mcp_server.mcp.middleware[0].logger = ListLogger()
    task_metadata = types.TaskMetadata()
    request = types.CallToolRequest(
        params=types.CallToolRequestParams(
            name="list_emails",
            arguments={"params": {"lanid": "user01", "name": "张三"}},
            task=task_metadata,
        )
    )
    context = RequestContext(
        request_id=1,
        meta=None,
        session=SimpleNamespace(),
        lifespan_context=None,
        experimental=Experimental(task_metadata=task_metadata),
    )

    async def run_case():
        token = request_ctx.set(context)
        try:
            handler = mcp_server.mcp._mcp_server.request_handlers[
                types.CallToolRequest
            ]
            return await handler(request)
        finally:
            request_ctx.reset(token)

    result = asyncio.run(run_case())

    assert result.root.isError is True
    assert len(messages) == 1


def test_schema_rejected_tool_call_is_audited():
    import json

    from mcp import types

    import mcp_server

    messages = []

    class ListLogger:
        def info(self, message):
            messages.append(message)

    mcp_server.mcp.middleware[0].logger = ListLogger()
    request = types.CallToolRequest(
        params=types.CallToolRequestParams(
            name="list_emails",
            arguments={"params": {"lanid": "user01"}},
        )
    )

    async def run_case():
        handler = mcp_server.mcp._mcp_server.request_handlers[
            types.CallToolRequest
        ]
        return await handler(request)

    result = asyncio.run(run_case())

    assert result.root.isError is True
    assert len(messages) == 1
    record = json.loads(messages[0])
    assert record["tool"] == "list_emails"
    assert record["identity_assurance"] == "not_verified"
    assert record["status"] == "error"


def test_normal_tool_call_is_audited_once_with_identity_match(monkeypatch):
    import json

    from mcp import types
    from mcp.server.experimental.request_context import Experimental
    from mcp.server.lowlevel.server import request_ctx
    from mcp.shared.context import RequestContext

    import mcp_server

    messages = []

    class ListLogger:
        def info(self, message):
            messages.append(message)

    class MailClient:
        def get_emails(self, *args, **kwargs):
            return []

    mcp_server.mcp.middleware[0].logger = ListLogger()
    monkeypatch.setattr(
        mcp_server,
        "resolve_identity_by_lanid",
        lambda landid, expected_name: mcp_server.ResolvedIdentity(
            lanid=landid,
            requested_name=expected_name,
            oa_name=expected_name,
            email="user@example.com",
        ),
    )
    monkeypatch.setattr(
        mcp_server.OutlookConfig,
        "from_service_env",
        lambda email: SimpleNamespace(email=email),
    )
    monkeypatch.setattr(mcp_server, "OutlookClient", lambda config: MailClient())

    request = types.CallToolRequest(
        params=types.CallToolRequestParams(
            name="list_emails",
            arguments={
                "params": {
                    "lanid": "user01",
                    "name": "张三",
                }
            },
        )
    )
    context = RequestContext(
        request_id=2,
        meta=None,
        session=SimpleNamespace(),
        lifespan_context=None,
        experimental=Experimental(),
    )

    async def run_case():
        token = request_ctx.set(context)
        try:
            handler = mcp_server.mcp._mcp_server.request_handlers[
                types.CallToolRequest
            ]
            return await handler(request)
        finally:
            request_ctx.reset(token)

    result = asyncio.run(run_case())

    assert result.root.isError is False
    assert len(messages) == 1
    record = json.loads(messages[0])
    assert record["status"] == "success"
    assert record["identity_assurance"] == "oa_name_match"
    assert record["result_count"] == 0


def test_remove_blank_lines_keeps_nonempty_content():
    from llm.utils import remove_blank_lines

    assert remove_blank_lines("first\n\n  \nsecond\n") == "first\nsecond"


def test_call_llm_uses_anthropic_environment(monkeypatch):
    from llm import utils

    captured = {}

    class Messages:
        def create(self, **kwargs):
            captured.update(kwargs)
            return SimpleNamespace(
                content=[SimpleNamespace(type="text", text="model result")]
            )

    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://llm.internal")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setenv("ANTHROPIC_MODEL", "test-model")
    monkeypatch.setattr(
        utils,
        "_build_client",
        lambda: SimpleNamespace(messages=Messages()),
    )

    result = utils.call_llm("user input", "system prompt")

    assert result == "model result"
    assert captured["model"] == "test-model"
    assert captured["system"] == "system prompt"
    assert captured["messages"] == [
        {"role": "user", "content": "user input"}
    ]


def test_call_llm_rejects_missing_model_before_request(monkeypatch):
    from llm import utils

    monkeypatch.delenv("ANTHROPIC_MODEL", raising=False)
    monkeypatch.setattr(
        utils,
        "_build_client",
        lambda: pytest.fail("client must not initialize"),
    )

    with pytest.raises(ValueError, match="ANTHROPIC_MODEL"):
        utils.call_llm("input", "prompt")


def test_mysql_contact_lookup_is_optional_without_configuration(monkeypatch):
    from utils.mysql import MySQLOperations

    for name in (
        "db_host",
        "db_port",
        "db_user",
        "db_password",
        "db_database",
        "DB_FOLLOW_QUERY",
    ):
        monkeypatch.delenv(name, raising=False)

    with MySQLOperations() as operations:
        assert operations.select_by_id("DOMAIN\\User01") == []
