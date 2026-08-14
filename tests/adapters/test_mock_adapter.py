from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from mail_mcp.adapters.mock import MockExchangeAdapter
from mail_mcp.domain.exchange import (
    ExchangeAttachmentMetadata,
    ExchangeFolder,
    ExchangeMessage,
    ExchangeSearchQuery,
    ExchangeUnavailable,
)

NOW = datetime(2026, 8, 14, 5, 0, tzinfo=UTC)


def seeded_adapter() -> MockExchangeAdapter:
    adapter = MockExchangeAdapter(clock=lambda: NOW)
    folders = (
        ExchangeFolder("inbox", None, "Inbox", "inbox", 2, 1),
        ExchangeFolder("sent", None, "Sent Items", "sent", 0, 0),
        ExchangeFolder("drafts", None, "Drafts", "drafts", 0, 0),
        ExchangeFolder("custom", None, "Projects", "custom", 0, 0),
    )
    messages = (
        ExchangeMessage(
            item_id="message-1",
            change_key="change-1",
            folder_id="inbox",
            subject="Quarterly plan",
            sender="boss@company.test",
            to=("user@company.test",),
            cc=("colleague@company.test",),
            bcc=(),
            received_at=NOW - timedelta(minutes=10),
            sent_at=NOW - timedelta(minutes=11),
            is_read=False,
            has_attachments=True,
            size=2048,
            body_text="Review the quarterly plan.",
            body_html=None,
            internet_message_id="<message-1@company.test>",
            references=("<parent@company.test>",),
            attachments=(
                ExchangeAttachmentMetadata(
                    attachment_id="attachment-1",
                    filename="plan.txt",
                    media_type="text/plain",
                    size=4,
                    is_item_attachment=False,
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
            size=512,
            body_text="Routine content",
            body_html=None,
            internet_message_id="<message-2@company.test>",
            references=(),
            attachments=(),
        ),
    )
    adapter.seed_mailbox(
        "user@company.test",
        folders=folders,
        messages=messages,
        attachment_contents={"attachment-1": b"plan"},
    )
    adapter.seed_mailbox(
        "super@company.test",
        folders=folders,
        messages=(),
        attachment_contents={},
    )
    return adapter


def test_list_is_deterministic_paginated_and_does_not_mark_read() -> None:
    adapter = seeded_adapter()

    first = adapter.list_messages("user@company.test", "inbox", offset=0, limit=1)
    second = adapter.list_messages("user@company.test", "inbox", offset=1, limit=1)
    unchanged = adapter.get_message("user@company.test", "message-1")

    assert [item.item_id for item in first.items] == ["message-1"]
    assert first.has_more is True
    assert [item.item_id for item in second.items] == ["message-2"]
    assert unchanged.is_read is False


def test_search_combines_text_sender_date_and_attachment_filters() -> None:
    adapter = seeded_adapter()
    query = ExchangeSearchQuery(
        text="quarterly",
        sender="boss@company.test",
        received_after=NOW - timedelta(hours=1),
        received_before=NOW,
        has_attachments=True,
    )

    page = adapter.search_messages(
        "user@company.test", "inbox", query, offset=0, limit=20
    )

    assert [item.item_id for item in page.items] == ["message-1"]


def test_attachment_content_is_loaded_only_by_explicit_attachment_call() -> None:
    adapter = seeded_adapter()

    detail = adapter.get_message("user@company.test", "message-1")
    assert detail.attachments[0].filename == "plan.txt"
    assert adapter.attachment_content_reads == 0

    attachment = adapter.get_attachment(
        "user@company.test", "message-1", "attachment-1"
    )
    assert attachment.content == b"plan"
    assert adapter.attachment_content_reads == 1


def test_send_saves_copy_in_actual_sender_sent_items() -> None:
    adapter = seeded_adapter()

    receipt = adapter.send_mail(
        sender_mailbox="user@company.test",
        to=("recipient@company.test",),
        cc=(),
        bcc=(),
        subject="Hello",
        body_text="Body",
    )
    sent = adapter.list_messages("user@company.test", "sent", offset=0, limit=20)

    assert receipt.sender == "user@company.test"
    assert receipt.sent_at == NOW
    assert len(sent.items) == 1
    assert sent.items[0].subject == "Hello"


def test_native_reply_sender_and_all_compute_safe_recipients() -> None:
    adapter = seeded_adapter()

    sender_receipt = adapter.reply(
        mailbox="user@company.test",
        item_id="message-1",
        mode="sender",
        body_text="Reply",
    )
    all_receipt = adapter.reply(
        mailbox="user@company.test",
        item_id="message-1",
        mode="all",
        body_text="Reply all",
    )

    assert sender_receipt.to == ("boss@company.test",)
    assert all_receipt.to == ("boss@company.test",)
    assert all_receipt.cc == ("colleague@company.test",)
    assert all_receipt.sender == "user@company.test"


def test_linked_reply_uses_super_mailbox_and_preserves_thread_headers() -> None:
    adapter = seeded_adapter()
    source = adapter.get_message("user@company.test", "message-1")

    receipt = adapter.send_linked_reply(
        sender_mailbox="super@company.test",
        source=source,
        to=("boss@company.test",),
        cc=(),
        subject="Re: Quarterly plan",
        body_text="Handled by admin",
    )

    assert receipt.sender == "super@company.test"
    sent = adapter.get_message("super@company.test", receipt.item_id)
    assert sent.internet_message_id is not None
    assert sent.in_reply_to == "<message-1@company.test>"
    assert sent.references == (
        "<parent@company.test>",
        "<message-1@company.test>",
    )


def test_fault_injection_fails_once_without_network() -> None:
    adapter = seeded_adapter()
    adapter.fail_next("send_mail", ExchangeUnavailable("offline"))

    with pytest.raises(ExchangeUnavailable):
        adapter.send_mail(
            sender_mailbox="user@company.test",
            to=("recipient@company.test",),
            cc=(),
            bcc=(),
            subject="Hello",
            body_text="Body",
        )

    receipt = adapter.send_mail(
        sender_mailbox="user@company.test",
        to=("recipient@company.test",),
        cc=(),
        bcc=(),
        subject="Hello",
        body_text="Body",
    )
    assert receipt.sender == "user@company.test"
