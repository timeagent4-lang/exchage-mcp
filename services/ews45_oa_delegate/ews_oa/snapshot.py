"""Read-only, content-bound previews. Full content is hashed, not persisted."""

from .confirmation import fingerprint
from .errors import AdapterError


def addresses(values):
    result = []
    for value in values or []:
        if isinstance(value, str):
            address = value
        else:
            address = getattr(value, "email_address", None)
            if not address:
                address = getattr(getattr(value, "mailbox", None), "email_address", None)
        if isinstance(address, str) and address:
            result.append(address.lower())
    return sorted(set(result))


def item_snapshot(item):
    body = str(getattr(item, "body", None) or "")
    text = str(getattr(item, "text_body", None) or "")
    attachments = []
    for a in getattr(item, "attachments", None) or []:
        aid = getattr(getattr(a, "attachment_id", None), "id", None)
        attachments.append(
            {"id": aid, "name": getattr(a, "name", None), "size": getattr(a, "size", None)}
        )
    result = {
        "id": item.id,
        "changekey": getattr(item, "changekey", None),
        "parent": getattr(getattr(item, "parent_folder_id", None), "id", None),
        "type": type(item).__name__,
        "subject": getattr(item, "subject", None),
        "body_sha256": fingerprint([body, text]),
        "attachments": attachments,
        "body_preview": (text or body)[:20000],
        "body_truncated": len(text or body) > 20000,
        "to": addresses(getattr(item, "to_recipients", None)),
        "cc": addresses(getattr(item, "cc_recipients", None)),
        "bcc": addresses(getattr(item, "bcc_recipients", None)),
        "from": addresses([getattr(item, "author", None)]),
        "sender": addresses([getattr(item, "sender", None)]),
        "reply_to": addresses(getattr(item, "reply_to", None)),
        "attendees": addresses(
            [
                *(getattr(item, "required_attendees", None) or []),
                *(getattr(item, "optional_attendees", None) or []),
            ]
        ),
        "organizer": addresses([getattr(item, "organizer", None)]),
        "calendar_item_type": getattr(item, "type", None),
        "start": str(getattr(item, "start", None)),
        "end": str(getattr(item, "end", None)),
        "location": getattr(item, "location", None),
    }
    return result


async def snapshot(ctx, name, kwargs):
    from exchangelib import CalendarItem, Task

    from ewsmcp.dates import parse_when

    from .business import _window, make_oof, validate_event_actor
    from .mail import reply_addresses, require_message

    if name == "create_draft":
        mode = kwargs.get("mode", "new")
        if mode in ("new", "forward") and not kwargs.get("to"):
            raise AdapterError("RECIPIENT_REQUIRED", "preview")
        if mode != "new" and not kwargs.get("reply_to"):
            raise AdapterError("ORIGINAL_MESSAGE_REQUIRED", "preview")
    if name in ("update_draft", "update_event", "update_task", "update_messages"):
        fields = {
            "update_draft": ("to", "cc", "bcc", "subject", "body"),
            "update_event": ("subject", "start", "end", "location", "body"),
            "update_task": ("due", "complete"),
            "update_messages": ("set_read", "categories_add", "categories_remove"),
        }[name]
        if all(kwargs.get(k) is None for k in fields):
            raise AdapterError("NO_CHANGES", "preview")
        if (
            name == "update_messages"
            and kwargs.get("set_read") is None
            and not any(kwargs.get(k) for k in ("categories_add", "categories_remove"))
        ):
            raise AdapterError("NO_CHANGES", "preview")
    parsed = {}
    for key in ("start", "end", "due"):
        if key in kwargs:
            parsed[key] = parse_when(kwargs[key], key, ctx.settings.ews_tz).isoformat()
    if name == "create_event":
        _window(kwargs["start"], kwargs["end"], ctx.settings.ews_tz)
    if name == "set_oof":
        value = make_oof(
            kwargs["state"],
            kwargs.get("internal_reply"),
            kwargs.get("external_reply"),
            kwargs.get("start"),
            kwargs.get("end"),
            ctx.settings.ews_tz,
        )
        parsed["external_audience"] = value.external_audience
    targets = kwargs.get("ids") or [
        kwargs.get("draft_id")
        or kwargs.get("event_id")
        or kwargs.get("id")
        or kwargs.get("reply_to")
    ]
    targets = list(dict.fromkeys(v for v in targets if v))
    kind = (
        "draft"
        if "draft_id" in kwargs
        else "calendar"
        if "event_id" in kwargs
        else "task"
        if name == "update_task"
        else "mail"
    )

    def work(account):
        content = []
        versions = {}
        effective = {k: kwargs.get(k, []) for k in ("to", "cc", "bcc", "attendees")}
        if targets:
            rows = ctx.gateway.fetch_scoped(account, targets, kind=kind)
            for value in rows:
                if isinstance(value, Exception):
                    raise value
                entry = item_snapshot(value)
                if kind == "calendar":
                    if not isinstance(value, CalendarItem):
                        raise AdapterError("WRONG_ITEM_TYPE", "preview")
                    validate_event_actor(value, ctx.settings.ews_email, name)
                    if name == "update_event":
                        start = (
                            parse_when(kwargs["start"], "start", ctx.settings.ews_tz)
                            if "start" in kwargs
                            else value.start
                        )
                        end = (
                            parse_when(kwargs["end"], "end", ctx.settings.ews_tz)
                            if "end" in kwargs
                            else value.end
                        )
                        if end <= start:
                            raise AdapterError("INVALID_DATE_WINDOW", "preview")
                    effective["attendees"] = (
                        entry["organizer"] if name == "respond_to_event" else entry["attendees"]
                    )
                elif kind == "task":
                    if not isinstance(value, Task):
                        raise AdapterError("WRONG_ITEM_TYPE", "preview")
                elif name not in ("delete_messages", "update_messages", "move_messages"):
                    require_message(value)
                if name == "create_draft" and kwargs.get("mode") in ("reply", "reply_all"):
                    effective["to"], effective["cc"] = reply_addresses(
                        value,
                        ctx.settings.ews_email,
                        kwargs["mode"],
                        kwargs.get("to"),
                        kwargs.get("cc"),
                    )
                if name == "send_draft":
                    effective = {k: entry[k] for k in ("to", "cc", "bcc")}
                content.append(entry)
                versions[value.id] = getattr(value, "changekey", None)
        # Resolve required destination BEFORE the operation is claimed.
        destinations = []
        if name in ("create_draft", "update_draft"):
            destinations.append("drafts")
        if name in ("respond_to_event", "cancel_event"):
            destinations.append("sent")
        if name == "send_draft":
            destinations.append("sent")
            if not content or content[0]["from"] != [ctx.settings.ews_email.lower()]:
                raise AdapterError("SENDER_IDENTITY_MISMATCH", "preview")
            if not (content[0]["to"] or content[0]["cc"] or content[0]["bcc"]):
                raise AdapterError("RECIPIENT_REQUIRED", "preview")
        if name in ("delete_messages", "delete_draft"):
            destinations.append("trash")
        if name == "move_messages":
            destinations.append(kwargs["to_folder"])
        if name == "create_event":
            destinations.append("calendar")
        folder_ids = [
            ctx.gateway.resolve_folder(account, value, ctx.aliaser).id for value in destinations
        ]
        if name == "set_oof":
            current = account.oof_settings
            content.append(
                {
                    "oof_state": str(current.state),
                    "current_reply_hash": fingerprint(
                        [
                            str(current.internal_reply),
                            str(current.external_reply),
                            str(current.external_audience),
                            str(current.start),
                            str(current.end),
                        ]
                    ),
                }
            )
        return content, versions, folder_ids, effective

    content, versions, folders, effective = await ctx.gateway.call(work)
    descriptor = {
        "arguments": kwargs,
        "items": content,
        "destination_folders": folders,
        "effective_recipients": effective,
        "resolved_values": parsed,
    }
    targets = targets or ["new:" + name + ":" + fingerprint(kwargs)]
    if name == "set_oof":
        targets = ["mailbox:oof"]
    return {
        "targets": targets,
        "versions": versions,
        "content": descriptor,
        "preview": {
            "action": name,
            "arguments": kwargs,
            "items": content,
            "destination_folders": folders,
            "effective_recipients": effective,
            "resolved_values": parsed,
            "note": "Preview only. No write performed; confirmation binds this content.",
        },
    }
