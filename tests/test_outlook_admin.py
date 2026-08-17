import logging
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

import outlook_client as module
from config import OutlookConfig
from outlook_client import OutlookClient


def admin_config(mailboxes=("user1@example.com",)):
    return OutlookConfig(
        landid="DOMAIN\\Admin01",
        email="admin@example.com",
        password="server-secret",
        server="ews.internal.example",
        autodiscover=False,
        delegated_mailboxes=mailboxes,
    )


def bare_client(mailboxes=("user1@example.com",)):
    client = object.__new__(OutlookClient)
    client.config = admin_config(mailboxes)
    client.account = SimpleNamespace(drafts=object())
    client._delegated_accounts = {}
    return client


def test_module_import_does_not_require_htmlbody(monkeypatch):
    import importlib.util
    import sys
    import types
    from pathlib import Path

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


def test_delegated_account_rejects_non_allowlisted_mailbox_before_ews(monkeypatch):
    client = bare_client()
    monkeypatch.setattr(
        client,
        "_create_account",
        lambda mailbox: pytest.fail("EWS must not be called"),
        raising=False,
    )

    with pytest.raises(module.MailboxNotAllowedError):
        client.get_delegated_account("other@example.com")


def test_delegated_account_uses_delegate_and_is_cached(monkeypatch):
    created = []

    class FakeAccount:
        def __init__(self, **kwargs):
            created.append(kwargs)

    monkeypatch.setattr(module, "Credentials", lambda **kwargs: kwargs)
    monkeypatch.setattr(module, "Configuration", lambda **kwargs: kwargs)
    monkeypatch.setattr(module, "Account", FakeAccount)

    client = OutlookClient(admin_config())
    first = client.get_delegated_account(" USER1@example.com ")
    second = client.get_delegated_account("user1@example.com")

    assert first is second
    assert created[1]["primary_smtp_address"] == "user1@example.com"
    assert created[1]["access_type"] == module.DELEGATE
    assert len(created) == 2


def test_mark_delegated_email_changes_and_saves_real_message_state(monkeypatch):
    saved = []
    message = SimpleNamespace(is_read=False, save=lambda: saved.append(True))
    inbox = SimpleNamespace(get=lambda **kwargs: message)
    account = SimpleNamespace(inbox=inbox)
    client = bare_client()
    monkeypatch.setattr(client, "get_delegated_account", lambda mailbox: account)

    assert client.mark_delegated_email("user1@example.com", "item-1", True) is True
    assert message.is_read is True
    assert saved == [True]


def test_get_delegated_attachment_returns_matching_attachment(monkeypatch):
    expected = SimpleNamespace(attachment_id=SimpleNamespace(id="attachment-2"))
    message = SimpleNamespace(
        attachments=[
            SimpleNamespace(attachment_id=SimpleNamespace(id="attachment-1")),
            expected,
        ]
    )
    client = bare_client()
    monkeypatch.setattr(client, "get_delegated_email", lambda mailbox, item_id: message)

    assert client.get_delegated_attachment(
        "user1@example.com", "item-1", "attachment-2"
    ) is expected


def test_get_delegated_meetings_uses_allowlisted_account_calendar(monkeypatch):
    meeting = SimpleNamespace(id="meeting-1")
    calls = []

    class FakeCalendarQuery:
        def view(self, start, end):
            calls.append(("view", start, end))
            return self

        def order_by(self, field):
            calls.append(("order_by", field))
            return self

        def __getitem__(self, value):
            calls.append(("slice", value))
            return [meeting][value]

    account = SimpleNamespace(calendar=FakeCalendarQuery())
    client = bare_client()
    monkeypatch.setattr(client, "get_delegated_account", lambda mailbox: account)
    start = datetime(2026, 8, 17, 1, tzinfo=timezone.utc)
    end = datetime(2026, 8, 18, 1, tzinfo=timezone.utc)

    result = client.get_delegated_meetings(
        "user1@example.com", start, end, limit=1
    )

    assert result == [meeting]
    assert calls == [
        ("view", start, end),
        ("order_by", "start"),
        ("slice", slice(None, 1, None)),
    ]


def test_reply_from_admin_sends_new_message_from_admin_account(monkeypatch):
    sender = SimpleNamespace(email_address="sender@example.com")
    original = SimpleNamespace(sender=sender, author=None, subject="Question")
    client = bare_client()
    sent = []
    monkeypatch.setattr(client, "get_delegated_email", lambda mailbox, item_id: original)
    monkeypatch.setattr(
        client,
        "send_admin_email",
        lambda recipients, subject, body, **kwargs: sent.append(
            (recipients, subject, body, kwargs)
        ),
        raising=False,
    )

    result = client.reply_from_admin(
        "user1@example.com", "item-1", "Answer", use_html=False
    )

    assert sent == [(["sender@example.com"], "Re: Question", "Answer", {"use_html": False})]
    assert result["source_mailbox"] == "user1@example.com"


class FakeQuerySet:
    def __init__(self, values):
        self.values = values

    def all(self):
        return self

    def filter(self, *args, **kwargs):
        return self

    def order_by(self, field):
        assert field == "-datetime_received"
        return self

    def __getitem__(self, value):
        return self.values[value]


def test_list_search_and_get_stay_in_selected_delegated_account(monkeypatch):
    email = SimpleNamespace(id="item-1")
    query = FakeQuerySet([email])
    inbox = SimpleNamespace(
        all=query.all,
        filter=query.filter,
        get=lambda **kwargs: email,
    )
    account = SimpleNamespace(inbox=inbox)
    client = bare_client()
    monkeypatch.setattr(client, "get_delegated_account", lambda mailbox: account)

    assert client.list_delegated_emails("user1@example.com", limit=1) == [email]
    assert client.search_delegated_emails("user1@example.com", "needle", 1) == [email]
    assert client.get_delegated_email("user1@example.com", "item-1") is email


def test_missing_attachment_raises_specific_error(monkeypatch):
    message = SimpleNamespace(attachments=[])
    client = bare_client()
    monkeypatch.setattr(client, "get_delegated_email", lambda mailbox, item_id: message)

    with pytest.raises(module.AttachmentNotFoundError):
        client.get_delegated_attachment(
            "user1@example.com", "item-1", "attachment-missing"
        )


def test_admin_draft_and_send_use_admin_primary_account(monkeypatch):
    created = []

    class FakeMessage:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            self.id = "draft-1"
            self.saved = False
            self.sent = False
            created.append(self)

        def save(self):
            self.saved = True

        def send_and_save(self):
            self.sent = True

    monkeypatch.setattr(module, "Message", FakeMessage)
    client = bare_client()

    draft = client.create_admin_draft(
        ["to@example.com"], "Draft", "Body", use_html=False
    )
    assert draft.saved is True
    assert draft.kwargs["account"] is client.account

    assert client.send_admin_email(
        ["to@example.com"], "Message", "Body", use_html=False
    ) is True
    assert created[-1].sent is True
    assert created[-1].kwargs["account"] is client.account


def test_ews_exception_log_excludes_sensitive_payload(caplog):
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
