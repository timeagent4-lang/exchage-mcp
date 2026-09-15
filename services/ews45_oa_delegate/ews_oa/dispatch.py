"""One OA path for reads, previews, execution and durable status queries."""

import asyncio
import fnmatch
import re
import time
import uuid

import jsonschema

from .confirmation import fingerprint
from .errors import AdapterError, OperationBlocked
from .gateway import EXPECTED_VERSIONS
from .identity import resolve_identity
from .registry import public_tools
from .snapshot import snapshot

ID_KEYS = {"id", "message_id", "draft_id", "event_id", "reply_to", "folder", "to_folder", "parent"}


def handler_for(ctx, name):
    if name == "waiting_on":
        from .mirror import waiting_on

        return waiting_on
    from .business import HANDLERS as BUSINESS
    from .mail import HANDLERS
    from .reads import HANDLERS as READS

    if name in READS:
        return READS[name]
    if name in BUSINESS:
        return BUSINESS[name]
    if name in HANDLERS:
        return HANDLERS[name]
    raise AdapterError("UNKNOWN_TOOL")


def safe_error(exc, stage):
    from exchangelib import errors

    known = (
        (errors.ErrorAccessDenied, "ACCESS_DENIED"),
        (errors.ErrorItemNotFound, "ITEM_NOT_FOUND"),
        (errors.ErrorFolderNotFound, "FOLDER_UNAVAILABLE"),
        (errors.ErrorTimeoutExpired, "EWS_TIMEOUT"),
        (errors.ErrorConnectionFailed, "EWS_CONNECTION_FAILED"),
        (TimeoutError, "EWS_TIMEOUT"),
    )
    code = next(
        (code for kind, code in known if isinstance(exc, kind)),
        getattr(exc, "code", "UPSTREAM_ERROR"),
    )
    if not isinstance(code, str) or not re.fullmatch(r"[A-Za-z_]{1,64}", code):
        code = "UPSTREAM_ERROR"
    return {
        "ok": False,
        "code": code.upper(),
        "stage": getattr(exc, "stage", stage),
        "retry_allowed": False,
    }


def notify_operation(name, kwargs):
    return (
        name in {"send_draft", "respond_to_event", "cancel_event", "set_oof"}
        or name == "create_event"
        and bool(kwargs.get("send_invitations"))
        or name == "update_event"
        and bool(kwargs.get("notify_attendees"))
    )


def recipient_guard(settings, values):
    allow = [x.strip().lower() for x in settings.ews_recipient_allowlist.split(",") if x.strip()]
    deny = [x.strip().lower() for x in settings.ews_recipient_denylist.split(",") if x.strip()]
    for key in ("to", "cc", "bcc", "attendees"):
        for recipient in values.get(key, []) or []:
            if not isinstance(recipient, str) or "@" not in recipient:
                raise AdapterError("INVALID_RECIPIENT", "policy")
            addr = recipient.lower()
            if any(fnmatch.fnmatchcase(addr, p) for p in deny) or (
                allow and not any(fnmatch.fnmatchcase(addr, p) for p in allow)
            ):
                raise AdapterError("RECIPIENT_BLOCKED", "policy")


def receipt_result(result):
    # Persist only control-plane receipts; no draft preview, body or recipient lists.
    safe = {
        key: result[key]
        for key in (
            "ok",
            "sent",
            "deleted",
            "updated",
            "moved",
            "draft_id",
            "event_id",
            "task_id",
            "state",
            "responded",
            "cancelled",
            "code",
            "retry_allowed",
            "source_draft_id",
            "sent_item_id",
            "copy_saved_to",
            "changekey",
            "updated_fields",
            "results",
            "delete_type",
        )
        if key in result
    }
    if result.get("failed"):
        safe["failed_count"] = len(result["failed"])
    return safe


async def _execute(runtime, identity, name, kwargs, snap, op, request_id, ctx):
    started = time.monotonic()
    # Reserve a lease synchronously before scheduling, including during shutdown.
    try:
        token = EXPECTED_VERSIONS.set(snap["versions"])
        try:
            try:
                result = await handler_for(ctx, name)(ctx, **kwargs)
                if not isinstance(result, dict):
                    raise RuntimeError("Invalid handler response")
                status = (
                    "partial"
                    if result.get("failed")
                    else "unknown"
                    if result.get("ok") is False
                    else "success"
                )
                # Never surface raw per-item exception text from upstream handlers.
                if result.get("failed"):
                    result["failed"] = [
                        {
                            "id": x.get("id"),
                            "code": safe_error(
                                x
                                if isinstance(x, Exception)
                                else AdapterError(x.get("code", "ITEM_WRITE_UNKNOWN")),
                                "write",
                            )["code"],
                            "status": x.get("status", "unknown"),
                        }
                        for x in result["failed"]
                    ]
            except Exception as exc:
                status = (
                    "not_executed"
                    if isinstance(exc, AdapterError) and exc.stage in ("scope", "preview")
                    else "unknown"
                )
                result = safe_error(exc, "write")
            if ctx.sync:
                ctx.sync.invalidate()
            try:
                runtime.ledger.finish(op, status, receipt_result(result))
            except Exception:
                # The SDK may have completed. Keep the durable inflight claim and
                # return its identifier so the client never initiates a new send.
                return {
                    "ok": False,
                    "status": "unknown",
                    "operation_id": op,
                    "request_id": request_id,
                    "code": "RECEIPT_STORAGE_FAILED",
                    "retry_allowed": False,
                }
            try:
                runtime.audit.record(
                    identity.mailbox_key,
                    name,
                    status,
                    op,
                    request_id,
                    int((time.monotonic() - started) * 1000),
                )
            except Exception:
                result["audit_warning"] = "AUDIT_WRITE_FAILED"
            return {
                **result,
                "ok": status == "success",
                "status": status,
                "operation_id": op,
                "request_id": request_id,
                "retry_allowed": False,
            }
        finally:
            EXPECTED_VERSIONS.reset(token)
    finally:
        runtime.entries[identity.mailbox_key].leases -= 1


def replay(row):
    return {
        "ok": row["status"] == "success",
        "status": row["status"],
        "operation_id": row["id"],
        "result": row["result"],
        "retry_allowed": False,
        "replayed": True,
    }


async def _flow(runtime, name, arguments, request_id):
    public = {row["name"]: row for row in public_tools()}
    if name not in public:
        raise AdapterError("UNKNOWN_TOOL")
    try:
        jsonschema.Draft202012Validator(public[name]["inputSchema"]).validate(arguments)
    except jsonschema.ValidationError:
        raise AdapterError("INVALID_ARGUMENTS") from None
    p = dict(arguments["params"])
    identity = await runtime.pool.run(lambda: resolve_identity(p["lanid"], p["name"]))
    p.pop("lanid")
    p.pop("name")
    op = p.pop("operation_id", None)
    confirm_token = p.pop("confirm_token", None)
    if op and not p and not confirm_token:
        row = runtime.ledger.get(op, identity.mailbox_key)
        if row["action"] != name:
            raise OperationBlocked("OPERATION_TOOL_MISMATCH")
        return {
            "ok": row["status"] == "success",
            "status": row["status"],
            "operation_id": op,
            "result": row["result"],
            "retry_allowed": False,
        }
    async with runtime.lease(identity) as ctx:
        spec = ctx.registry[name]
        kwargs = {}
        for key, value in p.items():
            if key in ID_KEYS and isinstance(value, str):
                value = ctx.aliaser.resolve(value)
            elif key == "ids":
                value = list(dict.fromkeys(ctx.aliaser.resolve(v) for v in value))
            kwargs[key] = value
        if spec.side_effect_class == "read":
            result = await handler_for(ctx, name)(ctx, **kwargs)
            runtime.audit.record(identity.mailbox_key, name, "read", None, request_id, 0)
            return result
        try:
            jsonschema.Draft202012Validator(spec.input_schema).validate(kwargs)
        except jsonschema.ValidationError:
            raise AdapterError("INVALID_ARGUMENTS") from None
        request_hash = fingerprint(kwargs)
        prior = runtime.ledger.get(op, identity.mailbox_key) if op else None
        if prior:
            if prior["action"] != name or prior["request_hash"] != request_hash:
                raise OperationBlocked("CONFIRMATION_MISMATCH")
            if prior["status"] != "preview":
                return replay(prior)
        key = kwargs.get("idempotency_key")
        if key and not op:
            prior = runtime.ledger.lookup_key(identity.mailbox_key, name, key, request_hash)
            if prior:
                if prior["status"] == "preview":
                    return {
                        **replay(prior),
                        "ok": True,
                        "confirm_token": runtime.confirmation.sign(
                            prior["id"],
                            identity.mailbox_key,
                            prior["fingerprint"],
                            prior["expires"],
                        ),
                    }
                return replay(prior)
        if confirm_token and notify_operation(name, kwargs) and not ctx.settings.send_enabled:
            raise AdapterError("SEND_DISABLED", "policy")
        recipient_guard(ctx.settings, kwargs)
        snap = await snapshot(ctx, name, kwargs)
        if isinstance(snap["content"], dict):
            recipient_guard(ctx.settings, snap["content"].get("effective_recipients", {}))
        digest = fingerprint(
            {"mailbox": identity.mailbox_key, "action": name, "snapshot": snap["content"]}
        )
        if not confirm_token:
            if op:
                raise OperationBlocked("CONFIRMATION_REQUIRED")
            op = runtime.ledger.prepare(
                identity.mailbox_key,
                name,
                snap["targets"],
                digest,
                runtime.settings.confirm_ttl,
                request_hash=request_hash,
                key=key,
            )
            row = runtime.ledger.get(op, identity.mailbox_key)
            runtime.audit.record(identity.mailbox_key, name, "preview", op, request_id, 0)
            return {
                "ok": True,
                "status": "preview",
                "operation_id": op,
                "confirm_token": runtime.confirmation.sign(
                    op, identity.mailbox_key, digest, row["expires"]
                ),
                "preview": snap["preview"],
                "retry_allowed": False,
            }
        if not op:
            raise OperationBlocked("OPERATION_ID_REQUIRED")
        runtime.confirmation.verify(confirm_token, op, identity.mailbox_key, digest)
        runtime.audit.record(identity.mailbox_key, name, "prepared", op, request_id, 0)
        runtime.ledger.begin(
            op,
            identity.mailbox_key,
            digest,
            rate_limit=runtime.settings.max_writes_per_minute,
            notification_limit=runtime.settings.max_sends_per_hour
            if notify_operation(name, kwargs)
            else None,
        )
        execution_kwargs = dict(kwargs)
        # Freeze relative dates from this confirmed snapshot, including if a
        # queued SDK call starts on the next day.
        for field, value in snap.get("content", {}).get("resolved_values", {}).items():
            if field in ("start", "end", "due"):
                execution_kwargs[field] = value
        runtime.entries[identity.mailbox_key].leases += 1
        task = asyncio.create_task(
            _execute(runtime, identity, name, execution_kwargs, snap, op, request_id, ctx)
        )
        runtime.active_operations.add(task)
        task.add_done_callback(runtime.active_operations.discard)
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            # The actual write task retains its lease and completes its own receipt.
            # Persist unknown now; a late positive reply may refine it to success.
            row = runtime.ledger.get(op, identity.mailbox_key)
            if row["status"] == "inflight":
                runtime.ledger.finish(
                    op, "unknown", {"code": "WRITE_OUTCOME_UNKNOWN", "retry_allowed": False}
                )
            return {
                "ok": False,
                "status": "unknown",
                "operation_id": op,
                "code": "WRITE_OUTCOME_UNKNOWN",
                "retry_allowed": False,
            }


async def dispatch(runtime, name, arguments):
    request_id = uuid.uuid4().hex
    try:
        async with asyncio.timeout(runtime.settings.tool_timeout):
            result = await _flow(runtime, name, arguments, request_id)
        return {**result, "request_id": request_id}
    except TimeoutError:
        return {
            "ok": False,
            "code": "READ_OR_PREVIEW_TIMEOUT",
            "request_id": request_id,
            "retry_allowed": False,
        }
    except Exception as exc:
        return {**safe_error(exc, "dispatch"), "request_id": request_id}
