"""Calendar operations limited to the OA-resolved employee's own calendar."""

from datetime import date, datetime, time, timedelta

from exchangelib import CalendarItem, EWSDate, EWSDateTime, HTMLBody
from exchangelib.items import SEND_TO_ALL_AND_SAVE_COPY, SEND_TO_NONE

from tool_support import LOCAL_TIMEZONE, ToolOperationError, iso_datetime, parse_datetime, require_confirmation


EVENT_FIELDS = (
    'subject', 'body', 'start', 'end', 'location', 'organizer',
    'required_attendees', 'optional_attendees', 'resources', 'my_response_type',
    'is_all_day', 'is_meeting', 'is_cancelled', 'is_recurring', 'type',
    'recurrence', 'recurrence_id', 'original_start', 'uid',
)


def _event_time(value):
    # exchangelib returns inclusive start/end dates for all-day events.
    if isinstance(value, date) and not isinstance(value, datetime):
        return value.isoformat()
    return iso_datetime(value)


def _mailbox_detail(mailbox):
    if mailbox is None:
        return None
    return {'name': mailbox.name, 'email_address': mailbox.email_address}


def _attendee_detail(attendee):
    return {
        **(_mailbox_detail(attendee.mailbox) or {'name': None, 'email_address': None}),
        'response_type': attendee.response_type,
        'last_response_time': iso_datetime(attendee.last_response_time),
        'proposed_start': iso_datetime(attendee.proposed_start),
        'proposed_end': iso_datetime(attendee.proposed_end),
    }


def _event_detail(event):
    return {
        'id': event.id, 'changekey': event.changekey, 'uid': event.uid,
        'subject': event.subject, 'body': str(event.body) if event.body is not None else '',
        'body_type': 'HTML' if isinstance(event.body, HTMLBody) else 'Text',
        'start': _event_time(event.start), 'end': _event_time(event.end),
        'location': event.location, 'organizer': _mailbox_detail(event.organizer),
        'required_attendees': [_attendee_detail(a) for a in event.required_attendees or []],
        'optional_attendees': [_attendee_detail(a) for a in event.optional_attendees or []],
        'resources': [_attendee_detail(a) for a in event.resources or []],
        'my_response_type': event.my_response_type,
        'is_all_day': event.is_all_day, 'is_meeting': event.is_meeting,
        'is_cancelled': event.is_cancelled, 'is_recurring': event.is_recurring,
        'type': event.type, 'has_recurrence': event.recurrence is not None,
        'recurrence_id': _event_time(event.recurrence_id),
        'original_start': _event_time(event.original_start),
    }


def _boundary(value, *, end=False):
    if isinstance(value, date) and not isinstance(value, datetime):
        midnight = datetime.combine(value, time(), tzinfo=LOCAL_TIMEZONE)
        return midnight + timedelta(days=1) if end else midnight
    return parse_datetime(value)


class CalendarOperations:
    def _calendar_item(self, event_id):
        event = self._tool_item(event_id, folder_names=('calendar',), only_fields=EVENT_FIELDS)
        if not isinstance(event, CalendarItem):
            raise ToolOperationError('INVALID_EVENT', '指定项目不是当前员工日历中的日程。')
        return event

    def get_event(self, event_id):
        return _event_detail(self._calendar_item(event_id))

    def update_event(self, event_id, subject=None, body=None, start=None, end=None,
                     location=None, notify_attendees=False, confirm=False, confirmation_id=None):
        event = self._calendar_item(event_id)
        changes = {name: value for name, value in (
            ('subject', subject), ('body', body), ('start', start), ('end', end), ('location', location),
        ) if value is not None}
        if not changes:
            raise ToolOperationError('NO_CHANGES', '请至少指定一个需要更新的日程字段。')
        for name in ('start', 'end'):
            if name in changes:
                parsed = parse_datetime(changes[name]).astimezone(LOCAL_TIMEZONE)
                if event.is_all_day:
                    if parsed.time() != time():
                        raise ToolOperationError('INVALID_ALL_DAY_TIME', '全天日程请使用日期或午夜时间；结束日期包含当天。')
                    changes[name] = EWSDate.from_date(parsed.date())
                else:
                    changes[name] = EWSDateTime.from_datetime(parsed)
        if 'start' in changes or 'end' in changes:
            new_start = _boundary(changes.get('start', event.start))
            new_end = _boundary(changes.get('end', event.end), end=True)
            if new_start >= new_end:
                raise ToolOperationError('INVALID_TIME_RANGE', '日程开始时间必须早于结束时间。')
        changes = {name: value for name, value in changes.items() if value != getattr(event, name)}
        if not changes:
            return {'id': event.id, 'changekey': event.changekey, 'updated_fields': [], 'notified_attendees': False}
        if notify_attendees:
            preview = require_confirmation(
                mailbox=self.config.email, action='update_event', items=[_event_detail(event)],
                details={'changes': {name: _event_time(value) if name in ('start', 'end') else value
                                     for name, value in changes.items()}, 'notify_attendees': True},
                confirm=confirm, confirmation_id=confirmation_id,
            )
            if preview is not None:
                return preview
        for name, value in changes.items():
            setattr(event, name, value)
        event.save(update_fields=list(changes), send_meeting_invitations=(
            SEND_TO_ALL_AND_SAVE_COPY if notify_attendees else SEND_TO_NONE
        ))
        return {'id': event.id, 'changekey': event.changekey, 'updated_fields': list(changes),
                'notified_attendees': notify_attendees}

    def respond_to_event(self, event_id, response, message=None, confirm=False, confirmation_id=None):
        methods = {'accept': 'accept', 'tentative': 'tentatively_accept', 'decline': 'decline'}
        if response not in methods:
            raise ToolOperationError('INVALID_RESPONSE', '日程响应必须是 accept、tentative 或 decline。')
        event = self._calendar_item(event_id)
        preview = require_confirmation(
            mailbox=self.config.email, action='respond_to_event', items=[_event_detail(event)],
            details={'response': response, 'message': message}, confirm=confirm, confirmation_id=confirmation_id,
        )
        if preview is not None:
            return preview
        # SDK 5.6.0 reply objects have no author/From field. The scoped employee
        # account and exact event reference determine the represented identity;
        # sender remains server-managed. Do not invent unsupported reply fields.
        getattr(event, methods[response])(**({'body': message} if message is not None else {}))
        return {'id': event_id, 'response': response, 'responded': True}

    def cancel_event(self, event_id, message=None, confirm=False, confirmation_id=None):
        event = self._calendar_item(event_id)
        organizer = event.organizer.email_address if event.organizer is not None else None
        if not organizer or organizer.casefold() != self.config.email.casefold():
            raise ToolOperationError('NOT_ORGANIZER', '只有当前员工组织的日程才能取消。')
        preview = require_confirmation(
            mailbox=self.config.email, action='cancel_event', items=[_event_detail(event)],
            details={'message': message}, confirm=confirm, confirmation_id=confirmation_id,
        )
        if preview is not None:
            return preview
        # CancelCalendarItem explicitly excludes author in SDK 5.6.0. The
        # organizer check and scoped reference preserve the employee identity.
        event.cancel(**({'body': message} if message is not None else {}))
        return {'id': event_id, 'cancelled': True}
