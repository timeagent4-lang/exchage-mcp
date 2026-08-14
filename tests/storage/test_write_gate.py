from __future__ import annotations

import base64
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from mail_mcp.security.keyring import HmacKeyring
from mail_mcp.storage.audit import AuditStore
from mail_mcp.storage.database import Database
from mail_mcp.storage.write_gate import (
    ExternalRecipientDenied,
    IdempotencyConflict,
    IdempotencyInDoubt,
    RateLimited,
    RecipientLimitExceeded,
    WriteAuthorization,
    WriteGate,
)


class MutableClock:
    def __init__(self, value: datetime) -> None:
        self.value = value
        self._lock = threading.Lock()

    def __call__(self) -> datetime:
        with self._lock:
            return self.value


def setup_gate(
    tmp_path: Path,
    *,
    allow_external: bool = True,
    max_recipients: int = 20,
    user_minute: int = 10,
    user_day: int = 200,
    app_minute: int = 30,
    app_day: int = 1000,
) -> tuple[Database, WriteGate, MutableClock]:
    database = Database(tmp_path / "mail-mcp.db")
    database.migrate()
    now = "2026-08-14T04:00:00Z"
    with database.connect() as connection:
        connection.execute(
            """INSERT INTO applications (
                   id, client_id, name, super_mailbox, allow_external_recipients,
                   max_recipients, rate_user_per_minute, rate_user_per_day,
                   rate_app_per_minute, rate_app_per_day, created_at, updated_at
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                "app-1",
                "client-1",
                "App",
                "super@company.test",
                int(allow_external),
                max_recipients,
                user_minute,
                user_day,
                app_minute,
                app_day,
                now,
                now,
            ),
        )
    key_path = tmp_path / "audit-keys.json"
    encoded = base64.urlsafe_b64encode(b"A" * 32).decode().rstrip("=")
    key_path.write_text(
        json.dumps({"current_kid": "audit-v1", "keys": {"audit-v1": encoded}}),
        encoding="utf-8",
    )
    clock = MutableClock(datetime(2026, 8, 14, 4, 0, tzinfo=UTC))
    audit = AuditStore(database, HmacKeyring.load(key_path))
    return database, WriteGate(database, audit, clock=clock), clock


def request(number: int = 1, **overrides: object) -> WriteAuthorization:
    values: dict[str, object] = {
        "request_id": f"request-{number}",
        "application_id": "app-1",
        "client_id": "client-1",
        "user_sub": "employee-1",
        "tool": "mail_send",
        "mailbox": "user@company.test",
        "sender_mailbox": "user@company.test",
        "recipients": ("inside@company.test",),
        "external_domains": (),
        "request_hash": f"request-hash-{number}",
        "idempotency_key_hash": f"key-hash-{number}",
    }
    values.update(overrides)
    return WriteAuthorization(**values)


def test_completed_duplicate_returns_cached_result_without_second_authorization(
    tmp_path: Path,
) -> None:
    database, gate, _ = setup_gate(tmp_path)
    authorization = request()
    reservation = gate.reserve(authorization)
    gate.complete(reservation, status="SUCCEEDED", result={"status": "sent"})

    duplicate = gate.reserve(authorization)

    assert duplicate.action == "CACHED"
    assert duplicate.cached_result == {"status": "sent"}
    with database.connect() as connection:
        authorized_count = connection.execute(
            "SELECT COUNT(*) FROM audit_events WHERE phase = 'AUTHORIZED'"
        ).fetchone()[0]
    assert authorized_count == 1


def test_same_key_with_different_request_is_conflict(tmp_path: Path) -> None:
    _, gate, _ = setup_gate(tmp_path)
    authorization = request()
    gate.reserve(authorization)

    with pytest.raises(IdempotencyConflict) as error:
        gate.reserve(replace(authorization, request_hash="different-request"))

    assert error.value.code == "IDEMPOTENCY_CONFLICT"


@pytest.mark.parametrize("status", ["PENDING", "UNKNOWN"])
def test_uncertain_idempotency_state_blocks_retry(tmp_path: Path, status: str) -> None:
    _, gate, _ = setup_gate(tmp_path)
    authorization = request()
    reservation = gate.reserve(authorization)
    if status == "UNKNOWN":
        gate.complete(
            reservation,
            status="UNKNOWN",
            result={"code": "OPERATION_OUTCOME_UNKNOWN"},
        )

    with pytest.raises(IdempotencyInDoubt) as error:
        gate.reserve(authorization)

    assert error.value.code == "IDEMPOTENCY_IN_DOUBT"


def test_concurrent_same_key_creates_one_authorization_and_one_pending_row(
    tmp_path: Path,
) -> None:
    database, gate, _ = setup_gate(tmp_path)
    authorization = request()

    def attempt() -> str:
        try:
            return gate.reserve(authorization).action
        except IdempotencyInDoubt:
            return "BLOCKED"

    with ThreadPoolExecutor(max_workers=2) as executor:
        actions = list(executor.map(lambda _: attempt(), range(2)))

    assert sorted(actions) == ["BLOCKED", "PROCEED"]
    with database.connect() as connection:
        assert connection.execute("SELECT COUNT(*) FROM idempotency").fetchone()[0] == 1
        assert connection.execute(
            "SELECT COUNT(*) FROM audit_events WHERE phase = 'AUTHORIZED'"
        ).fetchone()[0] == 1


def test_failed_attempts_count_toward_user_minute_quota(tmp_path: Path) -> None:
    _, gate, _ = setup_gate(tmp_path, user_minute=2)
    for number in (1, 2):
        reservation = gate.reserve(request(number))
        gate.complete(reservation, status="FAILED", result={"code": "EXCHANGE_UNAVAILABLE"})

    with pytest.raises(RateLimited) as error:
        gate.reserve(request(3))

    assert error.value.scope == "user_minute"


def test_user_day_quota_uses_rolling_24_hour_window(tmp_path: Path) -> None:
    _, gate, clock = setup_gate(tmp_path, user_minute=10, user_day=2)
    first = gate.reserve(request(1))
    gate.complete(first, status="FAILED", result={"code": "EXCHANGE_UNAVAILABLE"})
    clock.value += timedelta(hours=2)
    second = gate.reserve(request(2))
    gate.complete(second, status="FAILED", result={"code": "EXCHANGE_UNAVAILABLE"})
    clock.value += timedelta(hours=2)

    with pytest.raises(RateLimited) as error:
        gate.reserve(request(3))

    assert error.value.scope == "user_day"


def test_application_minute_quota_combines_different_users(tmp_path: Path) -> None:
    _, gate, _ = setup_gate(tmp_path, user_minute=10, app_minute=2)
    first = gate.reserve(request(1, user_sub="employee-1"))
    gate.complete(first, status="FAILED", result={"code": "EXCHANGE_UNAVAILABLE"})
    second = gate.reserve(request(2, user_sub="employee-2"))
    gate.complete(second, status="FAILED", result={"code": "EXCHANGE_UNAVAILABLE"})

    with pytest.raises(RateLimited) as error:
        gate.reserve(request(3, user_sub="employee-3"))

    assert error.value.scope == "app_minute"


def test_application_day_quota_combines_users_across_minute_windows(tmp_path: Path) -> None:
    _, gate, clock = setup_gate(tmp_path, user_day=10, app_minute=10, app_day=2)
    first = gate.reserve(request(1, user_sub="employee-1"))
    gate.complete(first, status="FAILED", result={"code": "EXCHANGE_UNAVAILABLE"})
    clock.value += timedelta(hours=2)
    second = gate.reserve(request(2, user_sub="employee-2"))
    gate.complete(second, status="FAILED", result={"code": "EXCHANGE_UNAVAILABLE"})
    clock.value += timedelta(hours=2)

    with pytest.raises(RateLimited) as error:
        gate.reserve(request(3, user_sub="employee-3"))

    assert error.value.scope == "app_day"


def test_external_policy_and_recipient_limit_fail_before_reservation(tmp_path: Path) -> None:
    database, gate, _ = setup_gate(tmp_path, allow_external=False, max_recipients=2)
    with pytest.raises(ExternalRecipientDenied):
        gate.reserve(
            request(
                external_domains=("external.test",),
                recipients=("person@external.test",),
            )
        )
    with pytest.raises(RecipientLimitExceeded):
        gate.reserve(
            request(
                2,
                recipients=("one@company.test", "two@company.test", "three@company.test"),
            )
        )

    with database.connect() as connection:
        assert connection.execute("SELECT COUNT(*) FROM idempotency").fetchone()[0] == 0
        assert connection.execute(
            "SELECT COUNT(*) FROM audit_events WHERE phase = 'AUTHORIZED'"
        ).fetchone()[0] == 0
