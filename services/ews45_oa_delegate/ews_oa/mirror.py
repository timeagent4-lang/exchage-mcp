"""Opt-in bounded mirror, refreshed only for explicitly configured folders.

Full window snapshots intentionally replace upstream unbounded delta/hierarchy
scans. Truncation is visible and never interpreted as complete reply coverage.
"""

import asyncio
import json
import time
from datetime import datetime, timedelta
from itertools import islice
from zoneinfo import ZoneInfo

from ewsmcp.cache.sync import (
    ITEM_FIELDS,
    TASK_FIELDS,
    row_from_event,
    row_from_message,
    row_from_task,
)
from ewsmcp.dto import envelope

from .errors import AdapterError


class MirrorAccess:
    @staticmethod
    async def authorize(ctx, folder_keys):
        def check(account):
            for key in sorted(folder_keys):
                folder = ctx.gateway.resolve_folder(account, key, ctx.aliaser)
                # GetFolder alone does not prove ReadItems permission.
                list(islice(folder.all().only("id"), 1))

        try:
            await ctx.gateway.call(check)
        except Exception:
            raise AdapterError("CACHE_PERMISSION_UNVERIFIED", "read") from None


class ScopedSyncEngine:
    def __init__(self, ctx, service_settings):
        self.ctx, self.settings = ctx, service_settings
        self.folder_keys = service_settings.cache_folders.split(",")
        self.coverage = {}
        self.task = None
        self.stopped = False

    async def start(self):
        if self.task is None:
            self.task = asyncio.create_task(self._loop())

    async def stop(self):
        self.stopped = True
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)

    def invalidate(self):
        for key in self.coverage:
            self.coverage[key]["state"] = "stale"

    def status(self):
        return {
            "coverage": {k: dict(v) for k, v in self.coverage.items()},
            "window_days": self.settings.cache_window_days,
            "max_items_per_folder": self.settings.cache_max_items,
        }

    async def _loop(self):
        while not self.stopped:
            await self.cycle()
            await asyncio.sleep(self.settings.cache_refresh_seconds)

    async def cycle(self):
        for key in self.folder_keys:
            try:
                await self.ctx.gateway.call(
                    lambda account, folder_key=key: self._folder(account, folder_key)
                )
            except asyncio.CancelledError:
                raise
            except Exception:
                self.coverage[key] = {"state": "unavailable", "as_of": None}

    def _folder(self, account, key):
        ctx, store = self.ctx, self.ctx.cache
        folder = ctx.gateway.resolve_folder(account, key, ctx.aliaser)
        now = datetime.now(ZoneInfo(ctx.settings.ews_tz))
        floor = now - timedelta(days=self.settings.cache_window_days)
        cap = self.settings.cache_max_items
        if key == "calendar":
            values = list(folder.view(start=now, end=now + timedelta(days=14), max_items=cap + 1))
            rows = [row_from_event(it, ctx.settings.ews_tz) for it in values[:cap]]
            store.replace_events(rows)
        elif key == "tasks":
            values = list(islice(folder.all().only(*TASK_FIELDS), cap + 1))
            rows = [row_from_task(it, ctx.settings.ews_tz) for it in values[:cap]]
            with store._write() as db:
                db.execute("DELETE FROM tasks")
            store.upsert_tasks(rows)
        else:
            values = list(
                islice(
                    folder.filter(datetime_received__gte=floor)
                    .order_by("-datetime_received")
                    .only(*ITEM_FIELDS),
                    cap + 1,
                )
            )
            if any(isinstance(it, Exception) for it in values):
                raise AdapterError("SYNC_FAILED")
            rows = [row_from_message(it, key, ctx.settings.ews_tz) for it in values[:cap]]
            # A successful full-window query replaces that folder's old contents.
            # Old unrelated folders are purged by their own scoped cycle/retention.
            with store._write() as db:
                db.execute(
                    "DELETE FROM messages WHERE folder=? OR date_ts<? OR date_ts IS NULL",
                    (key, int(floor.timestamp())),
                )
            store.upsert_messages(rows)
        stamp = time.time()
        state = "truncated" if len(values) > cap else "ready"
        store.set_sync_state("item:" + key, None, stamp)
        self.coverage[key] = {"state": state, "as_of": stamp, "rows": len(rows)}


async def waiting_on(ctx, days=5, limit=25):
    if ctx.cache is None or ctx.sync is None:
        raise AdapterError("CACHE_NOT_READY", "read")
    await MirrorAccess.authorize(ctx, {"inbox", "sent"})
    coverage = ctx.sync.status()["coverage"]
    ready = all(
        coverage.get(k, {}).get("state") == "ready"
        and time.time() - coverage[k].get("as_of", 0) < 300
        for k in ("inbox", "sent")
    )
    if not ready:
        return {
            "ok": False,
            "code": "CACHE_NOT_READY",
            "partial": True,
            "items": [],
            "coverage": coverage,
            "note": "No conclusion about missing replies until both folders are synchronized.",
        }
    rows = ctx.cache.sent_without_reply(days, limit)

    # Prevent a moved/changed message from being served using its stale cached body.
    def check_items(account):
        for row in rows:
            items = ctx.gateway.fetch_scoped(
                account, [row["ews_id"]], kind="mail", only_fields=["id", "changekey"]
            )
            if (
                len(items) != 1
                or isinstance(items[0], Exception)
                or items[0].changekey != row["changekey"]
            ):
                raise AdapterError("CACHE_ITEM_STALE", "read")

    await ctx.gateway.call(check_items)
    # Render exactly the rows whose scope/version we checked; do not query the
    # concurrently refreshed cache a second time through an upstream helper.
    items = []
    for row in rows:
        items.append(
            {
                "id": ctx.aliaser.alias_for(row["ews_id"], "m", row["changekey"]),
                "thread": ctx.aliaser.alias_for(row["conversation_id"], "t")
                if row["conversation_id"]
                else None,
                "to": json.loads(row["to_json"] or "[]"),
                "subject": row["subject"] or "",
                "sent": row["date_iso"],
                "snippet": (row["body_clean"] or "")[:200],
            }
        )
    result = {**envelope(items, len(items), 0), "source": "cache"}
    return {
        **result,
        "coverage": coverage,
        "partial": False,
        "note": "No later inbound message in the synchronized Inbox/Sent window; this is a follow-up heuristic, not proof nobody replied.",
    }
