from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, Literal, Self

from email_validator import EmailNotValidError, validate_email
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class ContractModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class MailListInput(ContractModel):
    mailbox: str | None = None
    folder_ref: str | None = None
    page_size: int = Field(default=20, ge=1, le=50)
    cursor: str | None = None

    @field_validator("mailbox")
    @classmethod
    def normalize_optional_mailbox(cls, value: str | None) -> str | None:
        return None if value is None else normalize_email(value)


class MailSearchInput(MailListInput):
    text: str | None = Field(default=None, max_length=256)
    sender: str | None = None
    received_after: datetime | None = None
    received_before: datetime | None = None
    has_attachments: bool | None = None

    @field_validator("text")
    @classmethod
    def normalize_search_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        if not normalized:
            raise ValueError("search text cannot be blank")
        return normalized

    @field_validator("sender")
    @classmethod
    def normalize_sender(cls, value: str | None) -> str | None:
        return None if value is None else normalize_email(value)

    @field_validator("received_after", "received_before")
    @classmethod
    def require_utc(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() != timedelta(0):
            raise ValueError("mail search timestamps must be RFC 3339 UTC")
        return value.astimezone(UTC)

    @model_validator(mode="after")
    def validate_search(self) -> Self:
        if not any(
            value is not None
            for value in (
                self.text,
                self.sender,
                self.received_after,
                self.received_before,
                self.has_attachments,
            )
        ):
            raise ValueError("at least one mail search filter is required")
        if (
            self.received_after is not None
            and self.received_before is not None
            and self.received_after > self.received_before
        ):
            raise ValueError("received_after cannot be later than received_before")
        return self


class MailSendInput(ContractModel):
    to: tuple[str, ...]
    cc: tuple[str, ...] = ()
    bcc: tuple[str, ...] = ()
    subject: str = Field(max_length=998)
    body_text: str = Field(max_length=100_000)
    idempotency_key: str = Field(min_length=8, max_length=128)

    @model_validator(mode="before")
    @classmethod
    def normalize_recipient_fields(cls, value: Any) -> Any:
        if not isinstance(value, dict):
            return value
        normalized = dict(value)
        seen: set[str] = set()
        for field in ("to", "cc", "bcc"):
            recipients = normalized.get(field, ())
            if not isinstance(recipients, (list, tuple)):
                continue
            unique: list[str] = []
            for recipient in recipients:
                address = normalize_email(recipient)
                if address not in seen:
                    seen.add(address)
                    unique.append(address)
            normalized[field] = tuple(unique)
        return normalized

    @model_validator(mode="after")
    def require_recipient(self) -> Self:
        if not (self.to or self.cc or self.bcc):
            raise ValueError("at least one recipient is required")
        return self


class MailReplyInput(ContractModel):
    message_ref: str = Field(min_length=1)
    mode: Literal["sender", "all"]
    body_text: str = Field(max_length=100_000)
    idempotency_key: str = Field(min_length=8, max_length=128)


class MailGetInput(ContractModel):
    message_ref: str = Field(min_length=1)


class MailGetAttachmentInput(ContractModel):
    message_ref: str = Field(min_length=1)
    attachment_ref: str = Field(min_length=1)


class MailListFoldersInput(ContractModel):
    mailbox: str | None = None

    @field_validator("mailbox")
    @classmethod
    def normalize_optional_mailbox(cls, value: str | None) -> str | None:
        return None if value is None else normalize_email(value)


class MailSummary(ContractModel):
    message_ref: str
    folder_ref: str
    subject: str
    sender: str | None
    received_at: datetime | None
    sent_at: datetime | None
    is_read: bool
    has_attachments: bool
    size: int | None


class AttachmentMetadata(ContractModel):
    attachment_ref: str
    filename: str
    media_type: str
    size: int
    sha256: str | None = None


class MessageDetail(MailSummary):
    to: tuple[str, ...]
    cc: tuple[str, ...]
    body_text: str
    body_truncated: bool
    attachments: tuple[AttachmentMetadata, ...]


class FolderSummary(ContractModel):
    folder_ref: str
    parent_ref: str | None
    display_name: str
    total_count: int
    unread_count: int


class SendReceipt(ContractModel):
    sender: str
    to: tuple[str, ...]
    cc: tuple[str, ...]
    bcc: tuple[str, ...]
    sent_at: datetime
    idempotency_key_hash: str
    status: str


class Page[T](ContractModel):
    items: tuple[T, ...]
    next_cursor: str | None


class ToolError(ContractModel):
    code: str
    message: str
    retryable: bool


class ToolEnvelope[T](ContractModel):
    request_id: str
    audit_id: str | None
    ok: bool
    data: T | None
    warnings: tuple[str, ...] = ()
    error: ToolError | None = None


def normalize_email(value: Any) -> str:
    if not isinstance(value, str) or "\r" in value or "\n" in value:
        raise ValueError("invalid email address")
    try:
        result = validate_email(
            value.strip(),
            check_deliverability=False,
            allow_smtputf8=False,
            test_environment=True,
        )
    except EmailNotValidError as exc:
        raise ValueError("invalid email address") from exc
    return result.normalized.lower()
