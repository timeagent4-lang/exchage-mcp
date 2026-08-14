from __future__ import annotations

from datetime import UTC

import pytest
from pydantic import ValidationError

from mail_mcp.domain.models import (
    MailListInput,
    MailReplyInput,
    MailSearchInput,
    MailSendInput,
)


def test_send_normalizes_and_deduplicates_recipients_across_fields() -> None:
    model = MailSendInput(
        to=["USER@Company.Test", "second@company.test"],
        cc=["user@company.test", "third@external.test"],
        bcc=["THIRD@EXTERNAL.TEST", "hidden@company.test"],
        subject="Quarterly update",
        body_text="Body",
        idempotency_key="send-0001",
    )

    assert model.to == ("user@company.test", "second@company.test")
    assert model.cc == ("third@external.test",)
    assert model.bcc == ("hidden@company.test",)


@pytest.mark.parametrize(
    "address",
    ["victim@company.test\r\nBcc: attacker@external.test", "not-an-email"],
)
def test_send_rejects_header_injection_and_invalid_email(address: str) -> None:
    with pytest.raises(ValidationError):
        MailSendInput(
            to=[address],
            subject="Subject",
            body_text="Body",
            idempotency_key="send-0001",
        )


def test_send_requires_recipient_and_enforces_content_limits() -> None:
    with pytest.raises(ValidationError):
        MailSendInput(
            to=[], subject="Subject", body_text="Body", idempotency_key="send-0001"
        )
    with pytest.raises(ValidationError):
        MailSendInput(
            to=["user@company.test"],
            subject="x" * 999,
            body_text="Body",
            idempotency_key="send-0001",
        )
    with pytest.raises(ValidationError):
        MailSendInput(
            to=["user@company.test"],
            subject="Subject",
            body_text="x" * 100_001,
            idempotency_key="send-0001",
        )


def test_send_forbids_model_supplied_sender_or_confirmation() -> None:
    with pytest.raises(ValidationError):
        MailSendInput(
            to=["user@company.test"],
            subject="Subject",
            body_text="Body",
            idempotency_key="send-0001",
            from_address="attacker@company.test",
            confirmed=True,
        )


def test_search_requires_a_filter_and_utc_range() -> None:
    with pytest.raises(ValidationError):
        MailSearchInput()
    with pytest.raises(ValidationError):
        MailSearchInput(text="quarterly", received_after="2026-08-14T12:00:00+08:00")
    with pytest.raises(ValidationError):
        MailSearchInput(
            text="quarterly",
            received_after="2026-08-14T05:00:00Z",
            received_before="2026-08-14T04:00:00Z",
        )

    model = MailSearchInput(
        sender="BOSS@Company.Test",
        received_after="2026-08-14T03:00:00Z",
        received_before="2026-08-14T04:00:00Z",
    )
    assert model.sender == "boss@company.test"
    assert model.received_after is not None
    assert model.received_after.tzinfo == UTC


@pytest.mark.parametrize("page_size", [0, 51])
def test_list_rejects_page_size_outside_contract(page_size: int) -> None:
    with pytest.raises(ValidationError):
        MailListInput(page_size=page_size)


def test_reply_mode_and_idempotency_key_are_strict() -> None:
    with pytest.raises(ValidationError):
        MailReplyInput(
            message_ref="ref",
            mode="forward",
            body_text="Body",
            idempotency_key="reply-0001",
        )
    with pytest.raises(ValidationError):
        MailReplyInput(
            message_ref="ref",
            mode="sender",
            body_text="Body",
            idempotency_key="short",
        )
