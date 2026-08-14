from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

from mail_mcp.domain.exchange import ExchangeOutcomeUnknown, ExchangeUnavailable
from mail_mcp.domain.models import MailListInput, MailReplyInput, MailSendInput
from tests.domain.test_mail_service_read import ADMIN, USER, build_service


def send_request(*, idempotency_key: str = "send-key-0001") -> MailSendInput:
    return MailSendInput(
        to=["recipient@company.test"],
        subject="Status update",
        body_text="Plain text body",
        idempotency_key=idempotency_key,
    )


def test_user_send_is_idempotent_and_saved_in_own_sent_items(tmp_path: Path) -> None:
    database, adapter, service = build_service(tmp_path)
    request = send_request()

    first = service.mail_send(USER, request)
    duplicate = service.mail_send(USER, request)

    assert first.ok is True
    assert first.data is not None
    assert first.data.sender == "user@company.test"
    assert duplicate.ok is True
    assert duplicate.data == first.data
    sent = adapter.list_messages("user@company.test", "sent", offset=0, limit=20)
    assert len(sent.items) == 1
    with database.connect() as connection:
        phases = [
            row[0]
            for row in connection.execute(
                "SELECT phase FROM audit_events WHERE request_id = ? ORDER BY chain_index",
                (first.request_id,),
            ).fetchall()
        ]
        audit_rows = connection.execute(
            "SELECT * FROM audit_events WHERE request_id = ? ORDER BY chain_index",
            (first.request_id,),
        ).fetchall()
    assert phases == ["RECEIVED", "AUTHORIZED", "COMPLETED"]
    serialized_audit = json.dumps([dict(row) for row in audit_rows], sort_keys=True)
    assert request.subject not in serialized_audit
    assert request.body_text not in serialized_audit


def test_admin_send_always_uses_super_mailbox(tmp_path: Path) -> None:
    _, adapter, service = build_service(tmp_path)

    result = service.mail_send(ADMIN, send_request())

    assert result.ok is True
    assert result.data is not None
    assert result.data.sender == "super@company.test"
    assert len(
        adapter.list_messages("super@company.test", "sent", offset=0, limit=20).items
    ) == 1
    assert len(adapter.list_messages("user@company.test", "sent", offset=0, limit=20).items) == 0


def test_external_recipient_policy_denies_before_adapter_call(tmp_path: Path) -> None:
    database, adapter, service = build_service(tmp_path)
    with database.connect() as connection:
        connection.execute(
            "UPDATE applications SET allow_external_recipients = 0 WHERE id = 'app-1'"
        )

    result = service.mail_send(
        USER,
        MailSendInput(
            to=["outside@external.test"],
            subject="External",
            body_text="Body",
            idempotency_key="external-0001",
        ),
    )

    assert result.ok is False
    assert result.error is not None
    assert result.error.code == "EXTERNAL_RECIPIENT_DENIED"
    assert len(adapter.list_messages("user@company.test", "sent", offset=0, limit=20).items) == 0


def test_user_native_reply_sender_is_idempotent(tmp_path: Path) -> None:
    _, adapter, service = build_service(tmp_path)
    listed = service.mail_list(USER, MailListInput(page_size=1))
    assert listed.data is not None
    request = MailReplyInput(
        message_ref=listed.data.items[0].message_ref,
        mode="sender",
        body_text="Acknowledged",
        idempotency_key="reply-key-0001",
    )

    first = service.mail_reply(USER, request)
    duplicate = service.mail_reply(USER, request)

    assert first.ok is True
    assert first.data is not None
    assert first.data.sender == "user@company.test"
    assert first.data.to == ("boss@company.test",)
    assert duplicate.data == first.data
    assert len(adapter.list_messages("user@company.test", "sent", offset=0, limit=20).items) == 1


def test_admin_cross_mailbox_reply_all_is_sent_by_super_mailbox(tmp_path: Path) -> None:
    _, adapter, service = build_service(tmp_path)
    listed = service.mail_list(
        ADMIN, MailListInput(mailbox="user@company.test", page_size=1)
    )
    assert listed.data is not None

    result = service.mail_reply(
        ADMIN,
        MailReplyInput(
            message_ref=listed.data.items[0].message_ref,
            mode="all",
            body_text="Handled centrally",
            idempotency_key="reply-key-0002",
        ),
    )

    assert result.ok is True
    assert result.data is not None
    assert result.data.sender == "super@company.test"
    assert result.data.to == ("boss@company.test",)
    assert result.data.cc == ("reviewer@company.test",)
    sent = adapter.list_messages("super@company.test", "sent", offset=0, limit=20)
    assert len(sent.items) == 1
    detail = adapter.get_message("super@company.test", sent.items[0].item_id)
    assert detail.in_reply_to == "<message-1@company.test>"
    assert detail.cc == ("reviewer@company.test",)


def test_reply_rejects_invalid_source_address_before_adapter_write(tmp_path: Path) -> None:
    _, adapter, service = build_service(tmp_path)
    folders = adapter.list_folders("user@company.test")
    source = replace(
        adapter.get_message("user@company.test", "message-1"),
        sender="boss@company.test\r\nBcc: attacker@external.test",
    )
    adapter.seed_mailbox(
        "user@company.test",
        folders=folders,
        messages=(source,),
        attachment_contents={"attachment-1": b"report"},
    )
    listed = service.mail_list(USER, MailListInput(page_size=1))
    assert listed.data is not None

    result = service.mail_reply(
        USER,
        MailReplyInput(
            message_ref=listed.data.items[0].message_ref,
            mode="sender",
            body_text="No unsafe reply",
            idempotency_key="reply-invalid-source",
        ),
    )

    assert result.ok is False
    assert result.error is not None
    assert result.error.code == "INVALID_ARGUMENT"
    assert adapter.list_messages("user@company.test", "sent", offset=0, limit=20).items == ()


def test_user_reply_all_is_denied_without_sending(tmp_path: Path) -> None:
    _, adapter, service = build_service(tmp_path)
    listed = service.mail_list(USER, MailListInput(page_size=1))
    assert listed.data is not None

    result = service.mail_reply(
        USER,
        MailReplyInput(
            message_ref=listed.data.items[0].message_ref,
            mode="all",
            body_text="Should not send",
            idempotency_key="reply-key-0003",
        ),
    )

    assert result.ok is False
    assert result.error is not None
    assert result.error.code == "PERMISSION_DENIED"
    assert len(adapter.list_messages("user@company.test", "sent", offset=0, limit=20).items) == 0


def test_result_audit_failure_writes_emergency_and_blocks_duplicate(tmp_path: Path) -> None:
    database, adapter, service = build_service(tmp_path)
    with database.connect() as connection:
        connection.execute(
            """CREATE TRIGGER fail_result_audit
               BEFORE INSERT ON audit_events
               WHEN NEW.phase IN ('COMPLETED', 'FAILED')
               BEGIN SELECT RAISE(ABORT, 'simulated result audit failure'); END"""
        )
    request = send_request(idempotency_key="send-key-unknown")

    first = service.mail_send(USER, request)
    duplicate = service.mail_send(USER, request)

    assert first.ok is False
    assert first.error is not None
    assert first.error.code == "OPERATION_OUTCOME_UNKNOWN"
    assert duplicate.ok is False
    assert duplicate.error is not None
    assert duplicate.error.code == "IDEMPOTENCY_IN_DOUBT"
    assert len(adapter.list_messages("user@company.test", "sent", offset=0, limit=20).items) == 1
    assert (tmp_path / "emergency.jsonl").stat().st_size > 0


def test_received_audit_failure_prevents_adapter_call(tmp_path: Path) -> None:
    database, adapter, service = build_service(tmp_path)
    with database.connect() as connection:
        connection.execute(
            """CREATE TRIGGER fail_received_audit
               BEFORE INSERT ON audit_events
               WHEN NEW.phase = 'RECEIVED'
               BEGIN SELECT RAISE(ABORT, 'simulated received audit failure'); END"""
        )

    result = service.mail_send(USER, send_request())

    assert result.ok is False
    assert result.error is not None
    assert result.error.code == "INTERNAL_ERROR"
    assert len(adapter.list_messages("user@company.test", "sent", offset=0, limit=20).items) == 0


def test_definite_adapter_failure_is_cached_without_second_send(tmp_path: Path) -> None:
    _, adapter, service = build_service(tmp_path)
    adapter.fail_next("send_mail", ExchangeUnavailable("private endpoint detail"))
    request = send_request(idempotency_key="send-key-failed")

    first = service.mail_send(USER, request)
    duplicate = service.mail_send(USER, request)

    assert first.ok is False
    assert first.error is not None
    assert first.error.code == "EXCHANGE_UNAVAILABLE"
    assert first.error.retryable is True
    assert "private endpoint" not in first.error.message
    assert duplicate.ok is False
    assert duplicate.error == first.error
    assert len(adapter.list_messages("user@company.test", "sent", offset=0, limit=20).items) == 0


def test_unknown_adapter_outcome_blocks_same_idempotency_key(tmp_path: Path) -> None:
    _, adapter, service = build_service(tmp_path)
    adapter.fail_next("send_mail", ExchangeOutcomeUnknown("connection dropped"))
    request = send_request(idempotency_key="send-key-doubt")

    first = service.mail_send(USER, request)
    duplicate = service.mail_send(USER, request)

    assert first.ok is False
    assert first.error is not None
    assert first.error.code == "OPERATION_OUTCOME_UNKNOWN"
    assert duplicate.ok is False
    assert duplicate.error is not None
    assert duplicate.error.code == "IDEMPOTENCY_IN_DOUBT"


def test_emergency_file_failure_disables_following_writes(tmp_path: Path) -> None:
    database, adapter, service = build_service(tmp_path)
    (tmp_path / "emergency.jsonl").mkdir()
    with database.connect() as connection:
        connection.execute(
            """CREATE TRIGGER fail_result_audit_again
               BEFORE INSERT ON audit_events
               WHEN NEW.phase IN ('COMPLETED', 'FAILED')
               BEGIN SELECT RAISE(ABORT, 'simulated result audit failure'); END"""
        )
    first_request = send_request(idempotency_key="send-key-emergency-fail")
    second_request = send_request(idempotency_key="send-key-after-disable")

    first = service.mail_send(USER, first_request)
    second = service.mail_send(USER, second_request)

    assert first.ok is False
    assert first.error is not None
    assert first.error.code == "INTERNAL_ERROR"
    assert second.ok is False
    assert second.error is not None
    assert second.error.code == "INTERNAL_ERROR"
    assert len(adapter.list_messages("user@company.test", "sent", offset=0, limit=20).items) == 1
