from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from mail_mcp.security.jwt_verifier import (
    LocalDevelopmentTokenVerifier,
    Rs256TokenVerifier,
    build_auth_settings,
)

ISSUER = "https://identity.company.test"
AUDIENCE = "exchange-mail-mcp"


def claims(**overrides: object) -> dict[str, object]:
    now = datetime.now(UTC)
    values: dict[str, object] = {
        "iss": ISSUER,
        "aud": AUDIENCE,
        "sub": "employee-1001",
        "client_id": "mail-agent",
        "scope": "openid mail:mcp",
        "iat": now,
        "nbf": now - timedelta(seconds=1),
        "exp": now + timedelta(minutes=5),
    }
    values.update(overrides)
    return values


def make_verifier(public_path: Path) -> Rs256TokenVerifier:
    return Rs256TokenVerifier(
        public_key_file=public_path,
        issuer=ISSUER,
        audience=AUDIENCE,
    )


@pytest.mark.asyncio
async def test_verifier_returns_mcp_access_token_for_valid_rs256(
    rsa_key_files: tuple[Path, Path],
) -> None:
    private_path, public_path = rsa_key_files
    token = jwt.encode(claims(), private_path.read_bytes(), algorithm="RS256")

    access = await make_verifier(public_path).verify_token(token)

    assert access is not None
    assert access.subject == "employee-1001"
    assert access.client_id == "mail-agent"
    assert access.scopes == ["openid", "mail:mcp"]
    assert access.claims is not None
    assert access.claims["aud"] == AUDIENCE


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "claim_override",
    [
        {"iss": "https://attacker.invalid"},
        {"aud": "another-service"},
        {"exp": datetime.now(UTC) - timedelta(seconds=1)},
        {"nbf": datetime.now(UTC) + timedelta(minutes=5)},
        {"sub": None},
        {"client_id": None},
    ],
)
async def test_verifier_rejects_invalid_or_missing_required_claims(
    rsa_key_files: tuple[Path, Path], claim_override: dict[str, object]
) -> None:
    private_path, public_path = rsa_key_files
    token = jwt.encode(claims(**claim_override), private_path.read_bytes(), algorithm="RS256")

    assert await make_verifier(public_path).verify_token(token) is None


@pytest.mark.asyncio
async def test_verifier_rejects_none_and_hs256_algorithm_confusion(
    rsa_key_files: tuple[Path, Path],
) -> None:
    _, public_path = rsa_key_files
    none_token = jwt.encode(claims(), key="", algorithm="none")
    public_der = serialization.load_pem_public_key(public_path.read_bytes()).public_bytes(
        serialization.Encoding.DER,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    hs_token = jwt.encode(claims(), key=public_der, algorithm="HS256")
    verifier = make_verifier(public_path)

    assert await verifier.verify_token(none_token) is None
    assert await verifier.verify_token(hs_token) is None


@pytest.mark.asyncio
async def test_missing_scope_is_left_for_mcp_required_scope_middleware(
    rsa_key_files: tuple[Path, Path],
) -> None:
    private_path, public_path = rsa_key_files
    token = jwt.encode(claims(scope="openid"), private_path.read_bytes(), algorithm="RS256")

    access = await make_verifier(public_path).verify_token(token)

    assert access is not None
    assert access.scopes == ["openid"]
    assert build_auth_settings(ISSUER, AUDIENCE, "mail:mcp").required_scopes == ["mail:mcp"]


def test_verifier_rejects_non_rsa_public_key(tmp_path: Path) -> None:
    ec_key = ec.generate_private_key(ec.SECP256R1())
    public_path = tmp_path / "ec-public.pem"
    public_path.write_bytes(
        ec_key.public_key().public_bytes(
            serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
    )

    with pytest.raises(ValueError, match="RSA"):
        make_verifier(public_path)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "claim_override",
    [
        {"sub": ""},
        {"client_id": ""},
        {"scope": 123},
        {"scope": ["mail:mcp", 123]},
    ],
)
async def test_verifier_rejects_empty_identity_and_malformed_scope(
    rsa_key_files: tuple[Path, Path], claim_override: dict[str, object]
) -> None:
    private_path, public_path = rsa_key_files
    token = jwt.encode(claims(**claim_override), private_path.read_bytes(), algorithm="RS256")

    assert await make_verifier(public_path).verify_token(token) is None


@pytest.mark.asyncio
async def test_local_development_verifier_requires_exact_token() -> None:
    verifier = LocalDevelopmentTokenVerifier(
        token="local-development-token-value-12345",
        subject="developer-1",
        client_id="local-agent",
        required_scope="mail:mcp",
    )

    access = await verifier.verify_token("local-development-token-value-12345")

    assert access is not None
    assert access.subject == "developer-1"
    assert access.client_id == "local-agent"
    assert access.scopes == ["mail:mcp"]
    assert access.claims == {"auth_mode": "local-development"}
    assert await verifier.verify_token("local-development-token-value-1234X") is None
