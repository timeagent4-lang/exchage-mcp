from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

from mail_mcp.adapters.ews_probe import EwsCapabilityProbe
from mail_mcp.domain.exchange import (
    ExchangeAttachmentMetadata,
    ExchangeFolder,
    ExchangeMessage,
    ExchangeMessageSummary,
    ExchangePage,
)


class _Provider:
    def __init__(self) -> None:
        self.account = SimpleNamespace(
            version=SimpleNamespace(
                build=SimpleNamespace(
                    major_version=14,
                    minor_version=3,
                    major_build=123,
                    minor_build=4,
                ),
                api_version="Exchange2010_SP2",
            )
        )

    def get_account(self, _mailbox: str, *, for_write: bool = False) -> Any:
        assert for_write is False
        return self.account


class _Adapter:
    def __init__(self) -> None:
        self.list_calls = 0

    def list_folders(self, _mailbox: str) -> tuple[ExchangeFolder, ...]:
        return (
            ExchangeFolder("inbox", None, "Inbox", "inbox", 1, 1),
            ExchangeFolder("sent", None, "Sent Items", "sent", 0, 0),
        )

    def list_messages(
        self, _mailbox: str, _folder_id: str, *, offset: int, limit: int
    ) -> ExchangePage[ExchangeMessageSummary]:
        assert (offset, limit) == (0, 1)
        self.list_calls += 1
        message = ExchangeMessageSummary(
            item_id="m1",
            change_key="ck1",
            folder_id="inbox",
            subject="probe",
            sender="sender@example.net",
            to=("user@company.com",),
            cc=(),
            bcc=(),
            received_at=datetime(2026, 8, 14, tzinfo=UTC),
            sent_at=None,
            is_read=False,
            has_attachments=True,
            size=100,
        )
        return ExchangePage((message,), False)

    def get_message(
        self, _mailbox: str, item_id: str, change_key: str | None = None
    ) -> ExchangeMessage:
        assert (item_id, change_key) == ("m1", "ck1")
        return ExchangeMessage(
            item_id="m1",
            change_key="ck1",
            folder_id="inbox",
            subject="probe",
            sender="sender@example.net",
            to=("user@company.com",),
            cc=(),
            bcc=(),
            received_at=datetime(2026, 8, 14, tzinfo=UTC),
            sent_at=None,
            is_read=False,
            has_attachments=True,
            size=100,
            body_text="body",
            body_html=None,
            internet_message_id="<m1@example.net>",
            references=(),
            attachments=(
                ExchangeAttachmentMetadata(
                    attachment_id="att-1",
                    filename="report.pdf",
                    media_type="application/pdf",
                    size=100,
                    is_item_attachment=False,
                ),
            ),
        )


class _Field:
    def __init__(self, name: str) -> None:
        self.name = name


class _MessageClass:
    @classmethod
    def supported_fields(cls, _version: Any) -> tuple[_Field, ...]:
        return (_Field("in_reply_to"), _Field("references"))


def test_read_only_probe_records_actual_old_build_and_does_not_write() -> None:
    adapter = _Adapter()
    probe = EwsCapabilityProbe(
        _Provider(),
        adapter,
        message_cls=_MessageClass,
        clock=lambda: datetime(2026, 8, 14, 4, 0, tzinfo=UTC),
    )

    report = probe.run_read_only("user@company.com")

    assert report.exchange_build == "14.3.123.4"
    assert report.api_version == "Exchange2010_SP2"
    assert report.folder_kinds == ("inbox", "sent")
    assert report.read_sample_found is True
    assert report.unread_state_preserved is True
    assert report.attachment_metadata_observed is True
    assert report.thread_headers_supported is True
    assert report.native_reply_tested is False
    assert report.send_and_save_copy_tested is False
    assert report.checked_at == datetime(2026, 8, 14, 4, 0, tzinfo=UTC)
    assert adapter.list_calls == 2
