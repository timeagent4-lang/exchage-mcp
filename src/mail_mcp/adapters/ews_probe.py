from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol

from exchangelib import Message

from mail_mcp.adapters.ews import EwsAccountProvider
from mail_mcp.domain.exchange import (
    ExchangeFolder,
    ExchangeMessage,
    ExchangeMessageSummary,
    ExchangePage,
)


class ReadOnlyProbeAdapter(Protocol):
    def list_folders(self, mailbox: str) -> tuple[ExchangeFolder, ...]: ...

    def list_messages(
        self, mailbox: str, folder_id: str, *, offset: int, limit: int
    ) -> ExchangePage[ExchangeMessageSummary]: ...

    def get_message(
        self, mailbox: str, item_id: str, change_key: str | None = None
    ) -> ExchangeMessage: ...


@dataclass(frozen=True)
class EwsCapabilityReport:
    exchange_build: str
    api_version: str | None
    folder_kinds: tuple[str, ...]
    read_sample_found: bool
    unread_state_preserved: bool | None
    attachment_metadata_observed: bool
    thread_headers_supported: bool
    native_reply_tested: bool
    send_and_save_copy_tested: bool
    checked_at: datetime


class EwsCapabilityProbe:
    """Read-only capability probe. It never sends, replies, or modifies an item."""

    def __init__(
        self,
        account_provider: EwsAccountProvider,
        adapter: ReadOnlyProbeAdapter,
        *,
        message_cls: Any = Message,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._accounts = account_provider
        self._adapter = adapter
        self._message_cls = message_cls
        self._clock = clock or (lambda: datetime.now(UTC))

    def run_read_only(self, mailbox: str) -> EwsCapabilityReport:
        account = self._accounts.get_account(mailbox, for_write=False)
        version = account.version
        supported_fields = {
            field.name for field in self._message_cls.supported_fields(version)
        }
        folders = self._adapter.list_folders(mailbox)
        folder_kinds = tuple(dict.fromkeys(folder.kind for folder in folders))
        inbox = next((folder for folder in folders if folder.kind == "inbox"), None)

        sample_found = False
        unread_preserved: bool | None = None
        attachment_metadata_observed = False
        if inbox is not None:
            before_page = self._adapter.list_messages(
                mailbox, inbox.folder_id, offset=0, limit=1
            )
            if before_page.items:
                sample_found = True
                before = before_page.items[0]
                detail = self._adapter.get_message(
                    mailbox, before.item_id, before.change_key
                )
                attachment_metadata_observed = bool(detail.attachments)
                after_page = self._adapter.list_messages(
                    mailbox, inbox.folder_id, offset=0, limit=1
                )
                after = next(
                    (item for item in after_page.items if item.item_id == before.item_id),
                    None,
                )
                unread_preserved = (
                    after is not None and after.is_read == before.is_read == detail.is_read
                )

        checked_at = self._clock()
        if checked_at.tzinfo is None:
            raise ValueError("probe clock must be timezone-aware")
        build = version.build
        build_text = ".".join(
            str(value)
            for value in (
                build.major_version,
                build.minor_version,
                build.major_build,
                build.minor_build,
            )
        )
        return EwsCapabilityReport(
            exchange_build=build_text,
            api_version=getattr(version, "api_version", None),
            folder_kinds=folder_kinds,
            read_sample_found=sample_found,
            unread_state_preserved=unread_preserved,
            attachment_metadata_observed=attachment_metadata_observed,
            thread_headers_supported={"in_reply_to", "references"}.issubset(
                supported_fields
            ),
            native_reply_tested=False,
            send_and_save_copy_tested=False,
            checked_at=checked_at.astimezone(UTC),
        )
