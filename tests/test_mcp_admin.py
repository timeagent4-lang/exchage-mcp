import logging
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
