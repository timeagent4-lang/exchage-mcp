"""兼容个人邮箱并支持固定管理员代理访问的 OutlookClient。

核心概念：

* ``Credentials`` 中的 landid/password 表示“使用谁登录 Exchange”。
* ``Account.primary_smtp_address`` 表示“登录后打开哪个邮箱”。
* 管理员客户端的 ``self.account`` 始终是管理员邮箱，用于草稿和发件。
* 代理员工邮箱通过 ``get_delegated_account(mailbox)`` 按需创建，只用于读取和状态修改。

本实现继续使用 EWS DELEGATE 模式，不引入 Impersonation、数据库白名单或新身份系统。
"""

import logging
from datetime import datetime
from typing import Dict, Optional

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


class OutlookClientError(Exception):
    """所有本地 OutlookClient 业务错误的基类。"""


class MailboxNotAllowedError(OutlookClientError):
    """目标邮箱未列入 OUTLOOK_DELEGATED_MAILBOXES。"""


class AttachmentNotFoundError(OutlookClientError):
    """邮件存在，但调用方提供的 EWS Attachment ID 不存在。"""


class UnsupportedAttachmentTypeError(OutlookClientError):
    """附件不是第一版支持的普通 FileAttachment。"""


class FlagsStatus(ExtendedProperty):
    """读取 Outlook 跟进标记的扩展 MAPI 属性。"""

    property_tag = 0x1090
    property_type = "Integer"


try:
    Message.register("flag_status", FlagsStatus)
except Exception:
    # exchangelib 不允许重复注册同名字段；模块热加载时忽略已注册状态。
    pass


class OutlookClient:
    """同时提供现有个人邮箱操作和新增管理员代理邮箱操作。"""

    def __init__(self, config: OutlookConfig):
        self.config = config

        # 缓存键为规范化后的邮箱地址，值为已经完成 EWS Account 初始化的代理邮箱。
        # 缓存不保存邮件正文，也不会复制管理员密码。
        self._delegated_accounts: Dict[str, Account] = {}

        # 对个人客户端，这里创建员工邮箱；对管理员客户端，这里创建固定管理员邮箱。
        self.account = self._connect()

    def _connect(self) -> Account:
        """创建当前客户端的主 Account，并保持原有初始化入口不变。"""

        return self._create_account(self.config.email)

    def _create_account(self, mailbox: str) -> Account:
        """使用同一登录身份打开指定邮箱。

        这是本次改造最关键的复用点。原 `_connect()` 固定使用 `self.config.email`；现在把
        目标邮箱变成参数，使管理员登录身份能够打开 Exchange 已经授权的其他邮箱。
        """

        try:
            # 保留照片中现有 TLS Adapter 行为，不在本次业务改造中另做证书体系迁移。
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
                primary_smtp_address=mailbox,
                config=exchange_config,
                autodiscover=False,
                access_type=DELEGATE,
            )
            logger.info("Exchange Account 初始化成功: mailbox=%s", mailbox)
            return account
        except Exception:
            # 不记录 password；Exchange 真实异常继续抛给 MCP 层映射为稳定错误码。
            logger.exception("Exchange Account 初始化失败: mailbox=%s", mailbox)
            raise

    def get_delegated_account(self, mailbox: str) -> Account:
        """校验应用白名单，并按需返回代理邮箱 Account。

        白名单检查发生在 `_create_account()` 前，因此不允许的邮箱不会收到 EWS 请求。
        通过白名单后，Exchange 仍会验证管理员登录身份对该邮箱是否有 FullAccess。
        """

        normalized_mailbox = mailbox.strip().lower()
        allowed = set(self.config.delegated_mailboxes)
        if normalized_mailbox not in allowed:
            raise MailboxNotAllowedError(normalized_mailbox)

        account = self._delegated_accounts.get(normalized_mailbox)
        if account is None:
            account = self._create_account(normalized_mailbox)
            self._delegated_accounts[normalized_mailbox] = account
        return account

    # ------------------------------------------------------------------
    # Account 级共用操作
    # ------------------------------------------------------------------

    def _list_account_emails(
        self,
        account: Account,
        limit: int = 20,
        unread_only: bool = False,
        start_date: Optional[datetime] = None,
        end_date: Optional[datetime] = None,
    ):
        """针对传入 Account 构建邮件列表查询，个人与代理路径共用。"""

        emails = account.inbox.all()
        if unread_only:
            emails = emails.filter(is_read=False)
        if start_date is not None:
            emails = emails.filter(datetime_received__gte=start_date)
        if end_date is not None:
            emails = emails.filter(datetime_received__lte=end_date)

        # 服务器端排序后切片，避免一次把整个 Inbox 拉到 MCP 进程。
        return emails.order_by("-datetime_received")[:limit]

    def _search_account_emails(
        self,
        account: Account,
        keyword: str,
        limit: int = 10,
    ):
        """在指定 Account 的 Inbox 主题或正文中执行现有模糊搜索。"""

        query = Q(subject__icontains=keyword) | Q(body__icontains=keyword)
        return account.inbox.filter(query).order_by("-datetime_received")[:limit]

    def _get_account_email(self, account: Account, email_id: str):
        """在指定邮箱内使用 EWS Item ID 获取一封完整邮件。"""

        return account.inbox.get(id=email_id)

    @staticmethod
    def _recipient_mailboxes(addresses):
        """沿用原客户端的收件人转换方式，统一生成 exchangelib Mailbox。"""

        return [Mailbox(email_address=value) for value in (addresses or [])]

    @staticmethod
    def _body_value(body: str, use_html: bool):
        """显式区分 HTMLBody 与普通文本，避免 HTML 被客户端当作纯文本显示。"""

        return HTMLBody(body) if use_html else body

    # ------------------------------------------------------------------
    # 现有个人邮箱公共方法：继续默认使用 self.account
    # ------------------------------------------------------------------

    def get_calendar(self):
        """返回主邮箱默认日历。"""

        return self.account.calendar

    def get_inbox(self):
        """返回主邮箱 Inbox。"""

        return self.account.inbox

    def search(self, keyword: str, limit: int = 10):
        """搜索当前个人主邮箱；现有 MCP 工具继续调用这个方法。"""

        return self._search_account_emails(self.account, keyword, limit)

    def get_emails(
        self,
        limit: int = 20,
        unread_only: bool = False,
        start_date: Optional[datetime] = None,
        end_date: Optional[datetime] = None,
    ):
        """列出当前个人主邮箱邮件。"""

        return self._list_account_emails(
            self.account,
            limit,
            unread_only,
            start_date,
            end_date,
        )

    def get_email_by_id(self, email_id: str):
        """从当前个人主邮箱读取 EWS Item。"""

        return self._get_account_email(self.account, email_id)

    def create_mail_draft(self, subject: str, body: str, to_recipients):
        """保留现有个人邮箱草稿行为。"""

        draft = Message(
            account=self.account,
            folder=self.account.drafts,
            subject=subject,
            body=body,
            to_recipients=self._recipient_mailboxes(to_recipients),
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
        """保留个人会议草稿，不扩展为管理员代理日历功能。"""

        draft = CalendarItem(
            account=self.account,
            folder=self.account.calendar,
            subject=subject,
            body=body,
            start=start_date,
            end=end_date,
            required_attendees=self._recipient_mailboxes(attendees),
            is_draft=True,
        )
        draft.save()
        return draft

    def mark_as_read(self, message: Message) -> bool:
        """保留现有 Message 级已读方法。"""

        message.is_read = True
        message.save()
        return True

    def mark_as_unread(self, message: Message) -> bool:
        """保留现有 Message 级未读方法。"""

        message.is_read = False
        message.save()
        return True

    def reply_to_email(
        self,
        original_email: Message,
        body: str,
        use_html: bool = False,
    ) -> bool:
        """保留个人邮箱原生 Reply，不改变现有个人工具的会话行为。"""

        try:
            reply = original_email.create_reply()
            reply.body = self._body_value(body, use_html)
            reply.send()
            return True
        except Exception:
            logger.exception("个人邮箱原生回复失败")
            return False

    # ------------------------------------------------------------------
    # 新增代理邮箱读取与状态操作
    # ------------------------------------------------------------------

    def list_delegated_emails(
        self,
        mailbox: str,
        limit: int = 20,
        unread_only: bool = False,
        start_date: Optional[datetime] = None,
        end_date: Optional[datetime] = None,
    ):
        """列出一个白名单代理邮箱的邮件。"""

        account = self.get_delegated_account(mailbox)
        return self._list_account_emails(
            account,
            limit,
            unread_only,
            start_date,
            end_date,
        )

    def search_delegated_emails(
        self,
        mailbox: str,
        keyword: str,
        limit: int = 10,
    ):
        """搜索一个白名单代理邮箱。"""

        account = self.get_delegated_account(mailbox)
        return self._search_account_emails(account, keyword, limit)

    def get_delegated_email(self, mailbox: str, email_id: str):
        """使用 mailbox + EWS Item ID 获取代理邮件。

        ``email_id`` 只在所属邮箱上下文中使用；MCP 端必须始终把 ``mailbox`` 和
        ``email_id`` 一起返回并在后续调用中一起传回。
        """

        account = self.get_delegated_account(mailbox)
        return self._get_account_email(account, email_id)

    def get_delegated_attachment(
        self,
        mailbox: str,
        email_id: str,
        attachment_id: str,
    ):
        """定位代理邮件中的一个附件对象，二进制返回格式由 MCP 层负责。"""

        message = self.get_delegated_email(mailbox, email_id)
        for attachment in message.attachments:
            current_id = getattr(
                getattr(attachment, "attachment_id", None),
                "id",
                None,
            )
            if current_id == attachment_id:
                return attachment
        raise AttachmentNotFoundError(attachment_id)

    def mark_delegated_email(
        self,
        mailbox: str,
        email_id: str,
        is_read: bool,
    ) -> bool:
        """设置一个代理邮件的已读状态；重复设置相同值是幂等操作。"""

        message = self.get_delegated_email(mailbox, email_id)
        message.is_read = is_read
        message.save()
        return True

    # ------------------------------------------------------------------
    # 新增固定管理员写操作
    # ------------------------------------------------------------------

    def create_admin_draft(
        self,
        to_recipients,
        subject: str,
        body: str,
        cc_recipients=None,
        bcc_recipients=None,
        use_html: bool = False,
    ):
        """只在管理员主邮箱 Drafts 中创建草稿。"""

        draft = Message(
            account=self.account,
            folder=self.account.drafts,
            subject=subject,
            body=self._body_value(body, use_html),
            to_recipients=self._recipient_mailboxes(to_recipients),
            cc_recipients=self._recipient_mailboxes(cc_recipients),
            bcc_recipients=self._recipient_mailboxes(bcc_recipients),
            is_draft=True,
        )
        draft.save()
        return draft

    def send_admin_email(
        self,
        to_recipients,
        subject: str,
        body: str,
        cc_recipients=None,
        bcc_recipients=None,
        use_html: bool = False,
    ) -> bool:
        """使用管理员主 Account 发送新邮件。

        方法没有 from_mailbox 参数，因此 Agent 无法通过 MCP Tool 改变发件身份。
        """

        message = Message(
            account=self.account,
            subject=subject,
            body=self._body_value(body, use_html),
            to_recipients=self._recipient_mailboxes(to_recipients),
            cc_recipients=self._recipient_mailboxes(cc_recipients),
            bcc_recipients=self._recipient_mailboxes(bcc_recipients),
        )
        message.send_and_save()
        return True

    def reply_from_admin(
        self,
        source_mailbox: str,
        email_id: str,
        body: str,
        use_html: bool = False,
    ):
        """读取代理邮箱原邮件，再由管理员发送一封新的业务回复。

        按已确认的简化方案，这里故意不调用 ``original.create_reply()``。这样不会尝试
        用员工邮箱身份发件，但也不会保留 Exchange 原生会话线程。
        """

        original = self.get_delegated_email(source_mailbox, email_id)
        # 部分 Exchange 版本或邮件类型只填 author，因此 sender 为空时回退 author。
        sender = getattr(original, "sender", None) or getattr(original, "author", None)
        recipient = getattr(sender, "email_address", None)
        if not recipient:
            raise ValueError("原邮件没有可回复的发送者地址")

        subject = original.subject or ""
        if not subject.lower().startswith("re:"):
            subject = "Re: " + subject

        self.send_admin_email(
            [recipient],
            subject,
            body,
            use_html=use_html,
        )
        return {
            "source_mailbox": source_mailbox.strip().lower(),
            "source_email_id": email_id,
            "recipient": recipient,
            "subject": subject,
        }
