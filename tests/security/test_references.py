from __future__ import annotations

import base64
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from mail_mcp.security.keyring import HmacKeyring, InvalidKeyringError
from mail_mcp.security.references import (
    InvalidReferenceError,
    ReferenceContext,
    ReferenceSigner,
)

NOW = datetime(2026, 8, 14, 3, 0, tzinfo=UTC)
CONTEXT = ReferenceContext(app_id="app-1", sub="employee-1", mailbox="user@company.test")


def encoded_key(byte: bytes) -> str:
    return base64.urlsafe_b64encode(byte * 32).decode().rstrip("=")


def write_keyring(path: Path, *, current: str = "ref-v1", include_old: bool = False) -> None:
    keys = {current: encoded_key(b"N")}
    if include_old:
        keys["ref-v1"] = encoded_key(b"O")
    path.write_text(json.dumps({"current_kid": current, "keys": keys}), encoding="utf-8")


def signer(path: Path) -> ReferenceSigner:
    return ReferenceSigner(HmacKeyring.load(path), clock=lambda: NOW)


def test_keyring_rejects_keys_shorter_than_32_bytes(tmp_path: Path) -> None:
    path = tmp_path / "keys.json"
    short_key = base64.urlsafe_b64encode(b"short").decode().rstrip("=")
    path.write_text(
        json.dumps({"current_kid": "weak", "keys": {"weak": short_key}}), encoding="utf-8"
    )

    with pytest.raises(InvalidKeyringError, match="32 bytes"):
        HmacKeyring.load(path)


@pytest.mark.parametrize(
    "document",
    [
        "not-json",
        "[]",
        "{}",
        '{"current_kid":"v1","keys":[]}',
        '{"current_kid":"v1","keys":{"v1":"%%%"}}',
        '{"current_kid":"missing","keys":{"v1":"Tk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk5OTk4"}}',
    ],
)
def test_keyring_rejects_malformed_or_inconsistent_documents(
    tmp_path: Path, document: str
) -> None:
    path = tmp_path / "keys.json"
    path.write_text(document, encoding="utf-8")

    with pytest.raises(InvalidKeyringError):
        HmacKeyring.load(path)


def test_message_reference_round_trip_binds_resource_fields(tmp_path: Path) -> None:
    path = tmp_path / "keys.json"
    write_keyring(path)
    references = signer(path)

    token = references.issue_message(CONTEXT, ews_item_id="item-42", change_key="change-7")
    parsed = references.verify_message(token, CONTEXT)

    assert parsed.ews_item_id == "item-42"
    assert parsed.change_key == "change-7"
    assert parsed.mailbox == "user@company.test"
    assert parsed.expires_at == NOW + timedelta(minutes=30)


@pytest.mark.parametrize(
    "wrong_context",
    [
        ReferenceContext("another-app", "employee-1", "user@company.test"),
        ReferenceContext("app-1", "employee-2", "user@company.test"),
        ReferenceContext("app-1", "employee-1", "other@company.test"),
    ],
)
def test_reference_cannot_be_reused_across_security_contexts(
    tmp_path: Path, wrong_context: ReferenceContext
) -> None:
    path = tmp_path / "keys.json"
    write_keyring(path)
    references = signer(path)
    token = references.issue_message(CONTEXT, ews_item_id="item-42")

    with pytest.raises(InvalidReferenceError) as error:
        references.verify_message(token, wrong_context)

    assert error.value.code == "INVALID_REFERENCE"


def test_tampered_and_expired_references_share_public_error(tmp_path: Path) -> None:
    path = tmp_path / "keys.json"
    write_keyring(path)
    references = signer(path)
    token = references.issue_message(CONTEXT, ews_item_id="item-42")
    replacement = "A" if token[-1] != "A" else "B"

    with pytest.raises(InvalidReferenceError) as tampered:
        references.verify_message(token[:-1] + replacement, CONTEXT)
    with pytest.raises(InvalidReferenceError) as expired:
        references.verify_message(token, CONTEXT, now=NOW + timedelta(minutes=31))

    assert tampered.value.code == "INVALID_REFERENCE"
    assert expired.value.code == "INVALID_REFERENCE"
    assert tampered.value.internal_reason != expired.value.internal_reason


def test_reference_type_cannot_be_substituted(tmp_path: Path) -> None:
    path = tmp_path / "keys.json"
    write_keyring(path)
    references = signer(path)
    folder_ref = references.issue_folder(CONTEXT, ews_folder_id="folder-inbox")

    with pytest.raises(InvalidReferenceError):
        references.verify_message(folder_ref, CONTEXT)


def test_attachment_is_bound_to_the_supplied_message_reference(tmp_path: Path) -> None:
    path = tmp_path / "keys.json"
    write_keyring(path)
    references = signer(path)
    message_ref = references.issue_message(CONTEXT, ews_item_id="item-42")
    another_message_ref = references.issue_message(CONTEXT, ews_item_id="item-99")
    attachment_ref = references.issue_attachment(
        CONTEXT,
        ews_attachment_id="attachment-3",
        message_ref=message_ref,
    )

    parsed = references.verify_attachment(attachment_ref, message_ref, CONTEXT)
    assert parsed.ews_attachment_id == "attachment-3"

    with pytest.raises(InvalidReferenceError):
        references.verify_attachment(attachment_ref, another_message_ref, CONTEXT)


def test_cursor_is_bound_to_folder_query_and_page_size(tmp_path: Path) -> None:
    path = tmp_path / "keys.json"
    write_keyring(path)
    references = signer(path)
    folder_ref = references.issue_folder(CONTEXT, ews_folder_id="folder-inbox")
    query = {"text": "quarterly", "sender": "boss@company.test"}
    cursor = references.issue_cursor(
        CONTEXT,
        folder_ref=folder_ref,
        query=query,
        offset=20,
        page_size=20,
    )

    parsed = references.verify_cursor(
        cursor,
        CONTEXT,
        folder_ref=folder_ref,
        query={"sender": "boss@company.test", "text": "quarterly"},
        page_size=20,
    )
    assert parsed.offset == 20

    with pytest.raises(InvalidReferenceError):
        references.verify_cursor(
            cursor,
            CONTEXT,
            folder_ref=folder_ref,
            query={"text": "different", "sender": "boss@company.test"},
            page_size=20,
        )
    with pytest.raises(InvalidReferenceError):
        references.verify_cursor(
            cursor,
            CONTEXT,
            folder_ref=folder_ref,
            query=query,
            page_size=50,
        )


def test_rotation_verifies_old_reference_while_old_key_is_retained(tmp_path: Path) -> None:
    old_path = tmp_path / "old.json"
    old_path.write_text(
        json.dumps(
            {"current_kid": "ref-v1", "keys": {"ref-v1": encoded_key(b"O")}}
        ),
        encoding="utf-8",
    )
    old_token = signer(old_path).issue_message(CONTEXT, ews_item_id="item-42")
    rotated_path = tmp_path / "rotated.json"
    write_keyring(rotated_path, current="ref-v2", include_old=True)

    parsed = signer(rotated_path).verify_message(old_token, CONTEXT)

    assert parsed.ews_item_id == "item-42"
