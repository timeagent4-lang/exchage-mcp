"""Bounded per-mailbox contexts; OA is resolved separately on every request."""

import asyncio
import re
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass

from ewsmcp.ids import IdAliaser
from ewsmcp.tools.base import Context

from .audit import SafeAudit
from .confirmation import Confirmation
from .errors import AdapterError
from .gateway import DelegateGateway, WorkPool, configure_transport
from .ledger import OperationLedger
from .registry import specs


class ScopedAliaser:
    def __init__(self, path, mailbox_key):
        self._base = IdAliaser(path)
        self.prefix = mailbox_key[:20] + ":"

    def alias_for(self, raw, kind="m", changekey=None, internet_message_id=None):
        if kind == "t" and not raw.startswith("conversation:"):
            raw = "conversation:" + raw
        alias = self._base.alias_for(raw, kind, changekey, internet_message_id)
        if not isinstance(alias, str) or not re.fullmatch(r"[a-z]{1,2}[0-9]+", alias):
            raise AdapterError("ALIAS_STORE_ERROR", "storage")
        return self.prefix + alias

    def alias_many(self, rows):
        return [self.alias_for(*row) for row in rows]

    def resolve(self, value):
        if not isinstance(value, str):
            raise AdapterError("INVALID_ID", "scope")
        if re.match(r"^[0-9a-f]{20}:", value):
            if not value.startswith(self.prefix):
                raise AdapterError("ITEM_OUT_OF_SCOPE", "scope")
            try:
                return self._base.resolve(value[len(self.prefix) :])
            except KeyError:
                raise AdapterError("ITEM_NOT_FOUND", "scope") from None
        if re.fullmatch(r"[a-z]{1,2}[0-9]+", value):
            raise AdapterError("UNSCOPED_ALIAS", "scope")
        return value

    def rebind(self, old, new):
        alias = self._base.rebind(old, new)
        return self.prefix + alias if alias else None

    def stats(self):
        return self._base.stats()


@dataclass
class Entry:
    context: Context
    leases: int = 0
    last_used: float = 0


class Runtime:
    def __init__(self, settings):
        self.settings = settings
        from .process_guard import ProcessGuard

        self.process_guard = ProcessGuard(settings.data_dir)
        try:
            self.ledger = OperationLedger(settings.data_dir / "operations.db")
            self.ledger.recover_inflight()
            self.confirmation = Confirmation(self.ledger.secret())
            self.audit = SafeAudit(settings.data_dir / "audit.db")
            configure_transport(settings.ews_timeout, settings.insecure_skip_verify)
            self.pool = WorkPool(settings.max_workers, settings.max_pending)
        except Exception:
            self.process_guard.close()
            raise
        self.entries = {}
        self._lock = asyncio.Lock()
        self._closed = False
        self.active_operations = set()

    @asynccontextmanager
    async def lease(self, identity):
        key = identity.mailbox_key
        async with self._lock:
            if self._closed:
                raise AdapterError("SERVICE_CLOSED", "runtime")
            now = time.monotonic()
            for old_key, entry in list(self.entries.items()):
                if (
                    entry.leases == 0
                    and not entry.context.gateway.pending
                    and now - entry.last_used > self.settings.idle_seconds
                ):
                    if entry.context.sync:
                        await entry.context.sync.stop()
                    entry.context.gateway.close()
                    if entry.context.cache:
                        entry.context.cache.close()
                    del self.entries[old_key]
            if key not in self.entries:
                if len(self.entries) >= self.settings.max_contexts:
                    raise AdapterError("BUSY", "runtime")
                settings = self.settings.for_mailbox(identity)
                gateway = DelegateGateway(settings, self.pool)
                context = Context(
                    settings=settings,
                    gateway=gateway,
                    manager=None,
                    aliaser=ScopedAliaser(settings.data_dir, key),
                    audit=None,
                    cache=None,
                    registry=specs(),
                )
                context.mailbox_key = key
                if self.settings.cache_enabled:
                    from pathlib import Path

                    from ewsmcp.cache.store import CacheStore

                    from .mirror import ScopedSyncEngine

                    context.cache = CacheStore(Path(settings.data_dir) / "mirror.db")
                    context.sync = ScopedSyncEngine(context, self.settings)
                    await context.sync.start()
                self.entries[key] = Entry(context)
            entry = self.entries[key]
            entry.leases += 1
        try:
            yield entry.context
        finally:
            async with self._lock:
                entry.leases -= 1
                entry.last_used = time.monotonic()

    async def close(self):
        self._closed = True
        for entry in self.entries.values():
            if entry.context.sync:
                await entry.context.sync.stop()
        if self.active_operations:
            await asyncio.gather(*list(self.active_operations), return_exceptions=True)
        await self.pool.drain()
        await asyncio.sleep(0)
        for entry in self.entries.values():
            entry.context.gateway.close()
            if entry.context.cache:
                entry.context.cache.close()
        self.pool.close()
        self.ledger.close()
        self.process_guard.close()
