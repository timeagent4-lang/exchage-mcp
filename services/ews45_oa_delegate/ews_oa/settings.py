"""Explicit configuration boundary; request arguments cannot select an account."""

import os
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator

from ewsmcp.config import Settings

from .identity import Identity
from .oa_protocol import _load_settings


class MailboxSettings(Settings):
    # The imported Settings normally reads EWS_* and .env; the adapter must not.
    ews_password: str | None = Field(default=None, repr=False, exclude=True)
    send_confirm_secret: str | None = Field(default=None, repr=False, exclude=True)

    @classmethod
    def settings_customise_sources(
        cls, settings_cls, init_settings, env_settings, dotenv_settings, file_secret_settings
    ):
        return (init_settings,)


class ServiceSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    service_user: str = Field(min_length=1, repr=False)
    service_password: SecretStr = Field(min_length=1, repr=False)
    server_url: str
    oa_timeout: int = Field(gt=0)
    data_dir: Path
    host: str = "127.0.0.1"
    port: int = Field(default=7805, ge=1, le=65535)
    allowed_hosts: str = "127.0.0.1:*,localhost:*"
    allowed_origins: str = "http://127.0.0.1:*,http://localhost:*"
    max_sessions: int = Field(default=32, ge=1, le=256)
    ews_timeout: int = Field(default=300, gt=0)
    tool_timeout: int = Field(default=420, gt=0)
    timezone: str = "Asia/Shanghai"
    send_enabled: bool = False
    cache_enabled: bool = False
    cache_folders: str = "inbox,sent"
    cache_window_days: int = Field(default=365, ge=1, le=3650)
    cache_refresh_seconds: int = Field(default=120, ge=30, le=240)
    cache_max_items: int = Field(default=2000, ge=1, le=10000)
    insecure_skip_verify: bool = False
    max_contexts: int = Field(default=16, ge=1, le=128)
    max_workers: int = Field(default=4, ge=1, le=16)
    max_pending: int = Field(default=32, ge=1, le=256)
    idle_seconds: int = Field(default=900, ge=1)
    confirm_ttl: int = Field(default=600, ge=1, le=3600)
    recipient_allowlist: str = ""
    recipient_denylist: str = ""
    max_sends_per_hour: int = Field(default=10, ge=1)
    max_writes_per_minute: int = Field(default=60, ge=1)

    @model_validator(mode="after")
    def validate_config(self):
        url = urlsplit(self.server_url)
        if url.scheme not in ("https", "http") or not url.hostname or url.username or url.password:
            raise ValueError("Invalid Exchange endpoint")
        if self.tool_timeout <= self.ews_timeout:
            raise ValueError("Tool timeout must exceed EWS timeout")
        if not self.data_dir.is_absolute():
            raise ValueError("Data directory must be absolute")
        if "*" in self.allowed_hosts.split(",") or "*" in self.allowed_origins.split(","):
            raise ValueError("Unrestricted hosts/origins prohibited")
        # Reuse upstream cloud-sync guard without reading environment settings.
        self.for_mailbox(Identity("config-probe", "config-probe", "probe@example.com"))
        from zoneinfo import ZoneInfo

        ZoneInfo(self.timezone)
        allowed = {"inbox", "sent", "drafts", "trash", "calendar", "tasks"}
        if not set(self.cache_folders.split(",")) <= allowed:
            raise ValueError("Unsupported cache folder")
        return self

    @classmethod
    def from_env(cls):
        oa = _load_settings()
        env = os.environ
        server = (env.get("OUTLOOK_SERVER") or env.get("outlook_host") or "").strip()
        if server and "://" not in server:
            server = "https://" + server.rstrip("/") + "/EWS/Exchange.asmx"
        values = dict(
            service_user=env.get("OUTLOOK_ADMIN_LANDID", "").strip(),
            service_password=env.get("OUTLOOK_ADMIN_PASSWORD", ""),
            server_url=server,
            oa_timeout=oa["OA_TIMEOUT"],
            data_dir=Path(env.get("EWS_OA_DATA_DIR", str(Path.cwd() / "data"))).resolve(),
        )
        mapping = {
            "host": "HOST",
            "port": "PORT",
            "tool_timeout": "TOOL_TIMEOUT",
            "timezone": "TIMEZONE",
            "send_enabled": "SEND_ENABLED",
            "cache_enabled": "CACHE_ENABLED",
            "cache_folders": "CACHE_FOLDERS",
            "insecure_skip_verify": "INSECURE_SKIP_VERIFY",
            "max_contexts": "MAX_CONTEXTS",
            "max_workers": "MAX_WORKERS",
            "max_pending": "MAX_PENDING",
            "idle_seconds": "IDLE_SECONDS",
            "confirm_ttl": "CONFIRM_TTL",
            "recipient_allowlist": "RECIPIENT_ALLOWLIST",
            "recipient_denylist": "RECIPIENT_DENYLIST",
            "max_sends_per_hour": "MAX_SENDS_PER_HOUR",
            "max_writes_per_minute": "MAX_WRITES_PER_MINUTE",
        }
        mapping.update(
            cache_window_days="CACHE_WINDOW_DAYS",
            cache_refresh_seconds="CACHE_REFRESH_SECONDS",
            cache_max_items="CACHE_MAX_ITEMS",
            allowed_hosts="ALLOWED_HOSTS",
            allowed_origins="ALLOWED_ORIGINS",
            max_sessions="MAX_SESSIONS",
        )
        for key, suffix in mapping.items():
            value = env.get("EWS_OA_" + suffix)
            if value is not None:
                values[key] = value
        if "OUTLOOK_EWS_TIMEOUT" in env:
            values["ews_timeout"] = env["OUTLOOK_EWS_TIMEOUT"]
        return cls(**values)

    def for_mailbox(self, identity: Identity) -> MailboxSettings:
        return MailboxSettings(
            _env_file=None,
            ews_server_url=self.server_url,
            ews_email=identity.email,
            ews_username=self.service_user,
            ews_password=self.service_password.get_secret_value(),
            ews_tz=self.timezone,
            request_timeout=self.ews_timeout,
            ews_insecure_skip_verify=self.insecure_skip_verify,
            ews_capability_tier="full",
            send_enabled=self.send_enabled,
            ews_cache_enabled=self.cache_enabled,
            ews_cache_folders=self.cache_folders,
            ews_semantic_index="none",
            ews_cache_window_days=self.cache_window_days,
            data_dir=str(self.data_dir / identity.mailbox_key),
            confirm_ttl_seconds=self.confirm_ttl,
            ews_retry_max_wait_seconds=0,
            ews_max_concurrency=self.max_workers,
            body_max_chars=20000,
            ews_recipient_allowlist=self.recipient_allowlist,
            ews_recipient_denylist=self.recipient_denylist,
            ews_max_sends_per_hour=self.max_sends_per_hour,
        )
