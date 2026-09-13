"""Offline real-SDK regressions for the retained legacy read methods."""

from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from exchangelib import Account, Build, CalendarItem, EWSDateTime, Mailbox, Message, Version
from exchangelib.account import Identity
from exchangelib.folders import Calendar, Inbox, Root
from exchangelib.folders.collections import FolderCollection
from exchangelib.properties import ParentFolderId
from exchangelib.services import GetItem

from outlook_client import OutlookClient
from tool_support import ToolOperationError


@pytest.fixture(params=[Build(14, 2, 0, 0), Build(15, 1, 0, 0)], ids=['Exchange2010SP2', 'Exchange2016'])
def client(request, monkeypatch):
    # Use a real Account without constructing a protocol or contacting Exchange.
    account = object.__new__(Account)
    account.identity = Identity(primary_smtp_address='employee@example.com')
    account._version = Version(build=request.param)
    account.protocol = SimpleNamespace(version=account._version)
    account.default_timezone = ZoneInfo('Asia/Shanghai')
    root = Root(account=account)
    folders = {'inbox': Inbox(root=root, id='inbox-id'), 'calendar': Calendar(root=root, id='calendar-id')}
    obj = object.__new__(OutlookClient)
    obj.account = account
    obj.config = SimpleNamespace(email='employee@example.com')
    obj._tool_folders = folders
    obj.start = EWSDateTime(2026, 9, 15, 9, 0, tzinfo=ZoneInfo('Asia/Shanghai'))
    obj.end = EWSDateTime(2026, 9, 15, 10, 0, tzinfo=ZoneInfo('Asia/Shanghai'))
    obj.items = {
        'm1': Message(account=account, id='m1', changekey='mc1',
                      parent_folder_id=ParentFolderId(id='inbox-id'), subject='Mail subject',
                      body='Full mail body', text_body='Plain mail text', datetime_received=obj.start,
                      sender=Mailbox(email_address='sender@example.com'), is_read=False),
        'e1': CalendarItem(account=account, id='e1', changekey='ec1',
                           parent_folder_id=ParentFolderId(id='calendar-id'), subject='Event subject',
                           body='Full event body', start=obj.start, end=obj.end,
                           organizer=Mailbox(email_address='employee@example.com')),
    }
    obj.finds = []
    obj.fetches = []

    def deny_root(_account):
        raise AssertionError('Legacy reads must not access Account.root')
    monkeypatch.setattr(Account, 'root', property(deny_root))

    def find(collection, q, **kwargs):
        assert all(not field.field.is_complex for field in kwargs['additional_fields'])
        if not kwargs.get('calendar_view'):
            q.to_xml(folders=collection.folders, version=account.version, applies_to='items')
        folder_id = collection.folders[0].id
        obj.finds.append((folder_id, kwargs))
        item = obj.items['m1' if folder_id == 'inbox-id' else 'e1']
        values = {field.field.name: getattr(item, field.field.name) for field in kwargs['additional_fields']}
        yield type(item)(account=account, id=item.id, changekey=item.changekey, **values)
    monkeypatch.setattr(FolderCollection, 'find_items', find)

    def get(service, items, additional_fields, shape):
        assert service.account is account
        fields = {field.field.name for field in additional_fields}
        obj.fetches.append(fields)
        for identity in items:
            item = obj.items[identity[0]]
            yield type(item)(account=account, id=item.id, changekey=item.changekey,
                             **{field: getattr(item, field) for field in fields})
    monkeypatch.setattr(GetItem, 'call', get)
    return obj


def test_legacy_mail_read_uses_version_supported_fields_and_keeps_details(client):
    result = client.get_emails(client.start, client.end, limit=5, unread_only=True)
    assert len(result) == 1
    message = result[0]
    assert message.id == 'm1'
    assert message.subject == 'Mail subject'
    assert str(message.body) == 'Full mail body'
    assert message.datetime_received == client.start
    assert message.sender.email_address == 'sender@example.com'
    assert message.is_read is False
    assert client.fetches[0] == {'parent_folder_id'}
    assert 'body' in client.fetches[1]
    supports_text_body = Message.get_field_by_fieldname('text_body').supports_version(client.account.version)
    assert ('text_body' in client.fetches[1]) == supports_text_body
    assert (str(message.text_body) if message.text_body is not None else str(message.body)) == (
        'Plain mail text' if supports_text_body else 'Full mail body')
    assert client.finds[0][0] == 'inbox-id'
    assert client.finds[0][1]['max_items'] == 5


@pytest.mark.parametrize('item_id,method', [('m1', 'get_emails'), ('e1', 'get_meeting')])
def test_legacy_reads_reject_wrong_parent_before_content_fetch(client, item_id, method):
    client.items[item_id].parent_folder_id = ParentFolderId(id='another-mailbox-folder')
    with pytest.raises(ToolOperationError) as caught:
        getattr(client, method)(client.start, client.end, limit=5)
    assert caught.value.code == 'ITEM_OUT_OF_SCOPE'
    assert client.fetches == [{'parent_folder_id'}]


def test_legacy_calendar_read_keeps_details_and_scope(client):
    result = client.get_meeting(client.start, client.end, limit=10)
    assert len(result) == 1
    event = result[0]
    assert event.id == 'e1'
    assert event.subject == 'Event subject'
    assert str(event.body) == 'Full event body'
    assert (event.start, event.end) == (client.start, client.end)
    assert event.organizer.email_address == 'employee@example.com'
    assert client.fetches[0] == {'parent_folder_id'}
    assert {'body', 'start', 'end'} <= client.fetches[1]
    assert client.finds[0][0] == 'calendar-id'
    assert client.finds[0][1]['max_items'] == 10
