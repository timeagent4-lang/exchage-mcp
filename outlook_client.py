import logging
from typing import List, Optional, Dict, Any
from exchangelib import Q, Account, Configuration, Credentials, DELEGATE, Message, CalendarItem, Mailbox, ExtendedProperty, Attendee
from exchangelib.folders import Inbox
from exchangelib.protocol import BaseProtocol, NoVerifyHTTPAdapter
from config import OutlookConfig
from datetime import datetime,timedelta
from zoneinfo import ZoneInfo

tz = ZoneInfo('Asia/Shanghai')

# 设置日志
# logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

class FlagStatus(ExtendedProperty):
    property_tag = 0x1090
    property_type = "Integer"

try:
    Message.register('flag_status', FlagStatus)
except:
    pass


class MailboxNotAllowedError(Exception):
    pass


class AttachmentNotFoundError(Exception):
    pass


class OutlookClient:
    """Outlook 邮件客户端"""

    def __init__(self, config: OutlookConfig):
        self.config = config
        self.account = self._connect()
        self._delegated_accounts = {}

    def _connect(self) -> Account:
        try:
            account = self._create_account(self.config.email)
            logger.info("成功连接到邮箱：%s", self.config.email)
            return account
        except Exception as e:
            logger.error("连接失败: error_type=%s", e.__class__.__name__)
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
            autodiscover=False,
            access_type=DELEGATE,
        )

    def get_delegated_account(self, mailbox: str) -> Account:
        normalized = mailbox.strip().lower()
        if normalized not in self.config.delegated_mailboxes:
            raise MailboxNotAllowedError(normalized)
        if normalized not in self._delegated_accounts:
            self._delegated_accounts[normalized] = self._create_account(normalized)
        return self._delegated_accounts[normalized]

    def list_delegated_emails(
        self, mailbox, limit=20, unread_only=False, start_date=None, end_date=None
    ):
        inbox = self.get_delegated_account(mailbox).inbox
        emails = inbox.all()
        if unread_only:
            emails = emails.filter(is_read=False)
        if start_date is not None:
            emails = emails.filter(datetime_received__gte=start_date)
        if end_date is not None:
            emails = emails.filter(datetime_received__lte=end_date)
        return emails.order_by("-datetime_received")[:limit]

    def search_delegated_emails(self, mailbox, keyword, limit=10):
        query = Q(subject__contains=keyword) | Q(body__contains=keyword)
        inbox = self.get_delegated_account(mailbox).inbox
        return inbox.filter(query).order_by("-datetime_received")[:limit]

    def get_delegated_email(self, mailbox, email_id):
        return self.get_delegated_account(mailbox).inbox.get(id=email_id)

    def get_delegated_attachment(self, mailbox, email_id, attachment_id):
        message = self.get_delegated_email(mailbox, email_id)
        for attachment in message.attachments:
            current_id = getattr(getattr(attachment, "attachment_id", None), "id", None)
            if current_id == attachment_id:
                return attachment
        raise AttachmentNotFoundError(attachment_id)

    def get_delegated_meetings(
        self, mailbox, start_date, end_date, limit=10
    ):
        calendar = self.get_delegated_account(mailbox).calendar
        return (
            calendar.view(start=start_date, end=end_date)
            .order_by("start")[:limit]
        )

    def mark_delegated_email(self, mailbox, email_id, is_read):
        message = self.get_delegated_email(mailbox, email_id)
        message.is_read = is_read
        message.save()
        return True

    @staticmethod
    def _recipients(values):
        return [Mailbox(email_address=value) for value in (values or [])]

    @staticmethod
    def _body(body, use_html):
        if use_html:
            from exchangelib import HTMLBody

            return HTMLBody(body)
        return body

    def create_admin_draft(
        self,
        to_recipients,
        subject,
        body,
        cc_recipients=None,
        bcc_recipients=None,
        use_html=False,
    ):
        draft = Message(
            account=self.account,
            folder=self.account.drafts,
            subject=subject,
            body=self._body(body, use_html),
            to_recipients=self._recipients(to_recipients),
            cc_recipients=self._recipients(cc_recipients),
            bcc_recipients=self._recipients(bcc_recipients),
            is_draft=True,
        )
        draft.save()
        return draft

    def send_admin_email(
        self,
        to_recipients,
        subject,
        body,
        cc_recipients=None,
        bcc_recipients=None,
        use_html=False,
    ):
        message = Message(
            account=self.account,
            subject=subject,
            body=self._body(body, use_html),
            to_recipients=self._recipients(to_recipients),
            cc_recipients=self._recipients(cc_recipients),
            bcc_recipients=self._recipients(bcc_recipients),
        )
        message.send_and_save()
        return True

    def reply_from_admin(self, source_mailbox, email_id, body, use_html=False):
        original = self.get_delegated_email(source_mailbox, email_id)
        sender = getattr(original, "sender", None) or getattr(original, "author", None)
        recipient = getattr(sender, "email_address", None)
        if not recipient:
            raise ValueError("原邮件没有可回复的发送者地址")
        subject = original.subject or ""
        if not subject.lower().startswith("re:"):
            subject = "Re: " + subject
        self.send_admin_email(
            [recipient], subject, body, use_html=use_html
        )
        return {
            "source_mailbox": source_mailbox.strip().lower(),
            "source_email_id": email_id,
            "recipient": recipient,
            "subject": subject,
        }

    def get_calendar(self) -> CalendarItem:
        """获取日程"""
        return self.account.calendar


    def get_inbox(self) -> Inbox:
        """获取收件箱"""
        return self.account.inbox

    def search(self,keyword, limit: int = 10):
        """搜索主题包含关键词的邮件（收件箱）"""
        inbox = self.get_inbox()
        # TODO 这个需要再修改、模糊搜索
        filter_query = Q(subject__contains=keyword)
        messages = inbox.filter(filter_query).order_by('-datetime_sent')[:limit]

        return messages
    def create_email_draft(self, subject, body, to_emails):
        """创建新草稿"""

        try:
            # 构建收件人列表（转换为Recipient对象）
            drafts_folder = self.account.drafts

            recipients = [Mailbox(email_address=email) for email in to_emails]

            # 创建邮件对象（不发送，仅作为草稿）
            new_draft = Message(
                account=self.account,
                folder=drafts_folder,
                subject=subject,
                body=body,
                to_recipients=recipients,
                is_draft=True  # 标记为草稿（可选，默认不发送即为草稿）
            )
            # 保存到草稿文件夹
            new_draft.save()
        except Exception as e:
            logger.error("存入草稿箱失败: error_type=%s", e.__class__.__name__)
            return False

    def create_meeting_draft(self, subject, body, to_emails,start_date=None,end_date=None):
        """创建会议邀请草稿"""

        try:
            attendees = [Attendee(mailbox= Mailbox(email_address=email)) for email in to_emails]

            new_draft = CalendarItem(
                account=self.account,
                folder = self.account.calendar,
                subject=subject,
                start  =start_date,
                end    =end_date,
                body   =body,
                required_attendees = attendees,
                is_draft=True
            )
            new_draft.save(send_meeting_invitations='SendToAllAndSaveCopy')
        except Exception as e:
            logger.error("存入会议草稿箱失败: error_type=%s", e.__class__.__name__)
            return False


    def get_meeting(self,
                    start_date: datetime = None,
                    end_date: datetime = None,
                    limit: int = 10) -> List[CalendarItem]:
        """获取日程列表"""
        calendar = self.get_calendar()
        meeting = calendar.view(start = start_date, end = end_date).order_by('start')[:limit]
        return meeting


    def get_emails(self,
                   start_date: datetime = None,
                   end_date: datetime = None,

                   limit: int = None, unread_only: bool = False) -> List[Message]:

        """获取邮件列表"""
        # 如果limit为空，设置一个大的数值，表示显示全部
        if not limit:
            limit = 1000
        inbox = self.get_inbox()
        if unread_only:

            emails = inbox.filter(is_read=False, datetime_received__range=(start_date, end_date)).order_by('-datetime_received')[:limit]
        else:
            emails = inbox.filter(datetime_received__range=(start_date, end_date)).order_by('-datetime_received')[:limit]
        return emails


    def get_emails1(self, limit: int = 10, unread_only: bool = False) -> List[Message]:
        """获取邮件列表"""
        inbox = self.get_inbox()
        if unread_only:
            emails = inbox.filter(is_read=False).order_by('-datetime_received')[:limit]
        else:
            emails = inbox.all().order_by('-datetime_received')[:limit]
        return emails

    def get_email_by_id(self, message_id: str) -> Optional[Message]:
        """根据ID获取邮件"""
        try:
            return self.account.inbox.get(id=message_id)
        except Exception as e:
            logger.error("获取邮件失败: error_type=%s", e.__class__.__name__)
            return None

    def mark_as_read(self, message: Message) -> bool:
        """标记邮件为已读"""
        try:
            message.is_read = True
            message.save()
            return True
        except Exception as e:
            logger.error("标记邮件为已读失败: error_type=%s", e.__class__.__name__)
            return False

    def mark_as_unread(self, message: Message) -> bool:
        """标记邮件为未读"""
        try:
            message.is_read = False
            message.save()
            return True
        except Exception as e:
            logger.error("标记邮件为未读失败: error_type=%s", e.__class__.__name__)
            return False

    def reply_to_email(self, original_email: Message, body: str, html: bool = False) -> bool:
        """回复邮件"""
        try:
            reply = original_email.create_reply()
            if html:
                from exchangelib import HTMLBody
                reply.body = HTMLBody(body)
            else:
                reply.body = body
            reply.send()
            logger.info("回复已发送")
            return True
        except Exception as e:
            logger.error("回复邮件失败: error_type=%s", e.__class__.__name__)
            return False

if __name__ == "__main__":

    from datetime import datetime,timedelta
    from config import OutlookConfig
    config = OutlookConfig.from_env()
    outlook_client = OutlookClient(config)
    inbox = outlook_client.get_inbox()
    from exchangelib import EWSTimeZone, EWSDateTime
    tz = outlook_client.account.default_timezone

    # start_date = datetime.now()


    end_date = EWSDateTime.now(tz=tz)
    start_date = end_date - timedelta(days=7)
    emails = inbox.filter( datetime_received__range=(start_date, end_date)).order_by('-datetime_received')
    for e in emails:
        print(f"subject:{e.subject}")
        # print(f"status:{e.flag_status}")
