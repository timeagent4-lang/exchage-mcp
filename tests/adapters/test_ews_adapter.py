from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar

import pytest
from exchangelib.errors import ErrorAccessDenied, ErrorServerBusy

from mail_mcp.adapters.ews import EwsAdapter, ExchangelibAccountProvider
from mail_mcp.domain.exchange import (
    ExchangeBusy,
    ExchangeError,
    ExchangeItemNotFound,
    ExchangeMessage,
    ExchangeOutcomeUnknown,
    ExchangeSearchQuery,
    ExchangeUnavailable,
)


class _FakeCredentials:
    def __init__(self, username: str, password: str) -> None:
        self.username = username
        self.password = password


class _FakeConfiguration:
    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs


class _FakeAccount:
    created: ClassVar[list[_FakeAccount]] = []

    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs
        self.created.append(self)


def test_account_provider_uses_fixed_endpoint_impersonation_and_mailbox_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ca_file = tmp_path / "internal-ca.pem"
    ca_file.write_text("test-ca", encoding="utf-8")
    credential_value = tmp_path.name
    _FakeAccount.created.clear()
    monkeypatch.delenv("REQUESTS_CA_BUNDLE", raising=False)

    provider = ExchangelibAccountProvider(
        service_endpoint="https://mail.company.com/EWS/Exchange.asmx",
        username="svc-mail",
        password=credential_value,
        auth_type="ntlm",
        ca_bundle_file=ca_file,
        account_cls=_FakeAccount,
        configuration_cls=_FakeConfiguration,
        credentials_cls=_FakeCredentials,
    )

    first = provider.get_account("User@One.Example")
    again = provider.get_account(" user@one.example ")
    second = provider.get_account("other@one.example")
    write_account = provider.get_account("user@one.example", for_write=True)

    assert first is again
    assert second is not first
    assert write_account is not first
    assert len(_FakeAccount.created) == 3
    assert first.kwargs["primary_smtp_address"] == "user@one.example"
    assert first.kwargs["autodiscover"] is False
    assert first.kwargs["access_type"] == "impersonation"
    configuration = first.kwargs["config"]
    assert configuration.kwargs["service_endpoint"] == (
        "https://mail.company.com/EWS/Exchange.asmx"
    )
    assert configuration.kwargs["auth_type"] == "NTLM"
    assert configuration.kwargs["credentials"].username == "svc-mail"
    assert configuration.kwargs["credentials"].password == credential_value
    assert configuration.kwargs["retry_policy"].max_wait == 60
    assert write_account.kwargs["config"].kwargs["retry_policy"].__class__.__name__ == (
        "FailFast"
    )
    assert provider.ca_bundle_environment_value == str(ca_file.resolve())


@pytest.mark.parametrize(
    ("endpoint", "auth_type", "allow_basic"),
    [
        ("http://mail.company.com/EWS/Exchange.asmx", "ntlm", False),
        ("https://mail.company.com/EWS/Exchange.asmx", "basic", False),
    ],
)
def test_account_provider_rejects_insecure_connection_options(
    endpoint: str, auth_type: str, allow_basic: bool
) -> None:
    with pytest.raises(ValueError):
        ExchangelibAccountProvider(
            service_endpoint=endpoint,
            username="svc-mail",
            password="secret",
            auth_type=auth_type,
            allow_basic=allow_basic,
        )


class _Query:
    def __init__(self, values: list[Any]) -> None:
        self.values = values
        self.filters: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    def only(self, *_fields: str) -> _Query:
        return self

    def order_by(self, *_fields: str) -> _Query:
        return self

    def filter(self, *args: Any, **kwargs: Any) -> _Query:
        self.filters.append((args, kwargs))
        return self

    def __getitem__(self, item: slice) -> list[Any]:
        return self.values[item]


class _Folder:
    def __init__(
        self,
        folder_id: str,
        name: str,
        items: list[Any],
        *,
        kind_name: str = "Folder",
        parent: _Folder | None = None,
        folder_class: str = "IPF.Note",
    ) -> None:
        self.id = folder_id
        self.name = name
        self.parent = parent
        self.total_count = len(items)
        self.unread_count = sum(not item.is_read for item in items)
        self._items = items
        self.kind_name = kind_name
        self.folder_class = folder_class
        self.last_query: _Query | None = None

    def all(self) -> _Query:
        self.last_query = _Query(self._items)
        return self.last_query


class _Root:
    def __init__(self, folders: list[_Folder]) -> None:
        self._folders = folders

    def walk(self) -> tuple[_Folder, ...]:
        return tuple(self._folders)


class _AccountProvider:
    def __init__(self, account: Any) -> None:
        self.account = account
        self.requested_write_modes: list[bool] = []

    def get_account(self, mailbox: str, *, for_write: bool = False) -> Any:
        self.requested_write_modes.append(for_write)
        self.account.primary_smtp_address = mailbox
        return self.account


def _mailbox(value: str) -> SimpleNamespace:
    return SimpleNamespace(email_address=value)


def _message(item_id: str, folder: _Folder) -> SimpleNamespace:
    return SimpleNamespace(
        id=item_id,
        changekey=f"ck-{item_id}",
        folder=folder,
        subject=f"Subject {item_id}",
        sender=_mailbox("sender@example.net"),
        author=_mailbox("sender@example.net"),
        to_recipients=[_mailbox("user@company.com")],
        cc_recipients=[],
        bcc_recipients=[],
        datetime_received=datetime(2026, 8, 14, 2, 0, tzinfo=UTC),
        datetime_sent=datetime(2026, 8, 14, 1, 59, tzinfo=UTC),
        is_read=False,
        has_attachments=False,
        size=321,
        text_body="plain body",
        body=None,
        message_id=f"<{item_id}@example.net>",
        references="<parent@example.net>",
        in_reply_to="<parent@example.net>",
        attachments=[],
    )


def test_list_and_search_map_ews_items_without_changing_read_state() -> None:
    inbox = _Folder("inbox-id", "Inbox", [])
    items = [_message("m1", inbox), _message("m2", inbox)]
    inbox._items = items
    inbox.total_count = 2
    account = SimpleNamespace(root=_Root([inbox]), inbox=inbox, sent=None)
    adapter = EwsAdapter(_AccountProvider(account))

    page = adapter.list_messages(
        "user@company.com", "inbox-id", offset=0, limit=1
    )
    searched = adapter.search_messages(
        "user@company.com",
        "inbox-id",
        ExchangeSearchQuery(
            text="urgent",
            sender="sender@example.net",
            received_after=datetime(2026, 8, 1, tzinfo=UTC),
            has_attachments=True,
        ),
        offset=0,
        limit=10,
    )

    assert [item.item_id for item in page.items] == ["m1"]
    assert page.has_more is True
    assert [item.item_id for item in searched.items] == ["m1", "m2"]
    assert all(item.is_read is False for item in items)
    assert inbox.last_query is not None
    query_text = str(inbox.last_query.filters[0][0][0])
    assert "subject icontains 'urgent'" in query_text
    assert "body icontains 'urgent'" in query_text
    assert "sender__email_address iexact 'sender@example.net'" in query_text
    assert "has_attachments == True" in query_text


class _LoadedMessage:
    source: Any

    def __init__(self, **kwargs: Any) -> None:
        self.account = kwargs["account"]
        self.id = kwargs.get("id")
        self.changekey = kwargs.get("changekey")

    def refresh(self) -> Any:
        return self.source


def test_get_message_maps_body_thread_and_attachment_metadata_lazily() -> None:
    inbox = _Folder("inbox-id", "Inbox", [])

    class LazyAttachment:
        attachment_id = SimpleNamespace(id="att-1")
        name = "report.pdf"
        content_type = "application/pdf"
        size = 100
        is_item_attachment = False

        @property
        def content(self) -> bytes:
            raise AssertionError("metadata read must not download attachment content")

    source = _message("m1", inbox)
    source.attachments = [LazyAttachment()]
    source.has_attachments = True
    _LoadedMessage.source = source
    account = SimpleNamespace(root=_Root([inbox]), version=object())
    adapter = EwsAdapter(_AccountProvider(account), message_cls=_LoadedMessage)

    result = adapter.get_message("user@company.com", "m1", "ck-m1")

    assert result.body_text == "plain body"
    assert result.internet_message_id == "<m1@example.net>"
    assert result.references == ("<parent@example.net>",)
    assert result.attachments[0].attachment_id == "att-1"
    assert result.attachments[0].size == 100


def test_get_message_falls_back_to_plain_body_on_older_exchange() -> None:
    inbox = _Folder("inbox-id", "Inbox", [])
    source = _message("m1", inbox)
    del source.text_body
    source.body = "legacy plain body"
    _LoadedMessage.source = source
    account = SimpleNamespace(root=_Root([inbox]), version=object())
    adapter = EwsAdapter(_AccountProvider(account), message_cls=_LoadedMessage)

    result = adapter.get_message("user@company.com", "m1")

    assert result.body_text == "legacy plain body"
    assert result.body_html is None


def test_send_failure_is_outcome_unknown_and_does_not_retry() -> None:
    attempts = 0

    class FailingMessage:
        def __init__(self, **_kwargs: Any) -> None:
            pass

        def send_and_save(self) -> None:
            nonlocal attempts
            attempts += 1
            raise TimeoutError("endpoint and secret must never escape")

    account = SimpleNamespace(root=_Root([]), version=object())
    provider = _AccountProvider(account)
    adapter = EwsAdapter(provider, message_cls=FailingMessage)

    with pytest.raises(ExchangeOutcomeUnknown) as caught:
        adapter.send_mail(
            sender_mailbox="user@company.com",
            to=("dest@example.net",),
            cc=(),
            bcc=(),
            subject="subject",
            body_text="body",
        )

    assert attempts == 1
    assert provider.requested_write_modes == [True]
    assert "endpoint" not in str(caught.value)
    assert "secret" not in str(caught.value)


def test_read_transport_failure_is_safe_and_retryable() -> None:
    class BrokenRoot:
        def walk(self) -> tuple[Any, ...]:
            raise TimeoutError("https://mail.company.com secret")

    adapter = EwsAdapter(_AccountProvider(SimpleNamespace(root=BrokenRoot())))

    with pytest.raises(ExchangeUnavailable) as caught:
        adapter.list_folders("user@company.com")

    assert caught.value.retryable is True
    assert "mail.company.com" not in str(caught.value)


def test_unknown_message_id_maps_to_safe_not_found() -> None:
    class MissingMessage(_LoadedMessage):
        def refresh(self) -> Any:
            raise LookupError("internal id m-secret")

    account = SimpleNamespace(root=_Root([]), version=object())
    adapter = EwsAdapter(_AccountProvider(account), message_cls=MissingMessage)

    with pytest.raises(ExchangeItemNotFound) as caught:
        adapter.get_message("user@company.com", "m-secret")

    assert "m-secret" not in str(caught.value)


@dataclass(frozen=True)
class _SupportedField:
    name: str


def test_linked_reply_uses_supported_thread_fields_before_single_send() -> None:
    sent: list[dict[str, Any]] = []

    class SendingMessage:
        def __init__(self, **kwargs: Any) -> None:
            sent.append(kwargs)

        @classmethod
        def supported_fields(cls, _version: Any) -> tuple[_SupportedField, ...]:
            return (_SupportedField("in_reply_to"), _SupportedField("references"))

        def send_and_save(self) -> None:
            sent[-1]["sent"] = True

    account = SimpleNamespace(root=_Root([]), version=object())
    adapter = EwsAdapter(
        _AccountProvider(account),
        message_cls=SendingMessage,
        clock=lambda: datetime(2026, 8, 14, 3, 0, tzinfo=UTC),
    )
    source = ExchangeMessage(
        item_id="m1",
        change_key="ck1",
        folder_id="inbox",
        subject="Question",
        sender="person@example.net",
        to=("user@company.com",),
        cc=(),
        bcc=(),
        received_at=datetime(2026, 8, 14, 2, 0, tzinfo=UTC),
        sent_at=None,
        is_read=False,
        has_attachments=False,
        size=100,
        body_text="question",
        body_html=None,
        internet_message_id="<m1@example.net>",
        references=("<parent@example.net>",),
        attachments=(),
    )

    receipt = adapter.send_linked_reply(
        sender_mailbox="super@company.com",
        source=source,
        to=("person@example.net",),
        cc=(),
        subject="Re: Question",
        body_text="answer",
    )

    assert len(sent) == 1
    assert sent[0]["in_reply_to"] == "<m1@example.net>"
    assert sent[0]["references"] == "<parent@example.net> <m1@example.net>"
    assert sent[0]["sent"] is True
    assert receipt.warnings == ()


def test_linked_reply_warns_before_send_when_thread_fields_are_unsupported() -> None:
    sent: list[dict[str, Any]] = []

    class OldMessage:
        def __init__(self, **kwargs: Any) -> None:
            sent.append(kwargs)

        @classmethod
        def supported_fields(cls, _version: Any) -> tuple[_SupportedField, ...]:
            return ()

        def send_and_save(self) -> None:
            sent[-1]["sent"] = True

    account = SimpleNamespace(root=_Root([]), version=object())
    adapter = EwsAdapter(_AccountProvider(account), message_cls=OldMessage)
    source = ExchangeMessage(
        item_id="m1",
        change_key=None,
        folder_id="inbox",
        subject="Question",
        sender="person@example.net",
        to=(),
        cc=(),
        bcc=(),
        received_at=None,
        sent_at=None,
        is_read=False,
        has_attachments=False,
        size=None,
        body_text=None,
        body_html=None,
        internet_message_id="<m1@example.net>",
        references=(),
        attachments=(),
    )

    receipt = adapter.send_linked_reply(
        sender_mailbox="super@company.com",
        source=source,
        to=("person@example.net",),
        cc=(),
        subject="Re: Question",
        body_text="answer",
    )

    assert "in_reply_to" not in sent[0]
    assert "references" not in sent[0]
    assert receipt.warnings == ("THREAD_LINK_BEST_EFFORT",)


def test_basic_auth_requires_opt_in_and_uses_basic_without_custom_ca() -> None:
    _FakeAccount.created.clear()
    provider = ExchangelibAccountProvider(
        service_endpoint="https://mail.company.com/EWS/Exchange.asmx",
        username="svc-mail",
        password="fixture-value",
        auth_type="basic",
        allow_basic=True,
        account_cls=_FakeAccount,
        configuration_cls=_FakeConfiguration,
        credentials_cls=_FakeCredentials,
    )

    account = provider.get_account("user@company.com")

    assert account.kwargs["config"].kwargs["auth_type"] == "basic"
    assert provider.ca_bundle_environment_value is None


@pytest.mark.parametrize(
    ("username", "password", "auth_type"),
    [("", "value", "ntlm"), ("svc", "", "ntlm"), ("svc", "value", "oauth")],
)
def test_account_provider_rejects_missing_credentials_and_unknown_auth(
    username: str, password: str, auth_type: str
) -> None:
    with pytest.raises(ValueError):
        ExchangelibAccountProvider(
            service_endpoint="https://mail.company.com/EWS/Exchange.asmx",
            username=username,
            password=password,
            auth_type=auth_type,
        )


def test_list_folders_classifies_old_and_sensitive_known_folder_types() -> None:
    root_parent = _Folder("root", "Root", [])
    class_names = (
        "Inbox",
        "SentItems",
        "Drafts",
        "JunkEmail",
        "DeletedItems",
        "RecoverableItemsRoot",
        "ArchiveInbox",
        "Folder",
        "Calendar",
        "Contacts",
        "Tasks",
        "Outbox",
        "MsgFolderRoot",
    )
    folders = [
        type(name, (_Folder,), {})(name, name, [], parent=root_parent)
        for name in class_names
    ]
    folders.append(type("Folder", (_Folder,), {})("", "No ID", []))
    adapter = EwsAdapter(_AccountProvider(SimpleNamespace(root=_Root(folders))))

    result = adapter.list_folders("user@company.com")

    assert [folder.kind for folder in result] == [
        "inbox",
        "sent",
        "drafts",
        "junk",
        "deleted",
        "recoverable",
        "archive",
        "custom",
        "other",
        "other",
        "other",
        "other",
        "other",
    ]
    assert all(folder.parent_id == "root" for folder in result)


def test_list_folders_denies_unknown_and_non_mail_custom_folder_classes() -> None:
    root_parent = _Folder("root", "Root", [])
    ordinary_mail = type("Folder", (_Folder,), {})(
        "mail", "Project Mail", [], parent=root_parent, folder_class="IPF.Note"
    )
    calendar_custom = _Folder(
        "calendar", "Team Calendar", [], parent=root_parent, folder_class="IPF.Appointment"
    )
    unknown = _Folder(
        "unknown", "Unknown", [], parent=root_parent, folder_class=""
    )
    adapter = EwsAdapter(
        _AccountProvider(SimpleNamespace(root=_Root([ordinary_mail, calendar_custom, unknown])))
    )

    result = adapter.list_folders("user@company.com")

    assert [folder.kind for folder in result] == ["custom", "other", "other"]


def test_empty_search_uses_no_restriction_and_validates_page_bounds() -> None:
    inbox = _Folder("inbox", "Inbox", [])
    account = SimpleNamespace(root=_Root([inbox]))
    adapter = EwsAdapter(_AccountProvider(account))

    result = adapter.search_messages(
        "user@company.com",
        "inbox",
        ExchangeSearchQuery(received_before=datetime(2026, 8, 14, tzinfo=UTC)),
        offset=0,
        limit=1,
    )

    assert result.items == ()
    assert inbox.last_query is not None
    assert "datetime_received <=" in str(inbox.last_query.filters[0][0][0])
    with pytest.raises(ValueError, match="pagination"):
        adapter.list_messages("user@company.com", "inbox", offset=-1, limit=1)


def test_get_attachment_downloads_file_content_and_marks_item_attachment() -> None:
    inbox = _Folder("inbox", "Inbox", [])
    source = _message("m1", inbox)
    reads = 0

    class FileValue:
        attachment_id = SimpleNamespace(id="file-1")
        name = None
        content_type = None
        size = 0
        is_item_attachment = False

        @property
        def content(self) -> bytes:
            nonlocal reads
            reads += 1
            return b"file-content"

    item_value = SimpleNamespace(
        attachment_id=SimpleNamespace(id="item-1"),
        name="message.eml",
        content_type="message/rfc822",
        size=20,
        is_item_attachment=True,
    )
    source.attachments = [FileValue(), item_value]
    _LoadedMessage.source = source
    adapter = EwsAdapter(
        _AccountProvider(SimpleNamespace(root=_Root([inbox]), version=object())),
        message_cls=_LoadedMessage,
    )

    file_result = adapter.get_attachment("user@company.com", "m1", "file-1")
    item_result = adapter.get_attachment("user@company.com", "m1", "item-1")

    assert file_result.filename == "attachment"
    assert file_result.media_type == "application/octet-stream"
    assert file_result.size == len(b"file-content")
    assert file_result.content == b"file-content"
    assert reads == 1
    assert item_result.is_item_attachment is True
    assert item_result.content == b""
    with pytest.raises(ExchangeItemNotFound):
        adapter.get_attachment("user@company.com", "m1", "missing")


def test_send_success_uses_write_account_and_returns_normalized_receipt() -> None:
    sent: list[dict[str, Any]] = []

    class SendingMessage:
        def __init__(self, **kwargs: Any) -> None:
            sent.append(kwargs)

        def send_and_save(self) -> None:
            sent[-1]["sent"] = True

    provider = _AccountProvider(SimpleNamespace(root=_Root([]), version=object()))
    adapter = EwsAdapter(
        provider,
        message_cls=SendingMessage,
        clock=lambda: datetime(2026, 8, 14, 5, 0, tzinfo=UTC),
    )

    receipt = adapter.send_mail(
        sender_mailbox=" User@Company.COM ",
        to=("dest@example.net",),
        cc=("copy@example.net",),
        bcc=(),
        subject="Subject",
        body_text="Body",
    )

    assert provider.requested_write_modes == [True]
    assert sent[0]["sent"] is True
    assert receipt.sender == "user@company.com"
    assert receipt.sent_at == datetime(2026, 8, 14, 5, 0, tzinfo=UTC)


@pytest.mark.parametrize("mode", ["sender", "all"])
def test_native_reply_uses_fail_fast_account_and_one_native_operation(mode: str) -> None:
    operations: list[str] = []
    inbox = _Folder("inbox", "Inbox", [])
    source = _message("m1", inbox)
    source.to_recipients = [
        _mailbox("user@company.com"),
        _mailbox("other@company.com"),
    ]
    source.cc_recipients = [_mailbox("copy@company.com")]
    source.reply = lambda **_kwargs: operations.append("sender")
    source.reply_all = lambda **_kwargs: operations.append("all")

    class NativeMessage(_LoadedMessage):
        pass

    NativeMessage.source = source
    provider = _AccountProvider(SimpleNamespace(root=_Root([inbox]), version=object()))
    adapter = EwsAdapter(provider, message_cls=NativeMessage)

    receipt = adapter.reply(
        mailbox="user@company.com",
        item_id="m1",
        mode=mode,  # type: ignore[arg-type]
        body_text="reply",
    )

    assert provider.requested_write_modes == [True]
    assert operations == [mode]
    assert receipt.to[0] == "sender@example.net"
    if mode == "all":
        assert receipt.cc == ("copy@company.com",)


@pytest.mark.parametrize(
    ("error", "expected_type"),
    [
        (ErrorServerBusy("soap-detail-123"), ExchangeBusy),
        (ErrorAccessDenied("soap-detail-123"), ExchangeError),
    ],
)
def test_read_errors_are_mapped_without_exposing_ews_detail(
    error: Exception, expected_type: type[ExchangeError]
) -> None:
    class BrokenRoot:
        def walk(self) -> tuple[Any, ...]:
            raise error

    adapter = EwsAdapter(_AccountProvider(SimpleNamespace(root=BrokenRoot())))

    with pytest.raises(expected_type) as caught:
        adapter.list_folders("user@company.com")

    assert "soap-detail-123" not in str(caught.value)
