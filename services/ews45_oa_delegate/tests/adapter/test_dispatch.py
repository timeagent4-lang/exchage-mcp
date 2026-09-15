import asyncio

import pytest
from test_runtime import config

from ews_oa.dispatch import dispatch
from ews_oa.errors import AdapterError
from ews_oa.identity import Identity
from ews_oa.runtime import Runtime


@pytest.fixture
def scenario(tmp_path, monkeypatch):
    import ews_oa.dispatch as module

    # Network/SDK boundaries are replaced. Actual schema/OA dispatch/lease/ledger remain.
    monkeypatch.setattr(module, "resolve_identity", lambda a, b: Identity(a, b, "a@example.com"))

    async def snapshot(ctx, name, kwargs):
        return {
            "targets": ["draft1"],
            "versions": {},
            "content": kwargs,
            "preview": {"subject": "test"},
        }

    monkeypatch.setattr(module, "snapshot", snapshot)
    runtime = Runtime(config(tmp_path, send_enabled=True))
    calls = []

    async def send(ctx, **kwargs):
        calls.append(kwargs)
        return {"sent": True}

    monkeypatch.setattr(module, "handler_for", lambda ctx, name: send)
    return module, runtime, calls


@pytest.mark.asyncio
async def test_preview_confirm_repeat_query(scenario):
    module, runtime, calls = scenario
    p = {"lanid": "U1", "name": "甲", "draft_id": "draft1"}
    try:
        preview = await dispatch(runtime, "send_draft", {"params": p})
        assert preview["status"] == "preview" and not calls
        confirmed = await dispatch(
            runtime,
            "send_draft",
            {
                "params": dict(
                    p, operation_id=preview["operation_id"], confirm_token=preview["confirm_token"]
                )
            },
        )
        assert confirmed["status"] == "success" and len(calls) == 1
        receipt = await dispatch(
            runtime,
            "send_draft",
            {"params": {"lanid": "U1", "name": "甲", "operation_id": preview["operation_id"]}},
        )
        assert receipt["status"] == "success" and len(calls) == 1
        await dispatch(
            runtime,
            "send_draft",
            {
                "params": dict(
                    p, operation_id=preview["operation_id"], confirm_token=preview["confirm_token"]
                )
            },
        )
        assert len(calls) == 1
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_oa_rejection_prevents_context_creation(scenario, monkeypatch):
    module, runtime, calls = scenario

    def reject(*args):
        raise AdapterError("IDENTITY_NAME_MISMATCH", "identity")

    monkeypatch.setattr(module, "resolve_identity", reject)
    try:
        result = await dispatch(
            runtime, "get_message", {"params": {"lanid": "U1", "name": "甲", "id": "raw"}}
        )
        assert result["code"] == "IDENTITY_NAME_MISMATCH"
        assert runtime.entries == {} and not calls
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_handler_error_is_unknown_and_blocks_new_confirmation(scenario, monkeypatch):
    module, runtime, calls = scenario

    async def fail(ctx, **kwargs):
        calls.append(kwargs)
        raise TimeoutError("private password body")

    monkeypatch.setattr(module, "handler_for", lambda ctx, name: fail)
    p = {"lanid": "U1", "name": "甲", "draft_id": "draft1"}
    try:
        preview = await dispatch(runtime, "send_draft", {"params": p})
        result = await dispatch(
            runtime,
            "send_draft",
            {
                "params": dict(
                    p, operation_id=preview["operation_id"], confirm_token=preview["confirm_token"]
                )
            },
        )
        assert result["status"] == "unknown" and result["retry_allowed"] is False
        assert "private" not in str(result)
        again = await dispatch(runtime, "send_draft", {"params": p})
        assert again["code"] == "OUTCOME_UNRESOLVED" and len(calls) == 1
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_timeout_does_not_cancel_background_write(scenario, monkeypatch):
    module, runtime, calls = scenario
    finished = asyncio.Event()
    proceed = asyncio.Event()

    async def delayed(ctx, **kwargs):
        calls.append(kwargs)
        await proceed.wait()
        finished.set()
        return {"sent": True}

    monkeypatch.setattr(module, "handler_for", lambda ctx, name: delayed)
    # Test-only budget, bypass frozen deployment validation.
    object.__setattr__(runtime.settings, "tool_timeout", 0.05)
    p = {"lanid": "U1", "name": "甲", "draft_id": "draft1"}
    try:
        preview = await dispatch(runtime, "send_draft", {"params": p})
        result = await dispatch(
            runtime,
            "send_draft",
            {
                "params": dict(
                    p, operation_id=preview["operation_id"], confirm_token=preview["confirm_token"]
                )
            },
        )
        assert result["status"] == "unknown" and not finished.is_set()
        proceed.set()
        await asyncio.wait_for(finished.wait(), 1)
        await asyncio.gather(*list(runtime.active_operations))
        assert len(calls) == 1
        receipt = runtime.ledger.get(
            result["operation_id"], Identity("U1", "甲", "a@example.com").mailbox_key
        )
        assert receipt["status"] == "success"
    finally:
        proceed.set()
        await runtime.close()


@pytest.mark.asyncio
async def test_key_replay_does_not_fetch_consumed_draft(scenario, monkeypatch):
    module, runtime, calls = scenario
    p = {"lanid": "U1", "name": "甲", "draft_id": "draft1", "idempotency_key": "unique"}
    try:
        preview = await dispatch(runtime, "send_draft", {"params": p})
        await dispatch(
            runtime,
            "send_draft",
            {
                "params": dict(
                    p, operation_id=preview["operation_id"], confirm_token=preview["confirm_token"]
                )
            },
        )

        async def no_fetch(*args):
            raise AssertionError("consumed draft must not be fetched")

        monkeypatch.setattr(module, "snapshot", no_fetch)
        replay = await dispatch(runtime, "send_draft", {"params": p})
        assert replay["status"] == "success" and len(calls) == 1
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_send_disabled_allows_preview_but_no_execution(scenario):
    module, runtime, calls = scenario
    object.__setattr__(runtime.settings, "send_enabled", False)
    p = {"lanid": "U1", "name": "Test", "draft_id": "draft1"}
    try:
        preview = await dispatch(runtime, "send_draft", {"params": p})
        assert preview["status"] == "preview"
        result = await dispatch(
            runtime,
            "send_draft",
            {
                "params": dict(
                    p, operation_id=preview["operation_id"], confirm_token=preview["confirm_token"]
                )
            },
        )
        assert result["code"] == "SEND_DISABLED" and not calls
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_receipt_storage_failure_retains_operation_id_and_claim(scenario, monkeypatch):
    module, runtime, calls = scenario
    p = {"lanid": "U1", "name": "Test", "draft_id": "draft1"}
    try:
        preview = await dispatch(runtime, "send_draft", {"params": p})

        def disk_error(*args):
            raise OSError("private location")

        monkeypatch.setattr(runtime.ledger, "finish", disk_error)
        result = await dispatch(
            runtime,
            "send_draft",
            {
                "params": dict(
                    p, operation_id=preview["operation_id"], confirm_token=preview["confirm_token"]
                )
            },
        )
        assert result["status"] == "unknown" and result["operation_id"] == preview["operation_id"]
        assert result["code"] == "RECEIPT_STORAGE_FAILED" and len(calls) == 1
        assert "private" not in str(result)
        assert (
            runtime.ledger.get(
                preview["operation_id"], Identity("U1", "Test", "a@example.com").mailbox_key
            )["status"]
            == "inflight"
        )
    finally:
        await runtime.close()
