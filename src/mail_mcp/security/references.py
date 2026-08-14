from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from mail_mcp.security.keyring import HmacKeyring


class InvalidReferenceError(ValueError):
    code = "INVALID_REFERENCE"

    def __init__(self, internal_reason: str) -> None:
        super().__init__("Invalid or expired resource reference")
        self.internal_reason = internal_reason


@dataclass(frozen=True)
class ReferenceContext:
    app_id: str
    sub: str
    mailbox: str


@dataclass(frozen=True)
class MessageReference:
    mailbox: str
    ews_item_id: str
    change_key: str | None
    expires_at: datetime
    jti: str


@dataclass(frozen=True)
class FolderReference:
    mailbox: str
    ews_folder_id: str
    expires_at: datetime
    jti: str


@dataclass(frozen=True)
class AttachmentReference:
    mailbox: str
    ews_attachment_id: str
    expires_at: datetime
    jti: str


@dataclass(frozen=True)
class CursorReference:
    mailbox: str
    offset: int
    page_size: int
    expires_at: datetime
    jti: str


class ReferenceSigner:
    def __init__(
        self,
        keyring: HmacKeyring,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._keyring = keyring
        self._clock = clock or (lambda: datetime.now(UTC))

    def issue_message(
        self,
        context: ReferenceContext,
        *,
        ews_item_id: str,
        change_key: str | None = None,
    ) -> str:
        fields: dict[str, Any] = {"ews_item_id": _required_string(ews_item_id, "ews_item_id")}
        if change_key is not None:
            fields["change_key"] = _required_string(change_key, "change_key")
        return self._issue("message", context, timedelta(minutes=30), fields)

    def verify_message(
        self,
        token: str,
        context: ReferenceContext,
        *,
        now: datetime | None = None,
    ) -> MessageReference:
        payload = self._verify(token, "message", context, now=now)
        return MessageReference(
            mailbox=payload["mailbox"],
            ews_item_id=_payload_string(payload, "ews_item_id"),
            change_key=_payload_optional_string(payload, "change_key"),
            expires_at=_from_timestamp(payload["exp"]),
            jti=payload["jti"],
        )

    def verify_message_for_identity(
        self,
        token: str,
        *,
        app_id: str,
        sub: str,
        now: datetime | None = None,
    ) -> MessageReference:
        """Verify cryptographic identity binding before mailbox authorization."""

        payload = self._verify_signed(token, "message", now=now)
        if (
            _payload_string(payload, "app_id") != app_id
            or _payload_string(payload, "sub") != sub
        ):
            raise InvalidReferenceError("identity_mismatch")
        return MessageReference(
            mailbox=_payload_string(payload, "mailbox"),
            ews_item_id=_payload_string(payload, "ews_item_id"),
            change_key=_payload_optional_string(payload, "change_key"),
            expires_at=_from_timestamp(payload["exp"]),
            jti=payload["jti"],
        )

    def issue_folder(self, context: ReferenceContext, *, ews_folder_id: str) -> str:
        return self._issue(
            "folder",
            context,
            timedelta(minutes=30),
            {"ews_folder_id": _required_string(ews_folder_id, "ews_folder_id")},
        )

    def verify_folder(
        self,
        token: str,
        context: ReferenceContext,
        *,
        now: datetime | None = None,
    ) -> FolderReference:
        payload = self._verify(token, "folder", context, now=now)
        return FolderReference(
            mailbox=payload["mailbox"],
            ews_folder_id=_payload_string(payload, "ews_folder_id"),
            expires_at=_from_timestamp(payload["exp"]),
            jti=payload["jti"],
        )

    def issue_attachment(
        self,
        context: ReferenceContext,
        *,
        ews_attachment_id: str,
        message_ref: str,
    ) -> str:
        return self._issue(
            "attachment",
            context,
            timedelta(minutes=5),
            {
                "ews_attachment_id": _required_string(
                    ews_attachment_id, "ews_attachment_id"
                ),
                "message_ref_hash": _sha256_text(message_ref),
            },
        )

    def verify_attachment(
        self,
        token: str,
        message_ref: str,
        context: ReferenceContext,
        *,
        now: datetime | None = None,
    ) -> AttachmentReference:
        payload = self._verify(token, "attachment", context, now=now)
        if not hmac.compare_digest(
            _payload_string(payload, "message_ref_hash"), _sha256_text(message_ref)
        ):
            raise InvalidReferenceError("attachment_message_mismatch")
        return AttachmentReference(
            mailbox=payload["mailbox"],
            ews_attachment_id=_payload_string(payload, "ews_attachment_id"),
            expires_at=_from_timestamp(payload["exp"]),
            jti=payload["jti"],
        )

    def issue_cursor(
        self,
        context: ReferenceContext,
        *,
        folder_ref: str | None,
        query: Mapping[str, Any],
        offset: int,
        page_size: int,
    ) -> str:
        if offset < 0 or not 1 <= page_size <= 50:
            raise ValueError("invalid cursor offset or page size")
        return self._issue(
            "cursor",
            context,
            timedelta(minutes=10),
            {
                "folder_ref_hash": _sha256_text(folder_ref or ""),
                "query_hash": _sha256_bytes(_canonical_json(dict(query))),
                "offset": offset,
                "page_size": page_size,
            },
        )

    def verify_cursor(
        self,
        token: str,
        context: ReferenceContext,
        *,
        folder_ref: str | None,
        query: Mapping[str, Any],
        page_size: int,
        now: datetime | None = None,
    ) -> CursorReference:
        payload = self._verify(token, "cursor", context, now=now)
        expected_folder_hash = _sha256_text(folder_ref or "")
        expected_query_hash = _sha256_bytes(_canonical_json(dict(query)))
        if not hmac.compare_digest(
            _payload_string(payload, "folder_ref_hash"), expected_folder_hash
        ):
            raise InvalidReferenceError("cursor_folder_mismatch")
        if not hmac.compare_digest(_payload_string(payload, "query_hash"), expected_query_hash):
            raise InvalidReferenceError("cursor_query_mismatch")
        stored_page_size = _payload_integer(payload, "page_size")
        if stored_page_size != page_size:
            raise InvalidReferenceError("cursor_page_size_mismatch")
        offset = _payload_integer(payload, "offset")
        if offset < 0 or not 1 <= stored_page_size <= 50:
            raise InvalidReferenceError("cursor_bounds")
        return CursorReference(
            mailbox=payload["mailbox"],
            offset=offset,
            page_size=stored_page_size,
            expires_at=_from_timestamp(payload["exp"]),
            jti=payload["jti"],
        )

    def _issue(
        self,
        reference_type: str,
        context: ReferenceContext,
        ttl: timedelta,
        resource_fields: Mapping[str, Any],
    ) -> str:
        now = _as_utc(self._clock())
        payload = {
            "v": 1,
            "kid": self._keyring.current_kid,
            "typ": reference_type,
            "app_id": _required_string(context.app_id, "app_id"),
            "sub": _required_string(context.sub, "sub"),
            "mailbox": _required_string(context.mailbox, "mailbox").lower(),
            "iat": int(now.timestamp()),
            "exp": int((now + ttl).timestamp()),
            "jti": str(uuid4()),
            **resource_fields,
        }
        payload_bytes = _canonical_json(payload)
        signature = hmac.digest(self._keyring.current_key, payload_bytes, "sha256")
        return f"{_encode_base64url(payload_bytes)}.{_encode_base64url(signature)}"

    def _verify(
        self,
        token: str,
        expected_type: str,
        context: ReferenceContext,
        *,
        now: datetime | None,
    ) -> dict[str, Any]:
        payload = self._verify_signed(token, expected_type, now=now)
        expected = (context.app_id, context.sub, context.mailbox.lower())
        actual = (
            _payload_string(payload, "app_id"),
            _payload_string(payload, "sub"),
            _payload_string(payload, "mailbox"),
        )
        if actual != expected:
            raise InvalidReferenceError("context_mismatch")
        return payload

    def _verify_signed(
        self,
        token: str,
        expected_type: str,
        *,
        now: datetime | None,
    ) -> dict[str, Any]:
        try:
            payload_part, signature_part = token.split(".")
            payload_bytes = _decode_base64url(payload_part)
            signature = _decode_base64url(signature_part)
            payload = json.loads(payload_bytes)
            if not isinstance(payload, dict):
                raise InvalidReferenceError("payload_not_object")
            kid = _payload_string(payload, "kid")
            key = self._keyring.get(kid)
            if key is None:
                raise InvalidReferenceError("unknown_key")
            expected_signature = hmac.digest(key, payload_bytes, "sha256")
            if not hmac.compare_digest(signature, expected_signature):
                raise InvalidReferenceError("signature_mismatch")
            if _payload_integer(payload, "v") != 1:
                raise InvalidReferenceError("unsupported_version")
            if _payload_string(payload, "typ") != expected_type:
                raise InvalidReferenceError("wrong_type")
            _payload_string(payload, "app_id")
            _payload_string(payload, "sub")
            _payload_string(payload, "mailbox")
            _payload_string(payload, "jti")
            issued_at = _payload_integer(payload, "iat")
            expires_at = _payload_integer(payload, "exp")
            current = int(_as_utc(now or self._clock()).timestamp())
            if issued_at > current + 60:
                raise InvalidReferenceError("issued_in_future")
            if expires_at <= issued_at or current >= expires_at:
                raise InvalidReferenceError("expired")
            return payload
        except InvalidReferenceError:
            raise
        except (
            AttributeError,
            binascii.Error,
            json.JSONDecodeError,
            TypeError,
            ValueError,
        ) as exc:
            raise InvalidReferenceError("malformed") from exc


def _canonical_json(value: Any) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def _encode_base64url(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")


def _decode_base64url(value: str) -> bytes:
    padding = "=" * (-len(value) % 4)
    decoded = base64.b64decode(value + padding, altchars=b"-_", validate=True)
    if _encode_base64url(decoded) != value:
        raise binascii.Error("non-canonical base64url encoding")
    return decoded


def _sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        raise ValueError("reference times must be timezone-aware")
    return value.astimezone(UTC)


def _from_timestamp(value: Any) -> datetime:
    return datetime.fromtimestamp(_integer(value, "timestamp"), tz=UTC)


def _required_string(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{name} must be a non-empty string")
    return value


def _payload_string(payload: Mapping[str, Any], name: str) -> str:
    value = payload.get(name)
    if not isinstance(value, str) or not value:
        raise InvalidReferenceError(f"invalid_{name}")
    return value


def _payload_optional_string(payload: Mapping[str, Any], name: str) -> str | None:
    value = payload.get(name)
    if value is None:
        return None
    if not isinstance(value, str) or not value:
        raise InvalidReferenceError(f"invalid_{name}")
    return value


def _payload_integer(payload: Mapping[str, Any], name: str) -> int:
    try:
        return _integer(payload.get(name), name)
    except ValueError as exc:
        raise InvalidReferenceError(f"invalid_{name}") from exc


def _integer(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be an integer")
    return int(value)
