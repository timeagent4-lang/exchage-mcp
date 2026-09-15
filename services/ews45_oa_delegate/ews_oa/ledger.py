"""Durable, fail-closed operation claims. No mail body is persisted here."""

import json
import os
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from .errors import OperationBlocked


class OperationLedger:
    def __init__(self, path):
        self.path = Path(path).resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS operations (
                    id TEXT PRIMARY KEY, mailbox TEXT NOT NULL, action TEXT NOT NULL,
                    targets TEXT NOT NULL, fingerprint TEXT NOT NULL,
                    expires REAL NOT NULL, status TEXT NOT NULL, result TEXT,
                    created REAL NOT NULL, updated REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS claims (
                    mailbox TEXT NOT NULL, target TEXT NOT NULL, operation_id TEXT NOT NULL,
                    PRIMARY KEY(mailbox, target));
                CREATE TABLE IF NOT EXISTS secrets (name TEXT PRIMARY KEY, value BLOB NOT NULL);
                CREATE TABLE IF NOT EXISTS requests (operation_id TEXT PRIMARY KEY, request_hash TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS idempotency (
                    mailbox TEXT, action TEXT, key_hash TEXT, operation_id TEXT,
                    PRIMARY KEY(mailbox, action, key_hash));
                CREATE TABLE IF NOT EXISTS executions (operation_id TEXT PRIMARY KEY, mailbox TEXT, started REAL);
                CREATE TABLE IF NOT EXISTS notifications (operation_id TEXT PRIMARY KEY, mailbox TEXT, started REAL);
            """)
        if os.name != "nt":
            os.chmod(self.path.parent, 0o700)
            os.chmod(self.path, 0o600)

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.path, timeout=5, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=FULL")
        try:
            yield db
        finally:
            if db.in_transaction:
                db.rollback()
            db.close()

    def secret(self):
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "INSERT OR IGNORE INTO secrets VALUES (?,?)", ("confirmation", os.urandom(32))
            )
            key = bytes(
                db.execute("SELECT value FROM secrets WHERE name=?", ("confirmation",)).fetchone()[
                    0
                ]
            )
            if len(key) != 32:
                raise ValueError("Invalid signing key storage")
            db.commit()
            return key

    def lookup_key(self, mailbox, action, key, request_hash):
        import hashlib

        with self._connect() as db:
            row = db.execute(
                "SELECT operation_id FROM idempotency WHERE mailbox=? AND action=? AND key_hash=?",
                (mailbox, action, hashlib.sha256(key.encode()).hexdigest()),
            ).fetchone()
            if not row:
                return None
            prior = self._get(db, row[0], mailbox)
            if prior["request_hash"] != request_hash:
                raise OperationBlocked("IDEMPOTENCY_MISMATCH")
            return prior

    def prepare(self, mailbox, action, target, fingerprint, ttl_s, *, request_hash="", key=None):
        targets = [target] if isinstance(target, str) else sorted(set(target))
        if not targets or not fingerprint or ttl_s <= 0:
            raise ValueError("Invalid operation descriptor")
        op, now = uuid.uuid4().hex, time.time()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            for item in targets:
                if db.execute(
                    "SELECT 1 FROM claims WHERE mailbox=? AND target=?", (mailbox, item)
                ).fetchone():
                    raise OperationBlocked("OUTCOME_UNRESOLVED")
            db.execute(
                "INSERT INTO operations VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    op,
                    mailbox,
                    action,
                    json.dumps(targets),
                    fingerprint,
                    now + ttl_s,
                    "preview",
                    None,
                    now,
                    now,
                ),
            )
            db.execute("INSERT INTO requests VALUES (?,?)", (op, request_hash))
            if key:
                import hashlib

                try:
                    db.execute(
                        "INSERT INTO idempotency VALUES (?,?,?,?)",
                        (mailbox, action, hashlib.sha256(key.encode()).hexdigest(), op),
                    )
                except sqlite3.IntegrityError:
                    raise OperationBlocked("IDEMPOTENCY_ALREADY_EXISTS") from None
            db.commit()
        return op

    def _get(self, db, operation_id, mailbox):
        row = db.execute(
            "SELECT * FROM operations WHERE id=? AND mailbox=?", (operation_id, mailbox)
        ).fetchone()
        if row is None:
            raise OperationBlocked("OPERATION_NOT_FOUND")
        out = dict(row)
        out["targets"] = json.loads(out["targets"])
        out["result"] = json.loads(out["result"]) if out["result"] else None
        request = db.execute(
            "SELECT request_hash FROM requests WHERE operation_id=?", (operation_id,)
        ).fetchone()
        out["request_hash"] = request[0] if request else ""
        return out

    def get(self, operation_id, mailbox):
        with self._connect() as db:
            return self._get(db, operation_id, mailbox)

    def begin(self, operation_id, mailbox, fingerprint, *, rate_limit=10, notification_limit=None):
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = self._get(db, operation_id, mailbox)
            if row["status"] != "preview":
                raise OperationBlocked("OPERATION_ALREADY_CLAIMED")
            if row["expires"] < time.time():
                raise OperationBlocked("CONFIRMATION_EXPIRED")
            if row["fingerprint"] != fingerprint:
                raise OperationBlocked("CONFIRMATION_MISMATCH")
            recent = db.execute(
                "SELECT COUNT(*) FROM executions WHERE mailbox=? AND started>?",
                (mailbox, time.time() - 60),
            ).fetchone()[0]
            if recent >= rate_limit:
                raise OperationBlocked("RATE_LIMITED")
            if notification_limit is not None:
                recent_notifications = db.execute(
                    "SELECT COUNT(*) FROM notifications WHERE mailbox=? AND started>?",
                    (mailbox, time.time() - 3600),
                ).fetchone()[0]
                if recent_notifications >= notification_limit:
                    raise OperationBlocked("NOTIFICATION_RATE_LIMITED")
                db.execute(
                    "INSERT INTO notifications VALUES (?,?,?)", (operation_id, mailbox, time.time())
                )
            for target in row["targets"]:
                try:
                    db.execute("INSERT INTO claims VALUES (?,?,?)", (mailbox, target, operation_id))
                except sqlite3.IntegrityError:
                    raise OperationBlocked("OUTCOME_UNRESOLVED") from None
            db.execute(
                "UPDATE operations SET status=?,updated=? WHERE id=?",
                ("inflight", time.time(), operation_id),
            )
            db.execute(
                "INSERT INTO executions VALUES (?,?,?)", (operation_id, mailbox, time.time())
            )
            db.commit()
            return row

    def finish(self, operation_id, status, result):
        if status not in {"success", "not_executed", "unknown", "partial"}:
            raise ValueError("Invalid terminal status")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            changed = db.execute(
                "UPDATE operations SET status=?,result=?,updated=? "
                "WHERE id=? AND status IN ('inflight','unknown')",
                (status, json.dumps(result, ensure_ascii=False), time.time(), operation_id),
            ).rowcount
            if changed != 1:
                raise OperationBlocked("INVALID_STATE_TRANSITION")
            if status in {"success", "not_executed"}:
                db.execute("DELETE FROM claims WHERE operation_id=?", (operation_id,))
            elif status == "partial":
                for item in result.get("results", []):
                    if item.get("status") in ("success", "not_executed"):
                        db.execute(
                            "DELETE FROM claims WHERE operation_id=? AND target=?",
                            (operation_id, item.get("id")),
                        )
            # Partial/unknown remain blocked until explicit reconciliation. Never clear
            # an uncertain target just because another member of the batch succeeded.
            db.commit()

    def recover_inflight(self):
        with self._connect() as db:
            return db.execute(
                "UPDATE operations SET status='unknown',updated=? WHERE status='inflight'",
                (time.time(),),
            ).rowcount

    def close(self):
        pass  # connections are bounded per transaction, no in-memory fallback
