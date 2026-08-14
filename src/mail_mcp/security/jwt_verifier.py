from __future__ import annotations

import hmac
from pathlib import Path
from typing import Any

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicKey
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from pydantic import AnyHttpUrl


class Rs256TokenVerifier:
    """Offline RS256 verifier compatible with the MCP SDK TokenVerifier protocol."""

    def __init__(self, *, public_key_file: Path, issuer: str, audience: str) -> None:
        public_key = serialization.load_pem_public_key(public_key_file.read_bytes())
        if not isinstance(public_key, RSAPublicKey):
            raise ValueError("JWT public key must be an RSA public key")
        self._public_key = public_key
        self._issuer = issuer
        self._audience = audience

    async def verify_token(self, token: str) -> AccessToken | None:
        try:
            claims = jwt.decode(
                token,
                self._public_key,
                algorithms=["RS256"],
                issuer=self._issuer,
                audience=self._audience,
                options={
                    "require": ["iss", "aud", "exp", "nbf", "sub", "client_id"],
                    "verify_signature": True,
                    "verify_exp": True,
                    "verify_nbf": True,
                    "verify_iss": True,
                    "verify_aud": True,
                },
            )
            subject = claims["sub"]
            client_id = claims["client_id"]
            if not isinstance(subject, str) or not subject.strip():
                return None
            if not isinstance(client_id, str) or not client_id.strip():
                return None
            scopes = _parse_scopes(claims.get("scope", []))
            if scopes is None:
                return None
            expires_at = _integer_claim(claims.get("exp"))
            if expires_at is None:
                return None
            return AccessToken(
                token=token,
                client_id=client_id,
                subject=subject,
                scopes=scopes,
                expires_at=expires_at,
                claims=dict(claims),
            )
        except (jwt.PyJWTError, KeyError, TypeError, ValueError):
            return None


class LocalDevelopmentTokenVerifier:
    """Exact-token verifier for loopback-only development and tests."""

    def __init__(
        self,
        *,
        token: str,
        subject: str,
        client_id: str,
        required_scope: str,
    ) -> None:
        self._token = token
        self._subject = subject
        self._client_id = client_id
        self._required_scope = required_scope

    async def verify_token(self, token: str) -> AccessToken | None:
        if not hmac.compare_digest(token, self._token):
            return None
        return AccessToken(
            token=token,
            client_id=self._client_id,
            subject=self._subject,
            scopes=[self._required_scope],
            expires_at=None,
            claims={"auth_mode": "local-development"},
        )


def _parse_scopes(value: Any) -> list[str] | None:
    if isinstance(value, str):
        return [scope for scope in value.split() if scope]
    if isinstance(value, list) and all(isinstance(scope, str) for scope in value):
        return [scope for scope in value if scope]
    return None


def _integer_claim(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return int(value)


def build_auth_settings(issuer: str, audience: str, required_scope: str) -> AuthSettings:
    """Build MCP-native resource server settings with middleware scope enforcement."""

    resource_url = audience if "://" in audience else f"https://{audience}"
    return AuthSettings(
        issuer_url=AnyHttpUrl(issuer),
        resource_server_url=AnyHttpUrl(resource_url),
        required_scopes=[required_scope],
    )
