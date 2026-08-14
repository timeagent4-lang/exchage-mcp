from __future__ import annotations

import base64
import json
from pathlib import Path

from mail_mcp.adapters.ews import EwsAdapter
from mail_mcp.adapters.mock import MockExchangeAdapter
from mail_mcp.application import build_runtime
from mail_mcp.config import Settings
from mail_mcp.storage.database import Database


def _keyring(path: Path, marker: bytes) -> Path:
    encoded = base64.urlsafe_b64encode(marker * 32).decode().rstrip("=")
    path.write_text(
        json.dumps({"current_kid": "v1", "keys": {"v1": encoded}}),
        encoding="utf-8",
    )
    return path


def test_build_mock_runtime_migrates_database_without_starting_server(
    tmp_path: Path, rsa_key_files: tuple[Path, Path]
) -> None:
    _, public_key = rsa_key_files
    settings = Settings(
        environment="test",
        database_path=tmp_path / "mail.db",
        jwt_public_key_file=public_key,
        jwt_issuer="https://identity.company.test",
        jwt_audience="https://mail-mcp.company.test",
        reference_hmac_keyring_file=_keyring(tmp_path / "reference.json", b"R"),
        audit_hmac_keyring_file=_keyring(tmp_path / "audit.json", b"A"),
        emergency_audit_file=tmp_path / "emergency.jsonl",
        internal_mail_domains=["company.test"],
        exchange_backend="mock",
    )

    runtime = build_runtime(settings)

    assert isinstance(runtime.exchange, MockExchangeAdapter)
    assert runtime.server.name == "exchange-mail-mcp"
    with runtime.database.connect() as connection:
        version = connection.execute(
            "SELECT version FROM schema_migrations"
        ).fetchone()
    assert version is not None
    assert version[0] == 1
    assert not settings.emergency_audit_file.exists()


def test_build_mock_runtime_seeds_all_active_managed_mailboxes(
    tmp_path: Path, rsa_key_files: tuple[Path, Path]
) -> None:
    _, public_key = rsa_key_files
    database_path = tmp_path / "mail.db"
    database = Database(database_path)
    database.migrate()
    with database.connect() as connection:
        connection.execute(
            """INSERT INTO applications
               (id, client_id, name, super_mailbox, created_at, updated_at)
               VALUES ('app-1', 'mail-agent', 'App',
                       'super@company.test', 'now', 'now')"""
        )
        connection.execute(
            """INSERT INTO memberships
               (id, application_id, user_sub, role, mailbox, created_at, updated_at)
               VALUES ('member-1', 'app-1', 'user-1', 'USER',
                       'user@company.test', 'now', 'now')"""
        )
    settings = Settings(
        environment="test",
        database_path=database_path,
        jwt_public_key_file=public_key,
        jwt_issuer="https://identity.company.test",
        jwt_audience="https://mail-mcp.company.test",
        reference_hmac_keyring_file=_keyring(tmp_path / "reference.json", b"R"),
        audit_hmac_keyring_file=_keyring(tmp_path / "audit.json", b"A"),
        emergency_audit_file=tmp_path / "emergency.jsonl",
        internal_mail_domains=["company.test"],
        exchange_backend="mock",
    )

    runtime = build_runtime(settings)

    for mailbox in ("super@company.test", "user@company.test"):
        folders = runtime.exchange.list_folders(mailbox)
        assert {folder.kind for folder in folders} == {"inbox", "sent"}
        inbox = next(folder for folder in folders if folder.kind == "inbox")
        messages = runtime.exchange.list_messages(
            mailbox, inbox.folder_id, offset=0, limit=20
        )
        assert len(messages.items) == 1
        assert messages.items[0].to == (mailbox,)
        assert messages.items[0].has_attachments is True


def test_build_ews_runtime_constructs_adapter_without_connecting(
    tmp_path: Path, rsa_key_files: tuple[Path, Path]
) -> None:
    _, public_key = rsa_key_files
    settings = Settings(
        environment="test",
        database_path=tmp_path / "mail.db",
        jwt_public_key_file=public_key,
        jwt_issuer="https://identity.company.test",
        jwt_audience="https://mail-mcp.company.test",
        reference_hmac_keyring_file=_keyring(tmp_path / "reference.json", b"R"),
        audit_hmac_keyring_file=_keyring(tmp_path / "audit.json", b"A"),
        emergency_audit_file=tmp_path / "emergency.jsonl",
        internal_mail_domains=["company.test"],
        exchange_backend="ews",
        ews_endpoint="https://mail.company.test/EWS/Exchange.asmx",
        ews_username="svc-mail",
        ews_password="fixture-value",
        ews_auth_type="ntlm",
    )

    runtime = build_runtime(settings)

    assert isinstance(runtime.exchange, EwsAdapter)
