"""Fixed-schema durable audit; business content and exception text are excluded."""

import sqlite3
import time
from pathlib import Path


class SafeAudit:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.path) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS events (
                time REAL, mailbox TEXT, tool TEXT, status TEXT,
                operation_id TEXT, request_id TEXT, duration_ms INTEGER)""")

    def record(self, mailbox, tool, status, operation_id, request_id, duration_ms):
        with sqlite3.connect(self.path) as db:
            db.execute("PRAGMA synchronous=FULL")
            db.execute(
                "INSERT INTO events VALUES (?,?,?,?,?,?,?)",
                (time.time(), mailbox, tool, status, operation_id, request_id, duration_ms),
            )
