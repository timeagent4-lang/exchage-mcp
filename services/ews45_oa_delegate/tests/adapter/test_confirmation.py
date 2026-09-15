import pytest

from ews_oa.confirmation import Confirmation
from ews_oa.errors import OperationBlocked
from ews_oa.ledger import OperationLedger


def test_token_is_bound_to_operation_mailbox_content_and_survives_restart(tmp_path):
    path = tmp_path / "operations.db"
    store = OperationLedger(path)
    confirmation = Confirmation(store.secret())
    token = confirmation.sign("op", "a", "fp", 9999999999)
    assert confirmation.verify(token, "op", "a", "fp") == 9999999999
    for op, box, fp in [("other", "a", "fp"), ("op", "b", "fp"), ("op", "a", "changed")]:
        with pytest.raises(OperationBlocked):
            confirmation.verify(token, op, box, fp)
    store.close()
    other = OperationLedger(path)
    assert Confirmation(other.secret()).verify(token, "op", "a", "fp") == 9999999999
    with pytest.raises(OperationBlocked):
        confirmation.verify(confirmation.sign("op", "a", "fp", 0), "op", "a", "fp")
