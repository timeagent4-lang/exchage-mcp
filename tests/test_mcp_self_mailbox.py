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
    def __init__(self):
        self.state = {}

    def set_state(self, key, value):
        self.state[key] = value

    def get_state(self, key):
        return self.state.get(key)


def test_discovery_exposes_only_original_personal_tools(load_mcp_server):
    server = load_mcp_server()

    assert set(server.mcp.registered_tools) == EXPECTED_TOOLS
    assert len(server.mcp.middlewares) == 1
    assert isinstance(server.mcp.middlewares[0], server.ToolAuditMiddleware)
    assert server.mcp.audit_fallback is server.mcp.middlewares[0]


def test_public_tools_expose_only_params_and_context(load_mcp_server):
    server = load_mcp_server()

    for name in EXPECTED_TOOLS:
        parameters = inspect.signature(server.mcp.registered_tools[name]).parameters
        assert set(parameters) == {"params", "ctx"}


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


def test_client_initialization_resolves_explicit_lanid_and_name(
    monkeypatch, load_mcp_server
):
    server = load_mcp_server()
    captured = {}
    config = object()

    monkeypatch.setattr(
        server,
        "resolve_identity_by_lanid",
        lambda landid, expected_name: captured.update(
            landid=landid,
            expected_name=expected_name,
        )
        or server.ResolvedIdentity(
            lanid="user01",
            requested_name="张三",
            oa_name="张三",
            email="resolved@example.com",
        ),
    )

    monkeypatch.setattr(
        server.OutlookConfig,
        "from_service_env",
        lambda email: captured.update(email=email) or config,
    )
    monkeypatch.setattr(server, "OutlookClient", lambda value: value)

    result = server.initialize_outlook_client(
        server.ListEmailsParams(
            lanid="DOMAIN\\user01",
            name="张三",
        )
    )

    assert captured == {
        "landid": "DOMAIN\\user01",
        "expected_name": "张三",
        "email": "resolved@example.com",
    }
    assert result is config


def test_name_mismatch_rejects_before_exchange_initialization(
    monkeypatch, load_mcp_server
):
    server = load_mcp_server()

    def reject_name(landid, expected_name):
        raise server.IdentityNameMismatchError("sensitive OA detail")

    monkeypatch.setattr(server, "resolve_identity_by_lanid", reject_name)
    monkeypatch.setattr(
        server.OutlookConfig,
        "from_service_env",
        lambda email: pytest.fail("Exchange configuration must not initialize"),
    )
    ctx = FakeContext()

    with pytest.raises(server.IdentityNameMismatchError):
        server.initialize_outlook_client(
            server.ListEmailsParams(lanid="user01", name="错误姓名"),
            ctx,
        )

    assert ctx.get_state(server.AUDIT_IDENTITY_STATE_KEY) == "oa_name_mismatch"


def test_todo_emails_uses_verified_mailbox_contents(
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
        lambda params, ctx=None: TodoClient(),
    )
    monkeypatch.setattr(
        server,
        "call_llm",
        lambda content, prompt: captured.update(content=content, prompt=prompt)
        or "todo-result",
    )

    result = server.todo_emails(
        params=server.TodoEmailsParams(lanid="user01", name="张三"),
        ctx=FakeContext(),
    )

    assert result.content == "todo_emails 执行成功"
    assert result.structured_content == {"results": "todo-result"}
    assert "Action required" in captured["content"]
    assert captured["prompt"] == server.EMAIL_TODO


def test_identity_lookup_failure_returns_fixed_error_code(
    monkeypatch, load_mcp_server
):
    server = load_mcp_server()

    def fail_lookup(params, ctx=None):
        raise server.IdentityResolutionError("sensitive upstream detail")

    monkeypatch.setattr(server, "initialize_outlook_client", fail_lookup)

    result = server.list_emails(
        params=server.ListEmailsParams(lanid="user01", name="张三"),
        ctx=FakeContext(),
    )

    assert result.structured_content == {
        "ok": False,
        "error_code": "IDENTITY_LOOKUP_FAILED",
        "results": None,
    }


def test_identity_name_mismatch_returns_fixed_error_code(
    monkeypatch, load_mcp_server
):
    server = load_mcp_server()

    def fail_name(params, ctx=None):
        raise server.IdentityNameMismatchError("sensitive upstream detail")

    monkeypatch.setattr(server, "initialize_outlook_client", fail_name)

    result = server.list_emails(
        params=server.ListEmailsParams(lanid="user01", name="错误姓名"),
        ctx=FakeContext(),
    )

    assert result.structured_content == {
        "ok": False,
        "error_code": "IDENTITY_NAME_MISMATCH",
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
        "initialize_outlook_client",
        lambda params, ctx=None: MailClient(),
    )

    result = server.list_emails(
        params=server.ListEmailsParams(lanid="user01", name="张三"),
        ctx=FakeContext(),
    )

    assert [
        item["datetime_received"]
        for item in result.structured_content["results"]
    ] == ["2026-08-20 09:30", "2026-08-20 09:30"]


@pytest.mark.parametrize("start_date", ["", "not-a-time"])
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
        "initialize_outlook_client",
        lambda params, ctx=None: MeetingClient(),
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
        params=server.CreateMeetingParams(
            lanid="user01",
            name="张三",
            subject="Meeting",
            body="Body",
            to_emails="guest@example.com",
            start_date=start_date,
            end_date="2026-08-20 11:00",
        ),
        ctx=FakeContext(),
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
        "initialize_outlook_client",
        lambda params, ctx=None: MeetingClient(),
    )
    monkeypatch.setattr(server.parser, "parse", datetime.fromisoformat)

    result = server.create_meeting(
        params=server.CreateMeetingParams(
            lanid="user01",
            name="张三",
            subject="Meeting",
            body="Body",
            start_date="2026-08-20 10:00",
            end_date="2026-08-20 10:00",
        ),
        ctx=FakeContext(),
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
        "initialize_outlook_client",
        lambda params, ctx=None: SummaryClient(),
    )
    monkeypatch.setattr(
        server,
        "call_llm",
        lambda content, prompt: captured.update(content=content) or "summary",
    )

    result = server.summary_yesterday(
        params=server.SummaryYesterdayParams(
            lanid="user01",
            name="张三",
        ),
        ctx=FakeContext(),
    )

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
        "initialize_outlook_client",
        lambda params, ctx=None: TodoClient(),
    )
    monkeypatch.setattr(
        server,
        "call_llm",
        lambda content, prompt: captured.update(content=content) or "todo",
    )

    result = server.todo_emails(
        params=server.TodoEmailsParams(lanid="user01", name="张三"),
        ctx=FakeContext(),
    )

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
        lambda params, ctx=None: DraftClient(),
    )

    result = server.create_mail_draft(
        params=server.CreateMailDraftParams(
            lanid="user01",
            name="张三",
            subject="Subject",
            body="Body",
            to_emails="one@example.com; two@example.com",
        ),
        ctx=FakeContext(),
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
        lambda params, ctx=None: DraftClient(),
    )

    result = server.create_mail_draft(
        params=server.CreateMailDraftParams(
            lanid="user01",
            name="张三",
            subject="Subject",
            body="Body",
            to_emails="recipient@example.com",
        ),
        ctx=FakeContext(),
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
        lambda params, ctx=None: MeetingClient(),
    )
    monkeypatch.setattr(server.parser, "parse", datetime.fromisoformat)

    result = server.create_meeting(
        params=server.CreateMeetingParams(
            lanid="user01",
            name="张三",
            subject="Meeting",
            body="Body",
            to_emails="guest@example.com",
            start_date="2026-08-20 10:00",
            end_date="2026-08-20 11:00",
        ),
        ctx=FakeContext(),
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
        lambda params, ctx=None: FailingClient(),
    )
    caplog.set_level(logging.ERROR, logger=server.__name__)

    result = server.create_mail_draft(
        params=server.CreateMailDraftParams(
            lanid="user01",
            name="张三",
            subject=sentinels[0],
            body=sentinels[1],
            to_emails="recipient@example.com",
        ),
        ctx=FakeContext(),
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
