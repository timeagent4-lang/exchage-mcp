import logging
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest


class FakeContext:
    def __init__(self, headers):
        self.headers = headers

    def get_http_request(self):
        return SimpleNamespace(headers=self.headers)


def set_admin_identity(monkeypatch):
    monkeypatch.setenv("OUTLOOK_ADMIN_LANDID", "DOMAIN\\Admin01")
    monkeypatch.setenv("OUTLOOK_ADMIN_EMAIL", "admin@example.com")


def test_matching_gateway_identity_gets_cached_admin_client(
    monkeypatch, load_mcp_server
):
    server = load_mcp_server()
    set_admin_identity(monkeypatch)
    sentinel = object()
    monkeypatch.setattr(server, "initialize_admin_outlook_client", lambda: sentinel)

    result = server._admin_client(
        FakeContext({"X-LanId": "domain\\admin01", "X-Email": "ADMIN@example.com"})
    )

    assert result is sentinel


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"x-lanid": "DOMAIN\\Admin01"},
        {"x-email": "admin@example.com"},
        {"x-lanid": "DOMAIN\\Other", "x-email": "admin@example.com"},
        {"x-lanid": "DOMAIN\\Admin01", "x-email": "other@example.com"},
    ],
)
def test_non_admin_identity_is_rejected_before_client_initialization(
    monkeypatch, load_mcp_server, headers
):
    server = load_mcp_server()
    set_admin_identity(monkeypatch)
    monkeypatch.setattr(
        server,
        "initialize_admin_outlook_client",
        lambda: pytest.fail("EWS client must not initialize"),
    )

    with pytest.raises(PermissionError):
        server._admin_client(FakeContext(headers))


def test_personal_client_initialization_does_not_log_encrypted_password(
    monkeypatch, caplog, load_mcp_server
):
    server = load_mcp_server()
    encrypted = "encrypted-value-that-must-not-enter-logs"
    monkeypatch.setattr(server, "decrypt_message_1", lambda value: "plain-password")
    monkeypatch.setattr(server, "OutlookClient", lambda config: config)
    caplog.set_level(logging.INFO, logger=server.__name__)

    server.initialize_outlook_client(
        {
            "x-lanid": "DOMAIN\\User01",
            "x-email": "user@example.com",
            "x-encrypted-password": encrypted,
        }
    )

    assert encrypted not in caplog.text
    assert "plain-password" not in caplog.text


def test_main_does_not_dump_environment_and_keeps_production_port(
    monkeypatch, capsys, load_mcp_server
):
    import runpy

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


def test_personal_draft_routes_to_real_client_method(monkeypatch, load_mcp_server):
    server = load_mcp_server()
    calls = []

    class DraftClient:
        def __init__(self, config):
            self.config = config

        def create_email_draft(self, subject, body, to_emails):
            calls.append((subject, body, to_emails))

    monkeypatch.setattr(server, "decrypt_message_1", lambda value: "plain-password")
    monkeypatch.setattr(server, "OutlookClient", DraftClient)

    result = server.create_mail_draft(
        "draft-subject",
        "draft-body",
        "recipient@example.com",
        FakeContext(
            {
                "x-lanid": "DOMAIN\\User01",
                "x-email": "user@example.com",
                "x-encrypted-password": "encrypted-password",
            }
        ),
    )

    assert result.content == "create_mail_draft 执行成功"
    assert calls == [
        ("draft-subject", "draft-body", ["recipient@example.com"])
    ]


def test_personal_draft_reports_client_save_failure(monkeypatch, load_mcp_server):
    server = load_mcp_server()

    class DraftClient:
        def create_email_draft(self, subject, body, to_emails):
            return False

    monkeypatch.setattr(
        server, "initialize_outlook_client", lambda headers: DraftClient()
    )

    result = server.create_mail_draft(
        "draft-subject",
        "draft-body",
        "recipient@example.com",
        FakeContext(
            {
                "x-lanid": "DOMAIN\\User01",
                "x-email": "user@example.com",
                "x-encrypted-password": "encrypted-password",
            }
        ),
    )

    assert result.content == "create_mail_draft 执行失败"


def test_personal_draft_and_meeting_do_not_log_request_content(
    monkeypatch, caplog, load_mcp_server
):
    server = load_mcp_server()

    class PersonalClient:
        def __init__(self, config):
            self.config = config

        def create_email_draft(self, subject, body, to_emails):
            pass

        def create_meeting_draft(
            self, subject, body, to_emails, start_date, end_date
        ):
            pass

    monkeypatch.setattr(server, "decrypt_message_1", lambda value: "plain-password")
    monkeypatch.setattr(server, "OutlookClient", PersonalClient)
    caplog.set_level(logging.INFO, logger=server.__name__)
    headers = {
        "x-lanid": "DOMAIN\\User01",
        "x-email": "user@example.com",
        "x-encrypted-password": "encrypted-password",
    }

    server.create_mail_draft(
        "draft-subject-sentinel",
        "draft-body-sentinel",
        "draft-recipient-sentinel@example.com",
        FakeContext(headers),
    )
    server.create_meeting(
        "meeting-subject-sentinel",
        "meeting-body-sentinel",
        "meeting-recipient-sentinel@example.com",
        ctx=FakeContext(headers),
    )

    for sentinel in (
        "draft-subject-sentinel",
        "draft-body-sentinel",
        "draft-recipient-sentinel@example.com",
        "meeting-subject-sentinel",
        "meeting-body-sentinel",
        "meeting-recipient-sentinel@example.com",
    ):
        assert sentinel not in caplog.text


def test_personal_mcp_tool_exception_log_excludes_sensitive_payload(
    monkeypatch, caplog, load_mcp_server
):
    server = load_mcp_server()
    sentinels = (
        "SOAP_BODY_SECRET_SENTINEL",
        "CREDENTIAL_SECRET_SENTINEL",
        "AUTHORIZATION_HEADER_SECRET_SENTINEL",
    )

    class FailingPersonalClient:
        def create_email_draft(self, subject, body, to_emails):
            raise RuntimeError(" | ".join(sentinels))

    monkeypatch.setattr(
        server, "initialize_outlook_client", lambda headers: FailingPersonalClient()
    )
    caplog.set_level(logging.ERROR, logger=server.__name__)

    result = server.create_mail_draft(
        "subject",
        "body",
        "recipient@example.com",
        FakeContext(
            {
                "x-lanid": "DOMAIN\\User01",
                "x-email": "user@example.com",
                "x-encrypted-password": "encrypted-password",
            }
        ),
    )

    assert result.content == "create_mail_draft 执行失败"
    for sentinel in sentinels:
        assert sentinel not in caplog.text
    assert "Traceback (most recent call last)" not in caplog.text
    assert "RuntimeError" in caplog.text


MANAGEMENT_CALLS = [
    ("proxy_list_emails", {"mailbox": "user1@example.com"}),
    ("proxy_list_all_emails", {}),
    (
        "proxy_search_emails",
        {"mailbox": "user1@example.com", "query": "needle"},
    ),
    ("proxy_search_all_emails", {"query": "needle"}),
    (
        "proxy_get_email",
        {"mailbox": "user1@example.com", "email_id": "item-1"},
    ),
    (
        "proxy_get_attachment",
        {
            "mailbox": "user1@example.com",
            "email_id": "item-1",
            "attachment_id": "attachment-1",
        },
    ),
    (
        "proxy_mark_email",
        {
            "mailbox": "user1@example.com",
            "email_id": "item-1",
            "is_read": True,
        },
    ),
    (
        "admin_create_draft",
        {"to_recipients": ["to@example.com"], "subject": "Draft", "body": "Body"},
    ),
    (
        "admin_send_email",
        {
            "to_recipients": ["to@example.com"],
            "subject": "Message",
            "body": "Body",
        },
    ),
    (
        "proxy_reply_email",
        {
            "source_mailbox": "user1@example.com",
            "email_id": "item-1",
            "body": "Answer",
        },
    ),
]


@pytest.mark.parametrize("function_name,kwargs", MANAGEMENT_CALLS)
def test_every_management_tool_rejects_before_ews(
    monkeypatch, load_mcp_server, function_name, kwargs
):
    server = load_mcp_server()
    set_admin_identity(monkeypatch)
    monkeypatch.setattr(
        server,
        "initialize_admin_outlook_client",
        lambda: pytest.fail("EWS client must not initialize"),
    )

    result = getattr(server, function_name)(
        ctx=FakeContext(
            {"x-lanid": "DOMAIN\\Other", "x-email": "other@example.com"}
        ),
        **kwargs,
    )

    assert result.structured_content["error"]["code"] == "FORBIDDEN"


class MetadataOnlyAttachment:
    attachment_id = SimpleNamespace(id="attachment-1")
    name = "report.txt"
    content_type = "text/plain"
    size = 23

    @property
    def content(self):
        pytest.fail("proxy_get_email must not download attachment content")


class FakeAdminClient:
    def __init__(self):
        self.config = SimpleNamespace(
            email="admin@example.com",
            delegated_mailboxes=("user1@example.com", "user2@example.com"),
        )
        self.marked = []
        self.sent = []
        self.email1 = SimpleNamespace(
            id="item-1",
            subject="First",
            sender=SimpleNamespace(email_address="sender@example.com"),
            datetime_received=datetime(2026, 8, 17, 10, tzinfo=timezone.utc),
            is_read=False,
            attachments=[MetadataOnlyAttachment()],
            body="Full body",
        )
        self.email2 = SimpleNamespace(
            id="item-2",
            subject="Second",
            sender=SimpleNamespace(email_address="sender2@example.com"),
            datetime_received=datetime(2026, 8, 17, 11, tzinfo=timezone.utc),
            is_read=True,
            attachments=[],
            body="Second body",
        )

    def list_delegated_emails(self, mailbox, *args):
        return [self.email1] if mailbox == "user1@example.com" else [self.email2]

    def search_delegated_emails(self, mailbox, query, limit):
        return self.list_delegated_emails(mailbox)

    def get_delegated_email(self, mailbox, email_id):
        return self.email1

    def get_delegated_attachment(self, mailbox, email_id, attachment_id):
        return SimpleNamespace(
            name="report.txt",
            content_type="text/plain",
            content=b"attachment-data",
        )

    def mark_delegated_email(self, mailbox, email_id, is_read):
        self.marked.append((mailbox, email_id, is_read))
        return True

    def create_admin_draft(self, *args):
        return SimpleNamespace(id="draft-1")

    def send_admin_email(self, *args):
        self.sent.append(args)
        return True

    def reply_from_admin(self, source_mailbox, email_id, body, use_html=False):
        return {
            "source_mailbox": source_mailbox,
            "source_email_id": email_id,
            "recipient": "sender@example.com",
            "subject": "Re: First",
        }


def test_proxy_read_tools_return_mailbox_scoped_results(monkeypatch, load_mcp_server):
    server = load_mcp_server()
    client = FakeAdminClient()
    monkeypatch.setattr(server, "_admin_client", lambda ctx: client)

    listed = server.proxy_list_emails("user1@example.com")
    searched = server.proxy_search_emails("user1@example.com", "First")
    detail = server.proxy_get_email("user1@example.com", "item-1")
    marked = server.proxy_mark_email("user1@example.com", "item-1", True)

    assert listed.structured_content["results"][0]["mailbox"] == "user1@example.com"
    assert searched.structured_content["results"][0]["email_id"] == "item-1"
    assert detail.structured_content["results"]["body"] == "Full body"
    assert detail.structured_content["results"]["attachments"] == [
        {
            "attachment_id": "attachment-1",
            "name": "report.txt",
            "content_type": "text/plain",
            "size": 23,
        }
    ]
    assert marked.structured_content["results"]["is_read"] is True
    assert client.marked == [("user1@example.com", "item-1", True)]


def test_aggregate_tools_globally_sort_and_limit(monkeypatch, load_mcp_server):
    server = load_mcp_server()
    client = FakeAdminClient()
    monkeypatch.setattr(server, "_admin_client", lambda ctx: client)

    listed = server.proxy_list_all_emails(limit=1)
    searched = server.proxy_search_all_emails("subject", limit=1)

    assert listed.structured_content["results"][0]["email_id"] == "item-2"
    assert searched.structured_content["results"][0]["email_id"] == "item-2"


def test_attachment_is_base64_and_never_writes_a_server_path(
    monkeypatch, load_mcp_server
):
    import base64

    server = load_mcp_server()
    monkeypatch.setattr(server, "_admin_client", lambda ctx: FakeAdminClient())

    result = server.proxy_get_attachment(
        "user1@example.com", "item-1", "attachment-1"
    )

    encoded = result.structured_content["results"]["content_base64"]
    assert base64.b64decode(encoded) == b"attachment-data"


def test_oversized_attachment_is_rejected_before_content_is_loaded(
    monkeypatch, load_mcp_server
):
    server = load_mcp_server()

    class OversizedAttachment:
        size = 10 * 1024 * 1024 + 1

        @property
        def content(self):
            raise AssertionError("oversized content must not be loaded")

    class OversizedAttachmentClient(FakeAdminClient):
        def get_delegated_attachment(self, mailbox, email_id, attachment_id):
            return OversizedAttachment()

    monkeypatch.setattr(
        server, "_admin_client", lambda ctx: OversizedAttachmentClient()
    )

    result = server.proxy_get_attachment(
        "user1@example.com", "item-1", "attachment-1"
    )

    assert result.structured_content["error"]["code"] == "INVALID_ARGUMENT"


def test_admin_write_tools_always_report_fixed_sender(monkeypatch, load_mcp_server):
    server = load_mcp_server()
    client = FakeAdminClient()
    monkeypatch.setattr(server, "_admin_client", lambda ctx: client)

    draft = server.admin_create_draft(["to@example.com"], "Draft", "Body")
    sent = server.admin_send_email(["to@example.com"], "Message", "Body")
    reply = server.proxy_reply_email("user1@example.com", "item-1", "Answer")

    assert draft.structured_content["results"]["from_mailbox"] == "admin@example.com"
    assert sent.structured_content["results"]["from_mailbox"] == "admin@example.com"
    assert reply.structured_content["results"]["send_mode"] == "new_message"
    assert reply.structured_content["results"]["from_mailbox"] == "admin@example.com"


def test_all_management_tools_hide_context_from_the_model(load_mcp_server):
    server = load_mcp_server()
    for function_name, _ in MANAGEMENT_CALLS:
        assert getattr(server, function_name).__tool_options__["exclude_args"] == ["ctx"]


def test_all_management_tools_annotate_context_for_fastmcp_injection(load_mcp_server):
    import inspect

    server = load_mcp_server()
    for function_name, _ in MANAGEMENT_CALLS:
        context_parameter = inspect.signature(
            getattr(server, function_name)
        ).parameters["ctx"]
        assert context_parameter.annotation is server.Context


def test_all_management_tool_business_arguments_have_schema_types(load_mcp_server):
    import inspect

    server = load_mcp_server()
    for function_name, _ in MANAGEMENT_CALLS:
        parameters = inspect.signature(getattr(server, function_name)).parameters
        for parameter in parameters.values():
            if parameter.name != "ctx":
                assert parameter.annotation is not inspect.Parameter.empty


def test_unknown_exchange_errors_do_not_log_exception_payload(
    monkeypatch, caplog, load_mcp_server
):
    server = load_mcp_server()
    sentinels = (
        "SOAP_BODY_SECRET_SENTINEL",
        "CREDENTIAL_SECRET_SENTINEL",
        "AUTHORIZATION_HEADER_SECRET_SENTINEL",
    )

    class FailingAdminClient(FakeAdminClient):
        def list_delegated_emails(self, mailbox, *args):
            raise RuntimeError(" | ".join(sentinels))

    monkeypatch.setattr(server, "_admin_client", lambda ctx: FailingAdminClient())
    caplog.set_level(logging.ERROR, logger=server.__name__)

    result = server.proxy_list_emails("user1@example.com")

    assert result.structured_content["error"]["code"] == "EXCHANGE_ERROR"
    for sentinel in sentinels:
        assert sentinel not in caplog.text
