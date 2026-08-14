from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from mail_mcp.storage.database import Database


class PermissionDenied(RuntimeError):
    code = "PERMISSION_DENIED"
    retryable = False


@dataclass(frozen=True)
class Principal:
    sub: str
    client_id: str
    scopes: tuple[str, ...]


@dataclass(frozen=True)
class MailboxAuthorization:
    application_id: str
    client_id: str
    user_sub: str
    role: Literal["ADMIN", "USER"]
    target_mailbox: str
    sender_mailbox: str
    super_mailbox: str
    native_reply: bool = False


@dataclass(frozen=True)
class _Membership:
    application_id: str
    client_id: str
    user_sub: str
    role: Literal["ADMIN", "USER"]
    mailbox: str | None
    super_mailbox: str


class AuthorizationService:
    def __init__(self, database: Database) -> None:
        self._database = database

    def authorize_read(
        self, principal: Principal, *, requested_mailbox: str | None
    ) -> MailboxAuthorization:
        membership = self._load_membership(principal)
        if membership.role == "USER":
            if membership.mailbox is None:
                raise PermissionDenied("user mailbox is not configured")
            own_mailbox = _normalize_mailbox(membership.mailbox)
            requested = own_mailbox if requested_mailbox is None else _normalize_mailbox(
                requested_mailbox
            )
            if requested != own_mailbox:
                raise PermissionDenied("user may access only their own mailbox")
            return _authorization(membership, requested, own_mailbox)

        super_mailbox = _normalize_mailbox(membership.super_mailbox)
        requested = super_mailbox if requested_mailbox is None else _normalize_mailbox(
            requested_mailbox
        )
        if requested != super_mailbox and not self._is_active_user_mailbox(
            membership.application_id, requested
        ):
            raise PermissionDenied("mailbox is not managed by this application")
        return _authorization(membership, requested, super_mailbox)

    def authorize_send(self, principal: Principal) -> MailboxAuthorization:
        membership = self._load_membership(principal)
        if membership.role == "USER":
            if membership.mailbox is None:
                raise PermissionDenied("user mailbox is not configured")
            sender = _normalize_mailbox(membership.mailbox)
        else:
            sender = _normalize_mailbox(membership.super_mailbox)
        return _authorization(membership, sender, sender)

    def authorize_reply(
        self,
        principal: Principal,
        *,
        source_mailbox: str,
        mode: Literal["sender", "all"],
    ) -> MailboxAuthorization:
        if mode not in {"sender", "all"}:
            raise PermissionDenied("unsupported reply mode")
        authorized = self.authorize_read(principal, requested_mailbox=source_mailbox)
        if authorized.role == "USER" and mode != "sender":
            raise PermissionDenied("users may reply only to the original sender")
        return MailboxAuthorization(
            **{
                **authorized.__dict__,
                "native_reply": authorized.target_mailbox == authorized.sender_mailbox,
            }
        )

    def _load_membership(self, principal: Principal) -> _Membership:
        with self._database.connect() as connection:
            row = connection.execute(
                """SELECT a.id AS application_id, a.client_id, a.super_mailbox,
                          m.user_sub, m.role, m.mailbox
                   FROM applications AS a
                   JOIN memberships AS m ON m.application_id = a.id
                   WHERE a.client_id = ? AND m.user_sub = ?
                     AND a.active = 1 AND m.active = 1""",
                (principal.client_id, principal.sub),
            ).fetchone()
        if row is None:
            raise PermissionDenied("identity is not an active application member")
        role_value = str(row["role"])
        if role_value not in {"ADMIN", "USER"}:
            raise PermissionDenied("membership role is invalid")
        role: Literal["ADMIN", "USER"] = "ADMIN" if role_value == "ADMIN" else "USER"
        mailbox = row["mailbox"]
        return _Membership(
            application_id=str(row["application_id"]),
            client_id=str(row["client_id"]),
            user_sub=str(row["user_sub"]),
            role=role,
            mailbox=None if mailbox is None else str(mailbox),
            super_mailbox=str(row["super_mailbox"]),
        )

    def _is_active_user_mailbox(self, application_id: str, mailbox: str) -> bool:
        with self._database.connect() as connection:
            row = connection.execute(
                """SELECT 1 FROM memberships
                   WHERE application_id = ? AND lower(mailbox) = ?
                     AND role = 'USER' AND active = 1""",
                (application_id, mailbox),
            ).fetchone()
        return row is not None


def _authorization(
    membership: _Membership, target_mailbox: str, sender_mailbox: str
) -> MailboxAuthorization:
    return MailboxAuthorization(
        application_id=membership.application_id,
        client_id=membership.client_id,
        user_sub=membership.user_sub,
        role=membership.role,
        target_mailbox=target_mailbox,
        sender_mailbox=sender_mailbox,
        super_mailbox=_normalize_mailbox(membership.super_mailbox),
    )


def _normalize_mailbox(mailbox: str) -> str:
    normalized = mailbox.strip().lower()
    if not normalized or "\r" in normalized or "\n" in normalized:
        raise PermissionDenied("mailbox is invalid")
    return normalized
