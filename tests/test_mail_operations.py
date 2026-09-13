import io
import copy
from zoneinfo import ZoneInfo
from unittest.mock import PropertyMock

import pytest
from exchangelib import Account, Configuration, Credentials, EWSDateTime, FileAttachment, ItemAttachment, Mailbox, Message, Version, Build
from exchangelib.folders import Calendar, Drafts, Inbox, Root, SentItems
from exchangelib.folders.collections import FolderCollection
from exchangelib.attachments import AttachmentId
from exchangelib.properties import ConversationId, ParentFolderId

from mail_operations import MailOperations
from tool_support import ToolOperationError


@pytest.fixture
def client(monkeypatch):
    account = Account('employee@example.com', config=Configuration(server='example.invalid', credentials=Credentials('service', 'unused'), version=Version(build=Build(15, 1, 2507, 6))), autodiscover=False)
    obj = MailOperations()
    obj.account = account
    root = Root(account=account)
    obj.folders = {}
    for name, cls in [('inbox', Inbox), ('drafts', Drafts), ('sent', SentItems), ('calendar', Calendar)]:
        folder = cls(root=root, id=name + '-id', name=name, total_count=8, unread_count=3)
        obj.folders[name] = folder
        monkeypatch.setattr(cls, 'get_distinguished', classmethod(lambda cls, root, folder=folder: folder))
    def reject_root(_):
        raise AssertionError('account.root must never be accessed')
    monkeypatch.setattr(Account, 'root', property(reject_root))
    obj.items = {}
    obj.fetches = []
    def fetch(account, ids, folder=None, only_fields=None, **kwargs):
        assert folder is not None, 'fetch requires explicit folder'
        obj.fetches.append((folder.id, only_fields))
        for identity in ids:
            item_id = identity[0] if isinstance(identity, tuple) else identity.id if hasattr(identity, 'id') else identity
            item = obj.items[item_id]
            if isinstance(item, Exception):
                yield item
                continue
            fields = only_fields if only_fields is not None else [f.name for f in item.FIELDS if not f.is_attribute]
            values = {f: getattr(item, f) for f in fields if f not in ('id', 'changekey')}
            if values.get('attachments'):
                values['attachments'] = [copy.copy(a) for a in values['attachments']]
                for attachment in values['attachments']:
                    attachment.parent_item = None
            yield Message(account=account, id=item.id, changekey=item.changekey, **values)
    monkeypatch.setattr(Account, 'fetch', fetch)
    obj.queries = []
    def find_items(collection, q, **kwargs):
        q.to_xml(folders=collection.folders, version=account.version, applies_to='items')
        obj.queries.append((q, kwargs, collection.folders[0].id))
        folder_id = collection.folders[0].id
        result = [i for i in obj.items.values() if isinstance(i, Message) and i.parent_folder_id.id == folder_id]
        reverse = kwargs['order_fields'][0].reverse
        field = kwargs['order_fields'][0].field_path.field.name
        result.sort(key=lambda i: getattr(i, field) or EWSDateTime(2000, 1, 1), reverse=reverse)
        start = kwargs.get('offset', 0)
        for item in result[start:start + kwargs['max_items']]:
            fields = [f.field.name for f in kwargs['additional_fields']]
            assert all(not Message.get_field_by_fieldname(f).is_complex for f in fields)
            yield Message(account=account, id=item.id, changekey=item.changekey, **{f: getattr(item, f) for f in fields})
    monkeypatch.setattr(FolderCollection, 'find_items', find_items)
    return obj


def add_message(client, item_id='m1', folder='inbox', **kwargs):
    values = dict(parent_folder_id=ParentFolderId(id=folder + '-id'), subject='Budget', body='original body', sender=Mailbox(email_address='sender@example.com'), author=Mailbox(email_address='author@example.com'), datetime_received=EWSDateTime(2026, 9, 14, 9, 0), datetime_sent=EWSDateTime(2026, 9, 14, 8, 0), datetime_created=EWSDateTime(2026, 9, 13, 8, 0), is_read=False)
    values.update(kwargs)
    message = Message(account=client.account, id=item_id, changekey='ck-' + item_id, **values)
    client.items[item_id] = message
    return message


def test_root_free_distinguished_folders(client):
    rows = client.list_folders()
    assert {f['id'] for f in rows} == {'inbox-id', 'drafts-id', 'sent-id'}
    assert client._tool_folder('calendar').id == 'calendar-id'


def test_scope_rejected_before_body_fetch(client):
    add_message(client, folder='other')
    with pytest.raises(ToolOperationError, match='folder|文件夹'):
        client.get_message(message_id='m1')
    assert len(client.fetches) == 1
    assert set(client.fetches[0][1]) == {'parent_folder_id'}


def test_aqs_uses_positional_query_and_lookahead(client):
    add_message(client)
    add_message(client, 'm2')
    result = client.search_messages(aqs='body:budget', limit=1)
    assert result['next_offset'] == 1
    assert len(result['items']) == 1
    assert client.queries[0][0].query_string == 'body:budget'
    assert client.queries[0][1]['max_items'] == 2


@pytest.mark.parametrize('kwargs', [{'query': 'budget'}, {'since': '2026-09-01'}, {'until': '2026-09-20'}, {'is_unread': False}, {'has_attachments': False}])
def test_aqs_rejects_mixed_filters(client, kwargs):
    with pytest.raises(ToolOperationError):
        client.search_messages(aqs='body:budget', **kwargs)
    assert not client.queries


def test_search_metadata_and_body_pagination(client):
    add_message(client, body='abcdefghij')
    result = client.get_message(message_id='m1', max_body_chars=4, body_offset=3)
    assert result['body'] == 'defg'
    assert result['body_truncated'] is True
    assert result['next_body_offset'] == 7
    assert result['sender'] == 'sender@example.com'
    assert result['from']['email_address'] == 'author@example.com'
    assert result['datetime_received'] == '2026-09-14 09:00'
    assert result['id'] == 'm1'


def test_search_without_body_does_not_fetch_body(client):
    add_message(client)
    result = client.search_messages(include_body=False)
    assert result['items'][0]['id'] == 'm1'
    assert all('body' not in fields for _, fields in client.fetches)
    assert result['next_offset'] is None


def test_drafts_sort_by_created_time(client):
    add_message(client, folder='drafts', datetime_received=None)
    assert client.search_messages(folder='drafts')['items'][0]['id'] == 'm1'
    assert client.queries[0][1]['order_fields'][0].field_path.field.name == 'datetime_created'


def test_thread_combines_scoped_folders_chronologically(client):
    conversation = ConversationId(id='conversation')
    add_message(client, conversation_id=conversation)
    add_message(client, 'm2', folder='sent', conversation_id=conversation, datetime_sent=EWSDateTime(2026, 9, 14, 10, 0))
    result = client.get_thread(message_id='m1', limit=1)
    assert [i['id'] for i in result['items']] == ['m1']
    assert result['next_offset'] == 1
    assert {q[2] for q in client.queries} == {'inbox-id', 'sent-id'}


def test_thread_without_conversation_id(client):
    add_message(client)
    with pytest.raises(ToolOperationError):
        client.get_thread(message_id='m1')


def attach(client, attachment):
    message = add_message(client)
    attachment.parent_item = message
    message.attachments = [attachment]
    return attachment


def test_attachment_listing_is_metadata_only(client, monkeypatch):
    attachment = FileAttachment(name='notes.txt', size=20, attachment_id=AttachmentId(id='a1'))
    attach(client, attachment)
    monkeypatch.setattr(FileAttachment, 'fp', PropertyMock(side_effect=AssertionError('download forbidden')))
    result = client.get_attachment(message_id='m1')
    assert result['attachments'][0]['attachment_id'] == 'a1'
    assert result['attachments'][0]['kind'] == 'file'


def test_attachment_id_must_belong_to_message(client):
    attach(client, FileAttachment(name='notes.txt', attachment_id=AttachmentId(id='a1')))
    with pytest.raises(ToolOperationError):
        client.get_attachment(message_id='m1', attachment_id='other')


@pytest.mark.parametrize('encoding', ['utf-8', 'utf-16', 'gb18030'])
def test_attachment_text_encoding(client, monkeypatch, encoding):
    payload = '这是中文测试'.encode(encoding)
    attach(client, FileAttachment(name='notes.txt', size=len(payload), attachment_id=AttachmentId(id='a1')))
    stream = io.BytesIO(payload)
    monkeypatch.setattr(FileAttachment, 'fp', PropertyMock(return_value=stream))
    result = client.get_attachment(message_id='m1', attachment_id='a1', mode='text')
    assert result['text'] == '这是中文测试'
    assert stream.closed


def test_attachment_actual_byte_limit_closes_stream(client, monkeypatch):
    attach(client, FileAttachment(name='notes.txt', size=1, attachment_id=AttachmentId(id='a1')))
    stream = io.BytesIO(b'a' * (5 * 1024 * 1024 + 1))
    monkeypatch.setattr(FileAttachment, 'fp', PropertyMock(return_value=stream))
    with pytest.raises(ToolOperationError):
        client.get_attachment(message_id='m1', attachment_id='a1')
    assert stream.closed


def test_attachment_declared_byte_limit_does_not_download(client, monkeypatch):
    attach(client, FileAttachment(name='notes.txt', size=5 * 1024 * 1024 + 1, attachment_id=AttachmentId(id='a1')))
    monkeypatch.setattr(FileAttachment, 'fp', PropertyMock(side_effect=AssertionError('download forbidden')))
    with pytest.raises(ToolOperationError):
        client.get_attachment(message_id='m1', attachment_id='a1')


def test_attachment_output_limit(client, monkeypatch):
    attach(client, FileAttachment(name='notes.txt', attachment_id=AttachmentId(id='a1')))
    monkeypatch.setattr(FileAttachment, 'fp', PropertyMock(return_value=io.BytesIO(b'a' * 20001)))
    result = client.get_attachment(message_id='m1', attachment_id='a1')
    assert len(result['text']) == 20000
    assert result['truncated'] is True


def test_item_attachment_info_only(client, monkeypatch):
    attach(client, ItemAttachment(name='forwarded.eml', attachment_id=AttachmentId(id='a1')))
    monkeypatch.setattr(ItemAttachment, 'item', PropertyMock(side_effect=AssertionError('nested download forbidden')))
    result = client.get_attachment(message_id='m1', attachment_id='a1', mode='text')
    assert result['kind'] == 'item'
    assert result['text_supported'] is False


def test_overview_is_mail_only(client):
    add_message(client)
    result = client.get_mailbox_overview(limit=1)
    assert result['inbox_unread_count'] == 3
    assert result['recent_unread']['items'][0]['id'] == 'm1'
    assert {q[2] for q in client.queries} == {'inbox-id'}


def test_structured_filters_serialize_with_real_sdk(client):
    add_message(client)
    result = client.search_messages(query='Budget', since='2026-09-01', until='2026-09-30', is_unread=True, has_attachments=False)
    assert result['items'][0]['id'] == 'm1'
    query_xml = client.queries[0][0].to_xml(folders=[client.folders['inbox']], version=client.account.version, applies_to='items')
    assert query_xml is not None


@pytest.mark.parametrize('folder', ['calendar', 'trash', 'root', '../inbox'])
def test_search_rejects_non_mail_folder(client, folder):
    with pytest.raises(ToolOperationError):
        client.search_messages(folder=folder)
    assert not client.queries


def test_detail_metadata_does_not_download_attachments(client, monkeypatch):
    attach(client, FileAttachment(name='notes.txt', attachment_id=AttachmentId(id='a1')))
    monkeypatch.setattr(FileAttachment, 'fp', PropertyMock(side_effect=AssertionError('download forbidden')))
    assert client.get_message(message_id='m1')['attachments'][0]['attachment_id'] == 'a1'


def test_binary_text_attachment_rejected(client, monkeypatch):
    attach(client, FileAttachment(name='notes.txt', attachment_id=AttachmentId(id='a1')))
    monkeypatch.setattr(FileAttachment, 'fp', PropertyMock(return_value=io.BytesIO(b'abc\x00def')))
    with pytest.raises(ToolOperationError):
        client.get_attachment(message_id='m1', attachment_id='a1')


def test_offset_datetimes_serialize_with_real_sdk(client):
    add_message(client)
    assert client.search_messages(since='2026-09-01T09:00:00+08:00', until='2026-09-30T09:00:00Z')['items'][0]['id'] == 'm1'


def test_legacy_received_time_is_displayed_in_shanghai(client):
    add_message(client, datetime_received=EWSDateTime(2026, 9, 14, 1, 0, tzinfo=ZoneInfo('UTC')))
    assert client.get_message(message_id='m1')['datetime_received'] == '2026-09-14 09:00'
