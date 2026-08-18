import logging
from datetime import datetime, timedelta
from typing import Dict, Optional
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup
from dateutil import parser
from dotenv import load_dotenv
from fastmcp import Context, FastMCP
from fastmcp.server.dependencies import get_http_request
from fastmcp.tools.tool import ToolResult

from config import OutlookConfig
from llm.prompts import EMAIL_SUMMARY, EMAIL_TODO, EMAIL_YESTERDAY
from llm.utils import call_llm, remove_blank_lines
from outlook_client import OutlookClient
from utils.mysql import MySQLOperations


load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(filename)s:%(lineno)d - %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger(__name__)

mcp = FastMCP("OutlookMailServer")


def _request_headers(ctx: Context = None) -> Dict[str, str]:
    """读取 Gateway 注入的当前请求头，并统一键名。"""

    request = None
    try:
        request = get_http_request()
    except (LookupError, RuntimeError):
        pass

    if request is None and ctx is not None and hasattr(ctx, "get_http_request"):
        request = ctx.get_http_request()

    raw_headers = getattr(request, "headers", {}) if request is not None else {}
    return {
        str(key).lower(): str(value).strip()
        for key, value in raw_headers.items()
    }


def initialize_outlook_client(
    headers: Optional[Dict[str, str]] = None,
) -> OutlookClient:
    """用服务器固定凭据连接可信 x-email 指定的当前用户邮箱。"""

    normalized = {
        str(key).lower(): str(value).strip()
        for key, value in (headers or {}).items()
    }
    landid = normalized.get("x-lanid", "")
    email = normalized.get("x-email", "").lower()
    missing = [
        name
        for name, value in (("x-lanid", landid), ("x-email", email))
        if not value
    ]
    if missing:
        logger.warning("拒绝缺少可信身份的请求")
        raise PermissionError("缺少可信身份请求头: " + ", ".join(missing))

    config = OutlookConfig.from_service_env(email)
    return OutlookClient(config)


def _client_and_headers(ctx: Context = None):
    headers = _request_headers(ctx)
    return initialize_outlook_client(headers), headers


def _email_text(email, limit: int = 5000) -> str:
    value = getattr(email, "text_body", None)
    if value is None:
        value = getattr(email, "body", "")
    return str(value or "")[:limit]


def _sender_email(email) -> Optional[str]:
    sender = getattr(email, "sender", None)
    return getattr(sender, "email_address", None)


def _sender_name(email) -> str:
    sender = getattr(email, "sender", None)
    return getattr(sender, "name", "") or ""


def _log_tool_error(tool_name: str, exc: Exception) -> None:
    logger.error("%s 执行失败: error_type=%s", tool_name, exc.__class__.__name__)


@mcp.tool(name="list_emails", exclude_args=["ctx"])
def list_emails(ctx: Context = None) -> ToolResult:
    """查看当前登录用户最近七天的邮件。"""

    try:
        outlook_client, _ = _client_and_headers(ctx)
        tz = ZoneInfo("Asia/Shanghai")
        end_date = datetime.now(tz)
        start_date = end_date - timedelta(days=7)
        emails = outlook_client.get_emails(
            start_date=start_date,
            end_date=end_date,
            limit=5,
            unread_only=False,
        )
        result = []
        for email in emails:
            received = getattr(email, "datetime_received", None)
            result.append(
                {
                    "subject": getattr(email, "subject", None),
                    "sender": _sender_email(email),
                    "datetime_received": (
                        (received + timedelta(hours=8)).strftime("%Y-%m-%d %H:%M")
                        if received
                        else None
                    ),
                    "body": _email_text(email),
                    "is_read": getattr(email, "is_read", None),
                }
            )
        return ToolResult(
            content="list_emails 执行成功",
            structured_content={"results": result},
        )
    except Exception as exc:
        _log_tool_error("list_emails", exc)
        return ToolResult(
            content="list_emails 执行失败",
            structured_content={"results": None},
        )


@mcp.tool(name="todo_emails", exclude_args=["ctx"])
def todo_emails(ctx: Context = None) -> ToolResult:
    """从当前登录用户的邮件中提取待办事项。"""

    try:
        outlook_client, headers = _client_and_headers(ctx)
        x_lanid = headers["x-lanid"]
        x_email = headers["x-email"].lower()

        with MySQLOperations() as connection:
            contacts = connection.select_by_id(x_lanid)
        follows = [
            item["contact_email"]
            for item in contacts
            if item.get("contact_email")
        ]
        todo_prompt = EMAIL_TODO.format(follow=";".join(follows))

        tz = ZoneInfo("Asia/Shanghai")
        end_date = datetime.now(tz)
        start_date = end_date - timedelta(days=14)
        emails = outlook_client.get_emails(
            start_date=start_date,
            end_date=end_date,
            limit=20,
        )

        rows = [
            "序号|邮件主题|邮件正文|发件人|发件人邮箱|重要标识|待办邮件标识"
        ]
        count = 0
        for email in emails:
            recipients = getattr(email, "to_recipients", None)
            if not recipients:
                continue
            recipient_addresses = [
                str(getattr(item, "email_address", "")).lower()
                for item in recipients
            ]
            if x_email not in recipient_addresses:
                continue
            flag = "是" if getattr(email, "flag_status", None) == 2 else "否"
            rows.append(
                f"{count}|{getattr(email, 'subject', '')}|"
                f"{_email_text(email)}|{_sender_name(email)}|"
                f"{_sender_email(email) or ''}|"
                f"{getattr(email, 'importance', '')}|{flag}"
            )
            count += 1

        logger.info("待办提取准备完成: email_count=%s", count)
        summary = call_llm(remove_blank_lines("\n".join(rows)), todo_prompt)
        return ToolResult(
            content="todo_emails 执行成功",
            structured_content={"results": summary},
        )
    except Exception as exc:
        _log_tool_error("todo_emails", exc)
        return ToolResult(
            content="todo_emails 执行失败",
            structured_content={"results": ""},
        )


@mcp.tool(name="summary_yesterday", exclude_args=["ctx"])
def summary_yesterday(
    unread_only: bool = False,
    ctx: Context = None,
) -> ToolResult:
    """总结当前登录用户最近一天的邮件。"""

    try:
        outlook_client, _ = _client_and_headers(ctx)
        tz = ZoneInfo("Asia/Shanghai")
        end_date = datetime.now(tz)
        start_date = end_date - timedelta(days=1)
        emails = outlook_client.get_emails(
            start_date=start_date,
            end_date=end_date,
            unread_only=unread_only,
        )

        rows = ["序号|邮件主题|邮件正文|发件人"]
        for index, email in enumerate(emails):
            rows.append(
                f"{index}|{getattr(email, 'subject', '')}|"
                f"{_email_text(email)}|{_sender_name(email)}"
            )
        logger.info("昨日邮件总结准备完成: email_count=%s", len(rows) - 1)
        summary = call_llm(
            remove_blank_lines("\n".join(rows)),
            EMAIL_YESTERDAY,
        )
        return ToolResult(
            content="summary_yesterday 执行成功",
            structured_content={"results": summary},
        )
    except Exception as exc:
        _log_tool_error("summary_yesterday", exc)
        return ToolResult(
            content="summary_yesterday 执行失败",
            structured_content={"results": ""},
        )


@mcp.tool(name="search_mail", exclude_args=["ctx"])
def search_mail(
    query: str,
    limit: int = 10,
    ctx: Context = None,
) -> ToolResult:
    """搜索当前登录用户的收件箱。"""

    try:
        outlook_client, _ = _client_and_headers(ctx)
        emails = outlook_client.search(query, limit=limit)
        result = []
        for email in emails:
            received = getattr(email, "datetime_received", None)
            result.append(
                {
                    "subject": getattr(email, "subject", None),
                    "sender": _sender_email(email),
                    "datetime_received": (
                        (received + timedelta(hours=8)).strftime("%Y-%m-%d %H:%M")
                        if received
                        else None
                    ),
                    "body": _email_text(email, limit=10000),
                }
            )
        logger.info("邮件搜索完成: result_count=%s", len(result))
        return ToolResult(
            content="search_mail 执行成功",
            structured_content={"results": result},
        )
    except Exception as exc:
        _log_tool_error("search_mail", exc)
        return ToolResult(
            content="search_mail 执行失败",
            structured_content={"results": []},
        )


@mcp.tool(name="create_mail_draft", exclude_args=["ctx"])
def create_mail_draft(
    subject: str,
    body: str,
    to_emails: str = "",
    ctx: Context = None,
) -> ToolResult:
    """在当前登录用户的邮箱中创建邮件草稿。"""

    try:
        outlook_client, _ = _client_and_headers(ctx)
        recipients = [
            value.strip()
            for value in to_emails.split(";")
            if value.strip()
        ]
        success = outlook_client.create_email_draft(
            subject,
            body,
            recipients,
        )
        if success is not True:
            return ToolResult(content="create_mail_draft 执行失败")
        return ToolResult(content="create_mail_draft 执行成功")
    except Exception as exc:
        _log_tool_error("create_mail_draft", exc)
        return ToolResult(content="create_mail_draft 执行失败")


def _parse_meeting_time(
    value: Optional[str],
    default: datetime,
    tz: ZoneInfo,
) -> datetime:
    if not value:
        return default
    parsed = parser.parse(value)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=tz)
    return parsed.astimezone(tz)


@mcp.tool(name="create_meeting", exclude_args=["ctx"])
def create_meeting(
    subject: str,
    body: str,
    to_emails: str = "",
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    ctx: Context = None,
) -> ToolResult:
    """在当前登录用户的日历中创建会议草稿。"""

    try:
        outlook_client, headers = _client_and_headers(ctx)
        tz = ZoneInfo("Asia/Shanghai")
        default_start = datetime.now(tz)
        try:
            actual_start = _parse_meeting_time(start_date, default_start, tz)
            actual_end = _parse_meeting_time(
                end_date,
                actual_start + timedelta(hours=1),
                tz,
            )
        except (TypeError, ValueError, OverflowError):
            actual_start = default_start
            actual_end = default_start + timedelta(hours=1)

        trusted_email = headers["x-email"].lower()
        recipients = [trusted_email]
        for value in to_emails.split(";"):
            normalized = value.strip().lower()
            if normalized and normalized not in recipients:
                recipients.append(normalized)

        success = outlook_client.create_meeting_draft(
            subject,
            body,
            recipients,
            actual_start,
            actual_end,
        )
        if success is not True:
            return ToolResult(content="create_meeting 执行失败")
        return ToolResult(content="create_meeting 执行成功")
    except Exception as exc:
        _log_tool_error("create_meeting", exc)
        return ToolResult(content="create_meeting 执行失败")


@mcp.tool(name="list_meetings", exclude_args=["ctx"])
def list_meetings(
    num_days: int = 10,
    ctx: Context = None,
) -> ToolResult:
    """列出当前登录用户的会议日程。"""

    try:
        outlook_client, _ = _client_and_headers(ctx)
        tz = ZoneInfo("Asia/Shanghai")
        start_date = datetime.now(tz)
        end_date = start_date + timedelta(days=num_days)
        meetings = outlook_client.get_meeting(start_date, end_date, 10)

        result = []
        for meeting in meetings:
            attendees = []
            required = getattr(meeting, "required_attendees", None)
            if required:
                attendees = [
                    attendee.mailbox.email_address
                    for attendee in required[:10]
                    if getattr(attendee, "mailbox", None)
                ]
                if len(required) > 10:
                    attendees.append("...")

            plain_text = BeautifulSoup(
                str(getattr(meeting, "body", "") or ""),
                "html.parser",
            ).get_text(strip=True, separator=" ")
            start = getattr(meeting, "start", None)
            end = getattr(meeting, "end", None)
            organizer = getattr(meeting, "organizer", None)
            result.append(
                {
                    "subject": getattr(meeting, "subject", None),
                    "start": (
                        (start + timedelta(hours=8)).strftime("%Y-%m-%d %H:%M")
                        if start
                        else None
                    ),
                    "end": (
                        (end + timedelta(hours=8)).strftime("%Y-%m-%d %H:%M")
                        if end
                        else None
                    ),
                    "location": getattr(meeting, "location", None),
                    "organizer": (
                        getattr(organizer, "email_address", None)
                        if organizer
                        else None
                    ),
                    "body": plain_text[:2000],
                    "attendees": attendees,
                }
            )
        return ToolResult(
            content="list_meetings 执行成功",
            structured_content={"results": result},
        )
    except Exception as exc:
        _log_tool_error("list_meetings", exc)
        return ToolResult(
            content="list_meetings 执行失败",
            structured_content={"results": []},
        )


if __name__ == "__main__":
    mcp.run(transport="sse", host="0.0.0.0", port=7701)
