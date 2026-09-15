"""Bounded live reads. Optional mirror is not an authorization fallback."""

import os
import re
import time
from datetime import datetime, timezone
from itertools import islice
from pathlib import Path
from uuid import uuid4

from exchangelib import FileAttachment
from exchangelib.properties import ConversationId

from ewsmcp.dto import envelope, msg_card, msg_full
from ewsmcp.tools.mail_read import (
    _fetch_one,
    _get_message,
    _is_texty,
    _pick_attachment,
    _project,
    _search_messages,
)

from .errors import AdapterError
from .gateway import FOLDERS


async def search_messages(ctx, **kwargs):
    # AQS must remain AQS; silently replacing it with mirror FTS changes semantics.
    kwargs["fresh"] = True
    return await _search_messages(ctx, **kwargs)


async def get_message(ctx, id, format="full", include_html=False, fresh=False):
    return await _get_message(ctx, id, format, include_html, fresh=True)


async def list_folders(ctx, parent=None, depth=2, include_empty=True, fresh=False):
    def work(account):
        rows, coverage, seen = [], {}, set()

        def add(folder, path, level):
            if folder.id in seen:
                return
            if len(seen) >= 1000:
                coverage["enumeration_limit"] = "truncated"
                return
            seen.add(folder.id)
            if include_empty or getattr(folder, "total_count", None):
                rows.append(
                    {
                        "id": ctx.aliaser.alias_for(folder.id, "f"),
                        "name": folder.name,
                        "path": path,
                        "total": getattr(folder, "total_count", None),
                        "unread": getattr(folder, "unread_count", None),
                        "children": getattr(folder, "child_folder_count", None),
                    }
                )
            if level < depth and getattr(folder, "child_folder_count", 0):
                try:
                    for child in islice(folder.children, 1001):
                        add(child, path + "/" + (child.name or ""), level + 1)
                        if len(seen) >= 1000:
                            coverage["enumeration_limit"] = "truncated"
                            break
                except Exception:
                    coverage[path + "/children"] = "unavailable"

        for key in [parent] if parent else list(FOLDERS):
            try:
                folder = ctx.gateway.resolve_folder(account, key, ctx.aliaser)
                add(folder, key, 1)
                coverage[key] = "available"
            except Exception:
                coverage[key] = "unavailable"
        if not any(v == "available" for v in coverage.values()):
            raise AdapterError("FOLDER_NOT_ACCESSIBLE", "read")
        return {
            **envelope(rows, len(rows), 0),
            "coverage": coverage,
            "source": "live",
            "partial": any(v != "available" for v in coverage.values()),
            "note": "Default enumerates known folders and accessible children, not a complete mailbox-root inventory.",
        }

    return await ctx.gateway.call(work)


async def get_thread(ctx, id, limit=20, offset=0, fresh=False):
    def work(account):
        seed = None
        if id.startswith("conversation:"):
            conv = ConversationId(id=id[len("conversation:") :])
        else:
            seed = _fetch_one(ctx, account, id)
            conv = getattr(seed, "conversation_id", None)
            if not getattr(conv, "id", None):
                raise AdapterError("CONVERSATION_NOT_FOUND", "read")
        found, coverage = {}, {}
        cap = min(offset + limit + 1, 10001)
        for key in ("inbox", "sent"):
            try:
                folder = ctx.gateway.resolve_folder(account, key, ctx.aliaser)
                rows = list(islice(_project(folder.filter(conversation_id=conv)), cap))
                for item in rows:
                    if isinstance(item, Exception):
                        raise item
                    found.setdefault(item.id, item)
                coverage[key] = "truncated" if len(rows) >= cap else "available"
            except Exception:
                coverage[key] = "unavailable"
        if seed is not None:
            found.setdefault(seed.id, seed)
        if not found and all(v == "unavailable" for v in coverage.values()):
            raise AdapterError("THREAD_NOT_ACCESSIBLE", "read")
        items = sorted(
            found.values(),
            key=lambda it: (
                getattr(it, "datetime_received", None) or datetime.min.replace(tzinfo=timezone.utc)
            ),
            reverse=True,
        )
        page = items[offset : offset + limit]
        out = envelope(
            [
                msg_full(it, ctx.aliaser, ctx.settings.ews_tz, 1500, include_html=False)
                for it in reversed(page)
            ],
            len(items) if all(v == "available" for v in coverage.values()) else None,
            offset,
            next_offset=offset + limit if len(items) > offset + limit else None,
        )
        return {
            **out,
            "thread_id": ctx.aliaser.alias_for(conv.id, "t"),
            "coverage": coverage,
            "partial": any(v != "available" for v in coverage.values()),
            "source": "live",
        }

    return await ctx.gateway.call(work)


def export_attachment(data, name, data_dir):
    base = Path(data_dir).resolve()
    target = base / "attachments"
    if target.is_symlink():
        raise AdapterError("UNSAFE_ATTACHMENT_PATH", "storage")
    target.mkdir(parents=True, exist_ok=True)
    if target.resolve().parent != base:
        raise AdapterError("UNSAFE_ATTACHMENT_PATH", "storage")
    if os.name != "nt":
        os.chmod(target, 0o700)
    # Only our generated, owner-directory exports are eligible; no recursive delete.
    for old in target.glob("export-*"):
        if not old.is_symlink() and old.is_file() and old.stat().st_mtime < time.time() - 86400:
            old.unlink()
    safe = re.sub(r"[^\w.\-]+", "_", name).strip("._")[:100] or "attachment.bin"
    path = target / ("export-" + uuid4().hex + "-" + safe)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(data)
    return str(path)


async def get_attachment(ctx, message_id, attachment=None, mode="auto"):
    def work(account):
        item = _fetch_one(ctx, account, message_id, only=["attachments"])
        att = _pick_attachment(list(item.attachments or []), attachment)
        name = att.name or "attachment"
        content_type = getattr(att, "content_type", None)
        selected = ("text" if _is_texty(name, content_type) else "info") if mode == "auto" else mode
        out = {
            "ok": True,
            "mode": selected,
            "name": name,
            "size_bytes": att.size,
            "content_type": content_type,
        }
        if selected == "info":
            return out
        if not isinstance(att, FileAttachment):
            raise AdapterError("ATTACHMENT_TYPE_UNSUPPORTED", "read")
        maximum = 5 * 1024 * 1024
        if att.size is not None and att.size > maximum:
            raise AdapterError("ATTACHMENT_TOO_LARGE", "read")
        with att.fp as reader:
            data = reader.read(maximum + 1)
        if len(data) > maximum:
            raise AdapterError("ATTACHMENT_TOO_LARGE", "read")
        if selected == "text":
            text = data.decode("utf-8", errors="replace")
            return {**out, "text": text[:20000], "truncated": len(text) > 20000}
        if selected != "save":
            raise AdapterError("INVALID_ATTACHMENT_MODE")
        return {**out, "saved_path": export_attachment(data, name, ctx.settings.data_dir)}

    return await ctx.gateway.call(work)


async def get_mailbox_overview(ctx, horizon_days=1, fresh=False):
    from .business import list_events

    def work(account):
        folder = ctx.gateway.resolve_folder(account, "inbox", ctx.aliaser)
        recent = list(islice(_project(folder.filter(is_read=False)), 10))
        return {
            "ok": True,
            "source": "live",
            "unread_total": folder.unread_count,
            "total": folder.total_count,
            "recent_unread": [msg_card(it, ctx.aliaser, ctx.settings.ews_tz) for it in recent],
        }

    result = await ctx.gateway.call(work)
    try:
        events = await list_events(ctx, end=f"+{horizon_days}d", limit=10)
        result.update(today_events=events["items"], calendar_status="available")
    except Exception:
        result.update(today_events=None, calendar_status="unavailable", partial=True)
    return result


HANDLERS = {
    fn.__name__: fn
    for fn in (
        search_messages,
        get_message,
        list_folders,
        get_thread,
        get_attachment,
        get_mailbox_overview,
    )
}
