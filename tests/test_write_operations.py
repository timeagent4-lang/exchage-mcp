"""Exercise actual exchangelib item methods with only EWS transport boundaries replaced."""
import json
import threading
from types import SimpleNamespace

import pytest
from exchangelib import Account, FileAttachment, Mailbox, Message
from exchangelib.account import Identity
from exchangelib.folders import Drafts, Inbox, Root, SentItems
from exchangelib.items.base import BulkCreateResult, MOVE_TO_DELETED_ITEMS
from exchangelib.items.message import ForwardItem, ReplyAllToItem, ReplyToItem
from exchangelib.attachments import AttachmentId
from exchangelib.properties import ParentFolderId
from exchangelib.services import CreateItem, MoveItem, SendItem, UpdateItem
from exchangelib.version import Build, Version

from tool_support import ToolOperationError
from write_operations import WriteOperations


def addresses(values):
    return [x.email_address.lower() for x in values or []]


@pytest.fixture
def client(monkeypatch):
    account = Account.__new__(Account)
    account.identity = Identity(primary_smtp_address='employee@example.com')
    account._version_lock = threading.Lock()
    account._version = Version(build=Build(15, 2, 1, 0))
    account.protocol = SimpleNamespace(version=account._version)
    root = Root(account=account, id='root')
    folders = {'inbox': Inbox(root=root, id='inbox'),
               'drafts': Drafts(root=root, id='drafts'),
               'sent': SentItems(root=root, id='sent')}
    records = {}
    calls = SimpleNamespace(create=[], update=[], send=[], delete=[], move=[])

    class Client(WriteOperations):
        def _tool_folder(self, name):
            return folders[name]

        def _tool_item(self, item_id, folder_names=('inbox', 'drafts', 'sent'), only_fields=None):
            item = records.get(item_id)
            if item is None:
                raise ToolOperationError('ITEM_NOT_FOUND', 'Item unavailable.')
            if item.parent_folder_id.id not in folder_names:
                raise ToolOperationError('FOLDER_OUT_OF_SCOPE', 'Item outside allowed folders.')
            return item

    value = Client()
    value.config = SimpleNamespace(email='employee@example.com')
    value.account = account
    value.calls, value.records, value.folders = calls, records, folders

    def create(service, **kwargs):
        calls.create.append(kwargs)
        item = kwargs['items'][0]
        # Verify the real SDK can serialize the chosen reply/message fields.
        item.to_xml(version=account.version)
        return BulkCreateResult(id='created', changekey='created-key')

    def update(service, **kwargs):
        calls.update.append(kwargs)
        item, fields = kwargs['items'][0]
        if item.id == 'denied':
            raise RuntimeError('SECRET private response')
        return item.id, 'updated-key'

    def send(service, **kwargs):
        calls.send.append(kwargs)

    def move(service, **kwargs):
        calls.move.append(kwargs)
        return 'moved-id', 'moved-key'

    def delete(**kwargs):
        calls.delete.append(kwargs)
        return [RuntimeError('SECRET private response') if item.id == 'denied' else True
                for item in kwargs['ids']]

    monkeypatch.setattr(CreateItem, 'get', create)
    monkeypatch.setattr(UpdateItem, 'get', update)
    monkeypatch.setattr(SendItem, 'get', send)
    monkeypatch.setattr(MoveItem, 'get', move)
    monkeypatch.setattr(account, 'bulk_delete', delete)
    return value


def put(client, item_id='draft-1', folder='drafts', **kwargs):
    params = dict(account=client.account, folder=client.folders[folder], id=item_id,
                  changekey='ck1', parent_folder_id=ParentFolderId(id=folder),
                  is_draft=folder == 'drafts', subject='subject', body='body',
                  author=Mailbox(email_address=client.config.email),
                  to_recipients=[Mailbox(email_address='recipient@example.com')])
    params.update(kwargs)
    item = Message(**params)
    client.records[item_id] = item
    return item


def test_new_draft_from_is_employee_and_folder_explicit(client):
    result = client.create_draft(subject='Hello', body='World', to_emails='one@example.com;two@example.com')
    request = client.calls.create[0]
    item = request['items'][0]
    assert item.author.email_address == client.config.email
    assert item.sender is None
    assert request['folder'] is client.folders['drafts']
    assert request['message_disposition'] == 'SaveOnly'
    assert result['id'] == 'created'
    assert len(item.to_recipients) == 2
    json.dumps(result)


@pytest.mark.parametrize('mode,kind', [('reply', ReplyToItem), ('reply_all', ReplyAllToItem), ('forward', ForwardItem)])
def test_response_drafts_use_real_sdk_and_employee_author(client, mode, kind):
    put(client, 'original', 'inbox', author=Mailbox(email_address='author@example.com'),
        sender=Mailbox(email_address='delegate@example.com'),
        reply_to=[Mailbox(email_address='reply@example.com')])
    result = client.create_draft(body='response', mode=mode, reply_to='original',
                                 to_emails='forward@example.com' if mode == 'forward' else '')
    request = client.calls.create[0]
    item = request['items'][0]
    assert isinstance(item, kind)
    assert item.author.email_address == client.config.email
    assert item.reference_item_id.id == 'original'
    assert request['folder'] is client.folders['drafts']
    assert result['id'] == 'created'
    if mode != 'forward':
        assert 'reply@example.com' in addresses(item.to_recipients)
        assert 'delegate@example.com' not in addresses(item.to_recipients)


def test_reply_all_deduplicates_across_fields_excludes_me_and_original_bcc(client):
    put(client, 'original', 'inbox', author=Mailbox(email_address='author@example.com'),
        reply_to=[Mailbox(email_address='REPLY@example.com')],
        to_recipients=[Mailbox(email_address='reply@example.com'), Mailbox(email_address='EMPLOYEE@example.com'),
                       Mailbox(email_address='to@example.com')],
        cc_recipients=[Mailbox(email_address='TO@example.com'), Mailbox(email_address='cc@example.com')],
        bcc_recipients=[Mailbox(email_address='hidden@example.com')])
    client.create_draft(body='reply', mode='reply_all', reply_to='original')
    item = client.calls.create[0]['items'][0]
    assert addresses(item.to_recipients) == ['reply@example.com', 'to@example.com']
    assert addresses(item.cc_recipients) == ['cc@example.com']
    assert not item.bcc_recipients


def test_reply_without_reply_to_uses_author(client):
    put(client, 'original', 'inbox', author=Mailbox(email_address='author@example.com'),
        sender=Mailbox(email_address='delegate@example.com'))
    client.create_draft(body='response', mode='reply', reply_to='original')
    assert addresses(client.calls.create[0]['items'][0].to_recipients) == ['author@example.com']


@pytest.mark.parametrize('operation', ['update_draft', 'send_draft', 'delete_draft'])
@pytest.mark.parametrize('folder,is_draft', [('inbox', True), ('drafts', False)])
def test_draft_methods_require_drafts_parent_and_draft_flag(client, operation, folder, is_draft):
    put(client, folder=folder, is_draft=is_draft)
    with pytest.raises(ToolOperationError):
        getattr(client, operation)('draft-1')
    assert not client.calls.update and not client.calls.send and not client.calls.delete


def test_update_only_requested_fields_preserves_attachments_and_repairs_author(client):
    item = put(client, author=Mailbox(email_address='wrong@example.com'))
    attachment = FileAttachment(name='notes.txt', attachment_id=AttachmentId(id='att'), size=20)
    item.attachments = [attachment]
    result = client.update_draft('draft-1', body='updated', cc_emails='')
    updated, fields = client.calls.update[0]['items'][0]
    assert set(fields) == {'body', 'cc_recipients', 'author'}
    assert updated.author.email_address == client.config.email
    assert updated.attachments == [attachment]
    assert updated.subject == 'subject'
    assert result['changekey'] == 'updated-key'


@pytest.mark.parametrize('changed', ['body', 'to_recipients', 'changekey', 'attachment'])
def test_send_confirmation_binds_entire_current_content(client, changed):
    item = put(client, body='a' * 10000)
    item.attachments = [FileAttachment(name='note.txt', size=1, attachment_id=AttachmentId(id='att'))]
    preview = client.send_draft('draft-1')
    assert preview['confirmation_required']
    assert not client.calls.send
    assert len(json.dumps(preview)) < 9000
    if changed == 'body':
        item.body = 'a' * 9999 + 'b'
    elif changed == 'to_recipients':
        item.to_recipients = [Mailbox(email_address='new@example.com')]
    elif changed == 'attachment':
        item.attachments[0].size = 2
    else:
        item.changekey = 'new-key'
    with pytest.raises(ToolOperationError, match='确认'):
        client.send_draft('draft-1', confirm=True, confirmation_id=preview['confirmation_id'])
    assert not client.calls.send


def test_send_existing_draft_explicit_employee_sent_copy(client):
    put(client)
    preview = client.send_draft('draft-1')
    result = client.send_draft('draft-1', confirm=True, confirmation_id=preview['confirmation_id'])
    assert len(client.calls.send) == 1
    assert client.calls.send[0]['saved_item_folder'] is client.folders['sent']
    assert result['sent'] is True
    assert not client.calls.update


def test_send_rejects_wrong_server_author_and_empty_recipients(client):
    item = put(client, author=Mailbox(email_address='service@example.com'))
    with pytest.raises(ToolOperationError):
        client.send_draft('draft-1')
    item.author = Mailbox(email_address=client.config.email)
    item.to_recipients = []
    with pytest.raises(ToolOperationError):
        client.send_draft('draft-1')
    assert not client.calls.send


def test_send_failure_is_not_retried(client, monkeypatch):
    put(client)
    attempts = []
    def fail(*args, **kwargs):
        attempts.append(1)
        raise TimeoutError('private server detail')
    monkeypatch.setattr(SendItem, 'get', fail)
    preview = client.send_draft('draft-1')
    with pytest.raises(ToolOperationError) as exc:
        client.send_draft('draft-1', confirm=True, confirmation_id=preview['confirmation_id'])
    assert 'private' not in str(exc.value)
    assert len(attempts) == 1


def test_updates_batch_partial_errors_and_categories(client):
    item = put(client, 'ok', 'inbox', categories=['old', 'keep'])
    put(client, 'denied', 'sent')
    result = client.update_messages(['ok', 'missing', 'denied'], set_read=True,
                                    categories_add=['new', 'keep'], categories_remove=['old'])
    assert item.categories == ['keep', 'new']
    assert item.is_read is True
    assert [r['success'] for r in result['results']] == [True, False, False]
    assert 'SECRET' not in json.dumps(result)


def test_move_only_normal_inbox_sent_returns_new_id(client):
    put(client, 'ok', 'inbox')
    put(client, 'draft', 'drafts')
    put(client, 'misplaced-draft', 'inbox', is_draft=True)
    result = client.move_messages(['ok', 'draft', 'misplaced-draft'], 'sent')
    assert result['results'][0]['new_id'] == 'moved-id'
    assert [r['success'] for r in result['results']] == [True, False, False]
    assert len(client.calls.move) == 1
    with pytest.raises(ToolOperationError):
        client.move_messages(['ok'], 'drafts')


@pytest.mark.parametrize('method', ['update_messages', 'move_messages', 'delete_messages'])
def test_batch_bounds(client, method):
    with pytest.raises(ToolOperationError):
        args = {'to_folder': 'sent'} if method == 'move_messages' else {}
        getattr(client, method)(['id'] * 51, **args)


def test_delete_requires_preview_and_only_move_to_deleted_items(client):
    put(client, 'ok', 'inbox')
    put(client, 'denied', 'drafts')
    preview = client.delete_messages(['ok', 'missing', 'denied'])
    assert not client.calls.delete
    result = client.delete_messages(['ok', 'missing', 'denied'], confirm=True,
                                    confirmation_id=preview['confirmation_id'])
    assert [r['success'] for r in result['results']] == [True, False, False]
    assert all(call['delete_type'] == MOVE_TO_DELETED_ITEMS for call in client.calls.delete)
    assert 'SECRET' not in json.dumps(result)


def test_delete_draft_confirms_and_deletes(client):
    put(client)
    preview = client.delete_draft('draft-1')
    assert not client.calls.delete
    result = client.delete_draft('draft-1', confirm=True, confirmation_id=preview['confirmation_id'])
    assert result['deleted'] is True
    assert client.calls.delete[0]['delete_type'] == MOVE_TO_DELETED_ITEMS
