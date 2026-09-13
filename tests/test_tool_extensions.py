import inspect
from types import SimpleNamespace

import pytest
from pydantic import ValidationError


CASES = {
    'list_emails': {}, 'search_mail': {'query': 'budget'},
    'create_mail_draft': {'subject': 's', 'body': 'b'},
    'create_meeting': {'subject': 's', 'body': 'b', 'start_date': '2026-09-15 09:00'},
    'list_meetings': {}, 'list_folders': {},
    'get_message': {'message_id': 'm1'}, 'get_thread': {'message_id': 'm1'},
    'get_attachment': {'message_id': 'm1'}, 'get_mailbox_overview': {},
    'update_draft': {'draft_id': 'd1', 'body': 'new'}, 'delete_draft': {'draft_id': 'd1'},
    'update_messages': {'ids': ['m1'], 'set_read': True},
    'move_messages': {'ids': ['m1'], 'to_folder': 'sent'},
    'send_draft': {'draft_id': 'd1'}, 'delete_messages': {'ids': ['m1']},
    'get_event': {'event_id': 'e1'}, 'update_event': {'event_id': 'e1', 'subject': 'new'},
    'respond_to_event': {'event_id': 'e1', 'response': 'accept'}, 'cancel_event': {'event_id': 'e1'},
}


def test_registry_has_approved_tools_and_no_llm_tools(load_mcp_server):
    server = load_mcp_server()
    assert set(server.mcp.registered_tools) == set(CASES)


@pytest.mark.parametrize('name, business', CASES.items())
def test_every_tool_requires_each_identity_field_with_valid_business_data(load_mcp_server, name, business):
    server = load_mcp_server()
    tool = server.mcp.registered_tools[name]
    model = inspect.signature(tool).parameters['params'].annotation
    for missing in ('lanid', 'name'):
        values = {'lanid': 'u', 'name': '张三', **business}
        del values[missing]
        with pytest.raises(ValidationError):
            model(**values)
    with pytest.raises(ValidationError):
        model(lanid='u', name='张三', mailbox='other@example.com', **business)


@pytest.mark.parametrize('name, business', CASES.items())
def test_every_tool_rejects_oa_failure_before_exchange(monkeypatch, load_mcp_server, name, business):
    server = load_mcp_server()
    def deny(*args):
        raise server.IdentityNameMismatchError('private')
    monkeypatch.setattr(server, 'resolve_identity_by_lanid', deny)
    monkeypatch.setattr(server, 'OutlookClient', lambda *_: pytest.fail('Exchange must not initialize'))
    tool = server.mcp.registered_tools[name]
    model = inspect.signature(tool).parameters['params'].annotation
    result = tool(params=model(lanid='u', name='张三', **business), ctx=None)
    assert result.structured_content['error_code'] == 'IDENTITY_NAME_MISMATCH'


def test_aqs_preserves_query_semantics_and_rejects_mixed_modes():
    from tool_params import SearchMailParams
    p = SearchMailParams(lanid='u', name='张三', aqs='body:budget', folder='sent')
    assert p.aqs == 'body:budget'
    for extra in ({'query': 'budget'}, {'is_unread': False}, {'since': '2026-09-01'}):
        with pytest.raises(ValidationError):
            SearchMailParams(lanid='u', name='张三', aqs='body:budget', **extra)
    with pytest.raises(ValidationError):
        SearchMailParams(lanid='u', name='张三', folder='calendar')


def test_search_passes_aqs_and_keeps_results_array(monkeypatch, load_mcp_server):
    server = load_mcp_server()
    captured = {}
    def search(**kwargs):
        captured.update(kwargs)
        return {'items': [{'id': 'm1', 'subject': 'budget'}], 'next_offset': 1}
    monkeypatch.setattr(server, 'initialize_outlook_client', lambda *args: SimpleNamespace(search_messages=search))
    result = server.search_mail(params=server.SearchMailParams(lanid='u', name='张三', aqs='body:budget', limit=1))
    assert captured['aqs'] == 'body:budget'
    assert 'lanid' not in captured
    assert result.structured_content['results'] == [{'id': 'm1', 'subject': 'budget'}]
    assert result.structured_content['next_offset'] == 1


def test_preview_reaches_caller_without_claiming_send_success(monkeypatch, load_mcp_server):
    server = load_mcp_server()
    monkeypatch.setattr(server, 'initialize_outlook_client', lambda *args: SimpleNamespace(send_draft=lambda **kw: {'confirmation_required': True, 'confirmation_id': 'digest'}))
    result = server.send_draft(params=server.SendDraftParams(lanid='u', name='张三', draft_id='d1'))
    assert result.structured_content['results']['confirmation_required'] is True
    assert '待确认' in result.content


def test_operation_error_has_safe_code_and_message(monkeypatch, load_mcp_server):
    server = load_mcp_server()
    from tool_support import ToolOperationError
    def denied(**kwargs):
        raise ToolOperationError('ITEM_OUT_OF_SCOPE', '项目不属于当前邮箱。')
    monkeypatch.setattr(server, 'initialize_outlook_client', lambda *args: SimpleNamespace(get_message=denied))
    result = server.get_message(params=server.GetMessageParams(lanid='u', name='张三', message_id='x'))
    assert result.structured_content['error_code'] == 'ITEM_OUT_OF_SCOPE'
    assert result.structured_content['message'] == '项目不属于当前邮箱。'

@pytest.mark.parametrize('states, expected_code', [([False, False], 'BATCH_FAILED'), ([True, False], 'BATCH_PARTIAL_FAILURE'), ([True, True], None)])
def test_batch_results_remain_flat_and_report_failures(monkeypatch, load_mcp_server, states, expected_code):
    server = load_mcp_server()
    rows = [{'id': str(index), 'success': value} for index, value in enumerate(states)]
    monkeypatch.setattr(server, 'initialize_outlook_client', lambda *args: SimpleNamespace(update_messages=lambda **kw: {'results': rows}))
    result = server.update_messages(params=server.UpdateMessagesParams(lanid='u', name='张三', ids=['0', '1'], set_read=True))
    assert result.structured_content['results'] == rows
    assert result.structured_content['ok'] is (expected_code is None)
    assert result.structured_content.get('error_code') == expected_code
    assert result.structured_content['failed_count'] == states.count(False)
    if expected_code:
        assert '失败' in result.content
