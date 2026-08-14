from __future__ import annotations

from dataclasses import dataclass

from mcp.server import MCPServer
from mcp.server.auth.provider import TokenVerifier

from mail_mcp.adapters.ews import EwsAdapter, ExchangelibAccountProvider
from mail_mcp.adapters.mock import MockExchangeAdapter
from mail_mcp.config import Settings
from mail_mcp.domain.authorization import AuthorizationService
from mail_mcp.domain.exchange import ExchangePort
from mail_mcp.domain.mail_service import MailService
from mail_mcp.security.jwt_verifier import (
    LocalDevelopmentTokenVerifier,
    Rs256TokenVerifier,
)
from mail_mcp.security.keyring import HmacKeyring
from mail_mcp.security.references import ReferenceSigner
from mail_mcp.server import build_mcp_server
from mail_mcp.storage.audit import AuditStore, EmergencyAuditStore
from mail_mcp.storage.database import Database
from mail_mcp.storage.write_gate import WriteGate


@dataclass(frozen=True)
class Runtime:
    settings: Settings
    database: Database
    exchange: ExchangePort
    audit: AuditStore
    emergency: EmergencyAuditStore
    service: MailService
    server: MCPServer[object]


def build_runtime(settings: Settings) -> Runtime:
    """Construct the runtime without opening a listening socket or calling EWS."""

    database = Database(settings.database_path)
    database.migrate()

    reference_keyring = HmacKeyring.load(settings.reference_hmac_keyring_file)
    audit_keyring = HmacKeyring.load(settings.audit_hmac_keyring_file)
    audit = AuditStore(database, audit_keyring)
    emergency = EmergencyAuditStore(settings.emergency_audit_file, audit_keyring)

    exchange: ExchangePort
    if settings.exchange_backend == "mock":
        mock_exchange = MockExchangeAdapter()
        for mailbox in _active_managed_mailboxes(database):
            mock_exchange.seed_demo_mailbox(mailbox)
        exchange = mock_exchange
    else:
        assert settings.ews_endpoint is not None
        assert settings.ews_username is not None
        assert settings.ews_password is not None
        provider = ExchangelibAccountProvider(
            service_endpoint=str(settings.ews_endpoint),
            username=settings.ews_username,
            password=settings.ews_password.get_secret_value(),
            auth_type=settings.ews_auth_type,
            allow_basic=settings.ews_allow_basic,
            ca_bundle_file=settings.ews_ca_bundle_file,
        )
        exchange = EwsAdapter(provider)

    authorization = AuthorizationService(database)
    service = MailService(
        authorization=authorization,
        exchange=exchange,
        references=ReferenceSigner(reference_keyring),
        audit=audit,
        write_gate=WriteGate(database, audit),
        emergency=emergency,
        internal_domains=set(settings.internal_mail_domains),
    )
    token_verifier: TokenVerifier
    if settings.dev_auth_enabled:
        assert settings.dev_auth_token is not None
        assert settings.dev_auth_sub is not None
        assert settings.dev_auth_client_id is not None
        token_verifier = LocalDevelopmentTokenVerifier(
            token=settings.dev_auth_token.get_secret_value(),
            subject=settings.dev_auth_sub,
            client_id=settings.dev_auth_client_id,
            required_scope=settings.jwt_required_scope,
        )
    else:
        token_verifier = Rs256TokenVerifier(
            public_key_file=settings.jwt_public_key_file,
            issuer=settings.jwt_issuer,
            audience=settings.jwt_audience,
        )
    server = build_mcp_server(
        service,
        token_verifier=token_verifier,
        issuer=settings.jwt_issuer,
        audience=settings.jwt_audience,
        required_scope=settings.jwt_required_scope,
        validation_audit=audit,
    )
    return Runtime(
        settings=settings,
        database=database,
        exchange=exchange,
        audit=audit,
        emergency=emergency,
        service=service,
        server=server,
    )


def _active_managed_mailboxes(database: Database) -> tuple[str, ...]:
    with database.connect() as connection:
        rows = connection.execute(
            """SELECT super_mailbox AS mailbox
               FROM applications
               WHERE active = 1
               UNION
               SELECT m.mailbox
               FROM memberships AS m
               JOIN applications AS a ON a.id = m.application_id
               WHERE a.active = 1 AND m.active = 1 AND m.role = 'USER'
               ORDER BY mailbox"""
        ).fetchall()
    return tuple(str(row["mailbox"]) for row in rows)
