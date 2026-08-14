from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from mail_mcp.storage.database import Database
from mail_mcp.storage.process_lock import AlreadyRunningError, ProcessLock


def test_database_enables_required_pragmas_and_schema(tmp_path: Path) -> None:
    database = Database(tmp_path / "mail-mcp.db")
    database.migrate()

    with database.connect() as connection:
        assert connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert connection.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
        assert connection.execute("PRAGMA synchronous").fetchone()[0] == 2
        assert connection.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
    assert {"applications", "memberships", "idempotency", "audit_events"} <= tables


def test_membership_role_mailbox_constraint_is_enforced(tmp_path: Path) -> None:
    database = Database(tmp_path / "mail-mcp.db")
    database.migrate()
    with database.connect() as connection:
        connection.execute(
            """INSERT INTO applications
               (id, client_id, name, super_mailbox, created_at, updated_at)
               VALUES ('app-1', 'client-1', 'App', 'super@company.test', 'now', 'now')"""
        )
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                """INSERT INTO memberships
                   (id, application_id, user_sub, role, mailbox, created_at, updated_at)
                   VALUES ('m-1', 'app-1', 'admin', 'ADMIN', 'admin@company.test', 'now', 'now')"""
            )
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                """INSERT INTO memberships
                   (id, application_id, user_sub, role, mailbox, created_at, updated_at)
                   VALUES ('m-2', 'app-1', 'user', 'USER', NULL, 'now', 'now')"""
            )


def test_user_membership_cannot_claim_application_super_mailbox(tmp_path: Path) -> None:
    database = Database(tmp_path / "mail-mcp.db")
    database.migrate()
    with database.connect() as connection:
        connection.execute(
            """INSERT INTO applications
               (id, client_id, name, super_mailbox, created_at, updated_at)
               VALUES ('app-1', 'client-1', 'App', 'super@company.test', 'now', 'now')"""
        )

        with pytest.raises(sqlite3.IntegrityError, match="super mailbox"):
            connection.execute(
                """INSERT INTO memberships
                   (id, application_id, user_sub, role, mailbox, created_at, updated_at)
                   VALUES ('m-1', 'app-1', 'user', 'USER',
                           'SUPER@company.test', 'now', 'now')"""
            )


def test_application_super_mailbox_cannot_claim_existing_user_mailbox(
    tmp_path: Path,
) -> None:
    database = Database(tmp_path / "mail-mcp.db")
    database.migrate()
    with database.connect() as connection:
        connection.execute(
            """INSERT INTO applications
               (id, client_id, name, super_mailbox, created_at, updated_at)
               VALUES ('app-1', 'client-1', 'App', 'super@company.test', 'now', 'now')"""
        )
        connection.execute(
            """INSERT INTO memberships
               (id, application_id, user_sub, role, mailbox, created_at, updated_at)
               VALUES ('m-1', 'app-1', 'user', 'USER',
                       'user@company.test', 'now', 'now')"""
        )

        with pytest.raises(sqlite3.IntegrityError, match="super mailbox"):
            connection.execute(
                """UPDATE applications
                   SET super_mailbox = 'USER@company.test'
                   WHERE id = 'app-1'"""
            )


def test_existing_membership_cannot_be_changed_to_super_mailbox_user(
    tmp_path: Path,
) -> None:
    database = Database(tmp_path / "mail-mcp.db")
    database.migrate()
    with database.connect() as connection:
        connection.execute(
            """INSERT INTO applications
               (id, client_id, name, super_mailbox, created_at, updated_at)
               VALUES ('app-1', 'client-1', 'App', 'super@company.test', 'now', 'now')"""
        )
        connection.execute(
            """INSERT INTO memberships
               (id, application_id, user_sub, role, mailbox, created_at, updated_at)
               VALUES ('m-1', 'app-1', 'admin', 'ADMIN', NULL, 'now', 'now')"""
        )

        with pytest.raises(sqlite3.IntegrityError, match="super mailbox"):
            connection.execute(
                """UPDATE memberships
                   SET role = 'USER', mailbox = 'super@company.test'
                   WHERE id = 'm-1'"""
            )


def test_migration_fails_closed_on_existing_super_mailbox_conflict(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "mail-mcp.db"
    with closing(sqlite3.connect(database_path)) as connection:
        connection.executescript(
            """CREATE TABLE applications (
                   id TEXT PRIMARY KEY,
                   super_mailbox TEXT NOT NULL
               );
               CREATE TABLE memberships (
                   application_id TEXT NOT NULL,
                   role TEXT NOT NULL,
                   mailbox TEXT
               );
               INSERT INTO applications (id, super_mailbox)
               VALUES ('app-1', 'super@company.test');
               INSERT INTO memberships (application_id, role, mailbox)
               VALUES ('app-1', 'USER', 'SUPER@company.test');"""
        )

    with pytest.raises(sqlite3.IntegrityError, match="existing USER mailbox"):
        Database(database_path).migrate()


def test_audit_events_are_append_only(tmp_path: Path) -> None:
    database = Database(tmp_path / "mail-mcp.db")
    database.migrate()
    with database.connect() as connection:
        connection.execute(
            """INSERT INTO audit_events
               (chain_index, event_id, request_id, timestamp, client_id, user_sub,
                tool, phase, previous_hmac, event_hmac, hmac_key_id)
               VALUES (1, 'event-1', 'request-1', 'now', 'client', 'sub',
                       'mail_list', 'RECEIVED', '', 'hmac', 'key-1')"""
        )
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            connection.execute("UPDATE audit_events SET outcome = 'changed' WHERE id = 1")
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            connection.execute("DELETE FROM audit_events WHERE id = 1")


def test_second_process_lock_is_rejected(tmp_path: Path) -> None:
    lock_path = tmp_path / "mail-mcp.db.lock"
    with ProcessLock(lock_path), pytest.raises(AlreadyRunningError), ProcessLock(lock_path):
        pass
