from __future__ import annotations

import base64
import hashlib
import json
from datetime import UTC, datetime
from functools import partial
from typing import Annotated, Any, Literal, Protocol
from uuid import uuid4

import anyio
from mcp.server import MCPServer
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import TokenVerifier
from mcp.server.context import (
    CallNext,
    HandlerResult,
    ServerMiddleware,
    ServerRequestContext,
)
from mcp_types import (
    BlobResourceContents,
    CallToolResult,
    EmbeddedResource,
    TextContent,
    ToolAnnotations,
)
from pydantic import BaseModel, Field, ValidationError

from mail_mcp.domain.authorization import Principal
from mail_mcp.domain.mail_service import AttachmentDownload
from mail_mcp.domain.models import (
    MailGetAttachmentInput,
    MailGetInput,
    MailListFoldersInput,
    MailListInput,
    MailReplyInput,
    MailSearchInput,
    MailSendInput,
    ToolEnvelope,
)
from mail_mcp.security.jwt_verifier import build_auth_settings
from mail_mcp.storage.audit import AuditEvent

_READ_ONLY = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=True,
)
_WRITE = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=True,
    idempotent_hint=True,
    open_world_hint=True,
)
_TOOL_INPUT_MODELS: dict[str, type[BaseModel]] = {
    "mail_list": MailListInput,
    "mail_search": MailSearchInput,
    "mail_get": MailGetInput,
    "mail_get_attachment": MailGetAttachmentInput,
    "mail_list_folders": MailListFoldersInput,
    "mail_send": MailSendInput,
    "mail_reply": MailReplyInput,
}
_MAIL_TOOLS = frozenset(_TOOL_INPUT_MODELS)


class AuditAppender(Protocol):
    def append(self, event: AuditEvent) -> str: ...


def build_mcp_server(
    service: Any,
    *,
    token_verifier: TokenVerifier,
    issuer: str,
    audience: str,
    required_scope: str,
    validation_audit: AuditAppender | None = None,
) -> MCPServer[Any]:
    """Create the authenticated MCP SDK server and register the V1 surface."""

    middleware: list[ServerMiddleware[Any]] | None = (
        [_ToolBoundaryAuditMiddleware(validation_audit)]
        if validation_audit is not None
        else None
    )
    server = MCPServer(
        name="exchange-mail-mcp",
        title="Exchange Mail MCP",
        description="Audited access to application-managed Exchange mailboxes.",
        instructions=(
            "Preview mail_send and mail_reply to the user and wait for explicit human "
            "approval before invoking them. Never infer a sender mailbox."
        ),
        version="0.1.0",
        token_verifier=token_verifier,
        auth=build_auth_settings(issuer, audience, required_scope),
        middleware=middleware,
    )

    @server.tool(
        name="mail_list",
        description="List messages in one authorized mailbox folder without marking them read.",
        annotations=_READ_ONLY,
    )
    async def mail_list(
        mailbox: str | None = None,
        folder_ref: str | None = None,
        page_size: Annotated[int, Field(ge=1, le=50)] = 20,
        cursor: str | None = None,
    ) -> dict[str, Any]:
        request = MailListInput(
            mailbox=mailbox,
            folder_ref=folder_ref,
            page_size=page_size,
            cursor=cursor,
        )
        return await _call_service(service.mail_list, request)

    @server.tool(
        name="mail_search",
        description="Search one authorized mailbox folder using bounded filters.",
        annotations=_READ_ONLY,
    )
    async def mail_search(
        mailbox: str | None = None,
        folder_ref: str | None = None,
        text: Annotated[str | None, Field(max_length=256)] = None,
        sender: str | None = None,
        received_after: datetime | None = None,
        received_before: datetime | None = None,
        has_attachments: bool | None = None,
        page_size: Annotated[int, Field(ge=1, le=50)] = 20,
        cursor: str | None = None,
    ) -> dict[str, Any]:
        request = MailSearchInput(
            mailbox=mailbox,
            folder_ref=folder_ref,
            text=text,
            sender=sender,
            received_after=received_after,
            received_before=received_before,
            has_attachments=has_attachments,
            page_size=page_size,
            cursor=cursor,
        )
        return await _call_service(service.mail_search, request)

    @server.tool(
        name="mail_get",
        description="Read a message referenced by a short-lived signed reference.",
        annotations=_READ_ONLY,
    )
    async def mail_get(
        message_ref: Annotated[str, Field(min_length=1)],
    ) -> dict[str, Any]:
        return await _call_service(service.mail_get, MailGetInput(message_ref=message_ref))

    @server.tool(
        name="mail_list_folders",
        description="List allowed folders for one authorized mailbox.",
        annotations=_READ_ONLY,
    )
    async def mail_list_folders(mailbox: str | None = None) -> dict[str, Any]:
        return await _call_service(
            service.mail_list_folders, MailListFoldersInput(mailbox=mailbox)
        )

    @server.tool(
        name="mail_get_attachment",
        description="Download one bounded file attachment as an embedded MCP blob resource.",
        annotations=_READ_ONLY,
        structured_output=False,
    )
    async def mail_get_attachment(
        message_ref: Annotated[str, Field(min_length=1)],
        attachment_ref: Annotated[str, Field(min_length=1)],
    ) -> CallToolResult:
        principal = _current_principal()
        request = MailGetAttachmentInput(
            message_ref=message_ref, attachment_ref=attachment_ref
        )
        download = await anyio.to_thread.run_sync(
            partial(service.mail_get_attachment, principal, request)
        )
        return _attachment_result(download)

    @server.tool(
        name="mail_send",
        description=(
            "Send one text-only email after the Agent has shown a preview and received "
            "explicit human approval. The server selects the sender from policy."
        ),
        annotations=_WRITE,
    )
    async def mail_send(
        to: tuple[str, ...],
        subject: Annotated[str, Field(max_length=998)],
        body_text: Annotated[str, Field(max_length=100_000)],
        idempotency_key: Annotated[str, Field(min_length=8, max_length=128)],
        cc: tuple[str, ...] = (),
        bcc: tuple[str, ...] = (),
    ) -> dict[str, Any]:
        request = MailSendInput(
            to=to,
            cc=cc,
            bcc=bcc,
            subject=subject,
            body_text=body_text,
            idempotency_key=idempotency_key,
        )
        return await _call_service(service.mail_send, request)

    @server.tool(
        name="mail_reply",
        description=(
            "Reply to one referenced message after explicit human approval. User identities "
            "may reply only to the original sender."
        ),
        annotations=_WRITE,
    )
    async def mail_reply(
        message_ref: Annotated[str, Field(min_length=1)],
        mode: Literal["sender", "all"],
        body_text: Annotated[str, Field(max_length=100_000)],
        idempotency_key: Annotated[str, Field(min_length=8, max_length=128)],
    ) -> dict[str, Any]:
        request = MailReplyInput(
            message_ref=message_ref,
            mode=mode,
            body_text=body_text,
            idempotency_key=idempotency_key,
        )
        return await _call_service(service.mail_reply, request)

    return server


class _ToolBoundaryAuditMiddleware:
    def __init__(self, audit: AuditAppender) -> None:
        self._audit = audit

    async def __call__(
        self, ctx: ServerRequestContext[Any, Any], call_next: CallNext
    ) -> HandlerResult:
        tool = _tool_name(ctx)
        if tool is not None and not _tool_arguments_are_valid(tool, ctx):
            return await self._record_and_reject(tool)
        result = await call_next(ctx)
        if tool is not None and _is_unstructured_tool_error(result):
            return await self._record_internal_failure(tool)
        return result

    async def _record_and_reject(self, tool: str) -> CallToolResult:
        token = get_access_token()
        if token is None or not token.subject or not token.client_id:
            raise RuntimeError("authenticated identity is unavailable")
        request_id = str(uuid4())
        audit_id = str(uuid4())
        now = datetime.now(UTC)
        events = (
            AuditEvent(
                event_id=audit_id,
                request_id=request_id,
                timestamp=now,
                application_id=None,
                client_id=token.client_id,
                user_sub=token.subject,
                tool=tool,
                phase="RECEIVED",
            ),
            AuditEvent(
                event_id=str(uuid4()),
                request_id=request_id,
                timestamp=now,
                application_id=None,
                client_id=token.client_id,
                user_sub=token.subject,
                tool=tool,
                phase="DENIED",
                decision="DENY",
                outcome="FAILED",
                reason_code="INVALID_ARGUMENT",
            ),
        )
        try:
            for event in events:
                await anyio.to_thread.run_sync(partial(self._audit.append, event))
        except Exception:
            raise RuntimeError("tool validation could not be safely audited") from None
        return _error_result(
            request_id=request_id,
            audit_id=audit_id,
            code="INVALID_ARGUMENT",
            message="The tool arguments are invalid.",
        )

    async def _record_internal_failure(self, tool: str) -> CallToolResult:
        token = get_access_token()
        if token is None or not token.subject or not token.client_id:
            return _error_result(
                request_id=str(uuid4()),
                audit_id=None,
                code="INTERNAL_ERROR",
                message="The mail operation could not be completed safely.",
            )
        request_id = str(uuid4())
        received_event_id = str(uuid4())
        audit_id: str | None = received_event_id
        now = datetime.now(UTC)
        events = (
            AuditEvent(
                event_id=received_event_id,
                request_id=request_id,
                timestamp=now,
                application_id=None,
                client_id=token.client_id,
                user_sub=token.subject,
                tool=tool,
                phase="RECEIVED",
            ),
            AuditEvent(
                event_id=str(uuid4()),
                request_id=request_id,
                timestamp=now,
                application_id=None,
                client_id=token.client_id,
                user_sub=token.subject,
                tool=tool,
                phase="FAILED",
                outcome="FAILED",
                reason_code="INTERNAL_ERROR",
            ),
        )
        try:
            for event in events:
                await anyio.to_thread.run_sync(partial(self._audit.append, event))
        except Exception:
            audit_id = None
        return _error_result(
            request_id=request_id,
            audit_id=audit_id,
            code="INTERNAL_ERROR",
            message="The mail operation could not be completed safely.",
        )


def _tool_name(ctx: ServerRequestContext[Any, Any]) -> str | None:
    if ctx.method != "tools/call" or ctx.params is None:
        return None
    value = ctx.params.get("name")
    return value if isinstance(value, str) and value in _MAIL_TOOLS else None


def _is_unstructured_tool_error(result: HandlerResult) -> bool:
    if not isinstance(result, dict):
        return False
    is_error = result.get("isError", result.get("is_error")) is True
    structured = result.get("structuredContent", result.get("structured_content"))
    return is_error and structured is None


def _tool_arguments_are_valid(
    tool: str, ctx: ServerRequestContext[Any, Any]
) -> bool:
    if ctx.params is None:
        return False
    arguments = ctx.params.get("arguments", {})
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, dict):
        return False
    try:
        _TOOL_INPUT_MODELS[tool].model_validate(arguments)
    except ValidationError:
        return False
    return True


def _error_result(
    *, request_id: str, audit_id: str | None, code: str, message: str
) -> CallToolResult:
    structured: dict[str, Any] = {
        "request_id": request_id,
        "audit_id": audit_id,
        "ok": False,
        "data": None,
        "warnings": [],
        "error": {
            "code": code,
            "message": message,
            "retryable": False,
        },
    }
    return CallToolResult(
        content=[
            TextContent(type="text", text=json.dumps(structured, ensure_ascii=False))
        ],
        structured_content=structured,
        is_error=True,
    )


async def _call_service(method: Any, request: Any) -> dict[str, Any]:
    principal = _current_principal()
    response = await anyio.to_thread.run_sync(partial(method, principal, request))
    if not isinstance(response, ToolEnvelope):
        raise RuntimeError("mail service returned an invalid response")
    return response.model_dump(mode="json")


def _current_principal() -> Principal:
    token = get_access_token()
    if token is None or not token.subject or not token.client_id:
        raise RuntimeError("authenticated identity is unavailable")
    return Principal(
        sub=token.subject,
        client_id=token.client_id,
        scopes=tuple(token.scopes),
    )


def _attachment_result(download: AttachmentDownload) -> CallToolResult:
    structured = download.response.model_dump(mode="json")
    content: list[TextContent | EmbeddedResource] = [
        TextContent(type="text", text=json.dumps(structured, ensure_ascii=False))
    ]
    if download.response.ok and download.response.data is not None and download.content is not None:
        metadata = download.response.data
        digest = hashlib.sha256(download.content).hexdigest()
        content.append(
            EmbeddedResource(
                type="resource",
                resource=BlobResourceContents(
                    uri=f"mail-attachment://{download.response.request_id}/{digest}",
                    mime_type=metadata.media_type,
                    blob=base64.b64encode(download.content).decode("ascii"),
                ),
            )
        )
    return CallToolResult(
        content=content,
        structured_content=structured,
        is_error=not download.response.ok,
    )
