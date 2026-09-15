from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from ews_oa.scope import MailboxScope
from ews_oa.errors import ScopeError


def item(raw='id-a', parent='folder-a', ck='ck1'):
    return NS(id=raw, changekey=ck, parent_folder_id=NS(id=parent))


def test_foreign_item_never_fetches_body():
    account = Mock()
    account.fetch.return_value = [item(parent='folder-b')]
    with pytest.raises(ScopeError):
        MailboxScope.require_parent(account, 'id-a', {'folder-a'})
    account.fetch.assert_called_once_with(ids=[('id-a', None)], only_fields=['parent_folder_id'])


@pytest.mark.parametrize('result', [[], [RuntimeError('private')], [item(), item()],
                                   [NS(id='id-a', parent_folder_id=None)]])
def test_bad_metadata_fails_closed(result):
    account = Mock()
    account.fetch.return_value = result
    with pytest.raises(ScopeError):
        MailboxScope.require_parent(account, 'id-a', {'folder-a'})


def test_valid_parent_returns_version():
    account = Mock()
    account.fetch.return_value = [item()]
    assert MailboxScope.require_parent(account, 'id-a', {'folder-a'}) == ('id-a', 'ck1')

