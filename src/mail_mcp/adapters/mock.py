from __future__ import annotations

import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Literal

from mail_mcp.domain.exchange import (
    ExchangeAttachment,
    ExchangeAttachmentMetadata,
    ExchangeFolder,
    ExchangeItemNotFound,
    ExchangeMessage,
    ExchangeMessageSummary,
    ExchangePage,
    ExchangeSearchQuery,
    ExchangeSendReceipt,
)


@dataclass
class _MailboxState:
    folders: dict[str, ExchangeFolder]
    messages: dict[str, ExchangeMessage]
    attachment_contents: dict[str, bytes]


class MockExchangeAdapter:
    """Deterministic, thread-safe ExchangePort for offline development."""

    def __init__(self, *, clock: Callable[[], datetime] | None = None) -> None:
        self._clock = clock or (lambda: datetime.now(UTC))
        self._mailboxes: dict[str, _MailboxState] = {}
        self._failures: dict[str, list[Exception]] = {}
        self._counter = 0
        self._lock = threading.RLock()
        self.attachment_content_reads = 0

    def seed_mailbox(
        self,
        mailbox: str,
        *,
        folders: Sequence[ExchangeFolder],
        messages: Sequence[ExchangeMessage],
        attachment_contents: Mapping[str, bytes],
    ) -> None:
        with self._lock:
            self._mailboxes[_mailbox(mailbox)] = _MailboxState(
                folders={folder.folder_id: folder for folder in folders},
                messages={message.item_id: message for message in messages},
                attachment_contents=dict(attachment_contents),
            )

    def seed_demo_mailbox(self, mailbox: str) -> None:
        """Create a small deterministic mailbox for local MCP integration."""

        normalized = _mailbox(mailbox)
        domain = normalized.rpartition("@")[2]
        now = _aware_utc(self._clock())
        attachment = b"Mock Exchange attachment for offline development.\n"
        folders = (
            ExchangeFolder("mock-inbox", None, "Inbox", "inbox", 1, 1),
            ExchangeFolder("mock-sent", None, "Sent Items", "sent", 0, 0),
        )
        message = ExchangeMessage(
            item_id="mock-message-1",
            change_key="mock-change-1",
            folder_id="mock-inbox",
            subject="Mock Exchange mailbox is ready",
            sender=f"mock-sender@{domain}",
            to=(normalized,),
            cc=(),
            bcc=(),
            received_at=now,
            sent_at=now,
            is_read=False,
            has_attachments=True,
            size=1024,
            body_text=(
                "This message exists only in the offline Mock Exchange backend."
            ),
            body_html=None,
            internet_message_id=f"<mock-message-1@{domain}>",
            references=(),
            attachments=(
                ExchangeAttachmentMetadata(
                    attachment_id="mock-attachment-1",
                    filename="mock-readme.txt",
                    media_type="text/plain",
                    size=len(attachment),
                    is_item_attachment=False,
                ),
            ),
        )
        self.seed_mailbox(
            normalized,
            folders=folders,
            messages=(message,),
            attachment_contents={"mock-attachment-1": attachment},
        )

    def fail_next(self, method: str, error: Exception) -> None:
        with self._lock:
            self._failures.setdefault(method, []).append(error)

    def list_folders(self, mailbox: str) -> tuple[ExchangeFolder, ...]:
        with self._lock:
            self._maybe_fail("list_folders")
            state = self._state(mailbox)
            return tuple(state.folders.values())

    def list_messages(
        self, mailbox: str, folder_id: str, *, offset: int, limit: int
    ) -> ExchangePage[ExchangeMessageSummary]:
        with self._lock:
            self._maybe_fail("list_messages")
            state = self._state(mailbox)
            self._folder(state, folder_id)
            messages = [
                message for message in state.messages.values() if message.folder_id == folder_id
            ]
            messages.sort(key=_message_time, reverse=True)
            return _page(messages, offset, limit)

    def search_messages(
        self,
        mailbox: str,
        folder_id: str,
        query: ExchangeSearchQuery,
        *,
        offset: int,
        limit: int,
    ) -> ExchangePage[ExchangeMessageSummary]:
        with self._lock:
            self._maybe_fail("search_messages")
            state = self._state(mailbox)
            self._folder(state, folder_id)
            messages = [
                message
                for message in state.messages.values()
                if message.folder_id == folder_id and _matches(message, query)
            ]
            messages.sort(key=_message_time, reverse=True)
            return _page(messages, offset, limit)

    def get_message(
        self, mailbox: str, item_id: str, change_key: str | None = None
    ) -> ExchangeMessage:
        with self._lock:
            self._maybe_fail("get_message")
            message = self._state(mailbox).messages.get(item_id)
            if message is None or (change_key is not None and message.change_key != change_key):
                raise ExchangeItemNotFound("message was not found")
            return message

    def get_attachment(
        self, mailbox: str, item_id: str, attachment_id: str
    ) -> ExchangeAttachment:
        with self._lock:
            self._maybe_fail("get_attachment")
            state = self._state(mailbox)
            message = self.get_message(mailbox, item_id)
            metadata = next(
                (
                    item
                    for item in message.attachments
                    if item.attachment_id == attachment_id
                ),
                None,
            )
            if metadata is None or attachment_id not in state.attachment_contents:
                raise ExchangeItemNotFound("attachment was not found")
            self.attachment_content_reads += 1
            return ExchangeAttachment(
                attachment_id=metadata.attachment_id,
                filename=metadata.filename,
                media_type=metadata.media_type,
                size=metadata.size,
                is_item_attachment=metadata.is_item_attachment,
                content=state.attachment_contents[attachment_id],
            )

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
        with self._lock:
            self._maybe_fail("send_mail")
            return self._save_sent(
                sender_mailbox=sender_mailbox,
                to=to,
                cc=cc,
                bcc=bcc,
                subject=subject,
                body_text=body_text,
                in_reply_to=None,
                references=(),
            )

    def reply(
        self,
        *,
        mailbox: str,
        item_id: str,
        mode: Literal["sender", "all"],
        body_text: str,
    ) -> ExchangeSendReceipt:
        with self._lock:
            self._maybe_fail("reply")
            source = self.get_message(mailbox, item_id)
            recipients, cc = _reply_recipient_fields(source, mailbox, mode)
            references = _thread_references(source)
            return self._save_sent(
                sender_mailbox=mailbox,
                to=recipients,
                cc=cc,
                bcc=(),
                subject=_reply_subject(source.subject),
                body_text=body_text,
                in_reply_to=source.internet_message_id,
                references=references,
            )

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
        with self._lock:
            self._maybe_fail("send_linked_reply")
            return self._save_sent(
                sender_mailbox=sender_mailbox,
                to=to,
                cc=cc,
                bcc=(),
                subject=subject,
                body_text=body_text,
                in_reply_to=source.internet_message_id,
                references=_thread_references(source),
            )

    def _save_sent(
        self,
        *,
        sender_mailbox: str,
        to: tuple[str, ...],
        cc: tuple[str, ...],
        bcc: tuple[str, ...],
        subject: str,
        body_text: str,
        in_reply_to: str | None,
        references: tuple[str, ...],
    ) -> ExchangeSendReceipt:
        state = self._state(sender_mailbox)
        sent_folder = next(
            (folder for folder in state.folders.values() if folder.kind == "sent"), None
        )
        if sent_folder is None:
            raise ExchangeItemNotFound("Sent Items folder was not found")
        self._counter += 1
        item_id = f"mock-sent-{self._counter}"
        sent_at = _aware_utc(self._clock())
        message = ExchangeMessage(
            item_id=item_id,
            change_key=f"mock-change-{self._counter}",
            folder_id=sent_folder.folder_id,
            subject=subject,
            sender=_mailbox(sender_mailbox),
            to=to,
            cc=cc,
            bcc=bcc,
            received_at=None,
            sent_at=sent_at,
            is_read=True,
            has_attachments=False,
            size=len(subject.encode("utf-8")) + len(body_text.encode("utf-8")),
            body_text=body_text,
            body_html=None,
            internet_message_id=f"<{item_id}@mock.local>",
            references=references,
            attachments=(),
            in_reply_to=in_reply_to,
        )
        state.messages[item_id] = message
        state.folders[sent_folder.folder_id] = replace(
            sent_folder, total_count=sent_folder.total_count + 1
        )
        return ExchangeSendReceipt(
            sender=_mailbox(sender_mailbox),
            to=to,
            cc=cc,
            bcc=bcc,
            sent_at=sent_at,
            item_id=item_id,
        )

    def _state(self, mailbox: str) -> _MailboxState:
        state = self._mailboxes.get(_mailbox(mailbox))
        if state is None:
            raise ExchangeItemNotFound("mailbox was not found")
        return state

    @staticmethod
    def _folder(state: _MailboxState, folder_id: str) -> ExchangeFolder:
        folder = state.folders.get(folder_id)
        if folder is None:
            raise ExchangeItemNotFound("folder was not found")
        return folder

    def _maybe_fail(self, method: str) -> None:
        failures = self._failures.get(method)
        if failures:
            raise failures.pop(0)


def _page(
    messages: Sequence[ExchangeMessage], offset: int, limit: int
) -> ExchangePage[ExchangeMessageSummary]:
    if offset < 0 or limit < 1:
        raise ValueError("invalid pagination")
    selected = messages[offset : offset + limit]
    return ExchangePage(
        items=tuple(_summary(message) for message in selected),
        has_more=offset + limit < len(messages),
    )


def _summary(message: ExchangeMessage) -> ExchangeMessageSummary:
    fields = ExchangeMessageSummary.__dataclass_fields__
    return ExchangeMessageSummary(**{name: getattr(message, name) for name in fields})


def _matches(message: ExchangeMessage, query: ExchangeSearchQuery) -> bool:
    if query.text is not None:
        haystack = f"{message.subject}\n{message.body_text or ''}".lower()
        if query.text.lower() not in haystack:
            return False
    if query.sender is not None and (message.sender or "").lower() != query.sender.lower():
        return False
    if query.received_after is not None and (
        message.received_at is None or message.received_at < query.received_after
    ):
        return False
    if query.received_before is not None and (
        message.received_at is None or message.received_at > query.received_before
    ):
        return False
    return query.has_attachments is None or message.has_attachments == query.has_attachments


def _reply_recipient_fields(
    source: ExchangeMessage, mailbox: str, mode: Literal["sender", "all"]
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    to_candidates: list[str] = []
    cc_candidates: list[str] = []
    if source.sender:
        to_candidates.append(source.sender)
    if mode == "all":
        to_candidates.extend(source.to)
        cc_candidates.extend(source.cc)
    own = _mailbox(mailbox)
    seen: set[str] = set()
    to: list[str] = []
    cc: list[str] = []
    for candidates, destination in ((to_candidates, to), (cc_candidates, cc)):
        for candidate in candidates:
            normalized = _mailbox(candidate)
            if normalized != own and normalized not in seen:
                seen.add(normalized)
                destination.append(normalized)
    return tuple(to), tuple(cc)


def _thread_references(source: ExchangeMessage) -> tuple[str, ...]:
    references = list(source.references)
    if source.internet_message_id and source.internet_message_id not in references:
        references.append(source.internet_message_id)
    return tuple(references)


def _reply_subject(subject: str) -> str:
    return subject if subject.lower().startswith("re:") else f"Re: {subject}"


def _message_time(message: ExchangeMessage) -> datetime:
    return message.received_at or message.sent_at or datetime.min.replace(tzinfo=UTC)


def _mailbox(value: str) -> str:
    return value.strip().lower()


def _aware_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        raise ValueError("mock clock must be timezone-aware")
    return value.astimezone(UTC)
