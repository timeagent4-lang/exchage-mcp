"""照片推断的现有个人邮箱 FastMCP 入口。

这里只保留本次改造涉及的工具和调用链。真实文件约一千行，照片未覆盖的 MySQL、LLM、
日历和其他工具没有复原。最重要的现状是：每次请求从 Header 取得员工身份，创建一个只
操作该员工邮箱的 ``OutlookClient``。
"""

import logging
import os
from typing import Dict, Optional

from dotenv import load_dotenv
from fastmcp import Context, FastMCP
from fastmcp.tools.tool import ToolResult

from config import OutlookConfig
from outlook_client import OutlookClient
from utils.rsa import decrypt_message


load_dotenv()
logger = logging.getLogger(__name__)
mcp = FastMCP("outlook-email-mcp")


def _request_headers(ctx: Optional[Context]) -> Dict[str, str]:
    """从 FastMCP HTTP Context 读取请求 Header，并统一转为小写键。"""

    if ctx is None:
        return {}
    request = ctx.get_http_request()
    return {key.lower(): value for key, value in request.headers.items()}


def initialize_outlook_client(headers: Dict[str, str]) -> OutlookClient:
    """根据请求中的员工身份创建个人 OutlookClient。

    Header 名和 ``decrypt_message`` import 根据照片推断；内网合并时必须核对真实名称。
    个人路径的凭据由每次请求产生，不从管理员环境变量读取。
    """

    landid = headers["x-lanid"]
    email = headers["x-email"].strip().lower()
    encrypted_password = headers["x-encrypted-password"]
    password = decrypt_message(encrypted_password)

    config = OutlookConfig(
        landid=landid,
        email=email,
        password=password,
        server=os.getenv("OUTLOOK_SERVER"),
        autodiscover=False,
        access_type="delegate",
    )
    return OutlookClient(config)


def _email_to_dict(email):
    """把 exchangelib Message 转成现有工具可返回的 JSON 字典。"""

    sender = getattr(email, "sender", None)
    received = getattr(email, "datetime_received", None)
    return {
        # email_id 是 EWS Item ID，不是邮件正文或 RFC Message-ID。
        "email_id": email.id,
        "subject": email.subject or "",
        "sender": getattr(sender, "email_address", None),
        "datetime_received": received.isoformat() if received else None,
        "body": str(getattr(email, "body", "")),
        "is_read": bool(getattr(email, "is_read", False)),
        "importance": str(getattr(email, "importance", "Normal")),
        "has_attachments": bool(getattr(email, "has_attachments", False)),
    }


@mcp.tool(name="search_emails", description="搜索当前员工自己的邮件")
def search_emails(
    query: str,
    limit: int = 10,
    ctx: Optional[Context] = None,
) -> ToolResult:
    """调用个人 OutlookClient 搜索当前请求员工的 Inbox。"""

    try:
        client = initialize_outlook_client(_request_headers(ctx))
        # 照片显示这里可能漏传 limit；before 保留这一疑似现状，after 会明确修正。
        emails = client.search(query)
        items = [_email_to_dict(email) for email in emails]
        return ToolResult(
            content="找到 {} 封邮件".format(len(items)),
            structured_content={"emails": items, "count": len(items)},
        )
    except Exception as error:
        logger.exception("搜索当前员工邮件失败")
        return ToolResult(
            content="搜索邮件失败: {}".format(error),
            structured_content={"status": "error"},
        )


@mcp.tool(name="get_email", description="读取当前员工的一封邮件")
def get_email(
    email_id: str,
    ctx: Optional[Context] = None,
) -> ToolResult:
    """根据 EWS Item ID 读取当前员工 Inbox 中的完整邮件。"""

    client = initialize_outlook_client(_request_headers(ctx))
    email = client.get_email_by_id(email_id)
    return ToolResult(
        content=email.subject or "无主题",
        structured_content={"email": _email_to_dict(email)},
    )


@mcp.tool(name="mark_email", description="标记当前员工邮件的已读状态")
def mark_email(
    email_id: str,
    is_read: bool,
    ctx: Optional[Context] = None,
) -> ToolResult:
    """先从当前员工 Inbox 取邮件，再复用客户端已有的保存方法。"""

    client = initialize_outlook_client(_request_headers(ctx))
    email = client.get_email_by_id(email_id)
    success = client.mark_as_read(email) if is_read else client.mark_as_unread(email)
    return ToolResult(
        content="邮件状态已更新" if success else "邮件状态更新失败",
        structured_content={"email_id": email_id, "is_read": is_read},
    )


@mcp.tool(name="create_mail_draft", description="创建当前员工的邮件草稿")
def create_mail_draft(
    to_recipients: list[str],
    subject: str,
    body: str,
    ctx: Optional[Context] = None,
) -> ToolResult:
    """在当前请求员工的 Drafts 中创建邮件草稿。"""

    client = initialize_outlook_client(_request_headers(ctx))
    draft = client.create_mail_draft(subject, body, to_recipients)
    return ToolResult(
        content="草稿已创建",
        structured_content={"draft_id": draft.id, "subject": subject},
    )


@mcp.tool(name="reply_to_email", description="回复当前员工的一封邮件")
def reply_to_email(
    email_id: str,
    body: str,
    use_html: bool = False,
    ctx: Optional[Context] = None,
) -> ToolResult:
    """使用 Exchange 原生 Reply，以当前员工邮箱身份回复。"""

    client = initialize_outlook_client(_request_headers(ctx))
    email = client.get_email_by_id(email_id)
    success = client.reply_to_email(email, body, use_html)
    return ToolResult(
        content="回复成功" if success else "回复失败",
        structured_content={"email_id": email_id, "success": success},
    )


if __name__ == "__main__":
    # 监听参数根据照片推断；审核包不会启动该服务。
    mcp.run(transport="sse", host="0.0.0.0", port=8000)

