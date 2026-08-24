import inspect
import logging
import runpy
from datetime import datetime, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError


EXPECTED_TOOLS = {
    "list_emails",
    "todo_emails",
    "summary_yesterday",
    "search_mail",
    "create_mail_draft",
    "create_meeting",
    "list_meetings",
}

EXPECTED_PARAM_MODELS = {
    "list_emails": "ListEmailsParams",
    "todo_emails": "TodoEmailsParams",
    "summary_yesterday": "SummaryYesterdayParams",
    "search_mail": "SearchMailParams",
    "create_mail_draft": "CreateMailDraftParams",
    "create_meeting": "CreateMeetingParams",
    "list_meetings": "ListMeetingsParams",
}

class FakePersonalClient:
    def get_emails(self, *args, **kwargs):
        return []


def test_discovery_exposes_only_original_personal_tools(load_mcp_server):
    server = load_mcp_server()

    assert set(server.mcp.registered_tools) == EXPECTED_TOOLS


def test_all_tools_expose_one_typed_params_object(load_mcp_server):
    server = load_mcp_server()

    for name, model_name in EXPECTED_PARAM_MODELS.items():
        tool = server.mcp.registered_tools[name]
        parameters = inspect.signature(tool).parameters
        assert set(parameters) == {"params", "ctx"}
        assert parameters["params"].annotation is getattr(server, model_name)
        context = parameters["ctx"]
        assert context.annotation is server.Context
        assert tool.__tool_options__["exclude_args"] == ["ctx"]


def test_params_models_require_trimmed_identity_and_keep_defaults(load_mcp_server):
    server = load_mcp_server()
    required_business_args = {
        "ListEmailsParams": {},
        "TodoEmailsParams": {},
        "SummaryYesterdayParams": {},
        "SearchMailParams": {"query": "Project"},
        "CreateMailDraftParams": {"subject": "Subject", "body": "Body"},
        "CreateMeetingParams": {
            "subject": "Meeting",
            "body": "Body",
            "start_date": "2026-08-25 10:00",
        },
        "ListMeetingsParams": {},
    }

    for model_name in EXPECTED_PARAM_MODELS.values():
        model = getattr(server, model_name)
        business_args = required_business_args[model_name]
        with pytest.raises(ValidationError):
            model(lanid="   ", user_name="张三", **business_args)
        with pytest.raises(ValidationError):
            model(lanid="user01", user_name="   ", **business_args)

    search = server.SearchMailParams(
        lanid=" user01 ",
        user_name=" 张三 ",
        query="Project",
    )
    assert search.lanid == "user01"
    assert search.user_name == "张三"
    assert search.limit == 10
    assert (
        server.SummaryYesterdayParams(
            lanid="user01",
            user_name="张三",
        ).unread_only
        is False
    )
    assert (
        server.ListMeetingsParams(
            lanid="user01",
            user_name="张三",
        ).num_days
        == 10
    )


def test_params_models_reject_unknown_identity_fields(load_mcp_server):
    server = load_mcp_server()

    with pytest.raises(ValidationError):
        server.ListEmailsParams(
            lanid="user01",
            user_name="张三",
            mailbox="forged@example.com",
        )


def test_personal_client_resolves_lanid_and_chinese_name_from_tool_params(
    monkeypatch, load_mcp_server
):
    server = load_mcp_server()
    captured = {}
    config = object()

    monkeypatch.setattr(
        server,
        "resolve_email_by_identity",
        lambda landid, user_name: captured.update(
            landid=landid,
            user_name=user_name,
        )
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

    result = server.initialize_outlook_client("DOMAIN\\user01", "张三")

    assert captured == {
        "landid": "DOMAIN\\user01",
        "user_name": "张三",
        "target_email": "resolved@example.com",
    }
    assert result is config


@pytest.mark.parametrize(
    ("landid", "user_name"),
    [
        (None, "张三"),
        ("", "张三"),
        ("   ", "张三"),
        ("user01", None),
        ("user01", ""),
        ("user01", "   "),
    ],
)
def test_client_initialization_rejects_missing_identity(
    monkeypatch, load_mcp_server, landid, user_name
):
    server = load_mcp_server()
    monkeypatch.setattr(
        server.OutlookConfig,
        "from_service_env",
        lambda email: pytest.fail("Exchange configuration must not initialize"),
        raising=False,
    )

    with pytest.raises(PermissionError, match="LANID|中文姓名"):
        server.initialize_outlook_client(landid, user_name)


def test_todo_emails_uses_identity_from_params_and_mailbox_contents(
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
        lambda landid, user_name: captured.update(
            landid=landid,
            user_name=user_name,
        )
        or TodoClient(),
    )
    monkeypatch.setattr(
        server,
        "call_llm",
        lambda content, prompt: captured.update(content=content, prompt=prompt)
        or "todo-result",
    )

    result = server.todo_emails(
        server.TodoEmailsParams(lanid="user01", user_name="张三"),
        ctx=object(),
    )

    assert result.content == "todo_emails 执行成功"
    assert result.structured_content == {"results": "todo-result"}
    assert captured["landid"] == "user01"
    assert captured["user_name"] == "张三"
    assert "Action required" in captured["content"]
    assert captured["prompt"] == server.EMAIL_TODO


def test_each_tool_call_routes_by_its_own_params_identity(
    monkeypatch, load_mcp_server
):
    server = load_mcp_server()
    captured = []
    monkeypatch.setattr(
        server,
        "initialize_outlook_client",
        lambda landid, user_name: captured.append((landid, user_name))
        or FakePersonalClient(),
    )

    first = server.list_emails(
        server.ListEmailsParams(lanid="user01", user_name="张三"),
        ctx=object(),
    )
    second = server.list_emails(
        server.ListEmailsParams(lanid="user02", user_name="李四"),
        ctx=object(),
    )

    assert first.content == "list_emails 执行成功"
    assert second.content == "list_emails 执行成功"
    assert captured == [("user01", "张三"), ("user02", "李四")]


def test_identity_lookup_failure_returns_fixed_error_code(
    monkeypatch, load_mcp_server
):
    server = load_mcp_server()

    def fail_lookup(landid, user_name):
        raise server.IdentityResolutionError("sensitive upstream detail")

    monkeypatch.setattr(server, "initialize_outlook_client", fail_lookup)

    result = server.list_emails(
        server.ListEmailsParams(lanid="user01", user_name="张三"),
        ctx=object(),
    )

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
        "initialize_outlook_client",
        lambda landid, user_name: MailClient(),
    )

    result = server.list_emails(
        server.ListEmailsParams(lanid="user01", user_name="张三"),
        ctx=object(),
    )

    assert [
        item["datetime_received"]
        for item in result.structured_content["results"]
    ] == ["2026-08-20 09:30", "2026-08-20 09:30"]


@pytest.mark.parametrize("start_date", ["", "not-a-time"])
def test_create_meeting_rejects_blank_or_invalid_start_time(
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
        lambda landid, user_name: MeetingClient(),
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
        server.CreateMeetingParams(
            lanid="user01",
            user_name="张三",
            subject="Meeting",
            body="Body",
            to_emails="guest@example.com",
            start_date=start_date,
            end_date="2026-08-20 11:00",
        ),
        ctx=object(),
    )

    assert result.content == "create_meeting 执行失败"
    assert result.structured_content["error_code"] == "INVALID_MEETING_TIME"
    assert calls == []


def test_create_meeting_params_require_start_time(load_mcp_server):
    server = load_mcp_server()

    with pytest.raises(ValidationError):
        server.CreateMeetingParams(
            lanid="user01",
            user_name="张三",
            subject="Meeting",
            body="Body",
        )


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
        lambda landid, user_name: MeetingClient(),
    )
    monkeypatch.setattr(server.parser, "parse", datetime.fromisoformat)

    result = server.create_meeting(
        server.CreateMeetingParams(
            lanid="user01",
            user_name="张三",
            subject="Meeting",
            body="Body",
            start_date="2026-08-20 10:00",
            end_date="2026-08-20 10:00",
        ),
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
        "initialize_outlook_client",
        lambda landid, user_name: SummaryClient(),
    )
    monkeypatch.setattr(
        server,
        "call_llm",
        lambda content, prompt: captured.update(content=content) or "summary",
    )

    result = server.summary_yesterday(
        server.SummaryYesterdayParams(
            lanid="user01",
            user_name="张三",
        ),
        ctx=object(),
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
        lambda landid, user_name: TodoClient(),
    )
    monkeypatch.setattr(
        server,
        "call_llm",
        lambda content, prompt: captured.update(content=content) or "todo",
    )

    result = server.todo_emails(
        server.TodoEmailsParams(lanid="user01", user_name="张三"),
        ctx=object(),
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
        lambda landid, user_name: DraftClient(),
    )

    result = server.create_mail_draft(
        server.CreateMailDraftParams(
            lanid="user01",
            user_name="张三",
            subject="Subject",
            body="Body",
            to_emails="one@example.com; two@example.com",
        ),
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
        lambda landid, user_name: DraftClient(),
    )

    result = server.create_mail_draft(
        server.CreateMailDraftParams(
            lanid="user01",
            user_name="张三",
            subject="Subject",
            body="Body",
            to_emails="recipient@example.com",
        ),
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
        lambda landid, user_name: MeetingClient(),
    )
    monkeypatch.setattr(server.parser, "parse", datetime.fromisoformat)

    result = server.create_meeting(
        server.CreateMeetingParams(
            lanid="user01",
            user_name="张三",
            subject="Meeting",
            body="Body",
            to_emails="guest@example.com",
            start_date="2026-08-20 10:00",
            end_date="2026-08-20 11:00",
        ),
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
        lambda landid, user_name: FailingClient(),
    )
    caplog.set_level(logging.ERROR, logger=server.__name__)

    result = server.create_mail_draft(
        server.CreateMailDraftParams(
            lanid="user01",
            user_name="张三",
            subject=sentinels[0],
            body=sentinels[1],
            to_emails="recipient@example.com",
        ),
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
