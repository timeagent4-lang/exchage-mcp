import importlib.util
import logging
import sys
import types
from pathlib import Path
from types import SimpleNamespace

import outlook_client as module
from config import OutlookConfig
from outlook_client import OutlookClient


def personal_config():
    return OutlookConfig(
        landid="DOMAIN\\Service01",
        email="user@example.com",
        password="service-secret",
        server="ews.internal.example",
        autodiscover=False,
    )


def bare_client():
    client = object.__new__(OutlookClient)
    client.config = personal_config()
    client.account = SimpleNamespace(drafts=object(), calendar=object())
    client.get_calendar = lambda: client.account.calendar
    return client


def test_module_import_does_not_require_htmlbody(monkeypatch):
    exchangelib = types.ModuleType("exchangelib")
    for name in (
        "Q",
        "Account",
        "Configuration",
        "Credentials",
        "DELEGATE",
        "Message",
        "CalendarItem",
        "Mailbox",
        "ExtendedProperty",
        "Attendee",
    ):
        setattr(exchangelib, name, type(name, (), {}))

    folders = types.ModuleType("exchangelib.folders")
    folders.Inbox = type("Inbox", (), {})
    protocol = types.ModuleType("exchangelib.protocol")
    protocol.BaseProtocol = type("BaseProtocol", (), {})
    protocol.NoVerifyHTTPAdapter = type("NoVerifyHTTPAdapter", (), {})

    monkeypatch.setitem(sys.modules, "exchangelib", exchangelib)
    monkeypatch.setitem(sys.modules, "exchangelib.folders", folders)
    monkeypatch.setitem(sys.modules, "exchangelib.protocol", protocol)

    spec = importlib.util.spec_from_file_location(
        "outlook_client_without_htmlbody", Path(module.__file__)
    )
    imported = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(imported)

    assert imported.OutlookClient._body("plain text", False) == "plain text"


def test_client_connects_service_credentials_to_requested_mailbox(monkeypatch):
    accounts = []
    credentials = []
    monkeypatch.setattr(
        module,
        "Credentials",
        lambda **kwargs: credentials.append(kwargs) or kwargs,
    )
    monkeypatch.setattr(module, "Configuration", lambda **kwargs: kwargs)
    monkeypatch.setattr(
        module,
        "Account",
        lambda **kwargs: accounts.append(kwargs) or SimpleNamespace(),
    )

    OutlookClient(personal_config())

    assert credentials == [
        {"username": "DOMAIN\\Service01", "password": "service-secret"}
    ]
    assert len(accounts) == 1
    assert accounts[0]["primary_smtp_address"] == "user@example.com"
    assert accounts[0]["access_type"] == module.DELEGATE


def test_client_exposes_no_cross_mailbox_methods():
    forbidden = {
        "get_delegated_account",
        "list_delegated_emails",
        "search_delegated_emails",
        "get_delegated_email",
        "get_delegated_attachment",
        "get_delegated_meetings",
        "mark_delegated_email",
        "create_admin_draft",
        "send_admin_email",
        "reply_from_admin",
    }

    assert forbidden.isdisjoint(vars(OutlookClient))


def test_create_email_draft_reports_success(monkeypatch):
    saved = []

    class FakeMessage:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        def save(self):
            saved.append(True)

    monkeypatch.setattr(module, "Message", FakeMessage)

    result = bare_client().create_email_draft(
        "Subject", "Body", ["recipient@example.com"]
    )

    assert result is True
    assert saved == [True]


def test_create_email_draft_reports_failure(monkeypatch):
    class FailingMessage:
        def __init__(self, **kwargs):
            pass

        def save(self):
            raise RuntimeError("SECRET_DRAFT_FAILURE")

    monkeypatch.setattr(module, "Message", FailingMessage)

    assert (
        bare_client().create_email_draft(
            "Subject", "Body", ["recipient@example.com"]
        )
        is False
    )


def test_create_meeting_draft_reports_success(monkeypatch):
    saved = []

    class FakeCalendarItem:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        def save(self, **kwargs):
            saved.append(kwargs)

    monkeypatch.setattr(module, "CalendarItem", FakeCalendarItem)

    result = bare_client().create_meeting_draft(
        "Meeting", "Body", ["recipient@example.com"]
    )

    assert result is True
    assert saved == [{"send_meeting_invitations": "SendToAllAndSaveCopy"}]


def test_exchange_exception_log_excludes_sensitive_payload(caplog):
    sentinels = (
        "SOAP_BODY_SECRET_SENTINEL",
        "CREDENTIAL_SECRET_SENTINEL",
        "AUTHORIZATION_HEADER_SECRET_SENTINEL",
    )

    def fail_get(**kwargs):
        raise RuntimeError(" | ".join(sentinels))

    client = bare_client()
    client.account.inbox = SimpleNamespace(get=fail_get)
    caplog.set_level(logging.ERROR, logger=module.__name__)

    assert client.get_email_by_id("item-1") is None
    for sentinel in sentinels:
        assert sentinel not in caplog.text
    assert "Traceback (most recent call last)" not in caplog.text
    assert "RuntimeError" in caplog.text
