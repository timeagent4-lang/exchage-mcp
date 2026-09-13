import json
from datetime import date
from types import SimpleNamespace

import pytest
from exchangelib import Account, Attendee, CalendarItem, EWSDateTime, Mailbox, Message
from exchangelib.items import AcceptItem, CancelCalendarItem, DeclineItem, TentativelyAcceptItem
from exchangelib.account import Identity

from tool_support import LOCAL_TIMEZONE, ToolOperationError, parse_datetime

from calendar_operations import CalendarOperations


@pytest.fixture
def client():
    account = object.__new__(Account)
    account.identity = Identity(primary_smtp_address='employee@example.com')
    event = CalendarItem(
        account=account, id='occurrence-1', changekey='ck1', subject='Planning',
        body='Full agenda', location='Room 3', type='Occurrence', is_recurring=True,
        start=EWSDateTime.from_datetime(parse_datetime('2026-09-15T09:00:00+08:00').astimezone(LOCAL_TIMEZONE)),
        end=EWSDateTime.from_datetime(parse_datetime('2026-09-15T10:00:00+08:00').astimezone(LOCAL_TIMEZONE)),
        organizer=Mailbox(name='Employee', email_address='employee@example.com'),
        required_attendees=[Attendee(mailbox=Mailbox(name='A', email_address='a@example.com'), response_type='Accept')],
        optional_attendees=[Attendee(mailbox=Mailbox(email_address='b@example.com'), response_type='Tentative')],
        resources=[Attendee(mailbox=Mailbox(email_address='room@example.com'), response_type='NoResponseReceived')],
        my_response_type='Organizer',
    )

    class Client(CalendarOperations):
        def _tool_item(self, item_id, folder_names, only_fields=None):
            self.fetches.append((item_id, folder_names, only_fields))
            if item_id != 'occurrence-1':
                raise ToolOperationError('ITEM_OUT_OF_SCOPE', 'Outside employee calendar')
            return self.event

    result = Client()
    result.account = account
    result.config = SimpleNamespace(email='employee@example.com')
    result.event = event
    result.fetches = []
    return result


def test_get_event_full_details_and_calendar_scope(client):
    result = client.get_event('occurrence-1')
    assert result['id'] == 'occurrence-1'
    assert result['body'] == 'Full agenda'
    assert result['start'] == '2026-09-15T09:00:00+08:00'
    assert result['organizer']['email_address'] == 'employee@example.com'
    assert result['required_attendees'][0]['response_type'] == 'Accept'
    assert result['optional_attendees'][0]['response_type'] == 'Tentative'
    assert result['resources'][0]['email_address'] == 'room@example.com'
    assert result['is_recurring'] is True
    assert result['type'] == 'Occurrence'
    assert result['my_response_type'] == 'Organizer'
    assert client.fetches[0][1] == ('calendar',)
    json.dumps(result)


def test_get_all_day_event_preserves_dates(client):
    client.event.is_all_day = True
    client.event.start = date(2026, 9, 15)
    client.event.end = date(2026, 9, 15)
    result = client.get_event('occurrence-1')
    assert result['start'] == '2026-09-15'
    assert result['end'] == '2026-09-15'
    assert result['is_all_day'] is True


@pytest.mark.parametrize('method,kwargs', [('get_event', {}), ('update_event', {'subject': 'X'}), ('respond_to_event', {'response': 'accept'}), ('cancel_event', {})])
def test_all_operations_reject_noncalendar_id(client, method, kwargs):
    with pytest.raises(ToolOperationError, match='Outside employee calendar'):
        getattr(client, method)('inbox-id', **kwargs)
    assert client.fetches[-1][1] == ('calendar',)


def test_rejects_message_item_even_in_calendar(client):
    client.event = Message(account=client.account, id='occurrence-1')
    with pytest.raises(ToolOperationError):
        client.get_event('occurrence-1')


def test_update_only_supplied_fields_without_notifications(client, monkeypatch):
    calls = []
    monkeypatch.setattr(CalendarItem, 'save', lambda self, **kw: calls.append((self.id, kw)))
    result = client.update_event('occurrence-1', subject='Revised', body='')
    assert client.event.subject == 'Revised'
    assert client.event.body == ''
    assert calls == [('occurrence-1', {'update_fields': ['subject', 'body'], 'send_meeting_invitations': 'SendToNone'})]
    assert result['id'] == 'occurrence-1'


@pytest.mark.parametrize('changes', [{'start': '2026-09-15T10:00+08:00'}, {'end': '2026-09-15T08:00+08:00'}, {'start': 'invalid'}])
def test_update_validates_against_existing_boundary_before_mutation(client, monkeypatch, changes):
    monkeypatch.setattr(CalendarItem, 'save', lambda *_a, **_kw: pytest.fail('Must not save invalid time'))
    with pytest.raises(ToolOperationError):
        client.update_event('occurrence-1', subject='Unapplied', **changes)
    assert client.event.subject == 'Planning'


def test_valid_time_update_uses_ews_datetime(client, monkeypatch):
    monkeypatch.setattr(CalendarItem, 'save', lambda *_a, **_kw: None)
    client.update_event('occurrence-1', start='2026-09-15T08:30:00')
    assert isinstance(client.event.start, EWSDateTime)
    assert client.event.start.isoformat() == '2026-09-15T08:30:00+08:00'


def test_notification_update_requires_matching_preview_before_mutation(client, monkeypatch):
    calls = []
    monkeypatch.setattr(CalendarItem, 'save', lambda self, **kw: calls.append(kw))
    preview = client.update_event('occurrence-1', subject='Revised', notify_attendees=True)
    assert preview['confirmation_required'] is True
    assert client.event.subject == 'Planning'
    assert calls == []
    assert 'a@example.com' in json.dumps(preview)
    with pytest.raises(ToolOperationError):
        client.update_event('occurrence-1', subject='Different', notify_attendees=True, confirm=True, confirmation_id=preview['confirmation_id'])
    client.update_event('occurrence-1', subject='Revised', notify_attendees=True, confirm=True, confirmation_id=preview['confirmation_id'])
    assert calls[0]['send_meeting_invitations'] == 'SendToAllAndSaveCopy'


@pytest.mark.parametrize('response,response_cls', [('accept', AcceptItem), ('tentative', TentativelyAcceptItem), ('decline', DeclineItem)])
def test_response_dispatch_uses_real_sdk_and_employee_item(client, monkeypatch, response, response_cls):
    calls = []
    monkeypatch.setattr(response_cls, 'send', lambda self, *args, **kwargs: calls.append((self, args, kwargs)))
    preview = client.respond_to_event('occurrence-1', response, message='My response')
    assert calls == []
    assert preview['confirmation_required'] is True
    result = client.respond_to_event('occurrence-1', response, message='My response', confirm=True, confirmation_id=preview['confirmation_id'])
    reply, args, kwargs = calls[0]
    assert reply.account is client.account
    assert reply.reference_item_id.id == 'occurrence-1'
    assert reply.body == 'My response'
    assert reply.sender is None
    assert result['response'] == response
    json.dumps(result)


def test_invalid_response_rejected(client):
    with pytest.raises(ToolOperationError):
        client.respond_to_event('occurrence-1', 'maybe')


def test_stale_event_response_confirmation_rejected(client):
    preview = client.respond_to_event('occurrence-1', 'accept')
    client.event.changekey = 'ck2'
    with pytest.raises(ToolOperationError):
        client.respond_to_event('occurrence-1', 'accept', confirm=True, confirmation_id=preview['confirmation_id'])


def test_nonorganizer_cannot_cancel(client, monkeypatch):
    client.event.organizer.email_address = 'someone@example.com'
    monkeypatch.setattr(CancelCalendarItem, 'send', lambda *_a, **_kw: pytest.fail('Nonorganizer cancel'))
    with pytest.raises(ToolOperationError):
        client.cancel_event('occurrence-1')


def test_cancel_requires_confirmation_and_uses_real_sdk(client, monkeypatch):
    calls = []
    monkeypatch.setattr(CancelCalendarItem, 'send', lambda self, *a, **kw: calls.append(self))
    preview = client.cancel_event('occurrence-1', message='Cancelled due to conflict')
    assert calls == []
    assert 'a@example.com' in json.dumps(preview)
    result = client.cancel_event('occurrence-1', message='Cancelled due to conflict', confirm=True, confirmation_id=preview['confirmation_id'])
    assert len(calls) == 1
    assert calls[0].account is client.account
    assert calls[0].reference_item_id.id == 'occurrence-1'
    assert calls[0].body == 'Cancelled due to conflict'
    assert result['id'] == 'occurrence-1'


def test_response_failure_is_not_retried(client, monkeypatch):
    calls = []
    def fail(self, *a, **kw):
        calls.append(self)
        raise RuntimeError('upstream failure')
    monkeypatch.setattr(AcceptItem, 'send', fail)
    preview = client.respond_to_event('occurrence-1', 'accept')
    with pytest.raises(RuntimeError):
        client.respond_to_event('occurrence-1', 'accept', confirm=True, confirmation_id=preview['confirmation_id'])
    assert len(calls) == 1


def test_update_serializes_real_sdk_payload_and_receives_new_changekey(client, monkeypatch):
    from exchangelib.services import UpdateItem
    from exchangelib.version import Build, Version
    from lxml import etree

    client.account._version = Version(build=Build(15, 1, 0, 0))
    client.account.protocol = SimpleNamespace(version=client.account._version)
    payloads = []
    def get(service, **kwargs):
        kwargs.pop('expect_result')
        payloads.append(etree.tostring(service.get_payload(**kwargs)).decode())
        return ('occurrence-1', 'new-ck')
    monkeypatch.setattr(UpdateItem, 'get', get)
    result = client.update_event('occurrence-1', start='2026-09-15T08:00:00+08:00')
    assert result['changekey'] == 'new-ck'
    assert 'SendMeetingInvitationsOrCancellations="SendToNone"' in payloads[0]
    assert 'Id="occurrence-1"' in payloads[0]
    assert 'calendar:Start' in payloads[0]
    assert 'calendar:End' not in payloads[0]
    assert 'calendar:Recurrence' not in payloads[0]


def test_update_no_changes_does_not_save(client, monkeypatch):
    monkeypatch.setattr(CalendarItem, 'save', lambda *_a, **_kw: pytest.fail('No save for no changes'))
    assert client.update_event('occurrence-1', subject='Planning')['updated_fields'] == []
    with pytest.raises(ToolOperationError):
        client.update_event('occurrence-1')


def test_all_day_update_uses_inclusive_date_end(client, monkeypatch):
    client.event.is_all_day = True
    client.event.start = date(2026, 9, 15)
    client.event.end = date(2026, 9, 15)
    monkeypatch.setattr(CalendarItem, 'save', lambda *_a, **_kw: None)
    client.update_event('occurrence-1', start='2026-09-16', end='2026-09-16')
    assert client.event.start == date(2026, 9, 16)
    assert client.event.end == date(2026, 9, 16)
    with pytest.raises(ToolOperationError):
        client.update_event('occurrence-1', start='2026-09-16T09:00')
    with pytest.raises(ToolOperationError):
        client.update_event('occurrence-1', start='2026-09-17')


def test_cancel_stale_attendees_requires_new_confirmation(client, monkeypatch):
    monkeypatch.setattr(CancelCalendarItem, 'send', lambda *_a, **_kw: pytest.fail('Stale cancel'))
    preview = client.cancel_event('occurrence-1')
    client.event.required_attendees.append(Attendee(mailbox=Mailbox(email_address='new@example.com')))
    with pytest.raises(ToolOperationError):
        client.cancel_event('occurrence-1', confirm=True, confirmation_id=preview['confirmation_id'])


@pytest.mark.parametrize('action,element', [('accept', 'AcceptItem'), ('tentative', 'TentativelyAcceptItem'), ('decline', 'DeclineItem'), ('cancel', 'CancelCalendarItem')])
def test_response_and_cancel_real_sdk_envelopes(client, monkeypatch, action, element):
    from exchangelib.services import CreateItem
    from exchangelib.version import Build, Version
    from lxml import etree

    client.account._version = Version(build=Build(15, 1, 0, 0))
    client.account.protocol = SimpleNamespace(version=client.account._version)
    payloads = []
    def call(service, **kwargs):
        assert service.account is client.account
        payloads.append(etree.tostring(service.get_payload(**kwargs)).decode())
        return [None]
    monkeypatch.setattr(CreateItem, 'call', call)
    kwargs = {'event_id': 'occurrence-1', 'message': 'Reply text'}
    method = client.cancel_event if action == 'cancel' else client.respond_to_event
    if action != 'cancel':
        kwargs['response'] = action
    preview = method(**kwargs)
    method(**kwargs, confirm=True, confirmation_id=preview['confirmation_id'])
    assert len(payloads) == 1
    assert element in payloads[0]
    assert 'MessageDisposition="SendAndSaveCopy"' in payloads[0]
    assert 'Id="occurrence-1"' in payloads[0]
    assert 'ChangeKey="ck1"' in payloads[0]
    assert ':From' not in payloads[0]
    assert ':Sender' not in payloads[0]
