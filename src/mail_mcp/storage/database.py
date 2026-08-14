from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

SCHEMA_V1 = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS applications (
    id TEXT PRIMARY KEY,
    client_id TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    super_mailbox TEXT NOT NULL,
    allow_external_recipients INTEGER NOT NULL DEFAULT 0
        CHECK (allow_external_recipients IN (0, 1)),
    max_recipients INTEGER NOT NULL DEFAULT 20 CHECK (max_recipients BETWEEN 1 AND 100),
    rate_user_per_minute INTEGER NOT NULL DEFAULT 10 CHECK (rate_user_per_minute > 0),
    rate_user_per_day INTEGER NOT NULL DEFAULT 200 CHECK (rate_user_per_day > 0),
    rate_app_per_minute INTEGER NOT NULL DEFAULT 30 CHECK (rate_app_per_minute > 0),
    rate_app_per_day INTEGER NOT NULL DEFAULT 1000 CHECK (rate_app_per_day > 0),
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS memberships (
    id TEXT PRIMARY KEY,
    application_id TEXT NOT NULL REFERENCES applications(id),
    user_sub TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('ADMIN', 'USER')),
    mailbox TEXT,
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (application_id, user_sub),
    UNIQUE (application_id, mailbox),
    CHECK ((role = 'ADMIN' AND mailbox IS NULL) OR (role = 'USER' AND mailbox IS NOT NULL))
);

CREATE TRIGGER IF NOT EXISTS memberships_no_super_mailbox_insert
BEFORE INSERT ON memberships
WHEN NEW.role = 'USER' AND EXISTS (
    SELECT 1 FROM applications
    WHERE id = NEW.application_id
      AND lower(trim(super_mailbox)) = lower(trim(NEW.mailbox))
)
BEGIN
    SELECT RAISE(ABORT, 'USER membership cannot use application super mailbox');
END;

CREATE TRIGGER IF NOT EXISTS memberships_no_super_mailbox_update
BEFORE UPDATE OF application_id, role, mailbox ON memberships
WHEN NEW.role = 'USER' AND EXISTS (
    SELECT 1 FROM applications
    WHERE id = NEW.application_id
      AND lower(trim(super_mailbox)) = lower(trim(NEW.mailbox))
)
BEGIN
    SELECT RAISE(ABORT, 'USER membership cannot use application super mailbox');
END;

CREATE TRIGGER IF NOT EXISTS applications_no_user_mailbox_as_super
BEFORE UPDATE OF super_mailbox ON applications
WHEN EXISTS (
    SELECT 1 FROM memberships
    WHERE application_id = NEW.id
      AND role = 'USER'
      AND lower(trim(mailbox)) = lower(trim(NEW.super_mailbox))
)
BEGIN
    SELECT RAISE(ABORT, 'application super mailbox cannot use a USER mailbox');
END;

CREATE TABLE IF NOT EXISTS idempotency (
    id TEXT PRIMARY KEY,
    application_id TEXT NOT NULL REFERENCES applications(id),
    user_sub TEXT NOT NULL,
    tool TEXT NOT NULL CHECK (tool IN ('mail_send', 'mail_reply')),
    idempotency_key_hash TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('PENDING', 'SUCCEEDED', 'FAILED', 'UNKNOWN')),
    result_json TEXT,
    created_at TEXT NOT NULL,
    completed_at TEXT,
    UNIQUE (application_id, user_sub, tool, idempotency_key_hash)
);

CREATE TABLE IF NOT EXISTS audit_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chain_index INTEGER NOT NULL UNIQUE,
    event_id TEXT NOT NULL UNIQUE,
    request_id TEXT NOT NULL,
    timestamp TEXT NOT NULL,
    application_id TEXT,
    client_id TEXT NOT NULL,
    user_sub TEXT NOT NULL,
    tool TEXT NOT NULL,
    phase TEXT NOT NULL
        CHECK (phase IN (
            'RECEIVED', 'DENIED', 'AUTHORIZED', 'COMPLETED', 'FAILED', 'RECOVERED_RESULT'
        )),
    mailbox TEXT,
    sender_mailbox TEXT,
    recipients_json TEXT,
    external_domains_json TEXT,
    resource_hash TEXT,
    request_hash TEXT,
    idempotency_key_hash TEXT,
    decision TEXT,
    outcome TEXT,
    reason_code TEXT,
    duration_ms INTEGER CHECK (duration_ms IS NULL OR duration_ms >= 0),
    previous_hmac TEXT NOT NULL,
    event_hmac TEXT NOT NULL,
    hmac_key_id TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_audit_user_rate
ON audit_events(application_id, user_sub, phase, tool, timestamp);
CREATE INDEX IF NOT EXISTS idx_audit_app_rate
ON audit_events(application_id, phase, tool, timestamp);
CREATE INDEX IF NOT EXISTS idx_audit_request ON audit_events(request_id);

CREATE TRIGGER IF NOT EXISTS audit_events_no_update
BEFORE UPDATE ON audit_events BEGIN
    SELECT RAISE(ABORT, 'audit_events is append-only');
END;
CREATE TRIGGER IF NOT EXISTS audit_events_no_delete
BEFORE DELETE ON audit_events BEGIN
    SELECT RAISE(ABORT, 'audit_events is append-only');
END;
"""


class Database:
    def __init__(self, path: Path) -> None:
        self.path = path

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.path, timeout=5.0, isolation_level=None)
        try:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys=ON")
            connection.execute("PRAGMA busy_timeout=5000")
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("PRAGMA synchronous=FULL")
            yield connection
        finally:
            connection.close()

    def migrate(self) -> None:
        with self.connect() as connection:
            connection.executescript(SCHEMA_V1)
            conflict = connection.execute(
                """SELECT 1
                   FROM memberships AS m
                   JOIN applications AS a ON a.id = m.application_id
                   WHERE m.role = 'USER'
                     AND lower(trim(m.mailbox)) = lower(trim(a.super_mailbox))
                   LIMIT 1"""
            ).fetchone()
            if conflict is not None:
                raise sqlite3.IntegrityError(
                    "existing USER mailbox conflicts with application super mailbox"
                )
            connection.execute(
                "INSERT OR IGNORE INTO schema_migrations(version, applied_at) "
                "VALUES (1, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))"
            )
