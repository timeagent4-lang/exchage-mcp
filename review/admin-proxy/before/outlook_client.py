"""照片推断的现有 OutlookClient 最小实现。

本文件只复原本次管理员代理改造所依赖的个人邮箱路径。照片外的业务方法没有补写。
当前结构的关键特点是：``self.account`` 永远由 ``self.config.email`` 创建，所以一个
``OutlookClient`` 实例只能操作一个人的邮箱。
"""

import logging
from datetime import datetime
from typing import Optional

from exchangelib import (
    DELEGATE,
    Account,
    CalendarItem,
    Configuration,
    Credentials,
    HTMLBody,
    Mailbox,
    Message,
    Q,
)
from exchangelib.extended_properties import ExtendedProperty
from exchangelib.protocol import BaseProtocol, NoVerifyHTTPAdapter

from config import OutlookConfig


logger = logging.getLogger(__name__)


class FlagsStatus(ExtendedProperty):
    """读取 Outlook 跟进标记的扩展 MAPI 属性。"""

    property_tag = 0x1090
    property_type = "Integer"


try:
    # 重复注册会抛异常；原照片采用 try/except 保证模块重复导入时仍可运行。
    Message.register("flag_status", FlagsStatus)
except Exception:
    pass


class OutlookClient:
    """封装当前员工单个邮箱的常用 EWS 操作。"""

    def __init__(self, config: OutlookConfig):
        self.config = config
        # 现有实现初始化时立即连接，并把当前员工邮箱固定在 self.account。
        self.account = self._connect()

    def _connect(self) -> Account:
        """使用 config 中的登录凭据打开 config.email 对应邮箱。"""

        try:
            # 照片显示现有内网环境使用 NoVerifyHTTPAdapter。
            # 这会关闭 TLS 证书验证，生产合并时应确认是否确有内部证书限制。
            BaseProtocol.HTTP_ADAPTER_CLS = NoVerifyHTTPAdapter

            credentials = Credentials(
                username=self.config.landid,
                password=self.config.password,
            )
            exchange_config = Configuration(
                server=self.config.server,
                credentials=credentials,
            )
            account = Account(
                primary_smtp_address=self.config.email,
                config=exchange_config,
                autodiscover=False,
                access_type=DELEGATE,
            )
            logger.info("Outlook 邮箱连接成功: %s", self.config.email)
            return account
        except Exception:
            logger.exception("Outlook 邮箱连接失败: %s", self.config.email)
            raise

    def get_calendar(self):
        """返回当前员工邮箱的默认日历目录。"""

        return self.account.calendar

    def get_inbox(self):
        """返回当前员工邮箱的 Inbox。"""

        return self.account.inbox

    def search(self, keyword: str, limit: int = 10):
        """在当前员工 Inbox 的主题和正文中搜索关键字。"""

        query = Q(subject__icontains=keyword) | Q(body__icontains=keyword)
        return self.get_inbox().filter(query)[:limit]

    def get_emails(
        self,
        limit: int = 20,
        unread_only: bool = False,
        start_date: Optional[datetime] = None,
        end_date: Optional[datetime] = None,
    ):
        """按收件时间返回当前员工 Inbox 邮件。"""

        emails = self.get_inbox().all()
        if unread_only:
            emails = emails.filter(is_read=False)
        if start_date is not None:
            emails = emails.filter(datetime_received__gte=start_date)
        if end_date is not None:
            emails = emails.filter(datetime_received__lte=end_date)
        return emails.order_by("-datetime_received")[:limit]

    def get_email_by_id(self, email_id: str):
        """使用 EWS Item ID 从当前员工 Inbox 获取一封邮件。"""

        return self.get_inbox().get(id=email_id)

    def create_mail_draft(self, subject: str, body: str, to_recipients):
        """在当前员工邮箱 Drafts 中创建新邮件草稿。"""

        recipients = [Mailbox(email_address=value) for value in to_recipients]
        draft = Message(
            account=self.account,
            folder=self.account.drafts,
            subject=subject,
            body=body,
            to_recipients=recipients,
            is_draft=True,
        )
        draft.save()
        return draft

    def create_meeting_draft(
        self,
        subject: str,
        body: str,
        start_date: datetime,
        end_date: datetime,
        attendees,
    ):
        """保留照片中可见的会议草稿入口，管理员代理改造不改变它。"""

        attendee_mailboxes = [Mailbox(email_address=value) for value in attendees]
        draft = CalendarItem(
            account=self.account,
            folder=self.account.calendar,
            subject=subject,
            body=body,
            start=start_date,
            end=end_date,
            required_attendees=attendee_mailboxes,
            is_draft=True,
        )
        draft.save()
        return draft

    def mark_as_read(self, message: Message) -> bool:
        """把已经取得的 Message 保存为已读。"""

        message.is_read = True
        message.save()
        return True

    def mark_as_unread(self, message: Message) -> bool:
        """把已经取得的 Message 保存为未读。"""

        message.is_read = False
        message.save()
        return True

    def reply_to_email(
        self,
        original_email: Message,
        body: str,
        use_html: bool = False,
    ) -> bool:
        """使用当前员工邮箱执行 Exchange 原生 Reply。"""

        try:
            reply = original_email.create_reply()
            reply.body = HTMLBody(body) if use_html else body
            reply.send()
            return True
        except Exception:
            logger.exception("回复邮件失败")
            return False

