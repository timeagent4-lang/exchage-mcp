"""Real FastMCP tools/call dispatch, with OA and mailbox backends kept offline."""
import asyncio
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest


TOKEN = 'a' * 64
CASES = [
    ('list_emails', 'get_emails', 'ListEmailsParams', {}),
    ('search_mail', 'search_messages', 'SearchMailParams', {
        'aqs': 'body:预算 AND hasattachment:true', 'folder': 'sent', 'offset': 3,
        'limit': 7, 'include_body': False}),
    ('create_mail_draft', 'create_draft', 'CreateMailDraftParams', {
        'subject': '回复主题', 'body': '正文\n第二行', 'to_emails': 'to@example.com',
        'cc_emails': 'cc@example.com', 'bcc_emails': 'bcc@example.com',
        'mode': 'reply_all', 'reply_to': 'original-id'}),
    ('create_meeting', 'create_meeting_draft', 'CreateMeetingParams', {
        'subject': '会议', 'body': '会议正文', 'start_date': '2026-09-15T09:00:00+08:00',
        'end_date': '2026-09-15T10:30:00+08:00',
        'to_emails': 'ATTENDEE@example.com; employee@example.com'}),
    ('list_meetings', 'get_meeting', 'ListMeetingsParams', {'num_days': 3}),
    ('list_folders', 'list_folders', 'ListFoldersParams', {}),
    ('get_message', 'get_message', 'GetMessageParams', {
        'message_id': 'message-id', 'clean_body': True, 'max_body_chars': 150,
        'body_offset': 40}),
    ('get_thread', 'get_thread', 'GetThreadParams', {
        'message_id': 'message-id', 'offset': 2, 'limit': 8}),
    ('get_attachment', 'get_attachment', 'GetAttachmentParams', {
        'message_id': 'message-id', 'attachment_id': 'attachment-id', 'mode': 'text'}),
    ('get_mailbox_overview', 'get_mailbox_overview', 'MailboxOverviewParams', {'limit': 4}),
    ('update_draft', 'update_draft', 'UpdateDraftParams', {
        'draft_id': 'draft-id', 'subject': '更新', 'body': '新正文',
        'to_emails': 'new@example.com', 'cc_emails': '', 'bcc_emails': None}),
    ('delete_draft', 'delete_draft', 'DeleteDraftParams', {
        'draft_id': 'draft-id', 'confirm': True, 'confirmation_id': TOKEN}),
    ('update_messages', 'update_messages', 'UpdateMessagesParams', {
        'ids': ['mail-1', 'mail-2'], 'set_read': False,
        'categories_add': ['项目甲'], 'categories_remove': ['待办']}),
    ('move_messages', 'move_messages', 'MoveMessagesParams', {
        'ids': ['mail-1', 'mail-2'], 'to_folder': 'sent'}),
    ('send_draft', 'send_draft', 'SendDraftParams', {
        'draft_id': 'draft-id', 'confirm': True, 'confirmation_id': TOKEN}),
    ('delete_messages', 'delete_messages', 'DeleteMessagesParams', {
        'ids': ['mail-1', 'mail-2'], 'confirm': True, 'confirmation_id': TOKEN}),
    ('get_event', 'get_event', 'GetEventParams', {'event_id': 'event-id'}),
    ('update_event', 'update_event', 'UpdateEventParams', {
        'event_id': 'event-id', 'subject': '调整会议', 'body': '说明',
        'start': '2026-09-16T10:00:00+08:00', 'end': '2026-09-16T11:00:00+08:00',
        'location': '会议室 A', 'notify_attendees': True,
        'confirm': True, 'confirmation_id': TOKEN}),
    ('respond_to_event', 'respond_to_event', 'RespondToEventParams', {
        'event_id': 'event-id', 'response': 'tentative', 'message': '暂定参加',
        'confirm': True, 'confirmation_id': TOKEN}),
    ('cancel_event', 'cancel_event', 'CancelEventParams', {
        'event_id': 'event-id', 'message': '会议取消',
        'confirm': True, 'confirmation_id': TOKEN}),
]
BATCH_NAMES = ('update_messages', 'move_messages', 'delete_messages')


def _success_backend_result(method):
    now = datetime(2026, 9, 15, 1, tzinfo=timezone.utc)
    if method == 'get_emails':
        return [SimpleNamespace(id='mail-1', subject='邮件主题', text_body='邮件正文',
            datetime_received=now, sender=SimpleNamespace(email_address='sender@example.com'), is_read=False)]
    if method == 'get_meeting':
        return [SimpleNamespace(id='event-id', subject='会议主题', body='<p>会议正文</p>',
            start=now, end=now + timedelta(hours=1), location='会议室',
            organizer=SimpleNamespace(email_address='employee@example.com'), required_attendees=[])]
    if method == 'create_meeting_draft':
        return True
    if method in BATCH_NAMES:
        return {'results': [{'id': 'mail-1', 'success': True}, {'id': 'mail-2', 'success': True}]}
    if method in ('search_messages', 'get_thread'):
        return {'items': [{'id': 'mail-1', 'subject': '搜索结果'}], 'next_offset': 4}
    if method == 'list_folders':
        return [{'name': 'inbox', 'id': 'inbox-id', 'display_name': '收件箱'}]
    return {'id': 'result-id', 'description': '结果正文', 'optional': None,
            'details': {'tags': ['甲', '乙'], 'enabled': True}}


@pytest.fixture
def runtime(monkeypatch):
    import mcp_server
    from fastmcp import FastMCP

    # This test deliberately avoids the FakeFastMCP fixture in conftest.py.
    assert isinstance(mcp_server.mcp, FastMCP)
    state = SimpleNamespace(server=mcp_server, audit=[], chain=[], calls=[], override=None)

    class ListLogger:
        def info(self, message):
            state.audit.append(json.loads(message))

    def resolve(lanid, name):
        state.chain.append(('resolve', lanid, name))
        return mcp_server.ResolvedIdentity(lanid=lanid, requested_name=name,
            oa_name=name, email='employee@example.com')

    def configure(email):
        state.chain.append(('config', email))
        return SimpleNamespace(email=email)

    class Backend:
        def __init__(self, config):
            state.chain.append(('client', config.email))
            self.config = config

        def __getattr__(self, method):
            def invoke(*args, **kwargs):
                state.chain.append(('backend', method))
                state.calls.append((method, args, kwargs))
                if state.override is not None:
                    return state.override
                return _success_backend_result(method)
            return invoke

    monkeypatch.setattr(mcp_server, 'resolve_identity_by_lanid', resolve)
    monkeypatch.setattr(mcp_server.OutlookConfig, 'from_service_env', configure)
    monkeypatch.setattr(mcp_server, 'OutlookClient', Backend)
    monkeypatch.setattr(mcp_server.tool_audit, 'logger', ListLogger())
    return state


def _call(runtime, name, business):
    from mcp import types
    from mcp.server.experimental.request_context import Experimental
    from mcp.server.lowlevel.server import request_ctx
    from mcp.shared.context import RequestContext

    request = types.CallToolRequest(params=types.CallToolRequestParams(name=name,
        arguments={'params': {'lanid': ' user01 ', 'name': ' 张三 ', **business}}))
    context = RequestContext(request_id=1, meta=None, session=SimpleNamespace(),
        lifespan_context=None, experimental=Experimental())

    async def run():
        token = request_ctx.set(context)
        try:
            handler = runtime.server.mcp._mcp_server.request_handlers[types.CallToolRequest]
            return await handler(request)
        finally:
            request_ctx.reset(token)

    result = asyncio.run(run())
    # Exercise actual MCP response encoding, including structuredContent and Unicode.
    encoded = json.loads(result.model_dump_json(by_alias=True))
    assert isinstance(encoded['content'], list)
    assert result.root.isError is False
    assert len(runtime.audit) == 1
    assert runtime.audit[0]['identity_assurance'] == 'oa_name_match'
    assert runtime.chain[:3] == [('resolve', 'user01', '张三'),
                                ('config', 'employee@example.com'), ('client', 'employee@example.com')]
    return result.root, encoded


@pytest.mark.parametrize('name,method,model_name,business', CASES, ids=[case[0] for case in CASES])
def test_twenty_tools_real_fastmcp_bridge_and_serialization(runtime, name, method, model_name, business):
    result, encoded = _call(runtime, name, business)
    assert len(runtime.calls) == 1
    actual_method, args, kwargs = runtime.calls[0]
    assert actual_method == method
    assert runtime.audit[0]['tool'] == name
    assert runtime.audit[0]['status'] == 'success'
    assert runtime.audit[0]['error_code'] is None
    assert any('执行成功' in content.text for content in result.content if hasattr(content, 'text'))

    if name == 'list_emails':
        assert args == ()
        assert kwargs['limit'] == 5 and kwargs['unread_only'] is False
        assert kwargs['end_date'] - kwargs['start_date'] == timedelta(days=7)
        assert kwargs['start_date'].utcoffset() == timedelta(hours=8)
        assert encoded['structuredContent']['results'][0]['body'] == '邮件正文'
    elif name == 'create_meeting':
        assert kwargs == {}
        assert args[:3] == ('会议', '会议正文', ['employee@example.com', 'attendee@example.com'])
        assert args[3].isoformat() == business['start_date']
        assert args[4].isoformat() == business['end_date']
    elif name == 'list_meetings':
        assert kwargs == {}
        assert args[1] - args[0] == timedelta(days=3)
        assert args[2] == 10
        assert encoded['structuredContent']['results'][0]['body'] == '会议正文'
    else:
        assert args == ()
        model = getattr(runtime.server, model_name)
        expected = model(lanid='user01', name='张三', **business).model_dump(exclude={'lanid', 'name'})
        assert kwargs == expected
        assert 'lanid' not in kwargs and 'name' not in kwargs
        assert encoded['structuredContent'] == result.structuredContent
        if name in BATCH_NAMES:
            assert encoded['structuredContent']['ok'] is True
            assert encoded['structuredContent']['success_count'] == 2
            assert encoded['structuredContent']['failed_count'] == 0
            assert isinstance(encoded['structuredContent']['results'], list)


@pytest.mark.parametrize('name', BATCH_NAMES)
@pytest.mark.parametrize('all_failed', [False, True], ids=['partial-failure', 'all-failed'])
def test_batch_failure_is_flat_serialized_and_audited_failure(runtime, name, all_failed):
    runtime.override = {'results': [
        {'id': 'mail-1', 'success': False, 'error_code': 'MAIL_OPERATION_FAILED', 'message': '操作失败'},
        {'id': 'mail-2', 'success': not all_failed},
    ]}
    business = next(case[3] for case in CASES if case[0] == name)
    result, encoded = _call(runtime, name, business)
    payload = encoded['structuredContent']
    assert payload['results'] == runtime.override['results']
    assert payload['ok'] is False
    assert payload['error_code'] == ('BATCH_FAILED' if all_failed else 'BATCH_PARTIAL_FAILURE')
    assert payload['failed_count'] == (2 if all_failed else 1)
    assert payload['success_count'] == (0 if all_failed else 1)
    text = '\n'.join(content.text for content in result.content if hasattr(content, 'text'))
    assert '执行成功' not in text
    assert ('执行失败' if all_failed else '部分失败') in text
    record = runtime.audit[0]
    assert record['status'] == 'failure'
    assert record['error_code'] == payload['error_code']
    assert record['result_count'] == 2
