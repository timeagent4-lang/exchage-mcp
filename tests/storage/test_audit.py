from __future__ import annotations

import base64
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

import pytest

from mail_mcp.security.keyring import HmacKeyring
from mail_mcp.storage.audit import AuditEvent, AuditStore, EmergencyAuditStore
from mail_mcp.storage.database import Database

NOW = datetime(2026, 8, 14, 4, 0, tzinfo=UTC)


def key(value: bytes) -> str:
    return base64.urlsafe_b64encode(value * 32).decode().rstrip("=")


def write_keyring(path: Path, *, current: str, keys: dict[str, str]) -> HmacKeyring:
    path.write_text(json.dumps({"current_kid": current, "keys": keys}), encoding="utf-8")
    return HmacKeyring.load(path)


def event(number: int, *, phase: str = "RECEIVED") -> AuditEvent:
    return AuditEvent(
        event_id=f"event-{number}",
        request_id=f"request-{number}",
        timestamp=NOW,
        application_id="app-1",
        client_id="client-1",
        user_sub="employee-1",
        tool="mail_send",
        phase=phase,
        mailbox="user@company.test",
        sender_mailbox="user@company.test",
        recipients=("first@external.test", "second@company.test"),
        external_domains=("external.test",),
        request_hash=f"request-hash-{number}",
        decision="ALLOW",
    )


def audit_store(tmp_path: Path) -> tuple[Database, AuditStore]:
    database = Database(tmp_path / "mail-mcp.db")
    database.migrate()
    keyring = write_keyring(
        tmp_path / "audit-keys.json", current="audit-v1", keys={"audit-v1": key(b"A")}
    )
    return database, AuditStore(database, keyring)


def test_append_builds_verifiable_chain_and_preserves_recipients(tmp_path: Path) -> None:
    database, store = audit_store(tmp_path)

    first_id = store.append(event(1))
    second_id = store.append(event(2, phase="AUTHORIZED"))
    verification = store.verify_chain()

    assert first_id == "event-1"
    assert second_id == "event-2"
    assert verification.valid is True
    assert verification.count == 2
    with database.connect() as connection:
        rows = connection.execute(
            "SELECT chain_index, previous_hmac, event_hmac, recipients_json "
            "FROM audit_events ORDER BY chain_index"
        ).fetchall()
    assert [row["chain_index"] for row in rows] == [1, 2]
    assert rows[1]["previous_hmac"] == rows[0]["event_hmac"]
    assert json.loads(rows[0]["recipients_json"]) == [
        "first@external.test",
        "second@company.test",
    ]


def test_verifier_detects_historical_event_tampering(tmp_path: Path) -> None:
    database, store = audit_store(tmp_path)
    store.append(event(1))
    with database.connect() as connection:
        connection.execute("DROP TRIGGER audit_events_no_update")
        connection.execute("UPDATE audit_events SET decision = 'DENY' WHERE chain_index = 1")

    verification = store.verify_chain()

    assert verification.valid is False
    assert verification.failure_index == 1
    assert verification.reason == "hmac_mismatch"


def test_verifier_detects_deleted_event_gap(tmp_path: Path) -> None:
    database, store = audit_store(tmp_path)
    store.append(event(1))
    store.append(event(2))
    with database.connect() as connection:
        connection.execute("DROP TRIGGER audit_events_no_delete")
        connection.execute("DELETE FROM audit_events WHERE chain_index = 1")

    verification = store.verify_chain()

    assert verification.valid is False
    assert verification.failure_index == 2
    assert verification.reason == "chain_index_gap"


def test_concurrent_appends_produce_one_linear_chain(tmp_path: Path) -> None:
    database, store = audit_store(tmp_path)

    with ThreadPoolExecutor(max_workers=8) as executor:
        list(executor.map(lambda number: store.append(event(number)), range(1, 25)))

    verification = store.verify_chain()
    assert verification.valid is True
    assert verification.count == 24
    with database.connect() as connection:
        indexes = [
            row[0]
            for row in connection.execute(
                "SELECT chain_index FROM audit_events ORDER BY chain_index"
            ).fetchall()
        ]
    assert indexes == list(range(1, 25))


def test_rotated_keyring_verifies_events_signed_by_retained_old_key(tmp_path: Path) -> None:
    database = Database(tmp_path / "mail-mcp.db")
    database.migrate()
    old_ring = write_keyring(
        tmp_path / "old.json", current="audit-v1", keys={"audit-v1": key(b"A")}
    )
    AuditStore(database, old_ring).append(event(1))
    rotated_ring = write_keyring(
        tmp_path / "rotated.json",
        current="audit-v2",
        keys={"audit-v1": key(b"A"), "audit-v2": key(b"B")},
    )
    rotated_store = AuditStore(database, rotated_ring)

    rotated_store.append(event(2))

    assert rotated_store.verify_chain().valid is True


def test_emergency_file_is_signed_and_tampering_is_detected(tmp_path: Path) -> None:
    ring = write_keyring(
        tmp_path / "audit-keys.json", current="audit-v1", keys={"audit-v1": key(b"A")}
    )
    emergency_path = tmp_path / "emergency.jsonl"
    emergency = EmergencyAuditStore(emergency_path, ring)
    emergency.append(event(1, phase="FAILED"))

    recovered = emergency.verify_all()

    assert [item.event_id for item in recovered] == ["event-1"]
    original = emergency_path.read_text(encoding="utf-8")
    emergency_path.write_text(original.replace("ALLOW", "DENY"), encoding="utf-8")
    with pytest.raises(ValueError, match="signature"):
        emergency.verify_all()


def test_emergency_recovery_appends_once_without_modifying_source_file(
    tmp_path: Path,
) -> None:
    database, audit = audit_store(tmp_path)
    ring = write_keyring(
        tmp_path / "emergency-keys.json",
        current="audit-v1",
        keys={"audit-v1": key(b"A")},
    )
    emergency_path = tmp_path / "emergency.jsonl"
    emergency = EmergencyAuditStore(emergency_path, ring)
    emergency.append(event(1, phase="FAILED"))
    original = emergency_path.read_bytes()

    first_count = emergency.recover_into(audit)
    second_count = emergency.recover_into(audit)

    assert first_count == 1
    assert second_count == 0
    assert emergency_path.read_bytes() == original
    assert audit.verify_chain().valid is True
    with database.connect() as connection:
        row = connection.execute(
            "SELECT phase, outcome, reason_code FROM audit_events"
        ).fetchone()
    assert row is not None
    assert tuple(row) == (
        "RECOVERED_RESULT",
        None,
        "EMERGENCY_RESULT_RECOVERED",
    )
