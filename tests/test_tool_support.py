from datetime import datetime

import pytest


def test_confirmation_rejects_other_mailbox_or_changed_content():
    from tool_support import ToolOperationError, require_confirmation

    preview = require_confirmation(mailbox='a@example.com', action='send', items=[{'id': '1', 'body': 'old'}])
    assert preview['confirmation_required'] is True
    for mailbox, body in [('b@example.com', 'old'), ('a@example.com', 'new')]:
        with pytest.raises(ToolOperationError) as error:
            require_confirmation(mailbox=mailbox, action='send', items=[{'id': '1', 'body': body}], confirm=True, confirmation_id=preview['confirmation_id'])
        assert error.value.code == 'CONFIRMATION_MISMATCH'


def test_confirmation_accepts_unchanged_snapshot_and_rejects_different_action():
    from tool_support import ToolOperationError, require_confirmation

    args = {'mailbox': 'a@example.com', 'action': 'send', 'items': [{'id': '1'}]}
    preview = require_confirmation(**args)
    assert require_confirmation(**args, confirm=True, confirmation_id=preview['confirmation_id']) is None
    args['action'] = 'delete'
    with pytest.raises(ToolOperationError):
        require_confirmation(**args, confirm=True, confirmation_id=preview['confirmation_id'])


def test_date_inputs_preserve_instants_and_assume_local_for_naive():
    from tool_support import iso_datetime, parse_datetime

    assert parse_datetime('2026-09-15 09:00').isoformat() == '2026-09-15T09:00:00+08:00'
    assert iso_datetime(parse_datetime('2026-09-15T01:00:00Z')) == '2026-09-15T09:00:00+08:00'
    assert iso_datetime(None) is None


def test_invalid_date_returns_tool_validation_error():
    from tool_support import ToolOperationError, parse_datetime

    with pytest.raises(ToolOperationError) as error:
        parse_datetime('not-a-date')
    assert error.value.code == 'INVALID_DATETIME'

@pytest.mark.parametrize('token', ['确认', '', None, 'x' * 64])
def test_malformed_confirmation_returns_expected_error(token):
    from tool_support import ToolOperationError, require_confirmation
    with pytest.raises(ToolOperationError) as error:
        require_confirmation(mailbox='a@example.com', action='send', items=[], confirm=True, confirmation_id=token)
    assert error.value.code == 'CONFIRMATION_MISMATCH'
