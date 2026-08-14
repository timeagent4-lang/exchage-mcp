from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from collections.abc import Sequence
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from mail_mcp.adapters.ews import EwsAdapter, ExchangelibAccountProvider
from mail_mcp.adapters.ews_probe import EwsCapabilityProbe
from mail_mcp.domain.models import normalize_email
from mail_mcp.security.keyring import HmacKeyring, InvalidKeyringError
from mail_mcp.storage.audit import AuditStore, EmergencyAuditStore
from mail_mcp.storage.database import Database


def main(argv: Sequence[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    try:
        return int(args.handler(args))
    except (InvalidKeyringError, OSError, sqlite3.Error, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="mail-mcp")
    commands = parser.add_subparsers(dest="command", required=True)

    init_db = commands.add_parser("init-db", help="create or migrate the SQLite database")
    _database_argument(init_db)
    init_db.set_defaults(handler=_init_db)

    app = commands.add_parser("app-upsert", help="create or update an application")
    _database_argument(app)
    app.add_argument("--client-id", required=True)
    app.add_argument("--name", required=True)
    app.add_argument("--super-mailbox", required=True)
    app.add_argument(
        "--allow-external",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="allow external recipients; new applications default to disabled",
    )
    app.add_argument("--max-recipients", type=int, default=20)
    app.add_argument("--rate-user-per-minute", type=int, default=10)
    app.add_argument("--rate-user-per-day", type=int, default=200)
    app.add_argument("--rate-app-per-minute", type=int, default=30)
    app.add_argument("--rate-app-per-day", type=int, default=1000)
    app.set_defaults(handler=_app_upsert)

    member = commands.add_parser("member-upsert", help="create or update a membership")
    _database_argument(member)
    member.add_argument("--client-id", required=True)
    member.add_argument("--user-sub", required=True)
    member.add_argument("--role", choices=("ADMIN", "USER"), required=True)
    member.add_argument("--mailbox")
    member.set_defaults(handler=_member_upsert)

    audit = commands.add_parser("audit-verify", help="verify the append-only audit chain")
    _database_argument(audit)
    audit.add_argument("--keyring", required=True, type=Path)
    audit.set_defaults(handler=_audit_verify)

    emergency_verify = commands.add_parser(
        "emergency-verify", help="verify signed emergency audit events"
    )
    emergency_verify.add_argument("--file", required=True, type=Path)
    emergency_verify.add_argument("--keyring", required=True, type=Path)
    emergency_verify.set_defaults(handler=_emergency_verify)

    emergency_recover = commands.add_parser(
        "emergency-recover", help="append verified emergency events to the audit chain"
    )
    _database_argument(emergency_recover)
    emergency_recover.add_argument("--file", required=True, type=Path)
    emergency_recover.add_argument("--keyring", required=True, type=Path)
    emergency_recover.set_defaults(handler=_emergency_recover)

    ews_probe = commands.add_parser(
        "ews-probe", help="run an explicitly confirmed read-only EWS capability probe"
    )
    ews_probe.add_argument("--endpoint", required=True)
    ews_probe.add_argument("--username", required=True)
    ews_probe.add_argument("--mailbox", required=True)
    ews_probe.add_argument("--auth-type", choices=("ntlm", "basic"), default="ntlm")
    ews_probe.add_argument("--allow-basic", action="store_true")
    ews_probe.add_argument("--ca-bundle", type=Path)
    ews_probe.add_argument("--confirm-network-read-only", action="store_true")
    ews_probe.set_defaults(handler=_ews_probe)
    return parser


def _database_argument(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--database", required=True, type=Path)


def _init_db(args: argparse.Namespace) -> int:
    database = Database(args.database)
    database.migrate()
    _print_json({"ok": True, "database": str(database.path.resolve())})
    return 0


def _app_upsert(args: argparse.Namespace) -> int:
    client_id = _required_text(args.client_id, "client_id")
    name = _required_text(args.name, "name")
    super_mailbox = normalize_email(args.super_mailbox)
    limits = (
        args.max_recipients,
        args.rate_user_per_minute,
        args.rate_user_per_day,
        args.rate_app_per_minute,
        args.rate_app_per_day,
    )
    if any(value < 1 for value in limits):
        raise ValueError("application limits must be positive")
    database = Database(args.database)
    database.migrate()
    now = _now_text()
    with database.connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        existing = connection.execute(
            "SELECT id, allow_external_recipients FROM applications WHERE client_id = ?",
            (client_id,),
        ).fetchone()
        if existing is None:
            application_id = str(uuid4())
            allow_external = bool(args.allow_external) if args.allow_external is not None else False
            connection.execute(
                """INSERT INTO applications (
                       id, client_id, name, super_mailbox, allow_external_recipients,
                       max_recipients, rate_user_per_minute, rate_user_per_day,
                       rate_app_per_minute, rate_app_per_day, active, created_at, updated_at
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)""",
                (
                    application_id,
                    client_id,
                    name,
                    super_mailbox,
                    int(allow_external),
                    *limits,
                    now,
                    now,
                ),
            )
        else:
            application_id = str(existing["id"])
            allow_external = (
                bool(existing["allow_external_recipients"])
                if args.allow_external is None
                else bool(args.allow_external)
            )
            connection.execute(
                """UPDATE applications
                   SET name = ?, super_mailbox = ?, allow_external_recipients = ?,
                       max_recipients = ?, rate_user_per_minute = ?, rate_user_per_day = ?,
                       rate_app_per_minute = ?, rate_app_per_day = ?, active = 1,
                       updated_at = ?
                   WHERE id = ?""",
                (
                    name,
                    super_mailbox,
                    int(allow_external),
                    *limits,
                    now,
                    application_id,
                ),
            )
        connection.execute("COMMIT")
    _print_json({"ok": True, "application_id": application_id, "client_id": client_id})
    return 0


def _member_upsert(args: argparse.Namespace) -> int:
    client_id = _required_text(args.client_id, "client_id")
    user_sub = _required_text(args.user_sub, "user_sub")
    role = str(args.role)
    if role == "ADMIN":
        if args.mailbox is not None:
            raise ValueError("ADMIN membership must not specify a mailbox")
        mailbox = None
    else:
        if args.mailbox is None:
            raise ValueError("USER membership requires a mailbox")
        mailbox = normalize_email(args.mailbox)
    database = Database(args.database)
    database.migrate()
    now = _now_text()
    with database.connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        application = connection.execute(
            "SELECT id FROM applications WHERE client_id = ?", (client_id,)
        ).fetchone()
        if application is None:
            raise ValueError("application was not found")
        application_id = str(application["id"])
        existing = connection.execute(
            "SELECT id FROM memberships WHERE application_id = ? AND user_sub = ?",
            (application_id, user_sub),
        ).fetchone()
        if existing is None:
            membership_id = str(uuid4())
            connection.execute(
                """INSERT INTO memberships (
                       id, application_id, user_sub, role, mailbox, active,
                       created_at, updated_at
                   ) VALUES (?, ?, ?, ?, ?, 1, ?, ?)""",
                (
                    membership_id,
                    application_id,
                    user_sub,
                    role,
                    mailbox,
                    now,
                    now,
                ),
            )
        else:
            membership_id = str(existing["id"])
            connection.execute(
                """UPDATE memberships
                   SET role = ?, mailbox = ?, active = 1, updated_at = ?
                   WHERE id = ?""",
                (role, mailbox, now, membership_id),
            )
        connection.execute("COMMIT")
    _print_json({"ok": True, "membership_id": membership_id, "user_sub": user_sub})
    return 0


def _audit_verify(args: argparse.Namespace) -> int:
    database = Database(args.database)
    database.migrate()
    result = AuditStore(database, HmacKeyring.load(args.keyring)).verify_chain()
    _print_json(
        {
            "valid": result.valid,
            "count": result.count,
            "failure_index": result.failure_index,
            "reason": result.reason,
        }
    )
    return 0 if result.valid else 1


def _emergency_verify(args: argparse.Namespace) -> int:
    events = EmergencyAuditStore(
        args.file, HmacKeyring.load(args.keyring)
    ).verify_all()
    _print_json({"valid": True, "count": len(events)})
    return 0


def _emergency_recover(args: argparse.Namespace) -> int:
    keyring = HmacKeyring.load(args.keyring)
    database = Database(args.database)
    database.migrate()
    audit = AuditStore(database, keyring)
    recovered = EmergencyAuditStore(args.file, keyring).recover_into(audit)
    _print_json({"ok": True, "recovered": recovered})
    return 0


def _ews_probe(args: argparse.Namespace) -> int:
    if not args.confirm_network_read_only:
        raise ValueError("EWS probe requires --confirm-network-read-only")
    password = os.environ.get("MAIL_MCP_EWS_PASSWORD")
    if not password:
        raise ValueError("MAIL_MCP_EWS_PASSWORD is required for EWS probe")
    provider = ExchangelibAccountProvider(
        service_endpoint=args.endpoint,
        username=args.username,
        password=password,
        auth_type=args.auth_type,
        allow_basic=bool(args.allow_basic),
        ca_bundle_file=args.ca_bundle,
    )
    adapter = EwsAdapter(provider)
    report = EwsCapabilityProbe(provider, adapter).run_read_only(
        normalize_email(args.mailbox)
    )
    output = asdict(report)
    output["checked_at"] = report.checked_at.isoformat().replace("+00:00", "Z")
    _print_json(output)
    return 0


def _required_text(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} is required")
    return value.strip()


def _now_text() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _print_json(value: dict[str, object]) -> None:
    print(json.dumps(value, ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    raise SystemExit(main())
