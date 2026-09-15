import concurrent.futures

import pytest

from ews_oa.errors import OperationBlocked
from ews_oa.ledger import OperationLedger


def test_inflight_survives_restart_and_blocks_new_preview(tmp_path):
    path = tmp_path / "operations.db"
    store = OperationLedger(path)
    op = store.prepare("a", "send_draft", ["draft1"], "fingerprint", 600)
    store.begin(op, "a", "fingerprint")
    store.close()
    restarted = OperationLedger(path)
    assert restarted.recover_inflight() == 1
    assert restarted.get(op, "a")["status"] == "unknown"
    with pytest.raises(OperationBlocked):
        restarted.begin(op, "a", "fingerprint")
    with pytest.raises(OperationBlocked):
        restarted.prepare("a", "send_draft", ["draft1"], "another-fingerprint", 600)
    restarted.close()


def test_exactly_one_concurrent_claim(tmp_path):
    ledger = OperationLedger(tmp_path / "operations.db")
    op = ledger.prepare("a", "delete_messages", ["id1", "id2"], "fp", 600)

    def begin(_):
        try:
            ledger.begin(op, "a", "fp")
            return True
        except OperationBlocked:
            return False

    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        assert sum(pool.map(begin, range(8))) == 1
    ledger.finish(op, "success", {"deleted": 2})
    assert ledger.get(op, "a")["result"] == {"deleted": 2}
    with pytest.raises(OperationBlocked):
        ledger.get(op, "b")


def test_changed_fingerprint_does_not_claim(tmp_path):
    ledger = OperationLedger(tmp_path / "operations.db")
    op = ledger.prepare("a", "send_draft", ["id1"], "fp", 600)
    with pytest.raises(OperationBlocked):
        ledger.begin(op, "a", "changed")
    assert ledger.get(op, "a")["status"] == "preview"


def test_partial_keeps_targets_locked(tmp_path):
    ledger = OperationLedger(tmp_path / "operations.db")
    op = ledger.prepare("a", "delete_messages", ["id1", "id2"], "fp", 600)
    ledger.begin(op, "a", "fp")
    ledger.finish(op, "partial", {"failed": [{"id": "id2", "status": "unknown"}]})
    with pytest.raises(OperationBlocked):
        ledger.prepare("a", "delete_messages", ["id2"], "next", 600)


def test_partial_releases_only_explicitly_known_targets(tmp_path):
    ledger = OperationLedger(tmp_path / "operations.db")
    op = ledger.prepare("a", "delete_messages", ["id1", "id2"], "fp", 600)
    ledger.begin(op, "a", "fp")
    ledger.finish(
        op,
        "partial",
        {"results": [{"id": "id1", "status": "success"}, {"id": "id2", "status": "unknown"}]},
    )
    ledger.prepare("a", "delete_messages", ["id1"], "new", 600)
    with pytest.raises(OperationBlocked):
        ledger.prepare("a", "delete_messages", ["id2"], "new", 600)


def test_durable_idempotency_scoped_and_request_bound(tmp_path):
    path = tmp_path / "operations.db"
    ledger = OperationLedger(path)
    op = ledger.prepare("a", "send_draft", "d", "fp", 600, request_hash="rh", key="key1")
    ledger = OperationLedger(path)
    assert ledger.lookup_key("a", "send_draft", "key1", "rh")["id"] == op
    assert ledger.lookup_key("b", "send_draft", "key1", "rh") is None
    with pytest.raises(OperationBlocked):
        ledger.lookup_key("a", "send_draft", "key1", "changed")


def test_write_rate_limit_is_atomic_and_survives_reopen(tmp_path):
    path = tmp_path / "operations.db"
    ledger = OperationLedger(path)
    first = ledger.prepare("a", "send_draft", "a", "fp", 600)
    ledger.begin(first, "a", "fp", rate_limit=1)
    ledger.finish(first, "success", {})
    ledger = OperationLedger(path)
    second = ledger.prepare("a", "send_draft", "b", "fp", 600)
    with pytest.raises(OperationBlocked, match="RATE_LIMITED"):
        ledger.begin(second, "a", "fp", rate_limit=1)


def test_notification_hourly_budget_survives_restart(tmp_path):
    ledger = OperationLedger(tmp_path / "operations.db")
    first = ledger.prepare("a", "send_draft", "a", "fp", 600)
    ledger.begin(first, "a", "fp", notification_limit=1)
    ledger.finish(first, "unknown", {})
    ledger = OperationLedger(tmp_path / "operations.db")
    second = ledger.prepare("a", "respond_to_event", "b", "fp", 600)
    with pytest.raises(OperationBlocked, match="NOTIFICATION_RATE_LIMITED"):
        ledger.begin(second, "a", "fp", notification_limit=1)
    # Non-notifying edits do not consume the notification budget.
    ledger.begin(second, "a", "fp")
