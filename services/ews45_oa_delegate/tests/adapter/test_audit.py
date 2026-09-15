import sqlite3

import pytest

from ews_oa.audit import SafeAudit


def test_audit_has_only_fixed_metadata(tmp_path):
    path = tmp_path / "audit.db"
    audit = SafeAudit(path)
    audit.record("hash", "send_draft", "prepared", "op", "request", 12)
    with sqlite3.connect(path) as db:
        row = db.execute(
            "SELECT mailbox,tool,status,operation_id,request_id,duration_ms FROM events"
        ).fetchone()
    assert row == ("hash", "send_draft", "prepared", "op", "request", 12)
    with pytest.raises(TypeError):
        audit.record("hash", "send_draft", "prepared", "op", "request", 12, body="private")
