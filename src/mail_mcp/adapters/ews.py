from __future__ import annotations

import os
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, Protocol
from urllib.parse import urlparse

from exchangelib import (
    BASIC,
    IMPERSONATION,
    NTLM,
    Account,
    Configuration,
    Credentials,
    FailFast,
    FaultTolerance,
    HTMLBody,
    Message,
    Q,
)
from exchangelib.attachments import ItemAttachment
from exchangelib.errors import (
    ErrorAccessDenied,
    ErrorConnectionFailed,
    ErrorConnectionFailedTransientError,
    ErrorExceededConnectionCount,
    ErrorFolderNotFound,
    ErrorImpersonationDenied,
    ErrorImpersonationFailed,
    ErrorItemNotFound,
    ErrorServerBusy,
    ErrorTimeoutExpired,
    ResponseMessageError,
)

from mail_mcp.domain.exchange import (
    ExchangeAttachment,
    ExchangeAttachmentMetadata,
    ExchangeBusy,
    ExchangeError,
    ExchangeFolder,
    ExchangeItemNotFound,
    ExchangeMessage,
    ExchangeMessageSummary,
    ExchangeOutcomeUnknown,
    ExchangePage,
    ExchangeSearchQuery,
    ExchangeSendReceipt,
    ExchangeUnavailable,
)


class EwsAccountProvider(Protocol):
    def get_account(self, mailbox: str, *, for_write: bool = False) -> Any: ...


class ExchangelibAccountProvider:
    """Build isolated impersonation Accounts without Autodiscover."""

    def __init__(
        self,
        *,
        service_endpoint: str,
        username: str,
        password: str,
        auth_type: str = "ntlm",
        allow_basic: bool = False,
        ca_bundle_file: Path | None = None,
        account_cls: Any = Account,
        configuration_cls: Any = Configuration,
        credentials_cls: Any = Credentials,
    ) -> None:
        parsed = urlparse(service_endpoint)
        if parsed.scheme.lower() != "https" or not parsed.netloc:
            raise ValueError("EWS requires a fixed HTTPS endpoint")
        normalized_auth = auth_type.strip().lower()
        if normalized_auth not in {"ntlm", "basic"}:
            raise ValueError("unsupported EWS authentication type")
        if normalized_auth == "basic" and not allow_basic:
            raise ValueError("Basic authentication requires explicit opt-in")
        if not username.strip() or not password:
            raise ValueError("EWS credentials are required")

        self._account_cls = account_cls
        self._accounts: dict[tuple[str, bool], Any] = {}
        self._lock = threading.RLock()
        self._ca_bundle_environment_value: str | None = None
        if ca_bundle_file is not None:
            resolved_ca = ca_bundle_file.resolve(strict=True)
            if not resolved_ca.is_file():
                raise ValueError("EWS CA bundle must be a file")
            self._ca_bundle_environment_value = str(resolved_ca)
            # exchangelib uses requests. In this single-purpose process, requests' standard
            # CA bundle variable is the narrowest supported way to inject an internal CA.
            os.environ["REQUESTS_CA_BUNDLE"] = self._ca_bundle_environment_value

        credentials = credentials_cls(username=username, password=password)
        selected_auth = NTLM if normalized_auth == "ntlm" else BASIC
        common_configuration = {
            "credentials": credentials,
            "service_endpoint": service_endpoint,
            "auth_type": selected_auth,
        }
        self._read_configuration = configuration_cls(
            **common_configuration,
            retry_policy=FaultTolerance(max_wait=60),
        )
        self._write_configuration = configuration_cls(
            **common_configuration,
            retry_policy=FailFast(),
        )

    @property
    def ca_bundle_environment_value(self) -> str | None:
        return self._ca_bundle_environment_value

    def get_account(self, mailbox: str, *, for_write: bool = False) -> Any:
        normalized = _normalize_mailbox(mailbox)
        cache_key = (normalized, for_write)
        with self._lock:
            account = self._accounts.get(cache_key)
            if account is None:
                account = self._account_cls(
                    primary_smtp_address=normalized,
                    config=(
                        self._write_configuration
                        if for_write
                        else self._read_configuration
                    ),
                    autodiscover=False,
                    access_type=IMPERSONATION,
                )
                self._accounts[cache_key] = account
            return account


class EwsAdapter:
    """ExchangePort implementation; no exchangelib type escapes this module."""

    _SUMMARY_FIELDS = (
        "subject",
        "sender",
        "author",
        "to_recipients",
        "cc_recipients",
        "bcc_recipients",
        "datetime_received",
        "datetime_sent",
        "is_read",
        "has_attachments",
        "size",
    )

    def __init__(
        self,
        account_provider: EwsAccountProvider,
        *,
        message_cls: Any = Message,
        q_cls: Any = Q,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._accounts = account_provider
        self._message_cls = message_cls
        self._q_cls = q_cls
        self._clock = clock or (lambda: datetime.now(UTC))

    def list_folders(self, mailbox: str) -> tuple[ExchangeFolder, ...]:
        try:
            account = self._accounts.get_account(mailbox)
            folders = tuple(account.root.walk())
            return tuple(self._map_folder(folder) for folder in folders if folder.id)
        except Exception as exc:
            raise _read_error(exc) from None

    def list_messages(
        self, mailbox: str, folder_id: str, *, offset: int, limit: int
    ) -> ExchangePage[ExchangeMessageSummary]:
        _validate_page(offset, limit)
        try:
            account = self._accounts.get_account(mailbox)
            folder = self._folder(account, folder_id)
            queryset = folder.all().only(*self._SUMMARY_FIELDS).order_by("-datetime_received")
            return self._summary_page(queryset, offset, limit)
        except Exception as exc:
            raise _read_error(exc) from None

    def search_messages(
        self,
        mailbox: str,
        folder_id: str,
        query: ExchangeSearchQuery,
        *,
        offset: int,
        limit: int,
    ) -> ExchangePage[ExchangeMessageSummary]:
        _validate_page(offset, limit)
        try:
            account = self._accounts.get_account(mailbox)
            folder = self._folder(account, folder_id)
            queryset = folder.all().only(*self._SUMMARY_FIELDS)
            restriction = self._search_restriction(query)
            if restriction is not None:
                queryset = queryset.filter(restriction)
            queryset = queryset.order_by("-datetime_received")
            return self._summary_page(queryset, offset, limit)
        except Exception as exc:
            raise _read_error(exc) from None

    def get_message(
        self, mailbox: str, item_id: str, change_key: str | None = None
    ) -> ExchangeMessage:
        try:
            account = self._accounts.get_account(mailbox)
            item = self._load_message(account, item_id, change_key)
            return self._map_message(item)
        except Exception as exc:
            raise _read_error(exc) from None

    def get_attachment(
        self, mailbox: str, item_id: str, attachment_id: str
    ) -> ExchangeAttachment:
        try:
            account = self._accounts.get_account(mailbox)
            item = self._load_message(account, item_id, None)
            attachment = next(
                (
                    candidate
                    for candidate in item.attachments or ()
                    if _attachment_id(candidate) == attachment_id
                ),
                None,
            )
            if attachment is None:
                raise ExchangeItemNotFound("attachment was not found")
            is_item = _is_item_attachment(attachment)
            content = b"" if is_item else bytes(attachment.content)
            return ExchangeAttachment(
                attachment_id=attachment_id,
                filename=str(attachment.name or "attachment"),
                media_type=str(attachment.content_type or "application/octet-stream"),
                size=int(attachment.size or len(content)),
                is_item_attachment=is_item,
                content=content,
            )
        except Exception as exc:
            raise _read_error(exc) from None

    def send_mail(
        self,
        *,
        sender_mailbox: str,
        to: tuple[str, ...],
        cc: tuple[str, ...],
        bcc: tuple[str, ...],
        subject: str,
        body_text: str,
    ) -> ExchangeSendReceipt:
        account = self._safe_account_for_write(sender_mailbox)
        try:
            message = self._message_cls(
                account=account,
                subject=subject,
                body=body_text,
                to_recipients=list(to),
                cc_recipients=list(cc),
                bcc_recipients=list(bcc),
            )
            message.send_and_save()
        except Exception:
            # EWS may have accepted the message before the connection failed. Blind retry
            # would risk duplicate mail, so every post-reservation write failure is unknown.
            raise ExchangeOutcomeUnknown("The send outcome could not be confirmed") from None
        return self._receipt(sender_mailbox, to, cc, bcc)

    def reply(
        self,
        *,
        mailbox: str,
        item_id: str,
        mode: Literal["sender", "all"],
        body_text: str,
    ) -> ExchangeSendReceipt:
        try:
            account = self._accounts.get_account(mailbox, for_write=True)
            source = self._load_message(account, item_id, None)
        except Exception as exc:
            raise _read_error(exc) from None
        recipients = _reply_recipients(source, mailbox, mode)
        cc = _reply_cc(source, mailbox) if mode == "all" else ()
        subject = _reply_subject(str(source.subject or ""))
        try:
            if mode == "all":
                source.reply_all(subject=subject, body=body_text)
            else:
                source.reply(subject=subject, body=body_text)
        except Exception:
            raise ExchangeOutcomeUnknown("The reply outcome could not be confirmed") from None
        return self._receipt(mailbox, recipients, cc, ())

    def send_linked_reply(
        self,
        *,
        sender_mailbox: str,
        source: ExchangeMessage,
        to: tuple[str, ...],
        cc: tuple[str, ...],
        subject: str,
        body_text: str,
    ) -> ExchangeSendReceipt:
        account = self._safe_account_for_write(sender_mailbox)
        try:
            supported = {
                field.name for field in self._message_cls.supported_fields(account.version)
            }
        except Exception:
            raise ExchangeError("Exchange capabilities could not be determined") from None

        message_kwargs: dict[str, Any] = {
            "account": account,
            "subject": subject,
            "body": body_text,
            "to_recipients": list(to),
            "cc_recipients": list(cc),
        }
        warnings: tuple[str, ...] = ()
        thread_fields_supported = {"in_reply_to", "references"}.issubset(supported)
        if thread_fields_supported and source.internet_message_id:
            references = list(source.references)
            if source.internet_message_id not in references:
                references.append(source.internet_message_id)
            message_kwargs["in_reply_to"] = source.internet_message_id
            message_kwargs["references"] = " ".join(references)
        else:
            warnings = ("THREAD_LINK_BEST_EFFORT",)
        try:
            message = self._message_cls(**message_kwargs)
            message.send_and_save()
        except Exception:
            raise ExchangeOutcomeUnknown("The reply outcome could not be confirmed") from None
        receipt = self._receipt(sender_mailbox, to, cc, ())
        return ExchangeSendReceipt(
            sender=receipt.sender,
            to=receipt.to,
            cc=receipt.cc,
            bcc=receipt.bcc,
            sent_at=receipt.sent_at,
            item_id=receipt.item_id,
            warnings=warnings,
        )

    def _safe_account_for_write(self, mailbox: str) -> Any:
        try:
            return self._accounts.get_account(mailbox, for_write=True)
        except Exception as exc:
            raise _read_error(exc) from None

    def _load_message(self, account: Any, item_id: str, change_key: str | None) -> Any:
        message = self._message_cls(account=account, id=item_id, changekey=change_key)
        return message.refresh()

    @staticmethod
    def _folder(account: Any, folder_id: str) -> Any:
        for folder in account.root.walk():
            if folder.id == folder_id:
                return folder
        raise ExchangeItemNotFound("folder was not found")

    @staticmethod
    def _summary_page(
        queryset: Any, offset: int, limit: int
    ) -> ExchangePage[ExchangeMessageSummary]:
        selected = list(queryset[offset : offset + limit + 1])
        return ExchangePage(
            items=tuple(EwsAdapter._map_summary(item) for item in selected[:limit]),
            has_more=len(selected) > limit,
        )

    def _search_restriction(self, query: ExchangeSearchQuery) -> Any | None:
        conditions: list[Any] = []
        if query.text is not None:
            conditions.append(
                self._q_cls(subject__icontains=query.text)
                | self._q_cls(body__icontains=query.text)
            )
        if query.sender is not None:
            conditions.append(self._q_cls(sender__email_address__iexact=query.sender))
        if query.received_after is not None:
            conditions.append(self._q_cls(datetime_received__gte=query.received_after))
        if query.received_before is not None:
            conditions.append(self._q_cls(datetime_received__lte=query.received_before))
        if query.has_attachments is not None:
            conditions.append(self._q_cls(has_attachments=query.has_attachments))
        if not conditions:
            return None
        result = conditions[0]
        for condition in conditions[1:]:
            result &= condition
        return result

    @staticmethod
    def _map_folder(folder: Any) -> ExchangeFolder:
        parent = getattr(folder, "parent", None)
        return ExchangeFolder(
            folder_id=str(folder.id),
            parent_id=str(parent.id) if parent is not None and parent.id else None,
            display_name=str(folder.name or ""),
            kind=_folder_kind(folder),
            total_count=int(folder.total_count or 0),
            unread_count=int(folder.unread_count or 0),
        )

    @staticmethod
    def _map_summary(item: Any) -> ExchangeMessageSummary:
        folder = getattr(item, "folder", None)
        sender = getattr(item, "sender", None) or getattr(item, "author", None)
        return ExchangeMessageSummary(
            item_id=str(item.id),
            change_key=str(item.changekey) if item.changekey else None,
            folder_id=str(folder.id) if folder is not None and folder.id else "",
            subject=str(item.subject or ""),
            sender=_email(sender),
            to=_emails(item.to_recipients),
            cc=_emails(item.cc_recipients),
            bcc=_emails(item.bcc_recipients),
            received_at=_utc_or_none(item.datetime_received),
            sent_at=_utc_or_none(item.datetime_sent),
            is_read=bool(item.is_read),
            has_attachments=bool(item.has_attachments),
            size=int(item.size) if item.size is not None else None,
        )

    @staticmethod
    def _map_message(item: Any) -> ExchangeMessage:
        summary = EwsAdapter._map_summary(item)
        body = getattr(item, "body", None)
        body_html = str(body) if isinstance(body, HTMLBody) else None
        body_text_value = getattr(item, "text_body", None)
        if body_text_value is not None:
            body_text = str(body_text_value)
        elif body is not None and body_html is None:
            body_text = str(body)
        else:
            body_text = None
        attachments = tuple(_attachment_metadata(value) for value in item.attachments or ())
        return ExchangeMessage(
            **summary.__dict__,
            body_text=body_text,
            body_html=body_html,
            internet_message_id=(str(item.message_id) if item.message_id else None),
            references=_split_references(item.references),
            attachments=attachments,
            in_reply_to=str(item.in_reply_to) if item.in_reply_to else None,
        )

    def _receipt(
        self,
        sender: str,
        to: tuple[str, ...],
        cc: tuple[str, ...],
        bcc: tuple[str, ...],
    ) -> ExchangeSendReceipt:
        sent_at = self._clock()
        if sent_at.tzinfo is None:
            raise ValueError("EWS adapter clock must be timezone-aware")
        return ExchangeSendReceipt(
            sender=_normalize_mailbox(sender),
            to=to,
            cc=cc,
            bcc=bcc,
            sent_at=sent_at.astimezone(UTC),
            # SendAndSaveCopy does not reliably return an EWS item ID. This value never
            # leaves the adapter boundary or appears in a Tool response.
            item_id="",
        )


def _read_error(exc: Exception) -> ExchangeError:
    if isinstance(exc, ExchangeError):
        return exc
    if isinstance(exc, (ErrorItemNotFound, ErrorFolderNotFound, LookupError)):
        return ExchangeItemNotFound("The Exchange resource was not found")
    if isinstance(exc, ErrorServerBusy):
        return ExchangeBusy("Exchange is temporarily busy")
    if isinstance(
        exc,
        (
            TimeoutError,
            ConnectionError,
            ErrorConnectionFailed,
            ErrorConnectionFailedTransientError,
            ErrorExceededConnectionCount,
            ErrorTimeoutExpired,
        ),
    ):
        return ExchangeUnavailable("Exchange is temporarily unavailable")
    if isinstance(
        exc,
        (
            ErrorAccessDenied,
            ErrorImpersonationDenied,
            ErrorImpersonationFailed,
            ResponseMessageError,
        ),
    ):
        return ExchangeError("Exchange rejected the operation")
    return ExchangeError("Exchange operation failed")


def _folder_kind(folder: Any) -> Literal[
    "inbox",
    "sent",
    "custom",
    "drafts",
    "junk",
    "deleted",
    "recoverable",
    "archive",
    "other",
]:
    name = folder.__class__.__name__.lower()
    if name == "inbox":
        return "inbox"
    if name == "sentitems":
        return "sent"
    if name == "drafts":
        return "drafts"
    if name == "junkemail":
        return "junk"
    if name == "deleteditems":
        return "deleted"
    if "recoverable" in name:
        return "recoverable"
    if "archive" in name:
        return "archive"
    folder_class = str(getattr(folder, "folder_class", "")).strip().upper()
    if name == "folder" and folder_class == "IPF.NOTE":
        return "custom"
    return "other"


def _attachment_metadata(value: Any) -> ExchangeAttachmentMetadata:
    return ExchangeAttachmentMetadata(
        attachment_id=_attachment_id(value),
        filename=str(value.name or "attachment"),
        media_type=str(value.content_type or "application/octet-stream"),
        size=int(value.size or 0),
        is_item_attachment=_is_item_attachment(value),
    )


def _attachment_id(value: Any) -> str:
    attachment_id = getattr(value, "attachment_id", None)
    raw_id = getattr(attachment_id, "id", None)
    if not raw_id:
        raise ExchangeItemNotFound("attachment was not found")
    return str(raw_id)


def _is_item_attachment(value: Any) -> bool:
    marker = getattr(value, "is_item_attachment", None)
    return bool(marker) if marker is not None else isinstance(value, ItemAttachment)


def _split_references(value: Any) -> tuple[str, ...]:
    if not value:
        return ()
    return tuple(part for part in str(value).split() if part)


def _email(value: Any) -> str | None:
    if value is None:
        return None
    address = getattr(value, "email_address", value)
    return _normalize_mailbox(str(address)) if address else None


def _emails(values: Any) -> tuple[str, ...]:
    return tuple(
        address
        for value in values or ()
        if (address := _email(value)) is not None
    )


def _reply_recipients(source: Any, mailbox: str, mode: Literal["sender", "all"]) -> tuple[str, ...]:
    candidates: list[str] = []
    sender = _email(getattr(source, "sender", None) or getattr(source, "author", None))
    if sender:
        candidates.append(sender)
    if mode == "all":
        candidates.extend(_emails(source.to_recipients))
    return _dedupe_without(candidates, mailbox)


def _reply_cc(source: Any, mailbox: str) -> tuple[str, ...]:
    return _dedupe_without(list(_emails(source.cc_recipients)), mailbox)


def _dedupe_without(values: list[str], excluded: str) -> tuple[str, ...]:
    excluded_normalized = _normalize_mailbox(excluded)
    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        normalized = _normalize_mailbox(value)
        if normalized != excluded_normalized and normalized not in seen:
            seen.add(normalized)
            result.append(normalized)
    return tuple(result)


def _reply_subject(subject: str) -> str:
    return subject if subject.lower().startswith("re:") else f"Re: {subject}"


def _normalize_mailbox(value: str) -> str:
    normalized = value.strip().lower()
    if not normalized or "\r" in normalized or "\n" in normalized:
        raise ValueError("invalid mailbox")
    return normalized


def _utc_or_none(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        raise ValueError("Exchange returned a naive datetime")
    return value.astimezone(UTC)


def _validate_page(offset: int, limit: int) -> None:
    if offset < 0 or limit < 1:
        raise ValueError("invalid pagination")
