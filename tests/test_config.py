from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from mail_mcp.config import Settings, validate_runtime_safety


def valid_settings(tmp_path: Path, **overrides: object) -> dict[str, object]:
    values: dict[str, object] = {
        "database_path": tmp_path / "mail-mcp.db",
        "jwt_public_key_file": tmp_path / "jwt.pem",
        "jwt_issuer": "https://identity.company.test",
        "jwt_audience": "exchange-mail-mcp",
        "reference_hmac_keyring_file": tmp_path / "reference-keys.json",
        "audit_hmac_keyring_file": tmp_path / "audit-keys.json",
        "emergency_audit_file": tmp_path / "emergency.jsonl",
        "internal_mail_domains": ["company.test"],
        "exchange_backend": "mock",
    }
    values.update(overrides)
    return values


def test_settings_reject_unknown_direct_input(tmp_path: Path) -> None:
    with pytest.raises(ValidationError):
        Settings(**valid_settings(tmp_path), made_up_secret="must-not-be-ignored")


def test_ews_requires_https_and_credentials(tmp_path: Path) -> None:
    with pytest.raises(ValidationError):
        Settings(
            **valid_settings(
                tmp_path,
                exchange_backend="ews",
                ews_endpoint="http://mail.company.test/EWS/Exchange.asmx",
                ews_username="svc",
                ews_password="secret",
            )
        )

    with pytest.raises(ValidationError):
        Settings(
            **valid_settings(
                tmp_path,
                exchange_backend="ews",
                ews_endpoint="https://mail.company.test/EWS/Exchange.asmx",
            )
        )


def test_basic_auth_requires_explicit_opt_in(tmp_path: Path) -> None:
    with pytest.raises(ValidationError):
        Settings(
            **valid_settings(
                tmp_path,
                exchange_backend="ews",
                ews_endpoint="https://mail.company.test/EWS/Exchange.asmx",
                ews_username="svc",
                ews_password="secret",
                ews_auth_type="basic",
            )
        )

    settings = Settings(
        **valid_settings(
            tmp_path,
            exchange_backend="ews",
            ews_endpoint="https://mail.company.test/EWS/Exchange.asmx",
            ews_username="svc",
            ews_password="secret",
            ews_auth_type="basic",
            ews_allow_basic=True,
        )
    )
    assert settings.ews_auth_type == "basic"


def test_dev_auth_is_restricted_to_loopback(tmp_path: Path) -> None:
    settings = Settings(
        **valid_settings(
            tmp_path,
            environment="development",
            dev_auth_enabled=True,
            dev_auth_token="a" * 32,
            dev_auth_sub="developer-1",
            dev_auth_client_id="local-agent",
            host="0.0.0.0",
        )
    )
    with pytest.raises(ValueError, match="loopback"):
        validate_runtime_safety(settings, {})


def test_dev_auth_requires_explicit_identity_and_strong_token(tmp_path: Path) -> None:
    with pytest.raises(ValidationError, match="development authentication"):
        Settings(
            **valid_settings(
                tmp_path,
                environment="development",
                dev_auth_enabled=True,
            )
        )


def test_dev_auth_is_forbidden_in_production(tmp_path: Path) -> None:
    with pytest.raises(ValidationError, match="production"):
        Settings(
            **valid_settings(
                tmp_path,
                dev_auth_enabled=True,
                dev_auth_token="a" * 32,
                dev_auth_sub="developer-1",
                dev_auth_client_id="local-agent",
            )
        )


def test_runtime_rejects_multiple_web_workers(tmp_path: Path) -> None:
    settings = Settings(**valid_settings(tmp_path))
    with pytest.raises(ValueError, match="single worker"):
        validate_runtime_safety(settings, {"WEB_CONCURRENCY": "2"})

    validate_runtime_safety(settings, {"WEB_CONCURRENCY": "1"})
