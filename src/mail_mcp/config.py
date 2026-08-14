from __future__ import annotations

import ipaddress
from collections.abc import Mapping
from pathlib import Path
from typing import Literal, Self

from pydantic import AnyHttpUrl, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Fail-closed runtime configuration loaded from MAIL_MCP_* variables."""

    model_config = SettingsConfigDict(
        env_prefix="MAIL_MCP_",
        env_file=None,
        extra="forbid",
        case_sensitive=False,
    )

    environment: Literal["development", "test", "production"] = "production"
    host: str = "127.0.0.1"
    port: int = Field(default=8000, ge=1, le=65535)
    database_path: Path
    jwt_public_key_file: Path
    jwt_issuer: str = Field(min_length=1)
    jwt_audience: str = Field(min_length=1)
    jwt_required_scope: str = "mail:mcp"
    reference_hmac_keyring_file: Path
    audit_hmac_keyring_file: Path
    emergency_audit_file: Path
    internal_mail_domains: list[str] = Field(min_length=1)

    exchange_backend: Literal["mock", "ews"] = "mock"
    ews_endpoint: AnyHttpUrl | None = None
    ews_username: str | None = None
    ews_password: SecretStr | None = None
    ews_auth_type: Literal["ntlm", "basic"] = "ntlm"
    ews_allow_basic: bool = False
    ews_ca_bundle_file: Path | None = None
    dev_auth_enabled: bool = False
    dev_auth_token: SecretStr | None = None
    dev_auth_sub: str | None = None
    dev_auth_client_id: str | None = None

    @model_validator(mode="after")
    def validate_exchange(self) -> Self:
        self.internal_mail_domains = sorted(
            {
                domain.strip().lower().rstrip(".")
                for domain in self.internal_mail_domains
                if domain.strip()
            }
        )
        if not self.internal_mail_domains:
            raise ValueError("at least one internal mail domain is required")
        if self.exchange_backend == "ews":
            if self.ews_endpoint is None or self.ews_endpoint.scheme != "https":
                raise ValueError("EWS requires a fixed HTTPS endpoint")
            if not self.ews_username or self.ews_password is None:
                raise ValueError("EWS credentials are required")
            if self.ews_auth_type == "basic" and not self.ews_allow_basic:
                raise ValueError("Basic authentication requires explicit opt-in")
        if self.dev_auth_enabled:
            if self.environment == "production":
                raise ValueError("development authentication is forbidden in production")
            token = (
                self.dev_auth_token.get_secret_value()
                if self.dev_auth_token is not None
                else ""
            )
            if (
                len(token) < 32
                or not self.dev_auth_sub
                or not self.dev_auth_sub.strip()
                or not self.dev_auth_client_id
                or not self.dev_auth_client_id.strip()
            ):
                raise ValueError(
                    "development authentication requires a token of at least 32 characters, "
                    "a subject, and a client ID"
                )
        return self


def validate_runtime_safety(settings: Settings, environ: Mapping[str, str]) -> None:
    """Reject deployment modes that violate the SQLite single-instance contract."""

    worker_value = environ.get("WEB_CONCURRENCY", "1").strip()
    try:
        workers = int(worker_value)
    except ValueError as exc:
        raise ValueError("WEB_CONCURRENCY must be the integer 1") from exc
    if workers != 1:
        raise ValueError("SQLite V1 requires a single worker")
    if settings.dev_auth_enabled:
        try:
            is_loopback = ipaddress.ip_address(settings.host).is_loopback
        except ValueError:
            is_loopback = settings.host.lower() == "localhost"
        if not is_loopback:
            raise ValueError("development authentication is restricted to a loopback listener")
