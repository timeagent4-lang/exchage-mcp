import logging
from datetime import datetime, timedelta, timezone
from typing import Optional
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup
from dateutil import parser
from dotenv import load_dotenv
from fastmcp import Context, FastMCP
from fastmcp.tools.tool import ToolResult

from config import OutlookConfig
from llm.prompts import EMAIL_SUMMARY, EMAIL_TODO, EMAIL_YESTERDAY
from llm.utils import call_llm, remove_blank_lines
from outlook_client import OutlookClient
from tool_params import (
    CreateMailDraftParams,
    CreateMeetingParams,
    ListEmailsParams,
    ListMeetingsParams,
    RequesterParams,
    SearchMailParams,
    SummaryYesterdayParams,
    TodoEmailsParams,
)
from utils.audit import (
    AUDIT_IDENTITY_STATE_KEY,
    ToolAuditMiddleware,
    install_tool_audit_fallback,
)
from utils.lanid_email import (
    IdentityNameMismatchError,
    IdentityResolutionError,
    ResolvedIdentity,
    resolve_identity_by_lanid,
)


load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(filename)s:%(lineno)d - %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger(__name__)

mcp = FastMCP("OutlookMailServer")
tool_audit = ToolAuditMiddleware()
mcp.add_middleware(tool_audit)
install_tool_audit_fallback(mcp, tool_audit)

LOCAL_TIMEZONE = ZoneInfo("Asia/Shanghai")
LLM_EMAIL_LIMIT = 50
LLM_BODY_LIMIT = 2000
LLM_INPUT_LIMIT = 60000


def _set_identity_assurance(ctx: Context, value: str) -> None:
    if ctx is not None:
        ctx.set_state(AUDIT_IDENTITY_STATE_KEY, value)


def initialize_outlook_client(
    params: RequesterParams,
    ctx: Context = None,
) -> OutlookClient:
    """经 OA 校验显式 LANID/姓名后连接同一记录中的邮箱。"""

    try:
        identity = resolve_identity_by_lanid(params.lanid, params.name)
    except IdentityNameMismatchError:
        _set_identity_assurance(ctx, "oa_name_mismatch")
        raise
    except IdentityResolutionError:
        _set_identity_assurance(ctx, "oa_lookup_failed")
        raise

    _set_identity_assurance(ctx, "oa_name_match")
    config = OutlookConfig.from_service_env(identity.email)
    return OutlookClient(config)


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


def _tool_failure(
    tool_name: str,
    *,
    exc: Exception = None,
    error_code: str = None,
    results=None,
) -> ToolResult:
    if exc is not None:
        _log_tool_error(tool_name, exc)
    if error_code is None:
        if isinstance(exc, IdentityNameMismatchError):
            error_code = "IDENTITY_NAME_MISMATCH"
        elif isinstance(exc, IdentityResolutionError):
            error_code = "IDENTITY_LOOKUP_FAILED"
        elif isinstance(exc, ValueError):
            error_code = "CONFIG_ERROR"
        elif exc is not None and "timeout" in exc.__class__.__name__.lower():
            error_code = "UPSTREAM_TIMEOUT"
        else:
            error_code = "UPSTREAM_ERROR"
    return ToolResult(
        content=f"{tool_name} 执行失败",
        structured_content={
            "ok": False,
            "error_code": error_code,
            "results": results,
        },
    )


def _format_local_datetime(value) -> Optional[str]:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(LOCAL_TIMEZONE).strftime("%Y-%m-%d %H:%M")


def _bounded_llm_input(rows) -> str:
    return remove_blank_lines("\n".join(rows))[:LLM_INPUT_LIMIT]


@mcp.tool(name="list_emails", exclude_args=["ctx"])
def list_emails(
    params: ListEmailsParams,
    ctx: Context = None,
) -> ToolResult:
    """查看当前登录用户最近七天的邮件。"""

    try:
        outlook_client = initialize_outlook_client(params, ctx)
        tz = LOCAL_TIMEZONE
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
                    "datetime_received": _format_local_datetime(received),
                    "body": _email_text(email),
                    "is_read": getattr(email, "is_read", None),
                }
            )
        return ToolResult(
            content="list_emails 执行成功",
            structured_content={"results": result},
        )
    except Exception as exc:
        return _tool_failure("list_emails", exc=exc, results=None)


@mcp.tool(name="todo_emails", exclude_args=["ctx"])
def todo_emails(
    params: TodoEmailsParams,
    ctx: Context = None,
) -> ToolResult:
    """从当前登录用户的邮件中提取待办事项。"""

    try:
        outlook_client = initialize_outlook_client(params, ctx)

        tz = LOCAL_TIMEZONE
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
            flag = "是" if getattr(email, "flag_status", None) == 2 else "否"
            rows.append(
                f"{count}|{getattr(email, 'subject', '')}|"
                f"{_email_text(email, limit=LLM_BODY_LIMIT)}|{_sender_name(email)}|"
                f"{_sender_email(email) or ''}|"
                f"{getattr(email, 'importance', '')}|{flag}"
            )
            count += 1

        logger.info("待办提取准备完成: email_count=%s", count)
        summary = call_llm(_bounded_llm_input(rows), EMAIL_TODO)
        return ToolResult(
            content="todo_emails 执行成功",
            structured_content={"results": summary},
        )
    except Exception as exc:
        return _tool_failure("todo_emails", exc=exc, results="")


@mcp.tool(name="summary_yesterday", exclude_args=["ctx"])
def summary_yesterday(
    params: SummaryYesterdayParams,
    ctx: Context = None,
) -> ToolResult:
    """总结当前登录用户最近一天的邮件。"""

    try:
        outlook_client = initialize_outlook_client(params, ctx)
        tz = LOCAL_TIMEZONE
        end_date = datetime.now(tz)
        start_date = end_date - timedelta(days=1)
        emails = outlook_client.get_emails(
            start_date=start_date,
            end_date=end_date,
            limit=LLM_EMAIL_LIMIT,
            unread_only=params.unread_only,
        )

        rows = ["序号|邮件主题|邮件正文|发件人"]
        for index, email in enumerate(emails):
            rows.append(
                f"{index}|{getattr(email, 'subject', '')}|"
                f"{_email_text(email, limit=LLM_BODY_LIMIT)}|{_sender_name(email)}"
            )
        logger.info("昨日邮件总结准备完成: email_count=%s", len(rows) - 1)
        summary = call_llm(
            _bounded_llm_input(rows),
            EMAIL_YESTERDAY,
        )
        return ToolResult(
            content="summary_yesterday 执行成功",
            structured_content={"results": summary},
        )
    except Exception as exc:
        return _tool_failure("summary_yesterday", exc=exc, results="")


@mcp.tool(name="search_mail", exclude_args=["ctx"])
def search_mail(
    params: SearchMailParams,
    ctx: Context = None,
) -> ToolResult:
    """搜索当前登录用户的收件箱。"""

    try:
        outlook_client = initialize_outlook_client(params, ctx)
        emails = outlook_client.search(params.query, limit=params.limit)
        result = []
        for email in emails:
            received = getattr(email, "datetime_received", None)
            result.append(
                {
                    "subject": getattr(email, "subject", None),
                    "sender": _sender_email(email),
                    "datetime_received": _format_local_datetime(received),
                    "body": _email_text(email, limit=10000),
                }
            )
        logger.info("邮件搜索完成: result_count=%s", len(result))
        return ToolResult(
            content="search_mail 执行成功",
            structured_content={"results": result},
        )
    except Exception as exc:
        return _tool_failure("search_mail", exc=exc, results=[])


@mcp.tool(name="create_mail_draft", exclude_args=["ctx"])
def create_mail_draft(
    params: CreateMailDraftParams,
    ctx: Context = None,
) -> ToolResult:
    """在当前登录用户的邮箱中创建邮件草稿。"""

    try:
        outlook_client = initialize_outlook_client(params, ctx)
        recipients = [
            value.strip()
            for value in params.to_emails.split(";")
            if value.strip()
        ]
        success = outlook_client.create_email_draft(
            params.subject,
            params.body,
            recipients,
        )
        if success is not True:
            return _tool_failure(
                "create_mail_draft",
                error_code="EXCHANGE_WRITE_FAILED",
            )
        return ToolResult(content="create_mail_draft 执行成功")
    except Exception as exc:
        return _tool_failure("create_mail_draft", exc=exc)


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
    params: CreateMeetingParams,
    ctx: Context = None,
) -> ToolResult:
    """在当前登录用户的日历中创建并发送会议邀请。"""

    try:
        outlook_client = initialize_outlook_client(params, ctx)
        if not params.start_date or not str(params.start_date).strip():
            return _tool_failure(
                "create_meeting",
                error_code="INVALID_MEETING_TIME",
            )
        try:
            actual_start = _parse_meeting_time(
                params.start_date,
                datetime.now(LOCAL_TIMEZONE),
                LOCAL_TIMEZONE,
            )
            actual_end = _parse_meeting_time(
                params.end_date,
                actual_start + timedelta(hours=1),
                LOCAL_TIMEZONE,
            )
        except (TypeError, ValueError, OverflowError):
            return _tool_failure(
                "create_meeting",
                error_code="INVALID_MEETING_TIME",
            )
        if actual_end <= actual_start:
            return _tool_failure(
                "create_meeting",
                error_code="INVALID_MEETING_TIME",
            )

        trusted_email = outlook_client.config.email.lower()
        recipients = [trusted_email]
        for value in params.to_emails.split(";"):
            normalized = value.strip().lower()
            if normalized and normalized not in recipients:
                recipients.append(normalized)

        success = outlook_client.create_meeting_draft(
            params.subject,
            params.body,
            recipients,
            actual_start,
            actual_end,
        )
        if success is not True:
            return _tool_failure(
                "create_meeting",
                error_code="EXCHANGE_WRITE_FAILED",
            )
        return ToolResult(content="create_meeting 执行成功")
    except Exception as exc:
        return _tool_failure("create_meeting", exc=exc)


@mcp.tool(name="list_meetings", exclude_args=["ctx"])
def list_meetings(
    params: ListMeetingsParams,
    ctx: Context = None,
) -> ToolResult:
    """列出当前登录用户的会议日程。"""

    try:
        outlook_client = initialize_outlook_client(params, ctx)
        tz = LOCAL_TIMEZONE
        start_date = datetime.now(tz)
        end_date = start_date + timedelta(days=params.num_days)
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
                    "start": _format_local_datetime(start),
                    "end": _format_local_datetime(end),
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
        return _tool_failure("list_meetings", exc=exc, results=[])


if __name__ == "__main__":
    mcp.run(transport="sse", host="0.0.0.0", port=7701)
