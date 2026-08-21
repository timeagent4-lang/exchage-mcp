import inspect
import logging
import runpy
from datetime import datetime, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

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


def test_personal_client_resolves_trusted_lanid_and_ignores_email_header(
    monkeypatch, load_mcp_server
):
    server = load_mcp_server()
    captured = {}
    config = object()

    monkeypatch.setattr(
        server,
        "resolve_email_by_lanid",
        lambda landid: captured.update(landid=landid)
        or "resolved@example.com",
        raising=False,
    )

    monkeypatch.setattr(
        server.OutlookConfig,
        "from_service_env",
        lambda target_email: captured.update(target_email=target_email) or config,
        raising=False,
    )
    monkeypatch.setattr(server, "OutlookClient", lambda value: value)

    result = server.initialize_outlook_client(
        {
            "x-lanid": "DOMAIN\\user01",
            "x-email": "forged@example.com",
        }
    )

    assert captured == {
        "landid": "DOMAIN\\user01",
        "target_email": "resolved@example.com",
    }
    assert result is config


@pytest.mark.parametrize(
    "headers",
    [{}, {"x-email": "forged@example.com"}],
)
def test_client_initialization_rejects_missing_trusted_lanid(
    monkeypatch, load_mcp_server, headers
):
    server = load_mcp_server()
    monkeypatch.setattr(
        server.OutlookConfig,
        "from_service_env",
        lambda email: pytest.fail("Exchange configuration must not initialize"),
        raising=False,
    )

    with pytest.raises(PermissionError, match="x-lanid"):
        server.initialize_outlook_client(headers)


def test_todo_emails_uses_mailbox_contents_without_lanid_or_contact_lookup(
    monkeypatch, load_mcp_server
):
    server = load_mcp_server()
    captured = {}
    email = SimpleNamespace(
        subject="Action required",
        text_body="Please confirm by Friday.",
        body="",
        sender=SimpleNamespace(name="Sender", email_address="sender@example.com"),
        importance="High",
        flag_status=2,
        to_recipients=None,
    )

    class TodoClient:
        def get_emails(self, *args, **kwargs):
            return [email]

    monkeypatch.setattr(
        server,
        "initialize_outlook_client",
        lambda headers: TodoClient(),
    )
    monkeypatch.setattr(
        server,
        "get_http_request",
        lambda: SimpleNamespace(headers={"x-email": "user@example.com"}),
    )
    monkeypatch.setattr(
        server,
        "call_llm",
        lambda content, prompt: captured.update(content=content, prompt=prompt)
        or "todo-result",
    )

    result = server.todo_emails(ctx=object())

    assert result.content == "todo_emails 执行成功"
    assert result.structured_content == {"results": "todo-result"}
    assert "Action required" in captured["content"]
    assert captured["prompt"] == server.EMAIL_TODO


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


def test_context_method_is_not_accepted_as_identity_source(
    load_mcp_server,
):
    server = load_mcp_server()

    result = server.list_emails(
        ctx=FakeContext({"x-lanid": "user01"})
    )

    assert result.content == "list_emails 执行失败"
    assert result.structured_content == {
        "ok": False,
        "error_code": "IDENTITY_MISSING",
        "results": None,
    }


def test_identity_lookup_failure_returns_fixed_error_code(
    monkeypatch, load_mcp_server
):
    server = load_mcp_server()

    def fail_lookup(headers):
        raise server.IdentityResolutionError("sensitive upstream detail")

    monkeypatch.setattr(server, "initialize_outlook_client", fail_lookup)
    monkeypatch.setattr(
        server,
        "get_http_request",
        lambda: SimpleNamespace(headers={"x-lanid": "user01"}),
    )

    result = server.list_emails(ctx=object())

    assert result.structured_content == {
        "ok": False,
        "error_code": "IDENTITY_LOOKUP_FAILED",
        "results": None,
    }


def test_list_emails_converts_aware_times_without_double_shift(
    monkeypatch, load_mcp_server
):
    server = load_mcp_server()
    shanghai = ZoneInfo("Asia/Shanghai")
    messages = [
        SimpleNamespace(
            subject="local",
            sender=None,
            datetime_received=datetime(2026, 8, 20, 9, 30, tzinfo=shanghai),
            text_body="body",
            is_read=False,
        ),
        SimpleNamespace(
            subject="utc",
            sender=None,
            datetime_received=datetime(2026, 8, 20, 1, 30, tzinfo=timezone.utc),
            text_body="body",
            is_read=False,
        ),
    ]

    class MailClient:
        def get_emails(self, *args, **kwargs):
            return messages

    monkeypatch.setattr(
        server,
        "get_http_request",
        lambda: SimpleNamespace(headers={"x-email": "user@example.com"}),
    )
    monkeypatch.setattr(
        server,
        "initialize_outlook_client",
        lambda headers: MailClient(),
    )

    result = server.list_emails(ctx=object())

    assert [
        item["datetime_received"]
        for item in result.structured_content["results"]
    ] == ["2026-08-20 09:30", "2026-08-20 09:30"]


@pytest.mark.parametrize("start_date", [None, "", "not-a-time"])
def test_create_meeting_rejects_missing_or_invalid_start_time(
    monkeypatch, load_mcp_server, start_date
):
    server = load_mcp_server()
    calls = []

    class MeetingClient:
        def create_meeting_draft(self, *args, **kwargs):
            calls.append((args, kwargs))
            return True

    monkeypatch.setattr(
        server,
        "get_http_request",
        lambda: SimpleNamespace(headers={"x-email": "user@example.com"}),
    )
    monkeypatch.setattr(
        server,
        "initialize_outlook_client",
        lambda headers: MeetingClient(),
    )
    monkeypatch.setattr(
        server.parser,
        "parse",
        lambda value: (
            datetime.fromisoformat(value)
            if value != "not-a-time"
            else (_ for _ in ()).throw(ValueError("invalid time"))
        ),
    )

    result = server.create_meeting(
        "Meeting",
        "Body",
        "guest@example.com",
        start_date=start_date,
        end_date="2026-08-20 11:00",
        ctx=object(),
    )

    assert result.content == "create_meeting 执行失败"
    assert result.structured_content["error_code"] == "INVALID_MEETING_TIME"
    assert calls == []


def test_create_meeting_rejects_end_not_after_start(
    monkeypatch, load_mcp_server
):
    server = load_mcp_server()
    calls = []

    class MeetingClient:
        def create_meeting_draft(self, *args, **kwargs):
            calls.append((args, kwargs))
            return True

    monkeypatch.setattr(
        server,
        "get_http_request",
        lambda: SimpleNamespace(headers={"x-email": "user@example.com"}),
    )
    monkeypatch.setattr(
        server,
        "initialize_outlook_client",
        lambda headers: MeetingClient(),
    )
    monkeypatch.setattr(server.parser, "parse", datetime.fromisoformat)

    result = server.create_meeting(
        "Meeting",
        "Body",
        start_date="2026-08-20 10:00",
        end_date="2026-08-20 10:00",
        ctx=object(),
    )

    assert result.structured_content["error_code"] == "INVALID_MEETING_TIME"
    assert calls == []


def test_summary_yesterday_bounds_model_input(
    monkeypatch, load_mcp_server
):
    server = load_mcp_server()
    captured = {}
    messages = [
        SimpleNamespace(
            subject=f"subject-{index}",
            text_body="x" * 5000,
            body="",
            sender=SimpleNamespace(name="Sender"),
        )
        for index in range(50)
    ]

    class SummaryClient:
        def get_emails(self, *args, **kwargs):
            captured["query"] = kwargs
            return messages

    monkeypatch.setattr(
        server,
        "get_http_request",
        lambda: SimpleNamespace(headers={"x-email": "user@example.com"}),
    )
    monkeypatch.setattr(
        server,
        "initialize_outlook_client",
        lambda headers: SummaryClient(),
    )
    monkeypatch.setattr(
        server,
        "call_llm",
        lambda content, prompt: captured.update(content=content) or "summary",
    )

    result = server.summary_yesterday(ctx=object())

    assert result.content == "summary_yesterday 执行成功"
    assert captured["query"]["limit"] == 50
    assert len(captured["content"]) <= 60000


def test_todo_emails_bounds_model_input(
    monkeypatch, load_mcp_server
):
    server = load_mcp_server()
    captured = {}
    messages = [
        SimpleNamespace(
            subject=f"subject-{index}",
            text_body="x" * 5000,
            body="",
            sender=SimpleNamespace(name="Sender", email_address="sender@example.com"),
            importance="Normal",
            flag_status=0,
        )
        for index in range(20)
    ]

    class TodoClient:
        def get_emails(self, *args, **kwargs):
            return messages

    monkeypatch.setattr(
        server,
        "get_http_request",
        lambda: SimpleNamespace(headers={"x-email": "user@example.com"}),
    )
    monkeypatch.setattr(
        server,
        "initialize_outlook_client",
        lambda headers: TodoClient(),
    )
    monkeypatch.setattr(
        server,
        "call_llm",
        lambda content, prompt: captured.update(content=content) or "todo",
    )

    result = server.todo_emails(ctx=object())

    assert result.content == "todo_emails 执行成功"
    assert len(captured["content"]) <= 60000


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
    monkeypatch.setattr(
        server,
        "get_http_request",
        lambda: SimpleNamespace(headers={"x-email": "user@example.com"}),
    )

    result = server.create_mail_draft(
        "Subject",
        "Body",
        "one@example.com; two@example.com",
        ctx=object(),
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
    monkeypatch.setattr(
        server,
        "get_http_request",
        lambda: SimpleNamespace(headers={"x-email": "user@example.com"}),
    )

    result = server.create_mail_draft(
        "Subject",
        "Body",
        "recipient@example.com",
        ctx=object(),
    )

    assert result.content == "create_mail_draft 执行失败"


def test_meeting_uses_trusted_email_as_current_mailbox_recipient(
    monkeypatch, load_mcp_server
):
    server = load_mcp_server()
    calls = []

    class MeetingClient:
        config = SimpleNamespace(email="user@example.com")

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
    monkeypatch.setattr(
        server,
        "get_http_request",
        lambda: SimpleNamespace(headers={"x-lanid": "user01"}),
    )
    monkeypatch.setattr(server.parser, "parse", datetime.fromisoformat)

    result = server.create_meeting(
        "Meeting",
        "Body",
        "guest@example.com",
        start_date="2026-08-20 10:00",
        end_date="2026-08-20 11:00",
        ctx=object(),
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
    monkeypatch.setattr(
        server,
        "get_http_request",
        lambda: SimpleNamespace(headers={"x-email": "user@example.com"}),
    )
    caplog.set_level(logging.ERROR, logger=server.__name__)

    result = server.create_mail_draft(
        sentinels[0],
        sentinels[1],
        "recipient@example.com",
        ctx=object(),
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
