import inspect
import logging
import runpy
from types import SimpleNamespace

import pytest


EXPECTED_TOOLS = {
    "list_emails",
    "todo_emails",
    "summary_yesterday",
    "search_mail",
    "create_mail_draft",
    "create_meeting",
    "list_meetings",
}


class FakePersonalClient:
    def get_emails(self, *args, **kwargs):
        return []


class FakeContext:
    def __init__(self, headers):
        self.headers = headers

    def get_http_request(self):
        return SimpleNamespace(headers=self.headers)


def test_discovery_exposes_only_original_personal_tools(load_mcp_server):
    server = load_mcp_server()

    assert set(server.mcp.registered_tools) == EXPECTED_TOOLS


def test_public_tools_do_not_accept_mailbox_or_password(load_mcp_server):
    server = load_mcp_server()

    for name in EXPECTED_TOOLS:
        parameters = inspect.signature(server.mcp.registered_tools[name]).parameters
        assert "mailbox" not in parameters
        assert "password" not in parameters
        assert "encrypted_password" not in parameters


def test_all_tools_use_injected_context_without_exposing_it(load_mcp_server):
    server = load_mcp_server()

    for name in EXPECTED_TOOLS:
        tool = server.mcp.registered_tools[name]
        context = inspect.signature(tool).parameters["ctx"]
        assert context.annotation is server.Context
        assert tool.__tool_options__["exclude_args"] == ["ctx"]


def test_all_tool_business_arguments_have_schema_types(load_mcp_server):
    server = load_mcp_server()

    for name in EXPECTED_TOOLS:
        parameters = inspect.signature(server.mcp.registered_tools[name]).parameters
        for parameter in parameters.values():
            assert parameter.annotation is not inspect.Parameter.empty


def test_personal_client_uses_identity_headers_without_password_header(
    monkeypatch, load_mcp_server
):
    server = load_mcp_server()
    captured = {}
    config = object()

    monkeypatch.setattr(
        server.OutlookConfig,
        "from_service_env",
        lambda target_email: captured.update(target_email=target_email) or config,
        raising=False,
    )
    monkeypatch.setattr(server, "OutlookClient", lambda value: value)

    result = server.initialize_outlook_client(
        {"x-lanid": "DOMAIN\\User01", "x-email": "User@Example.com"}
    )

    assert captured == {"target_email": "user@example.com"}
    assert result is config


@pytest.mark.parametrize(
    "headers",
    [{}, {"x-lanid": "DOMAIN\\User01"}, {"x-email": "user@example.com"}],
)
def test_client_initialization_rejects_missing_gateway_identity(
    monkeypatch, load_mcp_server, headers
):
    server = load_mcp_server()
    monkeypatch.setattr(
        server.OutlookConfig,
        "from_service_env",
        lambda email: pytest.fail("Exchange configuration must not initialize"),
        raising=False,
    )

    with pytest.raises(PermissionError, match="x-lanid|x-email"):
        server.initialize_outlook_client(headers)


def test_tool_reads_gateway_headers_from_fastmcp_request(
    monkeypatch, load_mcp_server
):
    server = load_mcp_server()
    captured = {}
    monkeypatch.setattr(
        server,
        "get_http_request",
        lambda: SimpleNamespace(
            headers={"X-LanId": "DOMAIN\\User01", "X-Email": "User@Example.com"}
        ),
    )
    monkeypatch.setattr(
        server,
        "initialize_outlook_client",
        lambda headers: captured.update(headers=headers) or FakePersonalClient(),
    )

    result = server.list_emails(ctx=object())

    assert result.content == "list_emails 执行成功"
    assert captured["headers"]["x-lanid"] == "DOMAIN\\User01"
    assert captured["headers"]["x-email"] == "User@Example.com"


def test_draft_routes_to_current_mailbox_client_without_password_header(
    monkeypatch, load_mcp_server
):
    server = load_mcp_server()
    calls = []

    class DraftClient:
        def create_email_draft(self, subject, body, recipients):
            calls.append((subject, body, recipients))
            return True

    monkeypatch.setattr(
        server,
        "initialize_outlook_client",
        lambda headers: DraftClient(),
    )

    result = server.create_mail_draft(
        "Subject",
        "Body",
        "one@example.com; two@example.com",
        FakeContext(
            {"x-lanid": "DOMAIN\\User01", "x-email": "user@example.com"}
        ),
    )

    assert result.content == "create_mail_draft 执行成功"
    assert calls == [
        ("Subject", "Body", ["one@example.com", "two@example.com"])
    ]


def test_draft_reports_client_save_failure(monkeypatch, load_mcp_server):
    server = load_mcp_server()

    class DraftClient:
        def create_email_draft(self, subject, body, recipients):
            return False

    monkeypatch.setattr(
        server,
        "initialize_outlook_client",
        lambda headers: DraftClient(),
    )

    result = server.create_mail_draft(
        "Subject",
        "Body",
        "recipient@example.com",
        FakeContext(
            {"x-lanid": "DOMAIN\\User01", "x-email": "user@example.com"}
        ),
    )

    assert result.content == "create_mail_draft 执行失败"


def test_meeting_uses_trusted_email_as_current_mailbox_recipient(
    monkeypatch, load_mcp_server
):
    server = load_mcp_server()
    calls = []

    class MeetingClient:
        def create_meeting_draft(
            self, subject, body, recipients, start_date, end_date
        ):
            calls.append(recipients)
            return True

    monkeypatch.setattr(
        server,
        "initialize_outlook_client",
        lambda headers: MeetingClient(),
    )

    result = server.create_meeting(
        "Meeting",
        "Body",
        "guest@example.com",
        ctx=FakeContext(
            {"x-lanid": "DOMAIN\\User01", "x-email": "User@Example.com"}
        ),
    )

    assert result.content == "create_meeting 执行成功"
    assert calls == [["user@example.com", "guest@example.com"]]


def test_tool_errors_do_not_log_request_or_exception_payload(
    monkeypatch, caplog, load_mcp_server
):
    server = load_mcp_server()
    sentinels = (
        "SUBJECT_SECRET_SENTINEL",
        "BODY_SECRET_SENTINEL",
        "EXCHANGE_SECRET_SENTINEL",
    )

    class FailingClient:
        def create_email_draft(self, subject, body, recipients):
            raise RuntimeError(sentinels[2])

    monkeypatch.setattr(
        server,
        "initialize_outlook_client",
        lambda headers: FailingClient(),
    )
    caplog.set_level(logging.ERROR, logger=server.__name__)

    result = server.create_mail_draft(
        sentinels[0],
        sentinels[1],
        "recipient@example.com",
        FakeContext(
            {"x-lanid": "DOMAIN\\User01", "x-email": "user@example.com"}
        ),
    )

    assert result.content == "create_mail_draft 执行失败"
    for sentinel in sentinels:
        assert sentinel not in caplog.text
    assert "RuntimeError" in caplog.text
    assert "Traceback (most recent call last)" not in caplog.text


def test_main_does_not_dump_environment_and_keeps_production_port(
    monkeypatch, capsys, load_mcp_server
):
    server = load_mcp_server()
    sentinel = "environment-secret-that-must-not-enter-stdout"
    monkeypatch.setenv("OUTLOOK_ADMIN_PASSWORD", sentinel)
    server.FastMCP.runs.clear()

    runpy.run_module("mcp_server", run_name="__main__")

    assert sentinel not in capsys.readouterr().out
    assert server.FastMCP.runs[-1] == {
        "transport": "sse",
        "host": "0.0.0.0",
        "port": 7701,
    }
