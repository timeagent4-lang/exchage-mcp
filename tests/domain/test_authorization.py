from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from mail_mcp.domain.authorization import AuthorizationService, PermissionDenied, Principal
from mail_mcp.storage.database import Database


def seed_authorization(tmp_path: Path) -> tuple[Database, AuthorizationService]:
    database = Database(tmp_path / "mail-mcp.db")
    database.migrate()
    now = datetime.now(UTC).isoformat()
    with database.connect() as connection:
        connection.execute(
            """INSERT INTO applications
               (id, client_id, name, super_mailbox, allow_external_recipients,
                created_at, updated_at)
               VALUES ('app-1', 'client-1', 'Mail App', 'super@company.test', 1, ?, ?)""",
            (now, now),
        )
        connection.executemany(
            """INSERT INTO memberships
               (id, application_id, user_sub, role, mailbox, active, created_at, updated_at)
               VALUES (?, 'app-1', ?, ?, ?, ?, ?, ?)""",
            [
                ("m-admin", "admin-1", "ADMIN", None, 1, now, now),
                ("m-user-1", "user-1", "USER", "user1@company.test", 1, now, now),
                ("m-user-2", "user-2", "USER", "user2@company.test", 1, now, now),
                ("m-inactive", "user-3", "USER", "inactive@company.test", 0, now, now),
            ],
        )
    return database, AuthorizationService(database)


def test_user_defaults_to_own_mailbox_for_read_and_send(tmp_path: Path) -> None:
    _, service = seed_authorization(tmp_path)
    principal = Principal(sub="user-1", client_id="client-1", scopes=("mail:mcp",))

    read = service.authorize_read(principal, requested_mailbox=None)
    send = service.authorize_send(principal)

    assert read.role == "USER"
    assert read.target_mailbox == "user1@company.test"
    assert send.target_mailbox == "user1@company.test"
    assert send.sender_mailbox == "user1@company.test"


def test_user_cannot_read_another_mailbox(tmp_path: Path) -> None:
    _, service = seed_authorization(tmp_path)
    principal = Principal(sub="user-1", client_id="client-1", scopes=("mail:mcp",))

    with pytest.raises(PermissionDenied):
        service.authorize_read(principal, requested_mailbox="user2@company.test")


def test_admin_defaults_to_super_mailbox_and_always_sends_from_it(tmp_path: Path) -> None:
    _, service = seed_authorization(tmp_path)
    principal = Principal(sub="admin-1", client_id="client-1", scopes=("mail:mcp",))

    default_read = service.authorize_read(principal, requested_mailbox=None)
    user_read = service.authorize_read(
        principal, requested_mailbox="USER1@COMPANY.TEST"
    )
    send = service.authorize_send(principal)

    assert default_read.target_mailbox == "super@company.test"
    assert user_read.target_mailbox == "user1@company.test"
    assert user_read.sender_mailbox == "super@company.test"
    assert send.target_mailbox == "super@company.test"
    assert send.sender_mailbox == "super@company.test"


@pytest.mark.parametrize(
    "mailbox", ["unknown@company.test", "inactive@company.test"]
)
def test_admin_cannot_read_unmanaged_or_inactive_mailbox(
    tmp_path: Path, mailbox: str
) -> None:
    _, service = seed_authorization(tmp_path)
    principal = Principal(sub="admin-1", client_id="client-1", scopes=("mail:mcp",))

    with pytest.raises(PermissionDenied):
        service.authorize_read(principal, requested_mailbox=mailbox)


def test_user_reply_all_is_denied_but_admin_reply_all_uses_super_mailbox(
    tmp_path: Path,
) -> None:
    _, service = seed_authorization(tmp_path)
    user = Principal(sub="user-1", client_id="client-1", scopes=("mail:mcp",))
    admin = Principal(sub="admin-1", client_id="client-1", scopes=("mail:mcp",))

    with pytest.raises(PermissionDenied):
        service.authorize_reply(user, source_mailbox="user1@company.test", mode="all")

    authorized = service.authorize_reply(
        admin, source_mailbox="user1@company.test", mode="all"
    )
    assert authorized.target_mailbox == "user1@company.test"
    assert authorized.sender_mailbox == "super@company.test"
    assert authorized.native_reply is False


def test_native_reply_only_when_sender_mailbox_matches_source(tmp_path: Path) -> None:
    _, service = seed_authorization(tmp_path)
    user = Principal(sub="user-1", client_id="client-1", scopes=("mail:mcp",))
    admin = Principal(sub="admin-1", client_id="client-1", scopes=("mail:mcp",))

    assert service.authorize_reply(
        user, source_mailbox="user1@company.test", mode="sender"
    ).native_reply is True
    assert service.authorize_reply(
        admin, source_mailbox="super@company.test", mode="all"
    ).native_reply is True


@pytest.mark.parametrize(
    "principal",
    [
        Principal(sub="missing", client_id="client-1", scopes=("mail:mcp",)),
        Principal(sub="user-1", client_id="unknown-client", scopes=("mail:mcp",)),
        Principal(sub="user-3", client_id="client-1", scopes=("mail:mcp",)),
    ],
)
def test_missing_or_inactive_membership_is_fail_closed(
    tmp_path: Path, principal: Principal
) -> None:
    _, service = seed_authorization(tmp_path)

    with pytest.raises(PermissionDenied):
        service.authorize_read(principal, requested_mailbox=None)
