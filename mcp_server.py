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
from outlook_client import OutlookClient
from tool_support import ToolOperationError
from tool_params import (
    CreateMailDraftParams,
    CreateMeetingParams,
    ListEmailsParams,
    ListMeetingsParams,
    RequesterParams,
    SearchMailParams,
    ListFoldersParams,
    GetMessageParams,
    GetThreadParams,
    GetAttachmentParams,
    MailboxOverviewParams,
    UpdateDraftParams,
    DeleteDraftParams,
    SendDraftParams,
    UpdateMessagesParams,
    MoveMessagesParams,
    DeleteMessagesParams,
    GetEventParams,
    UpdateEventParams,
    RespondToEventParams,
    CancelEventParams,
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
        elif isinstance(exc, ToolOperationError):
            error_code = exc.code
        elif exc is not None and exc.__class__.__name__ in {"ErrorAccessDenied", "ErrorSendAsDenied", "ErrorImpersonateUserDenied"}:
            error_code = "EXCHANGE_ACCESS_DENIED"
        elif exc is not None and exc.__class__.__name__ == "ErrorItemNotFound":
            error_code = "ITEM_NOT_FOUND"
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
            **({"message": exc.public_message} if isinstance(exc, ToolOperationError) else {}),
        },
    )


def _format_local_datetime(value) -> Optional[str]:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(LOCAL_TIMEZONE).strftime("%Y-%m-%d %H:%M")


def _invoke_tool(tool_name, params, ctx, *, method=None):
    """Keep all added operations behind the existing per-call identity lookup."""
    try:
        client = initialize_outlook_client(params, ctx)
        values = params.model_dump(exclude={"lanid", "name"})
        result = getattr(client, method or tool_name)(**values)
        if isinstance(result, dict) and isinstance(result.get("results"), list):
            rows = result["results"]
            failed = sum(row.get("success") is False for row in rows)
            payload = {**result, "ok": failed == 0,
                       "success_count": len(rows) - failed, "failed_count": failed}
            if failed:
                code = "BATCH_FAILED" if failed == len(rows) else "BATCH_PARTIAL_FAILURE"
                payload["error_code"] = code
            status = "执行成功" if failed == 0 else "执行失败" if failed == len(rows) else "部分失败"
            return ToolResult(content=f"{tool_name} {status}", structured_content=payload)
        if isinstance(result, dict) and "items" in result:
            payload = {"results": result["items"], **{key: value for key, value in result.items() if key != "items"}}
        else:
            payload = {"results": result}
        waiting = isinstance(result, dict) and result.get("confirmation_required") is True
        return ToolResult(content=f"{tool_name} {'待确认' if waiting else '执行成功'}", structured_content=payload)
    except Exception as exc:
        return _tool_failure(tool_name, exc=exc)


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
                    "id": getattr(email, "id", None),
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


@mcp.tool(name="search_mail", exclude_args=["ctx"])
def search_mail(
    params: SearchMailParams,
    ctx: Context = None,
) -> ToolResult:
    """搜索本人三个邮件文件夹。query 为主题关键词；aqs 为高级查询，两者及结构化筛选不可混用。"""

    return _invoke_tool("search_mail", params, ctx, method="search_messages")


@mcp.tool(name="create_mail_draft", exclude_args=["ctx"])
def create_mail_draft(
    params: CreateMailDraftParams,
    ctx: Context = None,
) -> ToolResult:
    """新建、回复、全部回复或转发草稿，返回草稿 ID；仅保存，使用 send_draft 发送。"""

    return _invoke_tool("create_mail_draft", params, ctx, method="create_draft")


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
                    "id": getattr(meeting, "id", None),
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


@mcp.tool(name="list_folders", exclude_args=["ctx"])
def list_folders(params: ListFoldersParams, ctx: Context = None) -> ToolResult:
    """列出当前员工的收件箱、草稿箱和已发送邮件。"""
    return _invoke_tool("list_folders", params, ctx)


@mcp.tool(name="get_message", exclude_args=["ctx"])
def get_message(params: GetMessageParams, ctx: Context = None) -> ToolResult:
    """读取当前员工邮件详情。body_offset 可继续读取被截断正文；clean_body 默认关闭。"""
    return _invoke_tool("get_message", params, ctx)


@mcp.tool(name="get_thread", exclude_args=["ctx"])
def get_thread(params: GetThreadParams, ctx: Context = None) -> ToolResult:
    """按指定邮件的会话 ID 整理本人收件箱及已发送邮件中的往来，支持分页。"""
    return _invoke_tool("get_thread", params, ctx)


@mcp.tool(name="get_attachment", exclude_args=["ctx"])
def get_attachment(params: GetAttachmentParams, ctx: Context = None) -> ToolResult:
    """不传附件 ID 时列出附件；info 只读信息，auto/text 按需读取受限文本文件。"""
    return _invoke_tool("get_attachment", params, ctx)


@mcp.tool(name="get_mailbox_overview", exclude_args=["ctx"])
def get_mailbox_overview(params: MailboxOverviewParams, ctx: Context = None) -> ToolResult:
    """返回当前员工的邮件概览，不调用 LLM。"""
    return _invoke_tool("get_mailbox_overview", params, ctx)


@mcp.tool(name="update_draft", exclude_args=["ctx"])
def update_draft(params: UpdateDraftParams, ctx: Context = None) -> ToolResult:
    """修改当前员工草稿的指定字段，保留其他字段和附件。"""
    return _invoke_tool("update_draft", params, ctx)


@mcp.tool(name="delete_draft", exclude_args=["ctx"])
def delete_draft(params: DeleteDraftParams, ctx: Context = None) -> ToolResult:
    """普通删除草稿。默认预览，确认后移至已删除邮件；权限失败不改为永久删除。"""
    return _invoke_tool("delete_draft", params, ctx)


@mcp.tool(name="update_messages", exclude_args=["ctx"])
def update_messages(params: UpdateMessagesParams, ctx: Context = None) -> ToolResult:
    """批量修改本人邮件的已读状态和分类，最多 50 封并返回逐项结果。"""
    return _invoke_tool("update_messages", params, ctx)


@mcp.tool(name="move_messages", exclude_args=["ctx"])
def move_messages(params: MoveMessagesParams, ctx: Context = None) -> ToolResult:
    """在本人收件箱和已发送邮件间移动普通邮件，返回新 ID；不会发送邮件。"""
    return _invoke_tool("move_messages", params, ctx)


@mcp.tool(name="send_draft", exclude_args=["ctx"])
def send_draft(params: SendDraftParams, ctx: Context = None) -> ToolResult:
    """由公邮代表员工发送草稿并保存副本到员工已发送邮件。先预览，再确认；不会自动重试。"""
    return _invoke_tool("send_draft", params, ctx)


@mcp.tool(name="delete_messages", exclude_args=["ctx"])
def delete_messages(params: DeleteMessagesParams, ctx: Context = None) -> ToolResult:
    """普通删除本人邮件。先预览再确认；仅移至已删除邮件，最多 50 封。"""
    return _invoke_tool("delete_messages", params, ctx)


@mcp.tool(name="get_event", exclude_args=["ctx"])
def get_event(params: GetEventParams, ctx: Context = None) -> ToolResult:
    """按 list_meetings 返回的 ID 读取当前员工会议详情，包括参会者回复。"""
    return _invoke_tool("get_event", params, ctx)


@mcp.tool(name="update_event", exclude_args=["ctx"])
def update_event(params: UpdateEventParams, ctx: Context = None) -> ToolResult:
    """修改当前员工会议的指定字段；默认不通知参会人，通知时需先预览确认。"""
    return _invoke_tool("update_event", params, ctx)


@mcp.tool(name="respond_to_event", exclude_args=["ctx"])
def respond_to_event(params: RespondToEventParams, ctx: Context = None) -> ToolResult:
    """接受、暂定或拒绝本人会议邀请；先预览再确认。response 为 accept/tentative/decline。"""
    return _invoke_tool("respond_to_event", params, ctx)


@mcp.tool(name="cancel_event", exclude_args=["ctx"])
def cancel_event(params: CancelEventParams, ctx: Context = None) -> ToolResult:
    """取消当前员工组织的会议并发送取消通知；先预览再确认。"""
    return _invoke_tool("cancel_event", params, ctx)


if __name__ == "__main__":
    mcp.run(transport="sse", host="0.0.0.0", port=7701)
