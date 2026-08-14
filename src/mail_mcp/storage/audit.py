from __future__ import annotations

import hashlib
import hmac
import json
import os
import sqlite3
import threading
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from mail_mcp.security.keyring import HmacKeyring
from mail_mcp.storage.database import Database

CHAIN_ORIGIN = "0" * 64

_SIGNED_COLUMNS = (
    "chain_index",
    "event_id",
    "request_id",
    "timestamp",
    "application_id",
    "client_id",
    "user_sub",
    "tool",
    "phase",
    "mailbox",
    "sender_mailbox",
    "recipients_json",
    "external_domains_json",
    "resource_hash",
    "request_hash",
    "idempotency_key_hash",
    "decision",
    "outcome",
    "reason_code",
    "duration_ms",
    "previous_hmac",
    "hmac_key_id",
)

_INSERT_AUDIT = """
INSERT INTO audit_events (
    chain_index, event_id, request_id, timestamp, application_id, client_id,
    user_sub, tool, phase, mailbox, sender_mailbox, recipients_json,
    external_domains_json, resource_hash, request_hash, idempotency_key_hash,
    decision, outcome, reason_code, duration_ms, previous_hmac, event_hmac,
    hmac_key_id
) VALUES (
    :chain_index, :event_id, :request_id, :timestamp, :application_id, :client_id,
    :user_sub, :tool, :phase, :mailbox, :sender_mailbox, :recipients_json,
    :external_domains_json, :resource_hash, :request_hash, :idempotency_key_hash,
    :decision, :outcome, :reason_code, :duration_ms, :previous_hmac, :event_hmac,
    :hmac_key_id
)
"""


@dataclass(frozen=True)
class AuditEvent:
    event_id: str
    request_id: str
    timestamp: datetime
    application_id: str | None
    client_id: str
    user_sub: str
    tool: str
    phase: str
    mailbox: str | None = None
    sender_mailbox: str | None = None
    recipients: tuple[str, ...] = ()
    external_domains: tuple[str, ...] = ()
    resource_hash: str | None = None
    request_hash: str | None = None
    idempotency_key_hash: str | None = None
    decision: str | None = None
    outcome: str | None = None
    reason_code: str | None = None
    duration_ms: int | None = None

    def payload(self) -> dict[str, Any]:
        timestamp = _utc_text(self.timestamp)
        return {
            **asdict(self),
            "timestamp": timestamp,
            "recipients": list(self.recipients),
            "external_domains": list(self.external_domains),
        }

    @classmethod
    def from_payload(cls, payload: dict[str, Any]) -> AuditEvent:
        values = dict(payload)
        try:
            values["timestamp"] = datetime.fromisoformat(
                _required_string(values["timestamp"], "timestamp").replace("Z", "+00:00")
            )
            values["recipients"] = tuple(_string_list(values.get("recipients", [])))
            values["external_domains"] = tuple(
                _string_list(values.get("external_domains", []))
            )
            return cls(**values)
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("invalid emergency audit event") from exc


@dataclass(frozen=True)
class AuditVerification:
    valid: bool
    count: int
    failure_index: int | None = None
    reason: str | None = None


class AuditStore:
    def __init__(self, database: Database, keyring: HmacKeyring) -> None:
        self._database = database
        self._keyring = keyring

    def append(self, event: AuditEvent) -> str:
        with self._database.connect() as connection:
            try:
                connection.execute("BEGIN IMMEDIATE")
                self.append_in_transaction(connection, event)
                connection.execute("COMMIT")
            except BaseException:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
                raise
        return event.event_id

    def append_in_transaction(
        self, connection: sqlite3.Connection, event: AuditEvent
    ) -> str:
        """Append to an already serialized caller-owned transaction."""

        if not connection.in_transaction:
            raise ValueError("audit append requires an active transaction")
        tail = connection.execute(
            "SELECT chain_index, event_hmac FROM audit_events "
            "ORDER BY chain_index DESC LIMIT 1"
        ).fetchone()
        chain_index = 1 if tail is None else int(tail["chain_index"]) + 1
        previous_hmac = CHAIN_ORIGIN if tail is None else str(tail["event_hmac"])
        record = _database_record(
            event,
            chain_index=chain_index,
            previous_hmac=previous_hmac,
            hmac_key_id=self._keyring.current_kid,
        )
        record["event_hmac"] = _record_hmac(record, self._keyring.current_key)
        connection.execute(_INSERT_AUDIT, record)
        return event.event_id

    def verify_chain(self) -> AuditVerification:
        with self._database.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM audit_events ORDER BY chain_index"
            ).fetchall()
        expected_index = 1
        previous_hmac = CHAIN_ORIGIN
        for row in rows:
            index = int(row["chain_index"])
            if index != expected_index:
                return AuditVerification(False, expected_index - 1, index, "chain_index_gap")
            if not hmac.compare_digest(str(row["previous_hmac"]), previous_hmac):
                return AuditVerification(False, expected_index - 1, index, "previous_hmac_mismatch")
            kid = str(row["hmac_key_id"])
            key = self._keyring.get(kid)
            if key is None:
                return AuditVerification(False, expected_index - 1, index, "unknown_key")
            record = {column: row[column] for column in _SIGNED_COLUMNS}
            calculated = _record_hmac(record, key)
            actual = str(row["event_hmac"])
            if not hmac.compare_digest(calculated, actual):
                return AuditVerification(False, expected_index - 1, index, "hmac_mismatch")
            previous_hmac = actual
            expected_index += 1
        return AuditVerification(True, len(rows))

    def contains_event(self, event_id: str) -> bool:
        with self._database.connect() as connection:
            row = connection.execute(
                "SELECT 1 FROM audit_events WHERE event_id = ?", (event_id,)
            ).fetchone()
        return row is not None


class EmergencyAuditStore:
    def __init__(self, path: Path, keyring: HmacKeyring) -> None:
        self._path = path
        self._keyring = keyring
        self._lock = threading.Lock()

    def append(self, event: AuditEvent) -> None:
        unsigned = {
            "v": 1,
            "kid": self._keyring.current_kid,
            "event": event.payload(),
        }
        envelope = {
            **unsigned,
            "hmac": hmac.digest(
                self._keyring.current_key, _canonical_json(unsigned), "sha256"
            ).hex(),
        }
        line = _canonical_json(envelope) + b"\n"
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock, self._path.open("ab") as handle:
            handle.write(line)
            handle.flush()
            os.fsync(handle.fileno())

    def verify_all(self) -> list[AuditEvent]:
        if not self._path.exists():
            return []
        verified: list[AuditEvent] = []
        try:
            lines = self._path.read_bytes().splitlines()
        except OSError as exc:
            raise ValueError("unable to read emergency audit file") from exc
        for line in lines:
            try:
                envelope = json.loads(line)
                if not isinstance(envelope, dict) or envelope.get("v") != 1:
                    raise ValueError("invalid envelope")
                kid = _required_string(envelope.get("kid"), "kid")
                event_payload = envelope.get("event")
                if not isinstance(event_payload, dict):
                    raise ValueError("invalid event")
                signature = _required_string(envelope.get("hmac"), "hmac")
                key = self._keyring.get(kid)
                if key is None:
                    raise ValueError("unknown signing key")
                unsigned = {"v": 1, "kid": kid, "event": event_payload}
                calculated = hmac.digest(key, _canonical_json(unsigned), "sha256").hex()
                if not hmac.compare_digest(signature, calculated):
                    raise ValueError("emergency audit signature mismatch")
                verified.append(AuditEvent.from_payload(event_payload))
            except (json.JSONDecodeError, TypeError, ValueError) as exc:
                if isinstance(exc, ValueError) and "signature" in str(exc):
                    raise
                raise ValueError("invalid emergency audit signature envelope") from exc
        return verified

    def recover_into(self, audit: AuditStore) -> int:
        """Append verified emergency results as new idempotent chain events."""

        recovered_count = 0
        for source in self.verify_all():
            recovered_id = str(uuid5(NAMESPACE_URL, f"mail-mcp-emergency:{source.event_id}"))
            if audit.contains_event(recovered_id):
                continue
            audit.append(
                AuditEvent(
                    event_id=recovered_id,
                    request_id=source.request_id,
                    timestamp=datetime.now(UTC),
                    application_id=source.application_id,
                    client_id=source.client_id,
                    user_sub=source.user_sub,
                    tool=source.tool,
                    phase="RECOVERED_RESULT",
                    mailbox=source.mailbox,
                    sender_mailbox=source.sender_mailbox,
                    recipients=source.recipients,
                    external_domains=source.external_domains,
                    resource_hash=hashlib.sha256(source.event_id.encode("utf-8")).hexdigest(),
                    request_hash=source.request_hash,
                    idempotency_key_hash=source.idempotency_key_hash,
                    decision=source.decision,
                    outcome=source.outcome,
                    reason_code="EMERGENCY_RESULT_RECOVERED",
                    duration_ms=source.duration_ms,
                )
            )
            recovered_count += 1
        return recovered_count


def _database_record(
    event: AuditEvent,
    *,
    chain_index: int,
    previous_hmac: str,
    hmac_key_id: str,
) -> dict[str, Any]:
    if event.duration_ms is not None and event.duration_ms < 0:
        raise ValueError("duration_ms cannot be negative")
    return {
        "chain_index": chain_index,
        "event_id": event.event_id,
        "request_id": event.request_id,
        "timestamp": _utc_text(event.timestamp),
        "application_id": event.application_id,
        "client_id": event.client_id,
        "user_sub": event.user_sub,
        "tool": event.tool,
        "phase": event.phase,
        "mailbox": event.mailbox,
        "sender_mailbox": event.sender_mailbox,
        "recipients_json": _optional_json_list(event.recipients),
        "external_domains_json": _optional_json_list(event.external_domains),
        "resource_hash": event.resource_hash,
        "request_hash": event.request_hash,
        "idempotency_key_hash": event.idempotency_key_hash,
        "decision": event.decision,
        "outcome": event.outcome,
        "reason_code": event.reason_code,
        "duration_ms": event.duration_ms,
        "previous_hmac": previous_hmac,
        "hmac_key_id": hmac_key_id,
    }


def _record_hmac(record: dict[str, Any], key: bytes) -> str:
    signed = {column: record[column] for column in _SIGNED_COLUMNS}
    return hmac.digest(key, _canonical_json(signed), "sha256").hex()


def _canonical_json(value: Any) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def _optional_json_list(values: tuple[str, ...]) -> str | None:
    if not values:
        return None
    return json.dumps(list(values), ensure_ascii=False, separators=(",", ":"))


def _utc_text(value: datetime) -> str:
    if value.tzinfo is None:
        raise ValueError("audit timestamp must be timezone-aware")
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _required_string(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{name} must be a non-empty string")
    return value


def _string_list(value: Any) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError("expected a list of strings")
    return value
