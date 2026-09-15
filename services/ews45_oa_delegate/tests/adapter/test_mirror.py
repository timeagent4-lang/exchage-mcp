from types import SimpleNamespace as NS

import pytest

from ews_oa.errors import AdapterError
from ews_oa.mirror import MirrorAccess, ScopedSyncEngine, waiting_on
from ewsmcp.cache.store import CacheStore


@pytest.mark.asyncio
async def test_bounded_sync_is_per_folder_and_marks_empty_ready(tmp_path):
    from test_runtime import config

    class Query(list):
        def only(self, *args):
            return self

        def order_by(self, *args):
            return self

    seen = []

    async def call(fn):
        return fn(NS())

    def resolve(account, key, aliaser):
        seen.append(key)
        if key == "sent":
            raise AdapterError("FOLDER_NOT_ACCESSIBLE")
        return NS(filter=lambda **kwargs: Query())

    store = CacheStore(tmp_path / "cache.db")
    ctx = NS(
        settings=NS(ews_tz="UTC"),
        cache=store,
        aliaser=None,
        gateway=NS(call=call, resolve_folder=resolve),
    )
    sync = ScopedSyncEngine(ctx, config(tmp_path, cache_enabled=True))
    try:
        await sync.cycle()
        assert seen == ["inbox", "sent"]
        assert sync.coverage["inbox"]["state"] == "ready" and sync.coverage["inbox"]["rows"] == 0
        assert sync.coverage["sent"]["state"] == "unavailable"
        assert store.watermark("item:inbox") is not None
    finally:
        store.close()


@pytest.mark.asyncio
async def test_complete_empty_mirror_is_a_known_empty_result(monkeypatch, tmp_path):
    import time

    store = CacheStore(tmp_path / "cache.db")

    async def call(fn):
        return fn(NS())

    async def authorize(*args):
        pass

    monkeypatch.setattr(MirrorAccess, "authorize", authorize)
    ctx = NS(
        cache=store,
        gateway=NS(call=call),
        aliaser=None,
        sync=NS(
            status=lambda: {
                "coverage": {k: {"state": "ready", "as_of": time.time()} for k in ("inbox", "sent")}
            }
        ),
    )
    try:
        result = await waiting_on(ctx)
        assert result["items"] == [] and result["partial"] is False
    finally:
        store.close()


@pytest.mark.asyncio
async def test_waiting_renders_only_the_rows_checked_once(monkeypatch):
    import time

    calls = []
    row = dict(
        ews_id="id1",
        changekey="ck1",
        conversation_id=None,
        to_json="[]",
        subject="safe",
        date_iso="2026-09-15",
        body_clean="preview",
    )

    def query(*args):
        calls.append("query")
        assert len(calls) == 1
        return [row]

    async def call(fn):
        return fn(NS())

    ctx = NS(
        cache=NS(sent_without_reply=query),
        gateway=NS(call=call, fetch_scoped=lambda *a, **k: [NS(changekey="ck1")]),
        aliaser=NS(alias_for=lambda raw, *a: raw),
        sync=NS(
            status=lambda: {
                "coverage": {k: {"state": "ready", "as_of": time.time()} for k in ("inbox", "sent")}
            }
        ),
    )

    async def authorize(*args):
        pass

    monkeypatch.setattr(MirrorAccess, "authorize", authorize)
    result = await waiting_on(ctx)
    assert result["items"][0]["subject"] == "safe" and len(calls) == 1


@pytest.mark.asyncio
async def test_waiting_off_is_not_empty_success():
    with pytest.raises(AdapterError, match="CACHE_NOT_READY"):
        await waiting_on(NS(cache=None))


@pytest.mark.asyncio
async def test_revoked_permission_blocks_cached_reply(tmp_path):
    store = CacheStore(tmp_path / "cache.db")

    class Gateway:
        async def call(self, fn):
            return fn(NS())

        def resolve_folder(self, *args):
            raise AdapterError("FOLDER_NOT_ACCESSIBLE")

    ctx = NS(cache=store, gateway=Gateway(), aliaser=None)
    try:
        with pytest.raises(AdapterError, match="CACHE_PERMISSION_UNVERIFIED"):
            await MirrorAccess.authorize(ctx, {"inbox", "sent"})
    finally:
        store.close()


@pytest.mark.asyncio
async def test_missing_inbox_coverage_is_partial_not_no_reply(tmp_path):
    store = CacheStore(tmp_path / "cache.db")

    async def call(fn):
        return fn(NS())

    ctx = NS(
        cache=store,
        gateway=NS(
            call=call, resolve_folder=lambda *a: NS(id="f", all=lambda: NS(only=lambda *a: []))
        ),
        aliaser=None,
        sync=NS(status=lambda: {"coverage": {"sent": {"state": "ready", "as_of": 1}}}),
    )
    try:
        result = await waiting_on(ctx)
        assert result["partial"] and result["items"] == [] and not result["ok"]
    finally:
        store.close()
