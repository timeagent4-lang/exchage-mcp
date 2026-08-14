from __future__ import annotations

import hashlib
import json
import threading
import time
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import uuid4

from mail_mcp.domain.authorization import (
    AuthorizationService,
    MailboxAuthorization,
    PermissionDenied,
    Principal,
)
from mail_mcp.domain.exchange import (
    ExchangeAttachment,
    ExchangeAttachmentMetadata,
    ExchangeBusy,
    ExchangeFolder,
    ExchangeItemNotFound,
    ExchangeMessage,
    ExchangeMessageSummary,
    ExchangeOutcomeUnknown,
    ExchangePage,
    ExchangePort,
    ExchangeSearchQuery,
    ExchangeUnavailable,
)
from mail_mcp.domain.html_text import html_to_text
from mail_mcp.domain.models import (
    AttachmentMetadata,
    FolderSummary,
    MailGetAttachmentInput,
    MailGetInput,
    MailListFoldersInput,
    MailListInput,
    MailReplyInput,
    MailSearchInput,
    MailSendInput,
    MailSummary,
    MessageDetail,
    Page,
    SendReceipt,
    ToolEnvelope,
    ToolError,
    normalize_email,
)
from mail_mcp.security.references import (
    InvalidReferenceError,
    MessageReference,
    ReferenceContext,
    ReferenceSigner,
)
from mail_mcp.storage.audit import AuditEvent, AuditStore, EmergencyAuditStore
from mail_mcp.storage.write_gate import (
    ExternalRecipientDenied,
    IdempotencyConflict,
    IdempotencyInDoubt,
    RateLimited,
    RecipientLimitExceeded,
    WriteAuthorization,
    WriteGate,
    WriteGateError,
    WriteReservation,
)

_ALLOWED_FOLDER_KINDS = {"inbox", "sent", "custom"}


class _MailServiceError(RuntimeError):
    def __init__(self, code: str, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.safe_message = message
        self.retryable = retryable


@dataclass(frozen=True)
class _ReadOutcome[T]:
    data: T
    application_id: str
    mailbox: str
    resource_hash: str | None = None
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class _AttachmentPayload:
    metadata: AttachmentMetadata
    content: bytes


@dataclass(frozen=True)
class AttachmentDownload:
    response: ToolEnvelope[AttachmentMetadata]
    content: bytes | None


@dataclass(frozen=True)
class _RequestState:
    request_id: str
    audit_id: str
    started: float
    tool: str


class MailService:
    def __init__(
        self,
        *,
        authorization: AuthorizationService,
        exchange: ExchangePort,
        references: ReferenceSigner,
        audit: AuditStore,
        write_gate: WriteGate,
        emergency: EmergencyAuditStore,
        internal_domains: set[str],
        clock: Callable[[], datetime] | None = None,
        attachment_max_bytes: int = 5 * 1024 * 1024,
    ) -> None:
        self._authorization = authorization
        self._exchange = exchange
        self._references = references
        self._audit = audit
        self._write_gate = write_gate
        self._emergency = emergency
        self._internal_domains = {domain.lower().rstrip(".") for domain in internal_domains}
        self._clock = clock or (lambda: datetime.now(UTC))
        self._attachment_max_bytes = attachment_max_bytes
        self._write_state_lock = threading.Lock()
        self._writes_disabled = False

    def mail_list(
        self, principal: Principal, request: MailListInput
    ) -> ToolEnvelope[Page[MailSummary]]:
        def operation() -> _ReadOutcome[Page[MailSummary]]:
            authorized = self._authorization.authorize_read(
                principal, requested_mailbox=request.mailbox
            )
            context = _reference_context(authorized)
            folder, allowed = self._resolve_folder(
                authorized.target_mailbox, context, request.folder_ref
            )
            query = {"tool": "mail_list"}
            offset = self._cursor_offset(
                request.cursor,
                context,
                folder_ref=request.folder_ref,
                query=query,
                page_size=request.page_size,
            )
            raw_page = self._exchange.list_messages(
                authorized.target_mailbox,
                folder.folder_id,
                offset=offset,
                limit=request.page_size,
            )
            page = self._mail_page(
                raw_page,
                context,
                allowed,
                folder_ref=request.folder_ref,
                query=query,
                offset=offset,
                page_size=request.page_size,
            )
            return _ReadOutcome(page, authorized.application_id, authorized.target_mailbox)

        return self._execute_read(principal, "mail_list", operation)

    def mail_search(
        self, principal: Principal, request: MailSearchInput
    ) -> ToolEnvelope[Page[MailSummary]]:
        def operation() -> _ReadOutcome[Page[MailSummary]]:
            authorized = self._authorization.authorize_read(
                principal, requested_mailbox=request.mailbox
            )
            context = _reference_context(authorized)
            folder, allowed = self._resolve_folder(
                authorized.target_mailbox, context, request.folder_ref
            )
            query_data = _search_query_data(request)
            offset = self._cursor_offset(
                request.cursor,
                context,
                folder_ref=request.folder_ref,
                query=query_data,
                page_size=request.page_size,
            )
            raw_page = self._exchange.search_messages(
                authorized.target_mailbox,
                folder.folder_id,
                ExchangeSearchQuery(
                    text=request.text,
                    sender=request.sender,
                    received_after=request.received_after,
                    received_before=request.received_before,
                    has_attachments=request.has_attachments,
                ),
                offset=offset,
                limit=request.page_size,
            )
            page = self._mail_page(
                raw_page,
                context,
                allowed,
                folder_ref=request.folder_ref,
                query=query_data,
                offset=offset,
                page_size=request.page_size,
            )
            return _ReadOutcome(page, authorized.application_id, authorized.target_mailbox)

        return self._execute_read(principal, "mail_search", operation)

    def mail_get(
        self, principal: Principal, request: MailGetInput
    ) -> ToolEnvelope[MessageDetail]:
        def operation() -> _ReadOutcome[MessageDetail]:
            authorized, message_reference = self._authorize_message_ref(
                principal, request.message_ref
            )
            message = self._exchange.get_message(
                authorized.target_mailbox,
                message_reference.ews_item_id,
                message_reference.change_key,
            )
            context = _reference_context(authorized)
            detail = self._message_detail(message, context, request.message_ref)
            return _ReadOutcome(
                detail,
                authorized.application_id,
                authorized.target_mailbox,
                resource_hash=_sha256(request.message_ref.encode("utf-8")),
            )

        return self._execute_read(principal, "mail_get", operation)

    def mail_list_folders(
        self, principal: Principal, request: MailListFoldersInput
    ) -> ToolEnvelope[tuple[FolderSummary, ...]]:
        def operation() -> _ReadOutcome[tuple[FolderSummary, ...]]:
            authorized = self._authorization.authorize_read(
                principal, requested_mailbox=request.mailbox
            )
            context = _reference_context(authorized)
            folders = self._allowed_folders(authorized.target_mailbox)
            folder_ids = {folder.folder_id for folder in folders}
            data = tuple(
                FolderSummary(
                    folder_ref=self._references.issue_folder(
                        context, ews_folder_id=folder.folder_id
                    ),
                    parent_ref=(
                        self._references.issue_folder(
                            context, ews_folder_id=folder.parent_id
                        )
                        if folder.parent_id in folder_ids
                        else None
                    ),
                    display_name=folder.display_name,
                    total_count=folder.total_count,
                    unread_count=folder.unread_count,
                )
                for folder in folders
            )
            return _ReadOutcome(data, authorized.application_id, authorized.target_mailbox)

        return self._execute_read(principal, "mail_list_folders", operation)

    def mail_get_attachment(
        self, principal: Principal, request: MailGetAttachmentInput
    ) -> AttachmentDownload:
        def operation() -> _ReadOutcome[_AttachmentPayload]:
            authorized, message_reference = self._authorize_message_ref(
                principal, request.message_ref
            )
            context = _reference_context(authorized)
            attachment_reference = self._references.verify_attachment(
                request.attachment_ref, request.message_ref, context
            )
            message = self._exchange.get_message(
                authorized.target_mailbox,
                message_reference.ews_item_id,
                message_reference.change_key,
            )
            attachment_metadata = _find_attachment(
                message.attachments, attachment_reference.ews_attachment_id
            )
            if attachment_metadata.is_item_attachment:
                raise _MailServiceError(
                    "UNSUPPORTED_ATTACHMENT_TYPE", "Item attachments are not supported."
                )
            if attachment_metadata.size > self._attachment_max_bytes:
                raise _MailServiceError(
                    "ATTACHMENT_TOO_LARGE", "Attachment exceeds the configured size limit."
                )
            attachment = self._exchange.get_attachment(
                authorized.target_mailbox,
                message_reference.ews_item_id,
                attachment_reference.ews_attachment_id,
            )
            if len(attachment.content) > self._attachment_max_bytes:
                raise _MailServiceError(
                    "ATTACHMENT_TOO_LARGE", "Attachment exceeds the configured size limit."
                )
            metadata = _attachment_output(
                attachment, request.attachment_ref, sha256=_sha256(attachment.content)
            )
            return _ReadOutcome(
                _AttachmentPayload(metadata, attachment.content),
                authorized.application_id,
                authorized.target_mailbox,
                resource_hash=_sha256(request.attachment_ref.encode("utf-8")),
            )

        internal = self._execute_read(principal, "mail_get_attachment", operation)
        if internal.ok and internal.data is not None:
            response = ToolEnvelope[AttachmentMetadata](
                request_id=internal.request_id,
                audit_id=internal.audit_id,
                ok=True,
                data=internal.data.metadata,
                warnings=internal.warnings,
                error=None,
            )
            return AttachmentDownload(response, internal.data.content)
        response = ToolEnvelope[AttachmentMetadata](
            request_id=internal.request_id,
            audit_id=internal.audit_id,
            ok=False,
            data=None,
            warnings=internal.warnings,
            error=internal.error,
        )
        return AttachmentDownload(response, None)

    def mail_send(
        self, principal: Principal, request: MailSendInput
    ) -> ToolEnvelope[SendReceipt]:
        state_or_error = self._start_write(principal, "mail_send")
        if isinstance(state_or_error, ToolEnvelope):
            return state_or_error
        state = state_or_error
        authorization: WriteAuthorization | None = None
        reservation: WriteReservation | None = None
        try:
            self._ensure_writes_enabled()
            mailbox = self._authorization.authorize_send(principal)
            recipients = (*request.to, *request.cc, *request.bcc)
            key_hash = _sha256(request.idempotency_key.encode("utf-8"))
            authorization = WriteAuthorization(
                request_id=state.request_id,
                application_id=mailbox.application_id,
                client_id=principal.client_id,
                user_sub=principal.sub,
                tool="mail_send",
                mailbox=mailbox.target_mailbox,
                sender_mailbox=mailbox.sender_mailbox,
                recipients=recipients,
                external_domains=_external_domains(recipients, self._internal_domains),
                request_hash=_request_hash(
                    {
                        "tool": "mail_send",
                        "sender": mailbox.sender_mailbox,
                        "to": request.to,
                        "cc": request.cc,
                        "bcc": request.bcc,
                        "subject": request.subject,
                        "body_text": request.body_text,
                    }
                ),
                idempotency_key_hash=key_hash,
            )
            reservation = self._write_gate.reserve(authorization)
            if reservation.action == "CACHED":
                return self._cached_write(principal, state, reservation)
            try:
                exchange_receipt = self._exchange.send_mail(
                    sender_mailbox=mailbox.sender_mailbox,
                    to=request.to,
                    cc=request.cc,
                    bcc=request.bcc,
                    subject=request.subject,
                    body_text=request.body_text,
                )
            except Exception as exc:
                return self._adapter_write_failed(
                    principal, state, reservation, authorization, exc
                )
            receipt = SendReceipt(
                sender=exchange_receipt.sender,
                to=exchange_receipt.to,
                cc=exchange_receipt.cc,
                bcc=exchange_receipt.bcc,
                sent_at=exchange_receipt.sent_at,
                idempotency_key_hash=key_hash,
                status="sent",
            )
            return self._write_succeeded(
                principal,
                state,
                reservation,
                authorization,
                receipt,
                exchange_receipt.warnings,
            )
        except Exception as exc:
            if reservation is not None and authorization is not None:
                return self._reserved_internal_failure(
                    principal, state, reservation, authorization, exc
                )
            return self._write_denied(principal, state, exc)

    def mail_reply(
        self, principal: Principal, request: MailReplyInput
    ) -> ToolEnvelope[SendReceipt]:
        state_or_error = self._start_write(principal, "mail_reply")
        if isinstance(state_or_error, ToolEnvelope):
            return state_or_error
        state = state_or_error
        authorization: WriteAuthorization | None = None
        reservation: WriteReservation | None = None
        try:
            self._ensure_writes_enabled()
            identity = self._authorization.authorize_send(principal)
            reference = self._references.verify_message_for_identity(
                request.message_ref,
                app_id=identity.application_id,
                sub=principal.sub,
            )
            mailbox = self._authorization.authorize_reply(
                principal, source_mailbox=reference.mailbox, mode=request.mode
            )
            source = self._exchange.get_message(
                mailbox.target_mailbox, reference.ews_item_id, reference.change_key
            )
            reply_to, reply_cc = _reply_recipient_fields(
                source,
                source_mailbox=mailbox.target_mailbox,
                sender_mailbox=mailbox.sender_mailbox,
                mode=request.mode,
            )
            recipients = (*reply_to, *reply_cc)
            if not recipients:
                raise _MailServiceError(
                    "INVALID_ARGUMENT", "The source message has no reply recipient."
                )
            key_hash = _sha256(request.idempotency_key.encode("utf-8"))
            authorization = WriteAuthorization(
                request_id=state.request_id,
                application_id=mailbox.application_id,
                client_id=principal.client_id,
                user_sub=principal.sub,
                tool="mail_reply",
                mailbox=mailbox.target_mailbox,
                sender_mailbox=mailbox.sender_mailbox,
                recipients=recipients,
                external_domains=_external_domains(recipients, self._internal_domains),
                request_hash=_request_hash(
                    {
                        "tool": "mail_reply",
                        "sender": mailbox.sender_mailbox,
                        "message_ref_hash": _sha256(request.message_ref.encode("utf-8")),
                        "mode": request.mode,
                        "to": reply_to,
                        "cc": reply_cc,
                        "body_text": request.body_text,
                    }
                ),
                idempotency_key_hash=key_hash,
            )
            reservation = self._write_gate.reserve(authorization)
            if reservation.action == "CACHED":
                return self._cached_write(principal, state, reservation)
            try:
                if mailbox.native_reply:
                    exchange_receipt = self._exchange.reply(
                        mailbox=mailbox.target_mailbox,
                        item_id=reference.ews_item_id,
                        mode=request.mode,
                        body_text=request.body_text,
                    )
                else:
                    exchange_receipt = self._exchange.send_linked_reply(
                        sender_mailbox=mailbox.sender_mailbox,
                        source=source,
                        to=reply_to,
                        cc=reply_cc,
                        subject=_reply_subject(source.subject),
                        body_text=request.body_text,
                    )
            except Exception as exc:
                return self._adapter_write_failed(
                    principal, state, reservation, authorization, exc
                )
            receipt = SendReceipt(
                sender=exchange_receipt.sender,
                to=exchange_receipt.to,
                cc=exchange_receipt.cc,
                bcc=exchange_receipt.bcc,
                sent_at=exchange_receipt.sent_at,
                idempotency_key_hash=key_hash,
                status="sent",
            )
            return self._write_succeeded(
                principal,
                state,
                reservation,
                authorization,
                receipt,
                exchange_receipt.warnings,
            )
        except Exception as exc:
            if reservation is not None and authorization is not None:
                return self._reserved_internal_failure(
                    principal, state, reservation, authorization, exc
                )
            return self._write_denied(principal, state, exc)

    def _start_write(
        self, principal: Principal, tool: str
    ) -> _RequestState | ToolEnvelope[SendReceipt]:
        state = _RequestState(str(uuid4()), str(uuid4()), time.perf_counter(), tool)
        try:
            self._audit.append(
                AuditEvent(
                    event_id=state.audit_id,
                    request_id=state.request_id,
                    timestamp=_as_utc(self._clock()),
                    application_id=None,
                    client_id=principal.client_id,
                    user_sub=principal.sub,
                    tool=tool,
                    phase="RECEIVED",
                )
            )
            return state
        except Exception:
            return ToolEnvelope[SendReceipt](
                request_id=state.request_id,
                audit_id=None,
                ok=False,
                data=None,
                error=ToolError(
                    code="INTERNAL_ERROR",
                    message="The operation could not be safely audited.",
                    retryable=False,
                ),
            )

    def _write_succeeded(
        self,
        principal: Principal,
        state: _RequestState,
        reservation: WriteReservation,
        authorization: WriteAuthorization,
        receipt: SendReceipt,
        warnings: tuple[str, ...],
    ) -> ToolEnvelope[SendReceipt]:
        safe_result = {
            "ok": True,
            "data": receipt.model_dump(mode="json"),
            "warnings": list(warnings),
        }
        try:
            self._write_gate.complete(
                reservation, status="SUCCEEDED", result=safe_result
            )
        except Exception:
            return self._emergency_unknown(principal, state, authorization)
        return ToolEnvelope[SendReceipt](
            request_id=state.request_id,
            audit_id=state.audit_id,
            ok=True,
            data=receipt,
            warnings=warnings,
            error=None,
        )

    def _adapter_write_failed(
        self,
        principal: Principal,
        state: _RequestState,
        reservation: WriteReservation,
        authorization: WriteAuthorization,
        exc: Exception,
    ) -> ToolEnvelope[SendReceipt]:
        error = _safe_error(exc)
        status: Literal["UNKNOWN", "FAILED"] = (
            "UNKNOWN" if isinstance(exc, ExchangeOutcomeUnknown) else "FAILED"
        )
        safe_result = {"ok": False, "error": error.model_dump(mode="json"), "warnings": []}
        try:
            self._write_gate.complete(reservation, status=status, result=safe_result)
        except Exception:
            return self._emergency_unknown(principal, state, authorization)
        return ToolEnvelope[SendReceipt](
            request_id=state.request_id,
            audit_id=state.audit_id,
            ok=False,
            data=None,
            error=error,
        )

    def _reserved_internal_failure(
        self,
        principal: Principal,
        state: _RequestState,
        reservation: WriteReservation,
        authorization: WriteAuthorization,
        exc: Exception,
    ) -> ToolEnvelope[SendReceipt]:
        return self._adapter_write_failed(
            principal, state, reservation, authorization, exc
        )

    def _cached_write(
        self,
        principal: Principal,
        state: _RequestState,
        reservation: WriteReservation,
    ) -> ToolEnvelope[SendReceipt]:
        cached = reservation.cached_result
        if cached is None:
            return self._write_denied(
                principal,
                state,
                IdempotencyInDoubt("cached idempotency result is missing"),
            )
        try:
            ok = cached.get("ok") is True
            warnings = tuple(str(item) for item in cached.get("warnings", []))
            data = SendReceipt.model_validate(cached["data"]) if ok else None
            error = None if ok else ToolError.model_validate(cached["error"])
            self._audit.append(
                AuditEvent(
                    event_id=str(uuid4()),
                    request_id=state.request_id,
                    timestamp=_as_utc(self._clock()),
                    application_id=reservation.authorization.application_id,
                    client_id=principal.client_id,
                    user_sub=principal.sub,
                    tool=state.tool,
                    phase="COMPLETED" if ok else "FAILED",
                    mailbox=reservation.authorization.mailbox,
                    sender_mailbox=reservation.authorization.sender_mailbox,
                    request_hash=reservation.authorization.request_hash,
                    idempotency_key_hash=reservation.authorization.idempotency_key_hash,
                    decision="ALLOW",
                    outcome="CACHED",
                    duration_ms=_duration_ms(state.started),
                )
            )
            return ToolEnvelope[SendReceipt](
                request_id=state.request_id,
                audit_id=state.audit_id,
                ok=ok,
                data=data,
                warnings=warnings,
                error=error,
            )
        except Exception:
            return ToolEnvelope[SendReceipt](
                request_id=state.request_id,
                audit_id=state.audit_id,
                ok=False,
                data=None,
                error=ToolError(
                    code="INTERNAL_ERROR",
                    message="The cached operation result could not be safely audited.",
                    retryable=False,
                ),
            )

    def _write_denied(
        self, principal: Principal, state: _RequestState, exc: Exception
    ) -> ToolEnvelope[SendReceipt]:
        error = _safe_error(exc)
        try:
            self._audit.append(
                AuditEvent(
                    event_id=str(uuid4()),
                    request_id=state.request_id,
                    timestamp=_as_utc(self._clock()),
                    application_id=None,
                    client_id=principal.client_id,
                    user_sub=principal.sub,
                    tool=state.tool,
                    phase="DENIED",
                    decision="DENY",
                    outcome="FAILED",
                    reason_code=error.code,
                    duration_ms=_duration_ms(state.started),
                )
            )
        except Exception:
            error = ToolError(
                code="INTERNAL_ERROR",
                message="The operation could not be safely audited.",
                retryable=False,
            )
        return ToolEnvelope[SendReceipt](
            request_id=state.request_id,
            audit_id=state.audit_id,
            ok=False,
            data=None,
            error=error,
        )

    def _emergency_unknown(
        self,
        principal: Principal,
        state: _RequestState,
        authorization: WriteAuthorization,
    ) -> ToolEnvelope[SendReceipt]:
        try:
            self._emergency.append(
                AuditEvent(
                    event_id=str(uuid4()),
                    request_id=state.request_id,
                    timestamp=_as_utc(self._clock()),
                    application_id=authorization.application_id,
                    client_id=principal.client_id,
                    user_sub=principal.sub,
                    tool=authorization.tool,
                    phase="FAILED",
                    mailbox=authorization.mailbox,
                    sender_mailbox=authorization.sender_mailbox,
                    recipients=authorization.recipients,
                    external_domains=authorization.external_domains,
                    request_hash=authorization.request_hash,
                    idempotency_key_hash=authorization.idempotency_key_hash,
                    decision="ALLOW",
                    outcome="UNKNOWN",
                    reason_code="OPERATION_OUTCOME_UNKNOWN",
                    duration_ms=_duration_ms(state.started),
                )
            )
            error = ToolError(
                code="OPERATION_OUTCOME_UNKNOWN",
                message="The operation outcome is unknown and must not be retried automatically.",
                retryable=False,
            )
        except Exception:
            with self._write_state_lock:
                self._writes_disabled = True
            error = ToolError(
                code="INTERNAL_ERROR",
                message="Mail writes are disabled because audit persistence failed.",
                retryable=False,
            )
        return ToolEnvelope[SendReceipt](
            request_id=state.request_id,
            audit_id=state.audit_id,
            ok=False,
            data=None,
            error=error,
        )

    def _ensure_writes_enabled(self) -> None:
        with self._write_state_lock:
            if self._writes_disabled:
                raise _MailServiceError(
                    "INTERNAL_ERROR", "Mail writes are disabled pending audit recovery."
                )

    def _execute_read[T](
        self,
        principal: Principal,
        tool: str,
        operation: Callable[[], _ReadOutcome[T]],
    ) -> ToolEnvelope[T]:
        request_id = str(uuid4())
        audit_id = str(uuid4())
        started = time.perf_counter()
        try:
            self._audit.append(
                AuditEvent(
                    event_id=audit_id,
                    request_id=request_id,
                    timestamp=_as_utc(self._clock()),
                    application_id=None,
                    client_id=principal.client_id,
                    user_sub=principal.sub,
                    tool=tool,
                    phase="RECEIVED",
                )
            )
        except Exception:
            return ToolEnvelope[T](
                request_id=request_id,
                audit_id=None,
                ok=False,
                data=None,
                error=ToolError(
                    code="INTERNAL_ERROR",
                    message="The operation could not be safely audited.",
                    retryable=False,
                ),
            )
        try:
            outcome = operation()
            self._audit.append(
                AuditEvent(
                    event_id=str(uuid4()),
                    request_id=request_id,
                    timestamp=_as_utc(self._clock()),
                    application_id=outcome.application_id,
                    client_id=principal.client_id,
                    user_sub=principal.sub,
                    tool=tool,
                    phase="COMPLETED",
                    mailbox=outcome.mailbox,
                    resource_hash=outcome.resource_hash,
                    decision="ALLOW",
                    outcome="SUCCEEDED",
                    duration_ms=_duration_ms(started),
                )
            )
            return ToolEnvelope[T](
                request_id=request_id,
                audit_id=audit_id,
                ok=True,
                data=outcome.data,
                warnings=outcome.warnings,
                error=None,
            )
        except Exception as exc:
            error = _safe_error(exc)
            phase = (
                "DENIED"
                if isinstance(exc, (PermissionDenied, InvalidReferenceError))
                else "FAILED"
            )
            try:
                self._audit.append(
                    AuditEvent(
                        event_id=str(uuid4()),
                        request_id=request_id,
                        timestamp=_as_utc(self._clock()),
                        application_id=None,
                        client_id=principal.client_id,
                        user_sub=principal.sub,
                        tool=tool,
                        phase=phase,
                        decision="DENY" if phase == "DENIED" else "ALLOW",
                        outcome="FAILED",
                        reason_code=error.code,
                        duration_ms=_duration_ms(started),
                    )
                )
            except Exception:
                error = ToolError(
                    code="INTERNAL_ERROR",
                    message="The operation could not be safely audited.",
                    retryable=False,
                )
            return ToolEnvelope[T](
                request_id=request_id,
                audit_id=audit_id,
                ok=False,
                data=None,
                error=error,
            )

    def _authorize_message_ref(
        self, principal: Principal, message_ref: str
    ) -> tuple[MailboxAuthorization, MessageReference]:
        identity = self._authorization.authorize_send(principal)
        verified = self._references.verify_message_for_identity(
            message_ref, app_id=identity.application_id, sub=principal.sub
        )
        authorized = self._authorization.authorize_read(
            principal, requested_mailbox=verified.mailbox
        )
        return authorized, verified

    def _resolve_folder(
        self,
        mailbox: str,
        context: ReferenceContext,
        folder_ref: str | None,
    ) -> tuple[ExchangeFolder, dict[str, ExchangeFolder]]:
        folders = {folder.folder_id: folder for folder in self._allowed_folders(mailbox)}
        if folder_ref is None:
            folder = next((item for item in folders.values() if item.kind == "inbox"), None)
        else:
            verified = self._references.verify_folder(folder_ref, context)
            folder = folders.get(verified.ews_folder_id)
        if folder is None:
            raise InvalidReferenceError("folder_not_allowed")
        return folder, folders

    def _allowed_folders(self, mailbox: str) -> tuple[ExchangeFolder, ...]:
        return tuple(
            folder
            for folder in self._exchange.list_folders(mailbox)
            if folder.kind in _ALLOWED_FOLDER_KINDS
        )

    def _cursor_offset(
        self,
        cursor: str | None,
        context: ReferenceContext,
        *,
        folder_ref: str | None,
        query: Mapping[str, Any],
        page_size: int,
    ) -> int:
        if cursor is None:
            return 0
        return self._references.verify_cursor(
            cursor,
            context,
            folder_ref=folder_ref,
            query=query,
            page_size=page_size,
        ).offset

    def _mail_page(
        self,
        raw_page: ExchangePage[ExchangeMessageSummary],
        context: ReferenceContext,
        folders: Mapping[str, ExchangeFolder],
        *,
        folder_ref: str | None,
        query: Mapping[str, Any],
        offset: int,
        page_size: int,
    ) -> Page[MailSummary]:
        items = tuple(self._mail_summary(item, context, folders) for item in raw_page.items)
        next_cursor = None
        if raw_page.has_more:
            next_cursor = self._references.issue_cursor(
                context,
                folder_ref=folder_ref,
                query=query,
                offset=offset + len(items),
                page_size=page_size,
            )
        return Page(items=items, next_cursor=next_cursor)

    def _mail_summary(
        self,
        message: ExchangeMessageSummary,
        context: ReferenceContext,
        folders: Mapping[str, ExchangeFolder],
    ) -> MailSummary:
        if message.folder_id not in folders:
            raise InvalidReferenceError("message_folder_not_allowed")
        return MailSummary(
            message_ref=self._references.issue_message(
                context, ews_item_id=message.item_id, change_key=message.change_key
            ),
            folder_ref=self._references.issue_folder(
                context, ews_folder_id=message.folder_id
            ),
            subject=message.subject,
            sender=message.sender,
            received_at=message.received_at,
            sent_at=message.sent_at,
            is_read=message.is_read,
            has_attachments=message.has_attachments,
            size=message.size,
        )

    def _message_detail(
        self, message: ExchangeMessage, context: ReferenceContext, message_ref: str
    ) -> MessageDetail:
        folder_ref = self._references.issue_folder(
            context, ews_folder_id=message.folder_id
        )
        if message.body_text is not None:
            body_text, truncated = _plain_text(message.body_text, 100_000)
        else:
            sanitized = html_to_text(message.body_html or "", max_chars=100_000)
            body_text, truncated = sanitized.text, sanitized.truncated
        attachments = tuple(
            AttachmentMetadata(
                attachment_ref=self._references.issue_attachment(
                    context,
                    ews_attachment_id=attachment.attachment_id,
                    message_ref=message_ref,
                ),
                filename=_safe_filename(attachment.filename),
                media_type=attachment.media_type,
                size=attachment.size,
                sha256=None,
            )
            for attachment in message.attachments
        )
        return MessageDetail(
            message_ref=message_ref,
            folder_ref=folder_ref,
            subject=message.subject,
            sender=message.sender,
            received_at=message.received_at,
            sent_at=message.sent_at,
            is_read=message.is_read,
            has_attachments=message.has_attachments,
            size=message.size,
            to=message.to,
            cc=message.cc,
            body_text=body_text,
            body_truncated=truncated,
            attachments=attachments,
        )


def _reference_context(authorization: MailboxAuthorization) -> ReferenceContext:
    return ReferenceContext(
        app_id=authorization.application_id,
        sub=authorization.user_sub,
        mailbox=authorization.target_mailbox,
    )


def _search_query_data(request: MailSearchInput) -> dict[str, Any]:
    return {
        "tool": "mail_search",
        "text": request.text,
        "sender": request.sender,
        "received_after": _optional_time(request.received_after),
        "received_before": _optional_time(request.received_before),
        "has_attachments": request.has_attachments,
    }


def _optional_time(value: datetime | None) -> str | None:
    return None if value is None else _as_utc(value).isoformat().replace("+00:00", "Z")


def _find_attachment(
    attachments: Sequence[ExchangeAttachmentMetadata], attachment_id: str
) -> ExchangeAttachmentMetadata:
    metadata = next(
        (item for item in attachments if item.attachment_id == attachment_id), None
    )
    if metadata is None:
        raise ExchangeItemNotFound("attachment was not found")
    return metadata


def _attachment_output(
    attachment: ExchangeAttachment, attachment_ref: str, *, sha256: str
) -> AttachmentMetadata:
    return AttachmentMetadata(
        attachment_ref=attachment_ref,
        filename=_safe_filename(attachment.filename),
        media_type=attachment.media_type,
        size=attachment.size,
        sha256=sha256,
    )


def _plain_text(value: str, limit: int) -> tuple[str, bool]:
    cleaned = "".join(
        character
        for character in value
        if character in {"\n", "\t"} or unicodedata.category(character) != "Cc"
    )
    return cleaned[:limit], len(cleaned) > limit


def _safe_filename(value: str) -> str:
    leaf = value.replace("\\", "/").split("/")[-1]
    cleaned = "".join(
        character for character in leaf if unicodedata.category(character) != "Cc"
    ).strip()
    return (cleaned if cleaned not in {"", ".", ".."} else "attachment.bin")[:255]


def _safe_error(exc: Exception) -> ToolError:
    if isinstance(exc, _MailServiceError):
        return ToolError(code=exc.code, message=exc.safe_message, retryable=exc.retryable)
    if isinstance(exc, PermissionDenied):
        return ToolError(
            code="PERMISSION_DENIED",
            message="The current identity may not access this mailbox.",
            retryable=False,
        )
    if isinstance(exc, IdempotencyConflict):
        return ToolError(
            code=exc.code,
            message="The idempotency key was already used for different content.",
            retryable=False,
        )
    if isinstance(exc, IdempotencyInDoubt):
        return ToolError(
            code=exc.code,
            message="The previous operation outcome is unresolved; do not retry automatically.",
            retryable=False,
        )
    if isinstance(exc, RateLimited):
        return ToolError(
            code=exc.code,
            message="The application send quota has been exceeded.",
            retryable=False,
        )
    if isinstance(exc, ExternalRecipientDenied):
        return ToolError(
            code=exc.code,
            message="This application is not allowed to send to external recipients.",
            retryable=False,
        )
    if isinstance(exc, RecipientLimitExceeded):
        return ToolError(
            code=exc.code,
            message="The recipient count exceeds the application limit.",
            retryable=False,
        )
    if isinstance(exc, WriteGateError):
        return ToolError(
            code=exc.code, message="The mail write was safely rejected.", retryable=False
        )
    if isinstance(exc, InvalidReferenceError):
        return ToolError(
            code="INVALID_REFERENCE",
            message="The resource reference is invalid or expired.",
            retryable=False,
        )
    if isinstance(exc, ExchangeItemNotFound):
        return ToolError(
            code="MESSAGE_NOT_FOUND",
            message="The requested mail resource was not found.",
            retryable=False,
        )
    if isinstance(exc, ExchangeBusy):
        return ToolError(
            code="EXCHANGE_BUSY", message="Exchange is temporarily busy.", retryable=True
        )
    if isinstance(exc, ExchangeUnavailable):
        return ToolError(
            code="EXCHANGE_UNAVAILABLE",
            message="Exchange is temporarily unavailable.",
            retryable=True,
        )
    if isinstance(exc, ExchangeOutcomeUnknown):
        return ToolError(
            code="OPERATION_OUTCOME_UNKNOWN",
            message="The operation outcome is unknown and must not be retried automatically.",
            retryable=False,
        )
    return ToolError(
        code="INTERNAL_ERROR", message="The mail operation failed safely.", retryable=False
    )


def _sha256(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _duration_ms(started: float) -> int:
    return max(0, int((time.perf_counter() - started) * 1000))


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        raise ValueError("mail service clock must be timezone-aware")
    return value.astimezone(UTC)


def _request_hash(value: Mapping[str, Any]) -> str:
    canonical = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return _sha256(canonical)


def _external_domains(
    recipients: Sequence[str], internal_domains: set[str]
) -> tuple[str, ...]:
    domains = {
        recipient.rsplit("@", 1)[1].lower().rstrip(".")
        for recipient in recipients
        if "@" in recipient
        and recipient.rsplit("@", 1)[1].lower().rstrip(".") not in internal_domains
    }
    return tuple(sorted(domains))


def _reply_recipient_fields(
    source: ExchangeMessage,
    *,
    source_mailbox: str,
    sender_mailbox: str,
    mode: Literal["sender", "all"],
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    try:
        excluded = {normalize_email(source_mailbox), normalize_email(sender_mailbox)}
    except ValueError as exc:
        raise _MailServiceError(
            "INVALID_ARGUMENT", "The reply mailbox address is invalid."
        ) from exc
    seen: set[str] = set()
    to: list[str] = []
    cc: list[str] = []

    def add(candidate: str, destination: list[str]) -> None:
        try:
            normalized = normalize_email(candidate)
        except ValueError as exc:
            raise _MailServiceError(
                "INVALID_ARGUMENT", "The source message has an invalid reply address."
            ) from exc
        if normalized not in excluded and normalized not in seen:
            seen.add(normalized)
            destination.append(normalized)

    if source.sender:
        add(source.sender, to)
    if mode == "all":
        for candidate in source.to:
            add(candidate, to)
        for candidate in source.cc:
            add(candidate, cc)
    return tuple(to), tuple(cc)


def _reply_subject(subject: str) -> str:
    return subject if subject.lower().startswith("re:") else f"Re: {subject}"
