from __future__ import annotations

import base64
import json
from datetime import UTC, datetime
from pathlib import Path

from mail_mcp.cli import main
from mail_mcp.security.keyring import HmacKeyring
from mail_mcp.storage.audit import AuditEvent, EmergencyAuditStore
from mail_mcp.storage.database import Database


def _keyring(path: Path) -> Path:
    encoded = base64.urlsafe_b64encode(b"K" * 32).decode().rstrip("=")
    path.write_text(
        json.dumps({"current_kid": "v1", "keys": {"v1": encoded}}),
        encoding="utf-8",
    )
    return path


def test_cli_initializes_application_and_role_constrained_memberships(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "mail.db"

    assert main(["init-db", "--database", str(database_path)]) == 0
    assert (
        main(
            [
                "app-upsert",
                "--database",
                str(database_path),
                "--client-id",
                "mail-agent",
                "--name",
                "POC Mail Agent",
                "--super-mailbox",
                "super@company.test",
                "--allow-external",
            ]
        )
        == 0
    )
    assert (
        main(
            [
                "member-upsert",
                "--database",
                str(database_path),
                "--client-id",
                "mail-agent",
                "--user-sub",
                "admin-1",
                "--role",
                "ADMIN",
            ]
        )
        == 0
    )
    assert (
        main(
            [
                "member-upsert",
                "--database",
                str(database_path),
                "--client-id",
                "mail-agent",
                "--user-sub",
                "user-1",
                "--role",
                "USER",
                "--mailbox",
                "user@company.test",
            ]
        )
        == 0
    )

    database = Database(database_path)
    with database.connect() as connection:
        application = connection.execute("SELECT * FROM applications").fetchone()
        memberships = connection.execute(
            "SELECT role, mailbox FROM memberships ORDER BY role"
        ).fetchall()
    assert application is not None
    assert application["allow_external_recipients"] == 1
    assert application["max_recipients"] == 20
    assert [(row["role"], row["mailbox"]) for row in memberships] == [
        ("ADMIN", None),
        ("USER", "user@company.test"),
    ]

    assert (
        main(
            [
                "app-upsert",
                "--database",
                str(database_path),
                "--client-id",
                "mail-agent",
                "--name",
                "Renamed App",
                "--super-mailbox",
                "super@company.test",
            ]
        )
        == 0
    )
    assert (
        main(
            [
                "member-upsert",
                "--database",
                str(database_path),
                "--client-id",
                "mail-agent",
                "--user-sub",
                "user-1",
                "--role",
                "ADMIN",
            ]
        )
        == 0
    )
    with database.connect() as connection:
        updated_app = connection.execute(
            "SELECT name, allow_external_recipients FROM applications"
        ).fetchone()
        updated_member = connection.execute(
            "SELECT role, mailbox FROM memberships WHERE user_sub = 'user-1'"
        ).fetchone()
    assert updated_app is not None
    assert tuple(updated_app) == ("Renamed App", 1)
    assert updated_member is not None
    assert tuple(updated_member) == ("ADMIN", None)


def test_cli_rejects_user_membership_without_mailbox(tmp_path: Path) -> None:
    database_path = tmp_path / "mail.db"
    assert (
        main(
            [
                "app-upsert",
                "--database",
                str(database_path),
                "--client-id",
                "mail-agent",
                "--name",
                "App",
                "--super-mailbox",
                "super@company.test",
            ]
        )
        == 0
    )

    result = main(
        [
            "member-upsert",
            "--database",
            str(database_path),
            "--client-id",
            "mail-agent",
            "--user-sub",
            "user-1",
            "--role",
            "USER",
        ]
    )

    assert result == 2


def test_cli_audit_verify_accepts_empty_valid_chain(tmp_path: Path) -> None:
    database_path = tmp_path / "mail.db"
    keyring_path = _keyring(tmp_path / "audit.json")
    database = Database(database_path)
    database.migrate()

    valid_result = main(
        [
            "audit-verify",
            "--database",
            str(database_path),
            "--keyring",
            str(keyring_path),
        ]
    )

    assert valid_result == 0


def test_cli_verifies_and_recovers_emergency_events(tmp_path: Path) -> None:
    database_path = tmp_path / "mail.db"
    keyring_path = _keyring(tmp_path / "audit.json")
    emergency_path = tmp_path / "emergency.jsonl"
    ring = HmacKeyring.load(keyring_path)
    EmergencyAuditStore(emergency_path, ring).append(
        AuditEvent(
            event_id="emergency-1",
            request_id="request-1",
            timestamp=datetime(2026, 8, 14, tzinfo=UTC),
            application_id=None,
            client_id="mail-agent",
            user_sub="user-1",
            tool="mail_send",
            phase="FAILED",
            outcome="UNKNOWN",
        )
    )

    verified = main(
        [
            "emergency-verify",
            "--file",
            str(emergency_path),
            "--keyring",
            str(keyring_path),
        ]
    )
    recovered = main(
        [
            "emergency-recover",
            "--database",
            str(database_path),
            "--file",
            str(emergency_path),
            "--keyring",
            str(keyring_path),
        ]
    )

    assert verified == 0
    assert recovered == 0
    with Database(database_path).connect() as connection:
        phase = connection.execute("SELECT phase FROM audit_events").fetchone()
    assert phase is not None
    assert phase[0] == "RECOVERED_RESULT"


def test_cli_ews_probe_requires_explicit_network_confirmation() -> None:
    result = main(
        [
            "ews-probe",
            "--endpoint",
            "https://mail.company.test/EWS/Exchange.asmx",
            "--username",
            "svc-mail",
            "--mailbox",
            "user@company.test",
        ]
    )

    assert result == 2
