from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import uuid4

from mail_mcp.storage.audit import AuditEvent, AuditStore
from mail_mcp.storage.database import Database


class WriteGateError(RuntimeError):
    code = "INTERNAL_ERROR"
    retryable = False


class IdempotencyConflict(WriteGateError):
    code = "IDEMPOTENCY_CONFLICT"


class IdempotencyInDoubt(WriteGateError):
    code = "IDEMPOTENCY_IN_DOUBT"


class ExternalRecipientDenied(WriteGateError):
    code = "EXTERNAL_RECIPIENT_DENIED"


class RecipientLimitExceeded(WriteGateError):
    code = "INVALID_ARGUMENT"


class RateLimited(WriteGateError):
    code = "RATE_LIMITED"

    def __init__(self, scope: str) -> None:
        super().__init__("send quota exceeded")
        self.scope = scope


@dataclass(frozen=True)
class WriteAuthorization:
    request_id: str
    application_id: str
    client_id: str
    user_sub: str
    tool: Literal["mail_send", "mail_reply"]
    mailbox: str
    sender_mailbox: str
    recipients: tuple[str, ...]
    external_domains: tuple[str, ...]
    request_hash: str
    idempotency_key_hash: str


@dataclass(frozen=True)
class WriteReservation:
    action: Literal["PROCEED", "CACHED"]
    idempotency_id: str
    authorized_audit_id: str | None
    authorization: WriteAuthorization
    cached_result: dict[str, Any] | None = None


class WriteGate:
    """Serializes policy, quota, audit reservation and idempotency state."""

    def __init__(
        self,
        database: Database,
        audit: AuditStore,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._database = database
        self._audit = audit
        self._clock = clock or (lambda: datetime.now(UTC))

    def reserve(self, authorization: WriteAuthorization) -> WriteReservation:
        now = _as_utc(self._clock())
        with self._database.connect() as connection:
            try:
                connection.execute("BEGIN IMMEDIATE")
                cached = self._existing_reservation(connection, authorization)
                if cached is not None:
                    connection.execute("COMMIT")
                    return cached
                application = connection.execute(
                    "SELECT * FROM applications "
                    "WHERE id = ? AND client_id = ? AND active = 1",
                    (authorization.application_id, authorization.client_id),
                ).fetchone()
                if application is None:
                    raise WriteGateError("active application not found")
                self._check_policy(application, authorization)
                self._check_quotas(connection, application, authorization, now)

                audit_id = str(uuid4())
                self._audit.append_in_transaction(
                    connection,
                    AuditEvent(
                        event_id=audit_id,
                        request_id=authorization.request_id,
                        timestamp=now,
                        application_id=authorization.application_id,
                        client_id=authorization.client_id,
                        user_sub=authorization.user_sub,
                        tool=authorization.tool,
                        phase="AUTHORIZED",
                        mailbox=authorization.mailbox,
                        sender_mailbox=authorization.sender_mailbox,
                        recipients=authorization.recipients,
                        external_domains=authorization.external_domains,
                        request_hash=authorization.request_hash,
                        idempotency_key_hash=authorization.idempotency_key_hash,
                        decision="ALLOW",
                    ),
                )
                idempotency_id = str(uuid4())
                connection.execute(
                    """INSERT INTO idempotency (
                           id, application_id, user_sub, tool, idempotency_key_hash,
                           request_hash, status, created_at
                       ) VALUES (?, ?, ?, ?, ?, ?, 'PENDING', ?)""",
                    (
                        idempotency_id,
                        authorization.application_id,
                        authorization.user_sub,
                        authorization.tool,
                        authorization.idempotency_key_hash,
                        authorization.request_hash,
                        _utc_text(now),
                    ),
                )
                connection.execute("COMMIT")
                return WriteReservation(
                    action="PROCEED",
                    idempotency_id=idempotency_id,
                    authorized_audit_id=audit_id,
                    authorization=authorization,
                )
            except BaseException:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
                raise

    def complete(
        self,
        reservation: WriteReservation,
        *,
        status: Literal["SUCCEEDED", "FAILED", "UNKNOWN"],
        result: dict[str, Any],
    ) -> str:
        if reservation.action != "PROCEED":
            raise ValueError("a cached reservation cannot be completed")
        now = _as_utc(self._clock())
        authorization = reservation.authorization
        event_id = str(uuid4())
        with self._database.connect() as connection:
            try:
                connection.execute("BEGIN IMMEDIATE")
                row = connection.execute(
                    "SELECT status FROM idempotency WHERE id = ?",
                    (reservation.idempotency_id,),
                ).fetchone()
                if row is None or row["status"] != "PENDING":
                    raise IdempotencyInDoubt("idempotency state is not pending")
                self._audit.append_in_transaction(
                    connection,
                    AuditEvent(
                        event_id=event_id,
                        request_id=authorization.request_id,
                        timestamp=now,
                        application_id=authorization.application_id,
                        client_id=authorization.client_id,
                        user_sub=authorization.user_sub,
                        tool=authorization.tool,
                        phase="COMPLETED" if status == "SUCCEEDED" else "FAILED",
                        mailbox=authorization.mailbox,
                        sender_mailbox=authorization.sender_mailbox,
                        recipients=authorization.recipients,
                        external_domains=authorization.external_domains,
                        request_hash=authorization.request_hash,
                        idempotency_key_hash=authorization.idempotency_key_hash,
                        decision="ALLOW",
                        outcome=status,
                        reason_code=_result_code(result),
                    ),
                )
                updated = connection.execute(
                    """UPDATE idempotency
                       SET status = ?, result_json = ?, completed_at = ?
                       WHERE id = ? AND status = 'PENDING'""",
                    (
                        status,
                        _canonical_json(result),
                        _utc_text(now),
                        reservation.idempotency_id,
                    ),
                )
                if updated.rowcount != 1:
                    raise IdempotencyInDoubt("idempotency state changed concurrently")
                connection.execute("COMMIT")
            except BaseException:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
                raise
        return event_id

    def _existing_reservation(
        self,
        connection: sqlite3.Connection,
        authorization: WriteAuthorization,
    ) -> WriteReservation | None:
        row = connection.execute(
            """SELECT id, request_hash, status, result_json
               FROM idempotency
               WHERE application_id = ? AND user_sub = ? AND tool = ?
                 AND idempotency_key_hash = ?""",
            (
                authorization.application_id,
                authorization.user_sub,
                authorization.tool,
                authorization.idempotency_key_hash,
            ),
        ).fetchone()
        if row is None:
            return None
        if row["request_hash"] != authorization.request_hash:
            raise IdempotencyConflict("idempotency key belongs to a different request")
        if row["status"] in {"PENDING", "UNKNOWN"}:
            raise IdempotencyInDoubt("previous operation outcome is not safely repeatable")
        result = _load_result(row["result_json"])
        return WriteReservation(
            action="CACHED",
            idempotency_id=str(row["id"]),
            authorized_audit_id=None,
            authorization=authorization,
            cached_result=result,
        )

    @staticmethod
    def _check_policy(application: sqlite3.Row, authorization: WriteAuthorization) -> None:
        if len(set(authorization.recipients)) > int(application["max_recipients"]):
            raise RecipientLimitExceeded("recipient count exceeds application limit")
        if authorization.external_domains and not bool(
            application["allow_external_recipients"]
        ):
            raise ExternalRecipientDenied("external recipients are disabled")

    def _check_quotas(
        self,
        connection: sqlite3.Connection,
        application: sqlite3.Row,
        authorization: WriteAuthorization,
        now: datetime,
    ) -> None:
        minute_start = _utc_text(now - timedelta(minutes=1))
        day_start = _utc_text(now - timedelta(hours=24))
        user_minute = _authorized_count(
            connection,
            application_id=authorization.application_id,
            user_sub=authorization.user_sub,
            since=minute_start,
        )
        if user_minute >= int(application["rate_user_per_minute"]):
            raise RateLimited("user_minute")
        user_day = _authorized_count(
            connection,
            application_id=authorization.application_id,
            user_sub=authorization.user_sub,
            since=day_start,
        )
        if user_day >= int(application["rate_user_per_day"]):
            raise RateLimited("user_day")
        app_minute = _authorized_count(
            connection,
            application_id=authorization.application_id,
            user_sub=None,
            since=minute_start,
        )
        if app_minute >= int(application["rate_app_per_minute"]):
            raise RateLimited("app_minute")
        app_day = _authorized_count(
            connection,
            application_id=authorization.application_id,
            user_sub=None,
            since=day_start,
        )
        if app_day >= int(application["rate_app_per_day"]):
            raise RateLimited("app_day")


def _authorized_count(
    connection: sqlite3.Connection,
    *,
    application_id: str,
    user_sub: str | None,
    since: str,
) -> int:
    if user_sub is None:
        row = connection.execute(
            """SELECT COUNT(*) AS count FROM audit_events
               WHERE application_id = ? AND phase = 'AUTHORIZED'
                 AND tool IN ('mail_send', 'mail_reply') AND timestamp >= ?""",
            (application_id, since),
        ).fetchone()
    else:
        row = connection.execute(
            """SELECT COUNT(*) AS count FROM audit_events
               WHERE application_id = ? AND user_sub = ? AND phase = 'AUTHORIZED'
                 AND tool IN ('mail_send', 'mail_reply') AND timestamp >= ?""",
            (application_id, user_sub, since),
        ).fetchone()
    return int(row["count"])


def _canonical_json(value: dict[str, Any]) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def _load_result(value: Any) -> dict[str, Any]:
    if not isinstance(value, str):
        raise IdempotencyInDoubt("terminal idempotency result is missing")
    try:
        result = json.loads(value)
    except json.JSONDecodeError as exc:
        raise IdempotencyInDoubt("terminal idempotency result is invalid") from exc
    if not isinstance(result, dict):
        raise IdempotencyInDoubt("terminal idempotency result is invalid")
    return result


def _result_code(result: dict[str, Any]) -> str | None:
    code = result.get("code")
    return code if isinstance(code, str) else None


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        raise ValueError("write gate time must be timezone-aware")
    return value.astimezone(UTC)


def _utc_text(value: datetime) -> str:
    return _as_utc(value).isoformat().replace("+00:00", "Z")
