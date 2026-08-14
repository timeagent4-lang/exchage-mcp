from __future__ import annotations

import base64
from datetime import UTC, datetime
from typing import Any

import pytest
from mcp.server.auth.middleware.auth_context import auth_context_var
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.server.auth.provider import AccessToken
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import CallToolResult

from mail_mcp.domain.authorization import Principal
from mail_mcp.domain.mail_service import AttachmentDownload
from mail_mcp.domain.models import AttachmentMetadata, ToolEnvelope
from mail_mcp.server import build_mcp_server


class _Service:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Principal, Any]] = []

    def _result(self, name: str, principal: Principal, request: Any) -> ToolEnvelope[Any]:
        self.calls.append((name, principal, request))
        return ToolEnvelope[Any](
            request_id="request-1",
            audit_id="audit-1",
            ok=True,
            data={"tool": name},
        )

    def mail_list(self, principal: Principal, request: Any) -> ToolEnvelope[Any]:
        return self._result("mail_list", principal, request)

    def mail_search(self, principal: Principal, request: Any) -> ToolEnvelope[Any]:
        return self._result("mail_search", principal, request)

    def mail_get(self, principal: Principal, request: Any) -> ToolEnvelope[Any]:
        return self._result("mail_get", principal, request)

    def mail_list_folders(self, principal: Principal, request: Any) -> ToolEnvelope[Any]:
        return self._result("mail_list_folders", principal, request)

    def mail_get_attachment(
        self, principal: Principal, request: Any
    ) -> AttachmentDownload:
        self.calls.append(("mail_get_attachment", principal, request))
        metadata = AttachmentMetadata(
            attachment_ref=request.attachment_ref,
            filename="report.pdf",
            media_type="application/pdf",
            size=3,
            sha256="hash",
        )
        return AttachmentDownload(
            ToolEnvelope[AttachmentMetadata](
                request_id="request-1",
                audit_id="audit-1",
                ok=True,
                data=metadata,
            ),
            b"pdf",
        )

    def mail_send(self, principal: Principal, request: Any) -> ToolEnvelope[Any]:
        return self._result("mail_send", principal, request)

    def mail_reply(self, principal: Principal, request: Any) -> ToolEnvelope[Any]:
        return self._result("mail_reply", principal, request)


class _Verifier:
    async def verify_token(self, _token: str) -> AccessToken | None:
        return None


def _access_token(scopes: list[str] | None = None) -> AccessToken:
    return AccessToken(
        token="opaque-test-token",
        client_id="mail-agent",
        subject="employee-1001",
        scopes=scopes or ["mail:mcp"],
        expires_at=int(datetime(2030, 1, 1, tzinfo=UTC).timestamp()),
        claims={"iss": "https://identity.company.test"},
    )


@pytest.mark.asyncio
async def test_server_registers_exact_tool_contract_and_annotations() -> None:
    server = build_mcp_server(
        _Service(),
        token_verifier=_Verifier(),
        issuer="https://identity.company.test",
        audience="https://mail-mcp.company.test",
        required_scope="mail:mcp",
    )

    tools = {tool.name: tool for tool in await server.list_tools()}

    assert set(tools) == {
        "mail_list",
        "mail_search",
        "mail_get",
        "mail_get_attachment",
        "mail_list_folders",
        "mail_send",
        "mail_reply",
    }
    assert tools["mail_list"].annotations is not None
    assert tools["mail_list"].annotations.read_only_hint is True
    assert tools["mail_send"].annotations is not None
    assert tools["mail_send"].annotations.read_only_hint is False
    send_properties = tools["mail_send"].input_schema["properties"]
    assert set(send_properties) == {
        "to",
        "cc",
        "bcc",
        "subject",
        "body_text",
        "idempotency_key",
    }
    assert "mailbox" not in send_properties
    assert "from" not in send_properties
    assert "attachments" not in send_properties
    assert "html" not in send_properties
    assert tools["mail_list"].input_schema["properties"]["page_size"] == {
        "default": 20,
        "maximum": 50,
        "minimum": 1,
        "title": "Page Size",
        "type": "integer",
    }
    assert send_properties["subject"]["maxLength"] == 998
    assert send_properties["body_text"]["maxLength"] == 100_000
    assert send_properties["idempotency_key"]["minLength"] == 8
    assert set(tools["mail_send"].input_schema["required"]) == {
        "to",
        "subject",
        "body_text",
        "idempotency_key",
    }


@pytest.mark.asyncio
async def test_tool_identity_comes_only_from_mcp_auth_context() -> None:
    service = _Service()
    server = build_mcp_server(
        service,
        token_verifier=_Verifier(),
        issuer="https://identity.company.test",
        audience="https://mail-mcp.company.test",
        required_scope="mail:mcp",
    )
    context_token = auth_context_var.set(AuthenticatedUser(_access_token()))
    try:
        result = await server.call_tool(
            "mail_list", {"mailbox": "user@company.com", "page_size": 5}
        )
    finally:
        auth_context_var.reset(context_token)

    assert isinstance(result, CallToolResult)
    assert result.is_error is False
    name, principal, request = service.calls[0]
    assert name == "mail_list"
    assert principal == Principal(
        sub="employee-1001", client_id="mail-agent", scopes=("mail:mcp",)
    )
    assert request.mailbox == "user@company.com"
    assert request.page_size == 5


@pytest.mark.asyncio
async def test_attachment_is_an_embedded_blob_not_base64_in_structured_json() -> None:
    service = _Service()
    server = build_mcp_server(
        service,
        token_verifier=_Verifier(),
        issuer="https://identity.company.test",
        audience="https://mail-mcp.company.test",
        required_scope="mail:mcp",
    )
    context_token = auth_context_var.set(AuthenticatedUser(_access_token()))
    try:
        result = await server.call_tool(
            "mail_get_attachment",
            {"message_ref": "message-ref", "attachment_ref": "attachment-ref"},
        )
    finally:
        auth_context_var.reset(context_token)

    assert isinstance(result, CallToolResult)
    assert result.structured_content is not None
    assert "cGRm" not in str(result.structured_content)
    resources = [item for item in result.content if item.type == "resource"]
    assert len(resources) == 1
    resource = resources[0].resource
    assert resource.mime_type == "application/pdf"
    assert base64.b64decode(resource.blob) == b"pdf"


@pytest.mark.asyncio
async def test_all_remaining_tools_forward_validated_inputs() -> None:
    service = _Service()
    server = build_mcp_server(
        service,
        token_verifier=_Verifier(),
        issuer="https://identity.company.test",
        audience="https://mail-mcp.company.test",
        required_scope="mail:mcp",
    )
    context_token = auth_context_var.set(AuthenticatedUser(_access_token()))
    try:
        calls = (
            (
                "mail_search",
                {"mailbox": "user@company.com", "text": "urgent", "page_size": 10},
            ),
            ("mail_get", {"message_ref": "message-ref"}),
            ("mail_list_folders", {"mailbox": "user@company.com"}),
            (
                "mail_send",
                {
                    "to": ["dest@example.net"],
                    "subject": "Subject",
                    "body_text": "Body",
                    "idempotency_key": "send-key-123",
                },
            ),
            (
                "mail_reply",
                {
                    "message_ref": "message-ref",
                    "mode": "sender",
                    "body_text": "Reply",
                    "idempotency_key": "reply-key-123",
                },
            ),
        )
        results = [await server.call_tool(name, arguments) for name, arguments in calls]
    finally:
        auth_context_var.reset(context_token)

    assert all(isinstance(result, CallToolResult) for result in results)
    assert [name for name, _, _ in service.calls] == [name for name, _ in calls]
    assert service.calls[0][2].text == "urgent"
    assert service.calls[3][2].to == ("dest@example.net",)
    assert service.calls[4][2].mode == "sender"


@pytest.mark.asyncio
async def test_direct_tool_call_without_authenticated_context_fails_closed() -> None:
    server = build_mcp_server(
        _Service(),
        token_verifier=_Verifier(),
        issuer="https://identity.company.test",
        audience="https://mail-mcp.company.test",
        required_scope="mail:mcp",
    )

    with pytest.raises(ToolError, match="authenticated identity is unavailable"):
        await server.call_tool("mail_get", {"message_ref": "message-ref"})
