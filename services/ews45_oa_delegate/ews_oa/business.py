"""Calendar, directory, contacts, tasks and mailbox settings in OA scope."""

from decimal import Decimal
from itertools import islice

from exchangelib import CalendarItem, Contact, OofSettings, Task
from exchangelib.items import (
    NEVER_OVERWRITE,
    SEND_TO_ALL_AND_SAVE_COPY,
    SEND_TO_CHANGED_AND_SAVE_COPY,
    SEND_TO_NONE,
    CancelCalendarItem,
)
from exchangelib.properties import ReferenceItemId

from ewsmcp.dates import parse_when
from ewsmcp.dto import envelope, event_card, fmt_dt
from ewsmcp.tools.calendar_people import (
    WORKING_HOURS,
    _contact_person,
    _gal_person,
    _get_event,
    _get_oof_settings,
    _window,
    merge_busy_and_find_slots,
)
from ewsmcp.tools.tasks import _task_item_dto
from ewsmcp.tools.writes import _wrap_html

from .errors import AdapterError
from .snapshot import addresses


def scoped(ctx, account, raw_id, kind, cls):
    rows = ctx.gateway.fetch_scoped(account, [raw_id], kind=kind)
    if len(rows) != 1:
        raise AdapterError("ITEM_NOT_FOUND", "scope")
    item = rows[0]
    if isinstance(item, Exception):
        raise item
    if not isinstance(item, cls):
        raise AdapterError("WRONG_ITEM_TYPE", "scope")
    return item


def validate_event_actor(item, own, action):
    if getattr(item, "type", None) not in ("Single", "Occurrence", "Exception"):
        raise AdapterError("RECURRING_SCOPE_REQUIRED", "preview")
    organizer = addresses([getattr(item, "organizer", None)])
    if action in ("cancel_event", "update_event") and organizer != [own.lower()]:
        raise AdapterError("NOT_ORGANIZER", "preview")
    if action == "respond_to_event" and (not organizer or organizer == [own.lower()]):
        raise AdapterError("NOT_ATTENDEE", "preview")


async def list_events(ctx, start="today", end="+7d", offset=0, limit=25):
    a, b = _window(start, end, ctx.settings.ews_tz)

    def work(account):
        folder = ctx.gateway.resolve_folder(account, "calendar", ctx.aliaser)
        return list(folder.view(start=a, end=b, max_items=offset + limit + 1))

    items = await ctx.gateway.call(work)
    return envelope(
        [event_card(v, ctx.aliaser, ctx.settings.ews_tz) for v in items[offset : offset + limit]],
        None if len(items) > offset + limit else len(items),
        offset,
        next_offset=offset + limit if len(items) > offset + limit else None,
    )


async def get_event(ctx, id):
    # Imported DTO logic with a gateway-scoped fetch and no mirror fallback.
    return await _get_event(ctx, id)


async def create_event(
    ctx, *, subject, start, end, attendees=None, location=None, body=None, send_invitations=False
):
    a, b = _window(start, end, ctx.settings.ews_tz)

    def work(account):
        folder = ctx.gateway.resolve_folder(account, "calendar", ctx.aliaser)
        item = CalendarItem(
            account=account,
            folder=folder,
            subject=subject,
            start=a,
            end=b,
            required_attendees=attendees,
            location=location,
            body=_wrap_html(body) if body is not None else None,
        )
        item.save(
            send_meeting_invitations=SEND_TO_ALL_AND_SAVE_COPY if send_invitations else SEND_TO_NONE
        )
        if not item.id:
            raise AdapterError("CREATED_EVENT_ID_UNKNOWN", "write")
        return {
            "ok": True,
            "event_id": ctx.aliaser.alias_for(item.id, "e", item.changekey),
            "changekey": item.changekey,
            "invitations_sent": send_invitations,
        }

    return await ctx.gateway.call(work)


async def update_event(
    ctx,
    *,
    event_id,
    subject=None,
    start=None,
    end=None,
    location=None,
    body=None,
    notify_attendees=False,
):
    values = {
        k: v
        for k, v in dict(
            subject=subject, start=start, end=end, location=location, body=body
        ).items()
        if v is not None
    }
    if not values:
        raise AdapterError("NO_CHANGES", "preview")
    for key in ("start", "end"):
        if key in values:
            values[key] = parse_when(values[key], key, ctx.settings.ews_tz)
    if "body" in values:
        values["body"] = _wrap_html(values["body"])

    def work(account):
        item = scoped(ctx, account, event_id, "calendar", CalendarItem)
        validate_event_actor(item, ctx.settings.ews_email, "update_event")
        if values.get("end", item.end) <= values.get("start", item.start):
            raise AdapterError("INVALID_DATE_WINDOW", "preview")
        for key, value in values.items():
            setattr(item, key, value)
        item.save(
            update_fields=list(values),
            conflict_resolution=NEVER_OVERWRITE,
            send_meeting_invitations=SEND_TO_CHANGED_AND_SAVE_COPY
            if notify_attendees
            else SEND_TO_NONE,
        )
        return {
            "ok": True,
            "event_id": ctx.aliaser.alias_for(event_id, "e", item.changekey),
            "updated_fields": list(values),
            "attendees_notified": notify_attendees,
            "changekey": item.changekey,
        }

    return await ctx.gateway.call(work)


async def cancel_event(ctx, *, event_id, message=None):
    def work(account):
        item = scoped(ctx, account, event_id, "calendar", CalendarItem)
        validate_event_actor(item, ctx.settings.ews_email, "cancel_event")
        sent = ctx.gateway.resolve_folder(account, "sent", ctx.aliaser)
        # Same native response object as CalendarItem.cancel(), with explicit Sent folder.
        response = CancelCalendarItem(
            account=account,
            reference_item_id=ReferenceItemId(id=item.id, changekey=item.changekey),
            new_body=message,
        )
        response.send(save_copy=True, copy_to_folder=sent)
        return {"cancelled": True, "event_id": event_id, "copy_saved_to": "requester_sent_items"}

    return await ctx.gateway.call(work)


async def respond_to_event(ctx, *, event_id, response, message=None):
    methods = {"accept": "accept", "tentative": "tentatively_accept", "decline": "decline"}
    if response not in methods:
        raise AdapterError("INVALID_RESPONSE")

    def work(account):
        item = scoped(ctx, account, event_id, "calendar", CalendarItem)
        validate_event_actor(item, ctx.settings.ews_email, "respond_to_event")
        sent = ctx.gateway.resolve_folder(account, "sent", ctx.aliaser)
        getattr(item, methods[response])(body=message, folder=sent)
        return {
            "responded": response,
            "event_id": event_id,
            "copy_saved_to": "requester_sent_items",
        }

    return await ctx.gateway.call(work)


async def find_people(ctx, query, source="auto", limit=10):
    q = query.strip()
    if not q:
        raise AdapterError("INVALID_QUERY")

    def work(account):
        people, coverage = [], {}
        if source in ("auto", "gal"):
            try:
                for entry in islice(
                    account.protocol.resolve_names([q], return_full_contact_data=True), 1000
                ):
                    if isinstance(entry, Exception):
                        if type(entry).__name__ == "ErrorNameResolutionNoResults":
                            continue
                        raise entry
                    if built := _gal_person(entry):
                        people.append(built)
                coverage["gal"] = "available"
            except Exception:
                coverage["gal"] = "unavailable"
        if source in ("auto", "contacts"):
            try:
                folder = ctx.gateway.resolve_folder(account, "contacts", ctx.aliaser)
                rows = folder.all().only(
                    "display_name", "email_addresses", "job_title", "company_name", "phone_numbers"
                )
                scanned = list(islice(rows, 1001))
                for item in scanned[:1000]:
                    if isinstance(item, Exception):
                        raise item
                    built = _contact_person(item)
                    if built and q.lower() in (built[1]["name"] + " " + built[1]["email"]).lower():
                        people.append(built)
                coverage["contacts"] = "truncated" if len(scanned) > 1000 else "available"
            except Exception:
                coverage["contacts"] = "unavailable"
        if not any(v in ("available", "truncated") for v in coverage.values()):
            raise AdapterError("PEOPLE_NOT_ACCESSIBLE", "read")
        seen, result = set(), []
        for key, person in people:
            if person["email"].lower() not in seen:
                seen.add(person["email"].lower())
                result.append({"id": ctx.aliaser.alias_for(key, "p"), **person})
        return {
            **envelope(result[:limit], len(result), 0),
            "coverage": coverage,
            "partial": any(v != "available" for v in coverage.values()),
        }

    return await ctx.gateway.call(work)


async def get_contact(ctx, id):
    def work(account):
        if "@" in id:
            matches = []
            for row in islice(
                account.protocol.resolve_names([id], return_full_contact_data=True), 1000
            ):
                if isinstance(row, Exception):
                    raise AdapterError("CONTACT_NOT_ACCESSIBLE", "read")
                if (built := _gal_person(row)) and built[1]["email"].lower() == id.lower():
                    matches.append(built)
            if len(matches) != 1:
                raise AdapterError("CONTACT_NOT_FOUND", "read")
            key, person = matches[0]
        else:
            item = scoped(ctx, account, id, "contact", Contact)
            built = _contact_person(item)
            if not built:
                raise AdapterError("CONTACT_ADDRESS_MISSING", "read")
            key, person = built
        return {"ok": True, "person": {"id": ctx.aliaser.alias_for(key, "p"), **person}}

    return await ctx.gateway.call(work)


async def check_availability(
    ctx, attendees, start, end, duration_minutes=30, working_hours_only=True
):
    a, b = _window(start, end, ctx.settings.ews_tz)
    emails = list(dict.fromkeys(x.strip().lower() for x in attendees))
    if not emails or len(emails) > 100 or any("@" not in x for x in emails):
        raise AdapterError("INVALID_RECIPIENT")
    views = await ctx.gateway.call(
        lambda account: list(
            account.protocol.get_free_busy_info(
                accounts=[(e, "Required", False) for e in emails], start=a, end=b
            )
        )
    )
    unknown, busy, details = [], {}, {}
    for i, email in enumerate(emails):
        view = views[i] if i < len(views) else None
        events = getattr(view, "calendar_events", None)
        if isinstance(view, Exception) or events is None:
            unknown.append(email)
            details[email] = {"status": "unknown"}
            continue
        blocks, rows, invalid = [], [], False
        for event in events:
            s, e, status = (
                getattr(event, "start", None),
                getattr(event, "end", None),
                getattr(event, "busy_type", None),
            )
            if (
                not s
                or not e
                or status not in ("Free", "Tentative", "Busy", "OOF", "WorkingElsewhere")
            ):
                invalid = True
                break
            if status != "Free":
                blocks.append((s, e))
            rows.append(
                {
                    "start": fmt_dt(s, ctx.settings.ews_tz),
                    "end": fmt_dt(e, ctx.settings.ews_tz),
                    "status": status,
                }
            )
        if invalid:
            unknown.append(email)
            details[email] = {"status": "unknown"}
        else:
            busy[email] = blocks
            details[email] = {"status": "known", "events": rows}
    slots = (
        []
        if unknown
        else merge_busy_and_find_slots(
            busy, a, b, duration_minutes, WORKING_HOURS if working_hours_only else None
        )
    )
    return {
        "ok": True,
        "partial": bool(unknown),
        "unknown_attendees": unknown,
        "per_attendee": details,
        "slots": [
            {"start": fmt_dt(s, ctx.settings.ews_tz), "end": fmt_dt(e, ctx.settings.ews_tz)}
            for s, e in slots
        ],
        "note": "Unknown attendee availability suppresses common-free suggestions."
        if unknown
        else "All requested views available.",
    }


def make_oof(state, internal_reply, external_reply, start, end, tz):
    if state not in ("disabled", "enabled", "scheduled"):
        raise AdapterError("INVALID_OOF_STATE")
    if state != "disabled" and not internal_reply:
        raise AdapterError("INTERNAL_REPLY_REQUIRED", "preview")
    if state == "scheduled" and not (start and end):
        raise AdapterError("OOF_WINDOW_REQUIRED", "preview")
    a, b = _window(start, end, tz) if state == "scheduled" else (None, None)
    value = OofSettings(
        state=state.title(),
        start=a,
        end=b,
        internal_reply=internal_reply,
        external_audience="All" if external_reply else "None",
        external_reply=external_reply or "External automatic replies disabled.",
    )
    value.clean()
    return value


async def set_oof(ctx, *, state, internal_reply=None, external_reply=None, start=None, end=None):
    value = make_oof(state, internal_reply, external_reply, start, end, ctx.settings.ews_tz)

    def work(account):
        account.oof_settings = value
        return {"state": state, "external_audience": value.external_audience}

    return await ctx.gateway.call(work)


async def get_oof_settings(ctx):
    return await _get_oof_settings(ctx)


async def list_tasks(ctx, include_completed=False, offset=0, limit=25, fresh=False):
    def work(account):
        folder = ctx.gateway.resolve_folder(account, "tasks", ctx.aliaser)
        query = folder.all() if include_completed else folder.filter(is_complete=False)
        rows = list(
            islice(
                query.only("subject", "due_date", "is_complete", "status"),
                offset,
                offset + limit + 1,
            )
        )
        return envelope(
            [_task_item_dto(ctx, v, ctx.settings.ews_tz) for v in rows[:limit]],
            None,
            offset,
            next_offset=offset + limit if len(rows) > limit else None,
        )

    return await ctx.gateway.call(work)


async def update_task(ctx, id, complete=None, due=None):
    if complete is None and due is None:
        raise AdapterError("NO_CHANGES", "preview")
    date = parse_when(due, "due", ctx.settings.ews_tz).date() if due is not None else None

    def work(account):
        item = scoped(ctx, account, id, "task", Task)
        changed = []
        if date is not None:
            item.due_date = date
            changed.append("due_date")
        if complete is not None:
            item.status = Task.COMPLETED if complete else Task.NOT_STARTED
            item.percent_complete = Decimal(100 if complete else 0)
            changed.extend(["status", "percent_complete"])
        item.save(update_fields=changed, conflict_resolution=NEVER_OVERWRITE)
        return {
            "ok": True,
            "task_id": ctx.aliaser.alias_for(id, "k", item.changekey),
            "updated_fields": changed,
            "complete": item.status == Task.COMPLETED,
        }

    return await ctx.gateway.call(work)


async def get_server_status(ctx):
    return {
        "ok": True,
        "version": "4.5.0a1-oa-delegate",
        "tools": 28,
        "access_type": "DELEGATE",
        "send_enabled": ctx.settings.send_enabled,
        "content_cache_enabled": ctx.settings.ews_cache_enabled,
        "ews_timeout": ctx.settings.request_timeout,
        "mailbox_scope": ctx.mailbox_key[:12],
        "mirror": ctx.sync.status() if ctx.sync else {"state": "disabled"},
    }


HANDLERS = {
    fn.__name__: fn
    for fn in (
        list_events,
        get_event,
        create_event,
        update_event,
        cancel_event,
        respond_to_event,
        find_people,
        get_contact,
        check_availability,
        set_oof,
        get_oof_settings,
        list_tasks,
        update_task,
        get_server_status,
    )
}
