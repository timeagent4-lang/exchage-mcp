from __future__ import annotations

import base64
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from mail_mcp.adapters.mock import MockExchangeAdapter
from mail_mcp.domain.authorization import AuthorizationService, Principal
from mail_mcp.domain.exchange import (
    ExchangeAttachmentMetadata,
    ExchangeBusy,
    ExchangeFolder,
    ExchangeMessage,
)
from mail_mcp.domain.mail_service import MailService
from mail_mcp.domain.models import (
    MailGetAttachmentInput,
    MailGetInput,
    MailListFoldersInput,
    MailListInput,
    MailSearchInput,
)
from mail_mcp.security.keyring import HmacKeyring
from mail_mcp.security.references import ReferenceSigner
from mail_mcp.storage.audit import AuditStore, EmergencyAuditStore
from mail_mcp.storage.database import Database
from mail_mcp.storage.write_gate import WriteGate

NOW = datetime(2026, 8, 14, 6, 0, tzinfo=UTC)
USER = Principal(sub="user-1", client_id="client-1", scopes=("mail:mcp",))
ADMIN = Principal(sub="admin-1", client_id="client-1", scopes=("mail:mcp",))


def write_ring(path: Path, kid: str, value: bytes) -> HmacKeyring:
    encoded = base64.urlsafe_b64encode(value * 32).decode().rstrip("=")
    path.write_text(
        json.dumps({"current_kid": kid, "keys": {kid: encoded}}), encoding="utf-8"
    )
    return HmacKeyring.load(path)


def build_service(tmp_path: Path) -> tuple[Database, MockExchangeAdapter, MailService]:
    database = Database(tmp_path / "mail-mcp.db")
    database.migrate()
    now_text = NOW.isoformat().replace("+00:00", "Z")
    with database.connect() as connection:
        connection.execute(
            """INSERT INTO applications
               (id, client_id, name, super_mailbox, allow_external_recipients,
                created_at, updated_at)
               VALUES ('app-1', 'client-1', 'App', 'super@company.test', 1, ?, ?)""",
            (now_text, now_text),
        )
        connection.executemany(
            """INSERT INTO memberships
               (id, application_id, user_sub, role, mailbox, created_at, updated_at)
               VALUES (?, 'app-1', ?, ?, ?, ?, ?)""",
            [
                ("admin", "admin-1", "ADMIN", None, now_text, now_text),
                ("user", "user-1", "USER", "user@company.test", now_text, now_text),
            ],
        )

    folders = (
        ExchangeFolder("inbox", None, "Inbox", "inbox", 2, 1),
        ExchangeFolder("sent", None, "Sent Items", "sent", 0, 0),
        ExchangeFolder("custom", None, "Projects", "custom", 0, 0),
        ExchangeFolder("drafts", None, "Drafts", "drafts", 0, 0),
        ExchangeFolder("junk", None, "Junk Email", "junk", 0, 0),
        ExchangeFolder("calendar", None, "Calendar", "other", 0, 0),
    )
    messages = (
        ExchangeMessage(
            item_id="message-1",
            change_key="change-1",
            folder_id="inbox",
            subject="Quarterly report",
            sender="boss@company.test",
            to=("user@company.test",),
            cc=("reviewer@company.test",),
            bcc=(),
            received_at=NOW - timedelta(minutes=5),
            sent_at=NOW - timedelta(minutes=6),
            is_read=False,
            has_attachments=True,
            size=1000,
            body_text=None,
            body_html="<p>Hello<br>team</p><script>bad()</script>",
            internet_message_id="<message-1@company.test>",
            references=(),
            attachments=(
                ExchangeAttachmentMetadata(
                    "attachment-1", "report.txt", "text/plain", 6, False
                ),
            ),
        ),
        ExchangeMessage(
            item_id="message-2",
            change_key=None,
            folder_id="inbox",
            subject="Routine notice",
            sender="notice@company.test",
            to=("user@company.test",),
            cc=(),
            bcc=(),
            received_at=NOW - timedelta(hours=2),
            sent_at=NOW - timedelta(hours=2),
            is_read=True,
            has_attachments=False,
            size=500,
            body_text="Routine body",
            body_html=None,
            internet_message_id="<message-2@company.test>",
            references=(),
            attachments=(),
        ),
    )
    adapter = MockExchangeAdapter(clock=lambda: NOW)
    adapter.seed_mailbox(
        "user@company.test",
        folders=folders,
        messages=messages,
        attachment_contents={"attachment-1": b"report"},
    )
    adapter.seed_mailbox(
        "super@company.test", folders=folders, messages=(), attachment_contents={}
    )
    audit_ring = write_ring(tmp_path / "audit.json", "audit-v1", b"A")
    reference_ring = write_ring(tmp_path / "reference.json", "reference-v1", b"R")
    audit = AuditStore(database, audit_ring)
    service = MailService(
        authorization=AuthorizationService(database),
        exchange=adapter,
        references=ReferenceSigner(reference_ring, clock=lambda: NOW),
        audit=audit,
        write_gate=WriteGate(database, audit, clock=lambda: NOW),
        emergency=EmergencyAuditStore(tmp_path / "emergency.jsonl", audit_ring),
        internal_domains={"company.test"},
        clock=lambda: NOW,
    )
    return database, adapter, service


def test_list_paginates_with_signed_cursor_and_preserves_unread_state(tmp_path: Path) -> None:
    _, adapter, service = build_service(tmp_path)

    first = service.mail_list(USER, MailListInput(page_size=1))
    assert first.ok is True
    assert first.data is not None
    assert [item.subject for item in first.data.items] == ["Quarterly report"]
    assert first.data.next_cursor is not None

    second = service.mail_list(
        USER, MailListInput(page_size=1, cursor=first.data.next_cursor)
    )
    assert second.ok is True
    assert second.data is not None
    assert [item.subject for item in second.data.items] == ["Routine notice"]
    assert adapter.get_message("user@company.test", "message-1").is_read is False


def test_get_uses_signed_reference_and_sanitizes_html(tmp_path: Path) -> None:
    _, _, service = build_service(tmp_path)
    listed = service.mail_list(USER, MailListInput(page_size=1))
    assert listed.data is not None
    message_ref = listed.data.items[0].message_ref

    result = service.mail_get(USER, MailGetInput(message_ref=message_ref))

    assert result.ok is True
    assert result.data is not None
    assert result.data.body_text == "Hello\nteam"
    assert result.data.body_truncated is False
    assert result.data.attachments[0].filename == "report.txt"
    assert result.data.attachments[0].attachment_ref


def test_folder_list_excludes_sensitive_system_folders(tmp_path: Path) -> None:
    _, _, service = build_service(tmp_path)

    result = service.mail_list_folders(USER, MailListFoldersInput())

    assert result.ok is True
    assert result.data is not None
    assert [folder.display_name for folder in result.data] == [
        "Inbox",
        "Sent Items",
        "Projects",
    ]


def test_search_returns_only_matching_messages(tmp_path: Path) -> None:
    _, _, service = build_service(tmp_path)

    result = service.mail_search(
        USER,
        MailSearchInput(text="quarterly", has_attachments=True, page_size=20),
    )

    assert result.ok is True
    assert result.data is not None
    assert [item.subject for item in result.data.items] == ["Quarterly report"]


def test_attachment_requires_bound_refs_and_returns_bytes_outside_json(tmp_path: Path) -> None:
    _, adapter, service = build_service(tmp_path)
    listed = service.mail_list(USER, MailListInput(page_size=1))
    assert listed.data is not None
    detail = service.mail_get(
        USER, MailGetInput(message_ref=listed.data.items[0].message_ref)
    )
    assert detail.data is not None

    download = service.mail_get_attachment(
        USER,
        MailGetAttachmentInput(
            message_ref=detail.data.message_ref,
            attachment_ref=detail.data.attachments[0].attachment_ref,
        ),
    )

    assert download.response.ok is True
    assert download.response.data is not None
    assert download.response.data.sha256 == (
        "845e91831319e89c4d656bdb80c278ac09a7230d61e5dfd2e1b1fbb436ac8917"
    )
    assert download.content == b"report"
    assert adapter.attachment_content_reads == 1


def test_user_mailbox_override_is_denied_and_audited_without_exchange(tmp_path: Path) -> None:
    database, _, service = build_service(tmp_path)

    result = service.mail_list(
        USER, MailListInput(mailbox="super@company.test", page_size=20)
    )

    assert result.ok is False
    assert result.error is not None
    assert result.error.code == "PERMISSION_DENIED"
    with database.connect() as connection:
        phases = [
            row[0]
            for row in connection.execute(
                "SELECT phase FROM audit_events ORDER BY chain_index"
            ).fetchall()
        ]
    assert phases == ["RECEIVED", "DENIED"]


def test_admin_can_read_managed_user_mailbox_but_refs_remain_admin_bound(
    tmp_path: Path,
) -> None:
    _, _, service = build_service(tmp_path)
    admin_list = service.mail_list(
        ADMIN, MailListInput(mailbox="user@company.test", page_size=1)
    )
    assert admin_list.data is not None

    user_attempt = service.mail_get(
        USER, MailGetInput(message_ref=admin_list.data.items[0].message_ref)
    )

    assert user_attempt.ok is False
    assert user_attempt.error is not None
    assert user_attempt.error.code == "INVALID_REFERENCE"


@pytest.mark.parametrize(
    ("metadata", "expected_code"),
    [
        (
            ExchangeAttachmentMetadata(
                "item-attachment", "message.eml", "message/rfc822", 100, True
            ),
            "UNSUPPORTED_ATTACHMENT_TYPE",
        ),
        (
            ExchangeAttachmentMetadata(
                "large-attachment",
                "large.bin",
                "application/octet-stream",
                5 * 1024 * 1024 + 1,
                False,
            ),
            "ATTACHMENT_TOO_LARGE",
        ),
    ],
)
def test_attachment_policy_rejects_item_and_oversized_metadata_before_download(
    tmp_path: Path,
    metadata: ExchangeAttachmentMetadata,
    expected_code: str,
) -> None:
    _, adapter, service = build_service(tmp_path)
    message = adapter.get_message("user@company.test", "message-1")
    adapter.seed_mailbox(
        "user@company.test",
        folders=adapter.list_folders("user@company.test"),
        messages=(replace(message, attachments=(metadata,)),),
        attachment_contents={metadata.attachment_id: b"not-read"},
    )
    listed = service.mail_list(USER, MailListInput(page_size=1))
    assert listed.data is not None
    detail = service.mail_get(USER, MailGetInput(message_ref=listed.data.items[0].message_ref))
    assert detail.data is not None

    result = service.mail_get_attachment(
        USER,
        MailGetAttachmentInput(
            message_ref=detail.data.message_ref,
            attachment_ref=detail.data.attachments[0].attachment_ref,
        ),
    )

    assert result.response.ok is False
    assert result.response.error is not None
    assert result.response.error.code == expected_code
    assert result.content is None
    assert adapter.attachment_content_reads == 0


def test_read_adapter_busy_error_is_safe_retryable_and_audited(tmp_path: Path) -> None:
    database, adapter, service = build_service(tmp_path)
    adapter.fail_next("list_folders", ExchangeBusy("internal server detail"))

    result = service.mail_list(USER, MailListInput())

    assert result.ok is False
    assert result.error is not None
    assert result.error.code == "EXCHANGE_BUSY"
    assert result.error.retryable is True
    assert "internal server detail" not in result.error.message
    with database.connect() as connection:
        phases = connection.execute(
            "SELECT phase FROM audit_events ORDER BY chain_index"
        ).fetchall()
    assert [row[0] for row in phases] == ["RECEIVED", "FAILED"]
