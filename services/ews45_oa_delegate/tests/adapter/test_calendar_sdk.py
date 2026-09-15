import pytest
from exchangelib import CalendarItem, Task
from exchangelib.folders import Calendar, Tasks
from exchangelib.properties import Mailbox
from exchangelib.services import CreateItem, UpdateItem
from test_sdk_write_boundary import mailbox as mailbox

from ews_oa.business import cancel_event, respond_to_event, update_event, update_task
from ewsmcp.dates import parse_when


def event_context(mailbox, monkeypatch, owner="a@example.com"):
    account, _, ctx = mailbox
    account.__dict__["calendar"] = Calendar(root=account.root, id="calendar")
    item = CalendarItem(
        account=account,
        folder=account.calendar,
        id="e1",
        changekey="ck1",
        subject="Test",
        start=parse_when("2026-10-01T09:00", "start", "Asia/Shanghai"),
        end=parse_when("2026-10-01T10:00", "end", "Asia/Shanghai"),
        type="Single",
        organizer=Mailbox(email_address=owner),
    )
    ctx.settings.ews_tz = "Asia/Shanghai"
    monkeypatch.setattr(ctx.gateway, "fetch_scoped", lambda *a, **kw: [item])
    return item, ctx


@pytest.mark.asyncio
async def test_update_event_sdk_silent_and_never_overwrite(mailbox, monkeypatch):
    item, ctx = event_context(mailbox, monkeypatch)
    calls = []

    def boundary(self, **kwargs):
        calls.append(kwargs)
        return item.id, "ck2"

    monkeypatch.setattr(UpdateItem, "get", boundary)
    result = await update_event(ctx, event_id="e1", location="", notify_attendees=False)
    assert result["updated_fields"] == ["location"]
    assert calls[0]["conflict_resolution"] == "NeverOverwrite"
    assert calls[0]["send_meeting_invitations_or_cancellations"] == "SendToNone"
    assert calls[0]["items"][0][0].location == ""


@pytest.mark.asyncio
async def test_native_cancel_reference_and_sent_target(mailbox, monkeypatch):
    item, ctx = event_context(mailbox, monkeypatch)
    calls = []

    def boundary(self, **kwargs):
        calls.append(kwargs)
        return None

    monkeypatch.setattr(CreateItem, "get", boundary)
    result = await cancel_event(ctx, event_id="e1")
    assert result["cancelled"]
    assert type(calls[0]["items"][0]).__name__ == "CancelCalendarItem"
    assert calls[0]["items"][0].reference_item_id.id == "e1"
    assert calls[0]["folder"].id == "folder-sent"


@pytest.mark.asyncio
async def test_task_reopen_one_sdk_save(mailbox, monkeypatch):
    account, _, ctx = mailbox
    account.__dict__["tasks"] = Tasks(root=account.root, id="tasks")
    item = Task(
        account=account, folder=account.tasks, id="k1", changekey="ck1", status=Task.COMPLETED
    )
    ctx.settings.ews_tz = "Asia/Shanghai"
    monkeypatch.setattr(ctx.gateway, "fetch_scoped", lambda *a, **kw: [item])
    calls = []

    def boundary(self, **kwargs):
        calls.append(kwargs)
        return item.id, "ck2"

    monkeypatch.setattr(UpdateItem, "get", boundary)
    result = await update_task(ctx, id="k1", complete=False)
    assert len(calls) == 1 and item.status == Task.NOT_STARTED and not result["complete"]


@pytest.mark.asyncio
async def test_attendee_response_uses_employee_sent(mailbox, monkeypatch):
    item, ctx = event_context(mailbox, monkeypatch, owner="organizer@example.com")
    calls = []

    def boundary(self, **kwargs):
        calls.append(kwargs)
        return []

    monkeypatch.setattr(CreateItem, "call", boundary)
    result = await respond_to_event(ctx, event_id="e1", response="accept")
    assert result["responded"] == "accept"
    assert calls[0]["folder"].id == "folder-sent"
    assert type(calls[0]["items"][0]).__name__ == "AcceptItem"
