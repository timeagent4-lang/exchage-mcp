"""在现有个人邮箱 MCP 上增加固定管理员代理邮箱工具。

文件保留两条完全独立的身份链：

* 个人工具从每次 HTTP 请求 Header 创建员工 ``OutlookClient``。
* ``proxy_*`` 和 ``admin_*`` 工具只从服务器环境变量创建缓存管理员客户端。

MCP 层负责参数校验、跨邮箱聚合、JSON 序列化和错误映射；所有 EWS 读写仍由
``OutlookClient`` 完成。代理工具不会读取 MySQL 来决定邮箱权限。
"""

import base64
import logging
import os
from datetime import datetime
from functools import lru_cache
from typing import Callable, Dict, Iterable, List, Optional
from urllib.parse import quote
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
from exchangelib import FileAttachment
from exchangelib.errors import (
    DoesNotExist,
    ErrorAccessDenied,
    ErrorItemNotFound,
    ErrorServerBusy,
    ErrorTimeoutExpired,
)
from fastmcp import Context, FastMCP
from fastmcp.tools.tool import ToolResult
from mcp.types import BlobResourceContents, EmbeddedResource, TextContent

from config import OutlookConfig
from outlook_client import (
    AttachmentNotFoundError,
    MailboxNotAllowedError,
    OutlookClient,
    UnsupportedAttachmentTypeError,
)
from utils.rsa import decrypt_message


load_dotenv()
logger = logging.getLogger(__name__)
mcp = FastMCP("outlook-email-mcp")

SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")
MAX_LIMIT = 100
MAX_ATTACHMENT_BYTES = 10 * 1024 * 1024

# 发送、回复、建草稿都可能在 Exchange 已成功处理后丢失响应。
# 对这些操作自动重试会产生重复邮件或重复草稿，因此错误映射会返回 SEND_STATUS_UNKNOWN。
NON_RETRYABLE_WRITE_OPERATIONS = {
    "admin_create_draft",
    "admin_send_email",
    "proxy_reply_email",
}


# ---------------------------------------------------------------------------
# 客户端初始化：个人请求身份与管理员服务器身份严格分离
# ---------------------------------------------------------------------------


def _request_headers(ctx: Optional[Context]) -> Dict[str, str]:
    """从 FastMCP HTTP Context 读取 Header，并统一成小写键。"""

    if ctx is None:
        return {}
    request = ctx.get_http_request()
    return {key.lower(): value for key, value in request.headers.items()}


def initialize_outlook_client(headers: Dict[str, str]) -> OutlookClient:
    """保留现有个人邮箱入口：身份和密码由每次请求产生。"""

    landid = headers["x-lanid"]
    email = headers["x-email"].strip().lower()
    encrypted_password = headers["x-encrypted-password"]
    password = decrypt_message(encrypted_password)

    return OutlookClient(
        OutlookConfig(
            landid=landid,
            email=email,
            password=password,
            server=os.getenv("OUTLOOK_SERVER"),
            autodiscover=False,
            access_type="delegate",
        )
    )


@lru_cache(maxsize=1)
def initialize_admin_outlook_client() -> OutlookClient:
    """延迟创建并复用固定管理员客户端。

    环境变量只在第一次管理员工具调用时读取。修改管理员账号或白名单后需要重启 MCP
    进程，避免同一进程同时使用旧 Account 缓存和新配置。
    """

    return OutlookClient(OutlookConfig.from_admin_env())


# ---------------------------------------------------------------------------
# 参数校验与基础序列化
# ---------------------------------------------------------------------------


def _validate_limit(operation: str, limit: int) -> Optional[ToolResult]:
    """限制一次工具调用的最终返回数量，防止模型无界读取邮箱。"""

    if 1 <= limit <= MAX_LIMIT:
        return None
    return _error_result(
        operation,
        "INVALID_ARGUMENT",
        "limit 必须在 1 到 {} 之间".format(MAX_LIMIT),
    )


def _parse_optional_datetime(value: Optional[str]) -> Optional[datetime]:
    """解析 ISO 8601 时间；未带时区时按现有服务的上海时区解释。"""

    if value is None or not value.strip():
        return None
    parsed = datetime.fromisoformat(value.strip())
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=SHANGHAI_TZ)
    return parsed


def _validate_date_range(
    start_date: Optional[datetime],
    end_date: Optional[datetime],
) -> None:
    """拒绝起始时间晚于结束时间的查询。"""

    if start_date is not None and end_date is not None and start_date > end_date:
        raise ValueError("start_date 不能晚于 end_date")


def _normalize_required_recipients(values: Iterable[str], field_name: str) -> List[str]:
    """清理必填收件人列表并拒绝空地址。"""

    normalized = [value.strip() for value in values if value and value.strip()]
    if not normalized:
        raise ValueError("{} 至少需要一个邮箱地址".format(field_name))
    return normalized


def _normalize_optional_recipients(values: Optional[Iterable[str]]) -> List[str]:
    """清理可选抄送或密送列表；None 转为空列表。"""

    return [value.strip() for value in (values or []) if value and value.strip()]


def _recipient_to_dict(recipient) -> Dict[str, Optional[str]]:
    """把 exchangelib Mailbox 转为稳定 JSON 结构。"""

    return {
        "name": getattr(recipient, "name", None),
        "address": getattr(recipient, "email_address", None),
    }


def _attachment_id(attachment) -> Optional[str]:
    """从 exchangelib AttachmentId 对象中提取可回传给工具的字符串 ID。"""

    return getattr(getattr(attachment, "attachment_id", None), "id", None)


def _serialize_attachment(attachment) -> Dict[str, object]:
    """只序列化附件元数据，不在邮件列表或详情中复制二进制内容。"""

    return {
        "attachment_id": _attachment_id(attachment),
        "name": getattr(attachment, "name", None),
        "content_type": getattr(attachment, "content_type", None),
        "size": getattr(attachment, "size", None),
        "is_inline": bool(getattr(attachment, "is_inline", False)),
        "attachment_type": (
            "file" if isinstance(attachment, FileAttachment) else "item"
        ),
    }


def _serialize_email_summary(mailbox: str, email) -> Dict[str, object]:
    """生成列表/搜索使用的轻量邮件摘要。

    ``email_id`` 是 Exchange EWS Item ID，后续详情、标记和附件调用必须与 ``mailbox``
    一起传回。``internet_message_id`` 只是 RFC 邮件头标识，不能替代 EWS Item ID。
    """

    sender = getattr(email, "sender", None)
    received = getattr(email, "datetime_received", None)
    text_body = getattr(email, "text_body", None)
    body_preview = str(text_body or getattr(email, "body", ""))[:500]

    return {
        "mailbox": mailbox.strip().lower(),
        "email_id": email.id,
        "internet_message_id": getattr(email, "message_id", None),
        "subject": email.subject or "",
        "sender": _recipient_to_dict(sender),
        "datetime_received": received.isoformat() if received else None,
        "is_read": bool(getattr(email, "is_read", False)),
        "importance": str(getattr(email, "importance", "Normal")),
        "has_attachments": bool(getattr(email, "has_attachments", False)),
        "body_preview": body_preview,
    }


def _serialize_email_detail(mailbox: str, email) -> Dict[str, object]:
    """生成单封邮件详情，并在摘要基础上补充正文、收件人和附件目录。"""

    detail = _serialize_email_summary(mailbox, email)
    body = getattr(email, "body", "")
    detail.update(
        {
            "to_recipients": [
                _recipient_to_dict(value)
                for value in (getattr(email, "to_recipients", None) or [])
            ],
            "cc_recipients": [
                _recipient_to_dict(value)
                for value in (getattr(email, "cc_recipients", None) or [])
            ],
            "body_type": (
                "html" if body.__class__.__name__ == "HTMLBody" else "text"
            ),
            "body": str(body),
            "attachments": [
                _serialize_attachment(value)
                for value in (getattr(email, "attachments", None) or [])
            ],
        }
    )
    return detail


# ---------------------------------------------------------------------------
# 统一 ToolResult 与错误映射
# ---------------------------------------------------------------------------


def _success_result(
    operation: str,
    message: str,
    data: Dict[str, object],
    status: str = "success",
    mailbox_errors: Optional[List[Dict[str, object]]] = None,
) -> ToolResult:
    """构造人类可读 content 和 Agent 可稳定读取的 structured_content。"""

    structured = {
        "status": status,
        "operation": operation,
        "data": data,
    }
    if mailbox_errors:
        structured["mailbox_errors"] = mailbox_errors
    return ToolResult(content=message, structured_content=structured)


def _error_result(
    operation: str,
    code: str,
    message: str,
    mailbox: Optional[str] = None,
    retryable: bool = False,
    mailbox_errors: Optional[List[Dict[str, object]]] = None,
) -> ToolResult:
    """构造不泄漏异常堆栈和凭据的稳定错误结果。"""

    error = {
        "code": code,
        "message": message,
        "retryable": retryable,
    }
    if mailbox:
        error["mailbox"] = mailbox.strip().lower()

    structured = {
        "status": "error",
        "operation": operation,
        "error": error,
    }
    if mailbox_errors:
        structured["mailbox_errors"] = mailbox_errors
    return ToolResult(content=message, structured_content=structured)


def _map_outlook_exception(
    operation: str,
    error: Exception,
    mailbox: Optional[str] = None,
) -> ToolResult:
    """把本地业务异常和 exchangelib 异常翻译成固定错误码。"""

    if isinstance(error, MailboxNotAllowedError):
        return _error_result(
            operation,
            "MAILBOX_NOT_ALLOWED",
            "目标邮箱不在服务器代理白名单中",
            mailbox=mailbox,
        )
    if isinstance(error, ErrorAccessDenied):
        return _error_result(
            operation,
            "MAILBOX_ACCESS_DENIED",
            "Exchange 未授予管理员账号访问该邮箱的权限",
            mailbox=mailbox,
        )
    if isinstance(error, (ErrorItemNotFound, DoesNotExist)):
        return _error_result(
            operation,
            "EMAIL_NOT_FOUND",
            "目标邮件在指定邮箱中不存在",
            mailbox=mailbox,
        )
    if isinstance(error, AttachmentNotFoundError):
        return _error_result(
            operation,
            "ATTACHMENT_NOT_FOUND",
            "目标附件不存在",
            mailbox=mailbox,
        )
    if isinstance(error, UnsupportedAttachmentTypeError):
        return _error_result(
            operation,
            "UNSUPPORTED_ATTACHMENT_TYPE",
            "第一版只支持普通文件附件",
            mailbox=mailbox,
        )

    # 写操作发生连接超时时，Exchange 可能已经完成处理，不能安全自动重试。
    if operation in NON_RETRYABLE_WRITE_OPERATIONS and isinstance(
        error,
        (TimeoutError, ConnectionError, ErrorTimeoutExpired),
    ):
        return _error_result(
            operation,
            "SEND_STATUS_UNKNOWN",
            "Exchange 响应中断，操作可能已经成功；请先检查管理员邮箱再决定是否重试",
            mailbox=mailbox,
        )

    if isinstance(error, (ErrorServerBusy, ErrorTimeoutExpired, TimeoutError)):
        return _error_result(
            operation,
            "EXCHANGE_TEMPORARY_ERROR",
            "Exchange 暂时繁忙或请求超时",
            mailbox=mailbox,
            retryable=True,
        )
    if isinstance(error, ValueError):
        code = "ADMIN_CONFIG_ERROR" if "OUTLOOK_" in str(error) else "INVALID_ARGUMENT"
        return _error_result(operation, code, str(error), mailbox=mailbox)

    # 未知异常的完整堆栈只进入服务器日志；日志不包含正文、附件或密码。
    logger.exception(
        "邮件工具执行失败: operation=%s mailbox=%s error_type=%s",
        operation,
        mailbox,
        error.__class__.__name__,
    )
    return _error_result(
        operation,
        "EXCHANGE_ERROR",
        "Exchange 邮件操作失败",
        mailbox=mailbox,
    )


def _mailbox_error(mailbox: str, error: Exception) -> Dict[str, object]:
    """把聚合查询中一个邮箱的异常压缩成 mailbox_errors 条目。"""

    mapped = _map_outlook_exception("aggregate_mailboxes", error, mailbox)
    payload = dict(mapped.structured_content["error"])
    payload["mailbox"] = mailbox
    return payload


def _received_timestamp(email) -> float:
    """为跨邮箱排序生成数值时间；没有收件时间的项目排到最后。"""

    value = getattr(email, "datetime_received", None)
    return value.timestamp() if value is not None else float("-inf")


def _aggregate_mailboxes(
    operation: str,
    fetch: Callable[[OutlookClient, str, int], Iterable],
    limit: int,
    extra_data: Optional[Dict[str, object]] = None,
) -> ToolResult:
    """遍历全部白名单邮箱、容忍单邮箱失败并执行全局排序。

    每个邮箱最多取 ``limit`` 个候选项，合并后再截取最终 ``limit``。因此工具参数始终
    表示最终返回总数，而不是每个邮箱各返回多少。
    """

    client = initialize_admin_outlook_client()
    mailboxes = client.config.delegated_mailboxes
    if not mailboxes:
        return _error_result(
            operation,
            "NO_DELEGATED_MAILBOXES",
            "服务器未配置代理邮箱白名单",
        )

    candidates = []
    mailbox_errors = []
    successful_mailboxes = 0

    for mailbox in mailboxes:
        try:
            emails = fetch(client, mailbox, limit)
            successful_mailboxes += 1
            for email in emails:
                candidates.append(
                    (
                        _received_timestamp(email),
                        _serialize_email_summary(mailbox, email),
                    )
                )
        except Exception as error:
            # 一个邮箱失败不终止其他邮箱，错误会随成功结果一起返回给 Agent。
            mailbox_errors.append(_mailbox_error(mailbox, error))

    if successful_mailboxes == 0:
        return _error_result(
            operation,
            "ALL_MAILBOXES_FAILED",
            "所有代理邮箱均访问失败",
            mailbox_errors=mailbox_errors,
        )

    candidates.sort(key=lambda pair: pair[0], reverse=True)
    items = [item for _, item in candidates[:limit]]
    data = {
        "count": len(items),
        "limit": limit,
        "scanned_mailboxes": len(mailboxes),
        "items": items,
    }
    if extra_data:
        data.update(extra_data)

    status = "partial_success" if mailbox_errors else "success"
    return _success_result(
        operation,
        "共找到 {} 封邮件".format(len(items)),
        data,
        status=status,
        mailbox_errors=mailbox_errors,
    )


# ---------------------------------------------------------------------------
# 现有个人工具：继续使用请求 Header 中的员工身份
# ---------------------------------------------------------------------------


@mcp.tool(name="search_emails", description="搜索当前员工自己的邮件")
def search_emails(
    query: str,
    limit: int = 10,
    ctx: Optional[Context] = None,
) -> ToolResult:
    """保留个人搜索，同时把工具 limit 明确传给客户端。"""

    invalid = _validate_limit("search_emails", limit)
    if invalid:
        return invalid
    try:
        client = initialize_outlook_client(_request_headers(ctx))
        emails = client.search(query, limit)
        items = [_serialize_email_summary(client.config.email, email) for email in emails]
        return _success_result(
            "search_emails",
            "找到 {} 封邮件".format(len(items)),
            {"query": query, "limit": limit, "count": len(items), "items": items},
        )
    except Exception as error:
        return _map_outlook_exception("search_emails", error)


@mcp.tool(name="get_email", description="读取当前员工的一封邮件")
def get_email(
    email_id: str,
    ctx: Optional[Context] = None,
) -> ToolResult:
    """保留个人详情工具，邮件归属由请求员工的 self.account 决定。"""

    try:
        client = initialize_outlook_client(_request_headers(ctx))
        email = client.get_email_by_id(email_id)
        return _success_result(
            "get_email",
            email.subject or "无主题",
            {"email": _serialize_email_detail(client.config.email, email)},
        )
    except Exception as error:
        return _map_outlook_exception("get_email", error)


@mcp.tool(name="mark_email", description="标记当前员工邮件的已读状态")
def mark_email(
    email_id: str,
    is_read: bool,
    ctx: Optional[Context] = None,
) -> ToolResult:
    """保留个人已读/未读行为。"""

    try:
        client = initialize_outlook_client(_request_headers(ctx))
        email = client.get_email_by_id(email_id)
        if is_read:
            client.mark_as_read(email)
        else:
            client.mark_as_unread(email)
        return _success_result(
            "mark_email",
            "邮件状态已更新",
            {"email_id": email_id, "is_read": is_read},
        )
    except Exception as error:
        return _map_outlook_exception("mark_email", error)


@mcp.tool(name="create_mail_draft", description="创建当前员工的邮件草稿")
def create_mail_draft(
    to_recipients: List[str],
    subject: str,
    body: str,
    ctx: Optional[Context] = None,
) -> ToolResult:
    """保留个人 Drafts 行为，不改为管理员草稿。"""

    try:
        recipients = _normalize_required_recipients(to_recipients, "to_recipients")
        client = initialize_outlook_client(_request_headers(ctx))
        draft = client.create_mail_draft(subject, body, recipients)
        return _success_result(
            "create_mail_draft",
            "草稿已创建",
            {"draft_id": draft.id, "subject": subject},
        )
    except Exception as error:
        return _map_outlook_exception("create_mail_draft", error)


@mcp.tool(name="reply_to_email", description="回复当前员工的一封邮件")
def reply_to_email(
    email_id: str,
    body: str,
    use_html: bool = False,
    ctx: Optional[Context] = None,
) -> ToolResult:
    """保留个人邮箱 Exchange 原生 Reply。"""

    try:
        client = initialize_outlook_client(_request_headers(ctx))
        email = client.get_email_by_id(email_id)
        if not client.reply_to_email(email, body, use_html):
            raise RuntimeError("个人邮箱回复失败")
        return _success_result(
            "reply_to_email",
            "回复成功",
            {"email_id": email_id, "success": True},
        )
    except Exception as error:
        return _map_outlook_exception("reply_to_email", error)


# ---------------------------------------------------------------------------
# 新增：单个代理邮箱读取与状态工具
# ---------------------------------------------------------------------------


@mcp.tool(name="proxy_list_emails", description="列出指定代理邮箱中的邮件")
def proxy_list_emails(
    mailbox: str,
    limit: int = 20,
    unread_only: bool = False,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    ctx: Optional[Context] = None,
) -> ToolResult:
    """列出一个白名单邮箱；ctx 只由框架注入，不用于管理员身份。"""

    invalid = _validate_limit("proxy_list_emails", limit)
    if invalid:
        return invalid
    try:
        start = _parse_optional_datetime(start_date)
        end = _parse_optional_datetime(end_date)
        _validate_date_range(start, end)
        emails = initialize_admin_outlook_client().list_delegated_emails(
            mailbox,
            limit,
            unread_only,
            start,
            end,
        )
        items = [_serialize_email_summary(mailbox, email) for email in emails]
        return _success_result(
            "proxy_list_emails",
            "找到 {} 封邮件".format(len(items)),
            {
                "mailbox": mailbox.strip().lower(),
                "limit": limit,
                "count": len(items),
                "items": items,
            },
        )
    except Exception as error:
        return _map_outlook_exception("proxy_list_emails", error, mailbox)


@mcp.tool(name="proxy_search_emails", description="搜索指定代理邮箱的主题或正文")
def proxy_search_emails(
    mailbox: str,
    query: str,
    limit: int = 10,
    ctx: Optional[Context] = None,
) -> ToolResult:
    """搜索一个白名单邮箱，并在每项中保留 mailbox + email_id。"""

    invalid = _validate_limit("proxy_search_emails", limit)
    if invalid:
        return invalid
    try:
        if not query.strip():
            raise ValueError("query 不能为空")
        emails = initialize_admin_outlook_client().search_delegated_emails(
            mailbox,
            query,
            limit,
        )
        items = [_serialize_email_summary(mailbox, email) for email in emails]
        return _success_result(
            "proxy_search_emails",
            "找到 {} 封邮件".format(len(items)),
            {
                "mailbox": mailbox.strip().lower(),
                "query": query,
                "limit": limit,
                "count": len(items),
                "items": items,
            },
        )
    except Exception as error:
        return _map_outlook_exception("proxy_search_emails", error, mailbox)


@mcp.tool(name="proxy_get_email", description="读取指定代理邮箱的一封完整邮件")
def proxy_get_email(
    mailbox: str,
    email_id: str,
    ctx: Optional[Context] = None,
) -> ToolResult:
    """使用 mailbox 选择邮箱，再使用 email_id 定位该邮箱内的 EWS Item。"""

    try:
        email = initialize_admin_outlook_client().get_delegated_email(
            mailbox,
            email_id,
        )
        return _success_result(
            "proxy_get_email",
            email.subject or "无主题",
            {"email": _serialize_email_detail(mailbox, email)},
        )
    except Exception as error:
        return _map_outlook_exception("proxy_get_email", error, mailbox)


@mcp.tool(name="proxy_mark_email", description="设置代理邮件的已读或未读状态")
def proxy_mark_email(
    mailbox: str,
    email_id: str,
    is_read: bool,
    ctx: Optional[Context] = None,
) -> ToolResult:
    """更新代理邮件状态；这个操作重复执行相同值不会产生重复邮件。"""

    try:
        initialize_admin_outlook_client().mark_delegated_email(
            mailbox,
            email_id,
            is_read,
        )
        return _success_result(
            "proxy_mark_email",
            "邮件状态已更新",
            {
                "mailbox": mailbox.strip().lower(),
                "email_id": email_id,
                "is_read": is_read,
            },
        )
    except Exception as error:
        return _map_outlook_exception("proxy_mark_email", error, mailbox)


@mcp.tool(name="proxy_get_attachment", description="读取代理邮件中的普通文件附件")
def proxy_get_attachment(
    mailbox: str,
    email_id: str,
    attachment_id: str,
    ctx: Optional[Context] = None,
) -> ToolResult:
    """通过 MCP EmbeddedResource 返回最多 10 MB 的 FileAttachment。

    工具不接受本地保存路径，避免 Agent 把附件写入任意服务器目录。二进制只放入 MCP
    content，structured_content 只保存可供后续程序处理的元数据。
    """

    try:
        attachment = initialize_admin_outlook_client().get_delegated_attachment(
            mailbox,
            email_id,
            attachment_id,
        )
        if not isinstance(attachment, FileAttachment):
            raise UnsupportedAttachmentTypeError(attachment_id)

        declared_size = getattr(attachment, "size", None)
        if declared_size is not None and declared_size > MAX_ATTACHMENT_BYTES:
            return _error_result(
                "proxy_get_attachment",
                "ATTACHMENT_TOO_LARGE",
                "附件超过 10 MB 限制",
                mailbox=mailbox,
            )

        # 流式接口最多读取上限加一个字节，即使服务器没给 size 也能执行硬限制。
        with attachment.fp as stream:
            binary = stream.read(MAX_ATTACHMENT_BYTES + 1)
        if len(binary) > MAX_ATTACHMENT_BYTES:
            return _error_result(
                "proxy_get_attachment",
                "ATTACHMENT_TOO_LARGE",
                "附件超过 10 MB 限制",
                mailbox=mailbox,
            )

        metadata = _serialize_attachment(attachment)
        resource_uri = "attachment://{}/{}/{}".format(
            quote(mailbox.strip().lower(), safe=""),
            quote(email_id, safe=""),
            quote(attachment_id, safe=""),
        )
        resource = EmbeddedResource(
            type="resource",
            resource=BlobResourceContents(
                uri=resource_uri,
                mimeType=metadata["content_type"] or "application/octet-stream",
                blob=base64.b64encode(binary).decode("ascii"),
            ),
        )
        return ToolResult(
            content=[
                TextContent(
                    type="text",
                    text="附件读取成功: {}".format(metadata["name"] or "未命名附件"),
                ),
                resource,
            ],
            structured_content={
                "status": "success",
                "operation": "proxy_get_attachment",
                "data": {
                    "mailbox": mailbox.strip().lower(),
                    "email_id": email_id,
                    "attachment": metadata,
                },
            },
        )
    except Exception as error:
        return _map_outlook_exception("proxy_get_attachment", error, mailbox)


# ---------------------------------------------------------------------------
# 新增：全部白名单邮箱聚合工具
# ---------------------------------------------------------------------------


@mcp.tool(name="proxy_list_all_emails", description="汇总全部授权代理邮箱的邮件")
def proxy_list_all_emails(
    limit: int = 20,
    unread_only: bool = False,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    ctx: Optional[Context] = None,
) -> ToolResult:
    """遍历环境变量白名单并按收件时间全局倒序返回最终 limit 项。"""

    invalid = _validate_limit("proxy_list_all_emails", limit)
    if invalid:
        return invalid
    try:
        start = _parse_optional_datetime(start_date)
        end = _parse_optional_datetime(end_date)
        _validate_date_range(start, end)
        return _aggregate_mailboxes(
            "proxy_list_all_emails",
            lambda client, mailbox, count: client.list_delegated_emails(
                mailbox,
                count,
                unread_only,
                start,
                end,
            ),
            limit,
            extra_data={"unread_only": unread_only},
        )
    except Exception as error:
        return _map_outlook_exception("proxy_list_all_emails", error)


@mcp.tool(name="proxy_search_all_emails", description="搜索全部授权代理邮箱")
def proxy_search_all_emails(
    query: str,
    limit: int = 20,
    ctx: Optional[Context] = None,
) -> ToolResult:
    """在所有白名单邮箱搜索，并容忍其中某个邮箱暂时无权限或不可用。"""

    invalid = _validate_limit("proxy_search_all_emails", limit)
    if invalid:
        return invalid
    try:
        if not query.strip():
            raise ValueError("query 不能为空")
        return _aggregate_mailboxes(
            "proxy_search_all_emails",
            lambda client, mailbox, count: client.search_delegated_emails(
                mailbox,
                query,
                count,
            ),
            limit,
            extra_data={"query": query},
        )
    except Exception as error:
        return _map_outlook_exception("proxy_search_all_emails", error)


# ---------------------------------------------------------------------------
# 新增：固定管理员草稿、发件和简化回复
# ---------------------------------------------------------------------------


@mcp.tool(name="admin_create_draft", description="在固定管理员邮箱中创建草稿")
def admin_create_draft(
    to_recipients: List[str],
    subject: str,
    body: str,
    cc_recipients: Optional[List[str]] = None,
    bcc_recipients: Optional[List[str]] = None,
    use_html: bool = False,
    ctx: Optional[Context] = None,
) -> ToolResult:
    """创建管理员草稿；接口故意没有 mailbox 或 from_mailbox 参数。"""

    try:
        recipients = _normalize_required_recipients(to_recipients, "to_recipients")
        cc_values = _normalize_optional_recipients(cc_recipients)
        bcc_values = _normalize_optional_recipients(bcc_recipients)
        client = initialize_admin_outlook_client()
        draft = client.create_admin_draft(
            recipients,
            subject,
            body,
            cc_values,
            bcc_values,
            use_html,
        )
        return _success_result(
            "admin_create_draft",
            "管理员草稿已创建",
            {
                "mailbox": client.config.email,
                "draft_id": getattr(draft, "id", None),
                "subject": subject,
                "to_recipients": recipients,
            },
        )
    except Exception as error:
        return _map_outlook_exception("admin_create_draft", error)


@mcp.tool(name="admin_send_email", description="使用固定管理员邮箱发送新邮件")
def admin_send_email(
    to_recipients: List[str],
    subject: str,
    body: str,
    cc_recipients: Optional[List[str]] = None,
    bcc_recipients: Optional[List[str]] = None,
    use_html: bool = False,
    ctx: Optional[Context] = None,
) -> ToolResult:
    """发送管理员新邮件；发生响应超时时不会自动重试。"""

    try:
        recipients = _normalize_required_recipients(to_recipients, "to_recipients")
        cc_values = _normalize_optional_recipients(cc_recipients)
        bcc_values = _normalize_optional_recipients(bcc_recipients)
        client = initialize_admin_outlook_client()
        client.send_admin_email(
            recipients,
            subject,
            body,
            cc_values,
            bcc_values,
            use_html,
        )
        return _success_result(
            "admin_send_email",
            "管理员邮件已发送",
            {
                "from_mailbox": client.config.email,
                "to_recipients": recipients,
                "subject": subject,
            },
        )
    except Exception as error:
        return _map_outlook_exception("admin_send_email", error)


@mcp.tool(name="proxy_reply_email", description="读取代理邮件并由管理员发送新回复")
def proxy_reply_email(
    source_mailbox: str,
    email_id: str,
    body: str,
    use_html: bool = False,
    ctx: Optional[Context] = None,
) -> ToolResult:
    """执行已确认的简化回复方案，不伪装为代理员工发送原生 Reply。"""

    try:
        client = initialize_admin_outlook_client()
        result = client.reply_from_admin(
            source_mailbox,
            email_id,
            body,
            use_html,
        )
        return _success_result(
            "proxy_reply_email",
            "管理员回复已发送",
            {
                "send_mode": "new_message",
                "source_mailbox": result["source_mailbox"],
                "source_email_id": result["source_email_id"],
                "from_mailbox": client.config.email,
                "to_recipients": [result["recipient"]],
                "subject": result["subject"],
            },
        )
    except Exception as error:
        return _map_outlook_exception("proxy_reply_email", error, source_mailbox)


if __name__ == "__main__":
    # 审核包不会启动服务；内网合并时沿用生产 mcp.run 的真实 transport/host/port。
    mcp.run(transport="sse", host="0.0.0.0", port=8000)
