"""Delegate-specific write handlers, retaining upstream native reply construction."""

from exchangelib import Message
from exchangelib.items import NEVER_OVERWRITE

from ewsmcp.tools.writes import _wrap_html

from .errors import AdapterError
from .snapshot import addresses


def require_message(item):
    if isinstance(item, Exception):
        raise item
    if not isinstance(item, Message):
        raise AdapterError("NOT_MAIL_MESSAGE", "scope")
    return item


def one(ctx, account, raw_id, kind="mail"):
    rows = ctx.gateway.fetch_scoped(account, [raw_id], kind=kind)
    if len(rows) != 1:
        raise AdapterError("ITEM_NOT_FOUND", "scope")
    return require_message(rows[0])


def reply_addresses(original, own, mode, to, cc):
    source = addresses(getattr(original, "reply_to", None)) or addresses(
        [getattr(original, "author", None)]
    )
    if to is not None:
        final_to = addresses(to)
    elif mode == "reply_all":
        final_to = sorted(
            set(source + addresses(getattr(original, "to_recipients", None))) - {own.lower()}
        )
    else:
        final_to = source
    final_cc = (
        addresses(cc)
        if cc is not None
        else (addresses(getattr(original, "cc_recipients", None)) if mode == "reply_all" else [])
    )
    # Exclude self only from inferred recipients, not an explicit user choice.
    excluded_cc = set(final_to)
    if cc is None:
        excluded_cc.add(own.lower())
    final_cc = sorted(set(final_cc) - excluded_cc)
    if not final_to and not final_cc:
        raise AdapterError("REPLY_RECIPIENT_REQUIRED", "preview")
    return final_to, final_cc


async def create_draft(
    ctx,
    *,
    body,
    mode="new",
    reply_to=None,
    to=None,
    cc=None,
    bcc=None,
    subject=None,
    importance=None,
):
    if mode not in {"new", "reply", "reply_all", "forward"}:
        raise AdapterError("INVALID_MODE")
    if mode in {"new", "forward"} and not to:
        raise AdapterError("RECIPIENT_REQUIRED")
    if mode != "new" and not reply_to:
        raise AdapterError("ORIGINAL_MESSAGE_REQUIRED")

    def work(account):
        drafts = ctx.gateway.resolve_folder(account, "drafts", ctx.aliaser)
        own = ctx.settings.ews_email
        html = _wrap_html(body)
        if mode == "new":
            draft = Message(
                account=account,
                folder=drafts,
                author=own,
                subject=subject or "",
                body=html,
                to_recipients=to,
                cc_recipients=cc,
                bcc_recipients=bcc,
                importance="High" if importance == "high" else "Normal",
            )
            draft.save()
        else:
            original = one(ctx, account, reply_to)
            prefix = "Fwd: " if mode == "forward" else "Re: "
            original_subject = original.subject or ""
            title = (
                subject
                if subject is not None
                else (
                    original_subject
                    if original_subject.lower().startswith(prefix.lower())
                    else prefix + original_subject
                )
            )
            if mode == "forward":
                reply = original.create_forward(
                    title, html, to, cc_recipients=cc, bcc_recipients=bcc
                )
                reply.author = own
            else:
                final_to, final_cc = reply_addresses(original, own, mode, to, cc)
                if mode == "reply":
                    reply = original.create_reply(
                        title,
                        html,
                        to_recipients=final_to,
                        cc_recipients=final_cc,
                        bcc_recipients=bcc,
                        author=own,
                    )
                else:
                    reply = original.create_reply_all(title, html, author=own)
                    reply.to_recipients, reply.cc_recipients = final_to, final_cc
                    reply.bcc_recipients = bcc  # never copy original Bcc automatically
            draft = reply.save(drafts)
        if not getattr(draft, "id", None):
            raise AdapterError("DRAFT_ID_NOT_RETURNED", "write")
        return {
            "ok": True,
            "draft_id": ctx.aliaser.alias_for(draft.id, "d", getattr(draft, "changekey", None)),
            "changekey": getattr(draft, "changekey", None),
            "folder": "f:drafts",
            "sent": False,
        }

    return await ctx.gateway.call(work)


async def update_draft(ctx, *, draft_id, to=None, cc=None, bcc=None, subject=None, body=None):
    changes = {
        field: value
        for field, value in [
            ("to_recipients", to),
            ("cc_recipients", cc),
            ("bcc_recipients", bcc),
            ("subject", subject),
            ("body", _wrap_html(body) if body is not None else None),
        ]
        if value is not None
    }
    if not changes:
        raise AdapterError("NO_CHANGES")

    def work(account):
        draft = one(ctx, account, draft_id, "draft")
        for key, value in changes.items():
            setattr(draft, key, value)
        draft.save(update_fields=list(changes), conflict_resolution=NEVER_OVERWRITE)
        return {
            "ok": True,
            "draft_id": ctx.aliaser.alias_for(draft_id, "d", draft.changekey),
            "changekey": draft.changekey,
            "updated_fields": list(changes),
        }

    return await ctx.gateway.call(work)


async def send_draft(ctx, *, draft_id, idempotency_key=None):
    # Durable idempotency belongs to dispatch/ledger, never the upstream global dict.
    def work(account):
        draft = one(ctx, account, draft_id, "draft")
        if addresses([draft.author]) != [ctx.settings.ews_email.lower()]:
            raise AdapterError("SENDER_IDENTITY_MISMATCH", "scope")
        if not (draft.to_recipients or draft.cc_recipients or draft.bcc_recipients):
            raise AdapterError("RECIPIENT_REQUIRED", "scope")
        sent = ctx.gateway.resolve_folder(account, "sent", ctx.aliaser)
        draft.send(save_copy=True, copy_to_folder=sent)
        return {
            "sent": True,
            "source_draft_id": draft_id,
            "sent_item_id": None,
            "copy_saved_to": "requester_sent_items",
            "note": "SendItem returned successfully; old draft ID is consumed. Re-query to locate sent copy.",
        }

    return await ctx.gateway.call(work)


def failure(raw_id, exc, attempted):
    return {
        "id": raw_id,
        "status": "unknown" if attempted else "not_executed",
        "code": getattr(exc, "code", "MAIL_OPERATION_FAILED"),
        "success": False,
    }


async def delete_items(ctx, *, ids, kind="mail"):
    def work(account):
        trash = ctx.gateway.resolve_folder(account, "trash", ctx.aliaser)
        account.__dict__["trash"] = trash  # SDK assigns this folder after DeleteItem returns
        rows = ctx.gateway.fetch_scoped(account, ids, kind=kind, only_fields=["id", "changekey"])
        results = []
        if len(rows) != len(ids):
            raise AdapterError("ITEM_BATCH_INCOMPLETE", "scope")
        for raw_id, item in zip(ids, rows, strict=True):
            attempted = False
            try:
                require_message(item)
                attempted = True
                item.move_to_trash()
                results.append({"id": raw_id, "success": True, "status": "success"})
            except Exception as exc:
                results.append(failure(raw_id, exc, attempted))
        return {
            "deleted": sum(r["success"] for r in results),
            "results": results,
            "failed": [r for r in results if not r["success"]],
            "delete_type": "MoveToDeletedItems",
        }

    return await ctx.gateway.call(work)


async def delete_draft(ctx, *, draft_id):
    return await delete_items(ctx, ids=[draft_id], kind="draft")


async def delete_messages(ctx, *, ids, disposition="trash"):
    if disposition != "trash":
        raise AdapterError("PERMANENT_DELETE_PROHIBITED")
    return await delete_items(ctx, ids=ids)


async def update_messages(ctx, *, ids, set_read=None, categories_add=None, categories_remove=None):
    if set_read is None and not categories_add and not categories_remove:
        raise AdapterError("NO_CHANGES")

    def work(account):
        rows = ctx.gateway.fetch_scoped(
            account, ids, kind="mail", only_fields=["is_read", "categories"]
        )
        results = []
        if len(rows) != len(ids):
            raise AdapterError("ITEM_BATCH_INCOMPLETE", "scope")
        for raw_id, item in zip(ids, rows, strict=True):
            attempted = False
            try:
                require_message(item)
                fields = []
                if set_read is not None:
                    item.is_read = set_read
                    fields.append("is_read")
                if categories_add or categories_remove:
                    item.categories = sorted(
                        (set(item.categories or []) | set(categories_add or []))
                        - set(categories_remove or [])
                    )
                    fields.append("categories")
                attempted = True
                item.save(update_fields=fields, conflict_resolution=NEVER_OVERWRITE)
                results.append({"id": raw_id, "success": True, "status": "success"})
            except Exception as exc:
                results.append(failure(raw_id, exc, attempted))
        return {
            "updated": sum(r["success"] for r in results),
            "results": results,
            "failed": [r for r in results if not r["success"]],
        }

    return await ctx.gateway.call(work)


async def move_messages(ctx, *, ids, to_folder):
    def work(account):
        folder = ctx.gateway.resolve_folder(account, to_folder, ctx.aliaser)
        if getattr(folder, "folder_class", None) != "IPF.Note":
            raise AdapterError("INVALID_MAIL_DESTINATION", "scope")
        results = []
        rows = ctx.gateway.fetch_scoped(account, ids, kind="mail", only_fields=["id", "changekey"])
        if len(rows) != len(ids):
            raise AdapterError("ITEM_BATCH_INCOMPLETE", "scope")
        for raw_id, item in zip(ids, rows, strict=True):
            attempted = False
            try:
                require_message(item)
                attempted = True
                item.move(folder)
                new_id = getattr(item, "id", None)
                if not new_id:
                    raise AdapterError("MOVED_ID_UNKNOWN", "write")
                # Do not rebind the old handle to silently select a different item.
                results.append(
                    {
                        "id": raw_id,
                        "new_id": ctx.aliaser.alias_for(new_id, "m"),
                        "success": True,
                        "status": "success",
                    }
                )
            except Exception as exc:
                results.append(failure(raw_id, exc, attempted))
        return {
            "moved": sum(r["success"] for r in results),
            "results": results,
            "failed": [r for r in results if not r["success"]],
        }

    return await ctx.gateway.call(work)


HANDLERS = {
    fn.__name__: fn
    for fn in (
        create_draft,
        update_draft,
        send_draft,
        delete_draft,
        delete_messages,
        update_messages,
        move_messages,
    )
}
