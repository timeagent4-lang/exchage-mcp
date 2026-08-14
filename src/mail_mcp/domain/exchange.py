from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol


class ExchangeError(RuntimeError):
    code = "EXCHANGE_UNAVAILABLE"
    retryable = False


class ExchangeUnavailable(ExchangeError):
    code = "EXCHANGE_UNAVAILABLE"
    retryable = True


class ExchangeBusy(ExchangeError):
    code = "EXCHANGE_BUSY"
    retryable = True


class ExchangeOutcomeUnknown(ExchangeError):
    code = "OPERATION_OUTCOME_UNKNOWN"


class ExchangeItemNotFound(ExchangeError):
    code = "MESSAGE_NOT_FOUND"


@dataclass(frozen=True)
class ExchangeFolder:
    folder_id: str
    parent_id: str | None
    display_name: str
    kind: Literal[
        "inbox",
        "sent",
        "custom",
        "drafts",
        "junk",
        "deleted",
        "recoverable",
        "archive",
        "other",
    ]
    total_count: int
    unread_count: int


@dataclass(frozen=True)
class ExchangeAttachmentMetadata:
    attachment_id: str
    filename: str
    media_type: str
    size: int
    is_item_attachment: bool


@dataclass(frozen=True)
class ExchangeAttachment:
    attachment_id: str
    filename: str
    media_type: str
    size: int
    is_item_attachment: bool
    content: bytes


@dataclass(frozen=True)
class ExchangeMessageSummary:
    item_id: str
    change_key: str | None
    folder_id: str
    subject: str
    sender: str | None
    to: tuple[str, ...]
    cc: tuple[str, ...]
    bcc: tuple[str, ...]
    received_at: datetime | None
    sent_at: datetime | None
    is_read: bool
    has_attachments: bool
    size: int | None


@dataclass(frozen=True)
class ExchangeMessage(ExchangeMessageSummary):
    body_text: str | None
    body_html: str | None
    internet_message_id: str | None
    references: tuple[str, ...]
    attachments: tuple[ExchangeAttachmentMetadata, ...]
    in_reply_to: str | None = None


@dataclass(frozen=True)
class ExchangePage[T]:
    items: tuple[T, ...]
    has_more: bool


@dataclass(frozen=True)
class ExchangeSearchQuery:
    text: str | None = None
    sender: str | None = None
    received_after: datetime | None = None
    received_before: datetime | None = None
    has_attachments: bool | None = None


@dataclass(frozen=True)
class ExchangeSendReceipt:
    sender: str
    to: tuple[str, ...]
    cc: tuple[str, ...]
    bcc: tuple[str, ...]
    sent_at: datetime
    item_id: str
    warnings: tuple[str, ...] = ()


class ExchangePort(Protocol):
    def list_folders(self, mailbox: str) -> tuple[ExchangeFolder, ...]: ...

    def list_messages(
        self, mailbox: str, folder_id: str, *, offset: int, limit: int
    ) -> ExchangePage[ExchangeMessageSummary]: ...

    def search_messages(
        self,
        mailbox: str,
        folder_id: str,
        query: ExchangeSearchQuery,
        *,
        offset: int,
        limit: int,
    ) -> ExchangePage[ExchangeMessageSummary]: ...

    def get_message(
        self, mailbox: str, item_id: str, change_key: str | None = None
    ) -> ExchangeMessage: ...

    def get_attachment(
        self, mailbox: str, item_id: str, attachment_id: str
    ) -> ExchangeAttachment: ...

    def send_mail(
        self,
        *,
        sender_mailbox: str,
        to: tuple[str, ...],
        cc: tuple[str, ...],
        bcc: tuple[str, ...],
        subject: str,
        body_text: str,
    ) -> ExchangeSendReceipt: ...

    def reply(
        self,
        *,
        mailbox: str,
        item_id: str,
        mode: Literal["sender", "all"],
        body_text: str,
    ) -> ExchangeSendReceipt: ...

    def send_linked_reply(
        self,
        *,
        sender_mailbox: str,
        source: ExchangeMessage,
        to: tuple[str, ...],
        cc: tuple[str, ...],
        subject: str,
        body_text: str,
    ) -> ExchangeSendReceipt: ...
