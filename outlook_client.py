import logging
from datetime import datetime
from typing import List, Optional

from exchangelib import (
    Q,
    Account,
    Attendee,
    CalendarItem,
    Configuration,
    Credentials,
    DELEGATE,
    ExtendedProperty,
    Mailbox,
    Message,
)
from exchangelib.folders import Inbox
from exchangelib.protocol import BaseProtocol, NoVerifyHTTPAdapter

from config import OutlookConfig
from mail_operations import MailOperations
from write_operations import WriteOperations
from calendar_operations import CalendarOperations


logger = logging.getLogger(__name__)


class FlagStatus(ExtendedProperty):
    property_tag = 0x1090
    property_type = "Integer"


try:
    Message.register("flag_status", FlagStatus)
except Exception:
    pass


class OutlookClient(MailOperations, WriteOperations, CalendarOperations):
    """使用固定服务凭据访问当前请求者邮箱的 Exchange 客户端。"""

    def __init__(self, config: OutlookConfig):
        self.config = config
        self.account = self._connect()

    def _connect(self) -> Account:
        try:
            account = self._create_account(self.config.email)
            logger.info("Exchange 邮箱连接成功")
            return account
        except Exception as exc:
            logger.error("连接失败: error_type=%s", exc.__class__.__name__)
            raise

    def _create_account(self, mailbox: str) -> Account:
        BaseProtocol.HTTP_ADAPTER_CLS = NoVerifyHTTPAdapter
        credentials = Credentials(
            username=self.config.landid,
            password=self.config.password,
        )
        exchange_config = Configuration(
            server=self.config.server,
            credentials=credentials,
        )
        return Account(
            primary_smtp_address=mailbox,
            config=exchange_config,
            autodiscover=self.config.autodiscover,
            access_type=DELEGATE,
        )

    @staticmethod
    def _body(body, use_html):
        if use_html:
            from exchangelib import HTMLBody

            return HTMLBody(body)
        return body

    def get_calendar(self) -> CalendarItem:
        """获取当前请求者的日程。"""
        return self._tool_folder("calendar")

    def get_inbox(self) -> Inbox:
        """获取当前请求者的收件箱。"""
        return self._tool_folder("inbox")

    def search(self, keyword, limit: int = 10):
        """搜索当前请求者收件箱中主题包含关键词的邮件。"""
        filter_query = Q(subject__contains=keyword)
        return (
            self.get_inbox()
            .filter(filter_query)
            .order_by("-datetime_sent")[:limit]
        )

    def create_email_draft(self, subject, body, to_emails) -> bool:
        """在当前请求者邮箱中创建邮件草稿。"""
        try:
            recipients = [Mailbox(email_address=email) for email in to_emails]
            draft = Message(
                account=self.account,
                folder=self.account.drafts,
                subject=subject,
                body=body,
                to_recipients=recipients,
                is_draft=True,
            )
            draft.save()
            return True
        except Exception as exc:
            logger.error(
                "存入草稿箱失败: error_type=%s", exc.__class__.__name__
            )
            return False

    def create_meeting_draft(
        self,
        subject,
        body,
        to_emails,
        start_date=None,
        end_date=None,
    ) -> bool:
        """在当前请求者日历中创建会议并向参会人发送邀请。"""
        try:
            attendees = [
                Attendee(mailbox=Mailbox(email_address=email))
                for email in to_emails
            ]
            draft = CalendarItem(
                account=self.account,
                folder=self.get_calendar(),
                subject=subject,
                start=start_date,
                end=end_date,
                body=body,
                required_attendees=attendees,
                is_draft=True,
            )
            draft.save(send_meeting_invitations="SendToAllAndSaveCopy")
            return True
        except Exception as exc:
            logger.error(
                "存入会议草稿箱失败: error_type=%s", exc.__class__.__name__
            )
            return False

    def get_meeting(
        self,
        start_date: datetime = None,
        end_date: datetime = None,
        limit: int = 10,
    ) -> List[CalendarItem]:
        """获取当前请求者的日程列表。"""
        rows = (
            self.get_calendar()
            .view(start=start_date, end=end_date)
            .only("id", "changekey", "start")
            .order_by("start")[:limit]
        )
        return [self._tool_item(row.id, ("calendar",), only_fields=[
            "subject", "start", "end", "body", "location", "organizer",
            "required_attendees",
        ]) for row in rows]

    def get_emails(
        self,
        start_date: datetime = None,
        end_date: datetime = None,
        limit: int = None,
        unread_only: bool = False,
    ) -> List[Message]:
        """获取当前请求者的邮件列表。"""
        if not limit:
            limit = 1000
        inbox = self.get_inbox()
        filters = {
            "datetime_received__range": (start_date, end_date),
        }
        if unread_only:
            filters["is_read"] = False
        rows = (
            inbox.filter(**filters)
            .only("id", "changekey", "datetime_received")
            .order_by("-datetime_received")[:limit]
        )
        fields = ["subject", "sender", "datetime_received", "body", "is_read"]
        if Message.get_field_by_fieldname("text_body").supports_version(self.account.version):
            fields.append("text_body")
        return [self._tool_item(row.id, ("inbox",), only_fields=fields) for row in rows]

    def get_emails1(
        self, limit: int = 10, unread_only: bool = False
    ) -> List[Message]:
        """获取当前请求者最近的邮件列表。"""
        inbox = self.get_inbox()
        emails = inbox.filter(is_read=False) if unread_only else inbox.all()
        return emails.order_by("-datetime_received")[:limit]

    def get_email_by_id(self, message_id: str) -> Optional[Message]:
        """根据 ID 获取当前请求者邮箱中的邮件。"""
        try:
            return self.account.inbox.get(id=message_id)
        except Exception as exc:
            logger.error(
                "获取邮件失败: error_type=%s", exc.__class__.__name__
            )
            return None

    def mark_as_read(self, message: Message) -> bool:
        try:
            message.is_read = True
            message.save()
            return True
        except Exception as exc:
            logger.error(
                "标记邮件为已读失败: error_type=%s", exc.__class__.__name__
            )
            return False

    def mark_as_unread(self, message: Message) -> bool:
        try:
            message.is_read = False
            message.save()
            return True
        except Exception as exc:
            logger.error(
                "标记邮件为未读失败: error_type=%s", exc.__class__.__name__
            )
            return False

    def reply_to_email(
        self, original_email: Message, body: str, html: bool = False
    ) -> bool:
        try:
            reply = original_email.create_reply()
            reply.body = self._body(body, html)
            reply.send()
            logger.info("回复已发送")
            return True
        except Exception as exc:
            logger.error(
                "回复邮件失败: error_type=%s", exc.__class__.__name__
            )
            return False
