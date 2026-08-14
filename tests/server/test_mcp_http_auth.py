from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import httpx2
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.server.auth.provider import AccessToken
from starlette.testclient import TestClient

from mail_mcp.domain.models import ToolEnvelope
from mail_mcp.server import build_mcp_server


class _Service:
    def mail_list(self, principal: Any, request: Any) -> ToolEnvelope[dict[str, str]]:
        return ToolEnvelope[dict[str, str]](
            request_id="request-1",
            audit_id="audit-1",
            ok=True,
            data={"sub": principal.sub, "mailbox": request.mailbox},
        )


class _FailingService(_Service):
    def mail_list(self, principal: Any, request: Any) -> ToolEnvelope[dict[str, str]]:
        raise RuntimeError("database-password-must-not-leak")


class _Verifier:
    async def verify_token(self, token: str) -> AccessToken | None:
        if token.startswith("valid-"):
            scopes = ["mail:mcp"] if token.split("-") == ["valid", "scope"] else ["openid"]
            return AccessToken(
                token=token,
                client_id="mail-agent",
                subject="employee-1001",
                scopes=scopes,
                expires_at=int(datetime(2030, 1, 1, tzinfo=UTC).timestamp()),
            )
        return None


class _Audit:
    def __init__(self) -> None:
        self.events: list[Any] = []

    def append(self, event: Any) -> str:
        self.events.append(event)
        return str(event.event_id)


def test_streamable_http_returns_401_for_missing_or_invalid_token() -> None:
    server = build_mcp_server(
        _Service(),
        token_verifier=_Verifier(),
        issuer="https://identity.company.test",
        audience="https://mail-mcp.company.test",
        required_scope="mail:mcp",
    )
    app = server.streamable_http_app(stateless_http=True, json_response=True)

    with TestClient(app) as client:
        missing = client.post("/mcp", json={})
        invalid = client.post(
            "/mcp",
            json={},
            headers={"Authorization": "Bearer invalid-super-secret-token"},
        )

    assert missing.status_code == 401
    assert invalid.status_code == 401
    assert "invalid-super-secret-token" not in invalid.text


def test_streamable_http_returns_403_for_valid_token_without_scope() -> None:
    server = build_mcp_server(
        _Service(),
        token_verifier=_Verifier(),
        issuer="https://identity.company.test",
        audience="https://mail-mcp.company.test",
        required_scope="mail:mcp",
    )
    app = server.streamable_http_app(stateless_http=True, json_response=True)

    with TestClient(app) as client:
        response = client.post(
            "/mcp",
            json={},
            headers={"Authorization": "Bearer valid-no-scope"},
        )

    assert response.status_code == 403


@pytest.mark.asyncio
async def test_real_mcp_http_client_carries_authenticated_principal_to_tool() -> None:
    server = build_mcp_server(
        _Service(),
        token_verifier=_Verifier(),
        issuer="https://identity.company.test",
        audience="https://mail-mcp.company.test",
        required_scope="mail:mcp",
    )
    app = server.streamable_http_app(stateless_http=True, json_response=True)
    transport = httpx2.ASGITransport(app=app)
    async with app.router.lifespan_context(app), httpx2.AsyncClient(
        transport=transport,
        base_url="http://127.0.0.1:8000",
        headers={"Authorization": "Bearer valid-scope"},
    ) as http_client, streamable_http_client(
        "http://127.0.0.1:8000/mcp",
        http_client=http_client,
        terminate_on_close=False,
    ) as streams, ClientSession(*streams) as session:
        await session.initialize()
        result = await session.call_tool(
            "mail_list", {"mailbox": "user@company.com"}
        )

    assert result.is_error is False
    assert result.structured_content is not None
    assert result.structured_content["data"] == {
        "sub": "employee-1001",
        "mailbox": "user@company.com",
    }


@pytest.mark.asyncio
async def test_authenticated_tool_validation_failure_is_audited_without_arguments() -> None:
    audit = _Audit()
    server = build_mcp_server(
        _Service(),
        token_verifier=_Verifier(),
        issuer="https://identity.company.test",
        audience="https://mail-mcp.company.test",
        required_scope="mail:mcp",
        validation_audit=audit,
    )
    app = server.streamable_http_app(stateless_http=True, json_response=True)
    transport = httpx2.ASGITransport(app=app)
    async with app.router.lifespan_context(app), httpx2.AsyncClient(
        transport=transport,
        base_url="http://127.0.0.1:8000",
        headers={"Authorization": "Bearer valid-scope"},
    ) as http_client, streamable_http_client(
        "http://127.0.0.1:8000/mcp",
        http_client=http_client,
        terminate_on_close=False,
    ) as streams, ClientSession(*streams) as session:
        await session.initialize()
        result = await session.call_tool(
            "mail_send",
            {
                "to": ["victim@company.test\r\nBcc: attacker@external.test"],
                "subject": "must-not-enter-audit",
                "body_text": "must-not-enter-audit-either",
                "idempotency_key": "invalid-0001",
            },
        )

    assert result.is_error is True
    assert [(event.tool, event.phase) for event in audit.events] == [
        ("mail_send", "RECEIVED"),
        ("mail_send", "DENIED"),
    ]
    serialized = " ".join(str(event) for event in audit.events)
    assert "must-not-enter-audit" not in serialized
    assert "must-not-enter-audit" not in str(result)
    assert all(event.client_id == "mail-agent" for event in audit.events)
    assert all(event.user_sub == "employee-1001" for event in audit.events)


@pytest.mark.asyncio
async def test_internal_tool_failure_is_not_mislabeled_or_exposed() -> None:
    audit = _Audit()
    server = build_mcp_server(
        _FailingService(),
        token_verifier=_Verifier(),
        issuer="https://identity.company.test",
        audience="https://mail-mcp.company.test",
        required_scope="mail:mcp",
        validation_audit=audit,
    )
    app = server.streamable_http_app(stateless_http=True, json_response=True)
    transport = httpx2.ASGITransport(app=app)
    async with app.router.lifespan_context(app), httpx2.AsyncClient(
        transport=transport,
        base_url="http://127.0.0.1:8000",
        headers={"Authorization": "Bearer valid-scope"},
    ) as http_client, streamable_http_client(
        "http://127.0.0.1:8000/mcp",
        http_client=http_client,
        terminate_on_close=False,
    ) as streams, ClientSession(*streams) as session:
        await session.initialize()
        result = await session.call_tool("mail_list", {})

    assert result.is_error is True
    assert result.structured_content is not None
    assert result.structured_content["error"]["code"] == "INTERNAL_ERROR"
    assert "database-password-must-not-leak" not in str(result)
    assert [(event.tool, event.phase) for event in audit.events] == [
        ("mail_list", "RECEIVED"),
        ("mail_list", "FAILED"),
    ]
    assert audit.events[-1].reason_code == "INTERNAL_ERROR"
    assert "database-password-must-not-leak" not in " ".join(
        str(event) for event in audit.events
    )
