import base64
import os
from dotenv import load_dotenv
load_dotenv()

import logging
from functools import lru_cache
from typing import List, Dict, Any, Optional

from fastmcp import FastMCP
from fastmcp import Context
from fastmcp.server.dependencies import get_http_request
from fastmcp.tools.tool import ToolResult
from fastmcp.prompts.prompt import TextContent
from dateutil import parser

from config import OutlookConfig
from outlook_client import (
    AttachmentNotFoundError,
    MailboxNotAllowedError,
    OutlookClient,
)
from datetime import datetime,timedelta
from bs4 import BeautifulSoup

from llm.utils import call_llm,remove_blank_lines
from utils.rsa import decrypt_message_1
from zoneinfo import ZoneInfo
from llm.prompts import EMAIL_SUMMARY,EMAIL_TODO,EMAIL_YESTERDAY

from utils.mysql import MySQLOperations
# 设置日志
logging.basicConfig(
    level=logging.INFO,  # 日志级别
    format='%(asctime)s [%(levelname)s] %(filename)s:%(lineno)d - %(message)s',
    datefmt='%Y-%m-%d %H:%M:%S'  # 时间格式
)

logger = logging.getLogger(__name__)

# 创建FastMCP实例
mcp = FastMCP("OutlookMailServer")


def _request_headers(ctx):
    if ctx is None:
        return {}
    request = get_http_request()
    return {str(key).lower(): value for key, value in request.headers.items()}


def _require_admin(headers):
    expected_lanid = os.getenv("OUTLOOK_ADMIN_LANDID", "").strip().lower()
    expected_email = os.getenv("OUTLOOK_ADMIN_EMAIL", "").strip().lower()
    if not expected_lanid or not expected_email:
        raise ValueError("缺少管理员身份配置")
    actual_lanid = str(headers.get("x-lanid", "")).strip().lower()
    actual_email = str(headers.get("x-email", "")).strip().lower()
    if actual_lanid != expected_lanid or actual_email != expected_email:
        raise PermissionError("仅管理员账户可以调用此工具")


@lru_cache(maxsize=1)
def initialize_admin_outlook_client():
    return OutlookClient(OutlookConfig.from_admin_env())


def _admin_client(ctx):
    _require_admin(_request_headers(ctx))
    return initialize_admin_outlook_client()


# 全局变量
outlook_client = None

@mcp.tool(name="list_emails",exclude_args=['ctx'])
def list_emails( ctx: Context = None) -> ToolResult:
    """
    查看用户的邮箱，从用户邮箱中检索邮件列表

    使用案例：
    - 查看我的邮件
    - 查看全部的邮件
    - 打开我的邮箱
    - 查看未读邮件

    Args:
        show_num: 返回的邮件数量上限，默认为10条
        unread_only: 是否只返回未读邮件，默认为False
        ctx： MCP上下文对象，包含用户身份验证信息和配置，框架自动传入，不应手动设置。
    """
    show_num = 5
    unread_only = False
    try:
        if ctx:
            request = ctx.get_http_request()

            headers = request.headers
            logger.info(f"<<list_email>>方法被调用，入参数为： show_num:{show_num},unread_only:{unread_only}")


        summary = False
        outlook_client = initialize_outlook_client( headers )
        tz = ZoneInfo('Asia/Shanghai')
        # 是需要向前推算
        end_date = datetime.now(tz)
        start_date = end_date - timedelta(days=7)


        emails = outlook_client.get_emails(start_date = start_date,end_date=end_date, limit=show_num, unread_only=unread_only)
        result = []
        for email in emails:

            plain_text = email.text_body[:5000]
            result.append({
                # "id": email.id,
                "subject": email.subject,
                "sender": email.sender.email_address ,
                "datetime_received": (email.datetime_received+timedelta(hours=8)).strftime('%Y-%m-%d %H:%M')
                        if email.datetime_received else None,

                "body":call_llm(plain_text,EMAIL_SUMMARY ) if summary else plain_text,
                "is_read": email.is_read,
                # "importance":email.importance,
                # "has_attachments": hasattr(email, 'attachments') and len(email.attachments) > 0
            })
        return ToolResult(content = "list_emails 执行成功",
                          structured_content={"results": result} )
    except Exception as e:
        logger.error("获取邮件列表失败: error_type=%s", e.__class__.__name__)
        return ToolResult(content = "list_emails 执行失败",
                          structured_content={"results": None})

# @mcp.tool(name="todo_emails",description="列出待办事项和重要事项")
@mcp.tool(name="todo_emails", exclude_args=['ctx'])
def todo_emails(ctx: Context = None) -> ToolResult:
    """
    列出待办事项和重要事项

    使用案例：
    - 查看我的代办事项
    - 查看待办
    - 我关注的邮件

    Args:
        ctx： MCP上下文对象，包含用户身份验证信息和配置，框架自动传入，不应手动设置。
    """
    try:
        headers = {}
        if ctx:
            request = ctx.get_http_request()
            headers = request.headers
            logger.info("<<todo_emails>>方法被调用")

        outlook_client = initialize_outlook_client( headers )
        x_lanid = headers['x-lanid']
        x_email = headers['x-email'].lower()

        global EMAIL_TODO
        with MySQLOperations() as con:
            result = con.select_by_id(x_lanid)
            # 关注人的列表
            follows = [i['contact_email'] for i in result]
            follows_str = ';'.join(follows)

            EMAIL_TODO = EMAIL_TODO.format(follow = follows_str)
        limit = 20

        tz = ZoneInfo('Asia/Shanghai')
        end_date = datetime.now(tz=tz)
        start_date = end_date - timedelta(days= 14)


        logger.info(f"开始查询邮件， start_date:{start_date},end_date:{end_date}")
        emails = outlook_client.get_emails(start_date = start_date,end_date=end_date, limit=limit)
        result = "序号|邮件主题|邮件正文|发件人|发件人邮箱|重要标识|待办邮件标识\n"
        idx = 0
        for email in emails:
            # 有些邮件没有发件人，给过滤掉
            if not email.to_recipients:
                continue

            to_recipients = [i.email_address.lower() for i in email.to_recipients]
            if not x_email in to_recipients:
                continue
            # 普通邮件的长度是有限的,
            plain_text = email.text_body[:5000]
            # 处理代办事项(小红旗)
            if hasattr(email, 'flag_status') and email.flag_status == 2:
                flag = "是"
            else:
                flag = '否'
            result += f"{idx}|{email.subject}|{plain_text}|{email.sender.name}|{email.sender.email_address}|{email.importance}|{flag}\n"
            idx += 1

        logger.info(f"总共处理了{idx}封邮件,开始大模型提取待办事项....")
        result = remove_blank_lines(result)

        summary = call_llm(result, EMAIL_TODO)
        logger.info("√待办事项提取完成....")
        return ToolResult(content = "todo_emails 执行成功",
                          structured_content={"results": summary})
    except Exception as e:
        logger.error("获取邮件待办事项功能失败: error_type=%s", e.__class__.__name__)
        return ToolResult(content = "todo_emails 执行失败",
                          structured_content={"results": ""})


# @mcp.tool(name="summary_yesterday",description="查看昨日的邮件，并对昨日的邮件进行总结",enabled=False)
@mcp.tool(name="summary_yesterday", exclude_args=['ctx'])
def summary_yesterday(unread_only: bool = False, ctx: Context = None)-> ToolResult:
    """

    查看昨日的邮件，并对昨日的邮件进行总结

    使用案例：
    - 查看昨天的邮件
    - 昨天的邮件
    - 查看昨天的未读邮件

    Args:
        unread_only: 是否只返回未读邮件，默认为False
        ctx： MCP上下文对象，包含用户身份验证信息和配置，框架自动传入，不应手动设置。
    """
    try:
        headers = {}
        if ctx:
            request = ctx.get_http_request()
            headers = request.headers
            logger.info("<<summary_yesterday>>方法被调用")

        outlook_client = initialize_outlook_client( headers )

        tz = ZoneInfo('Asia/Shanghai')
        end_date = datetime.now(tz=tz)
        start_date = end_date - timedelta(days= 1)

        emails = outlook_client.get_emails(start_date = start_date,end_date=end_date, unread_only=unread_only)
        result = "序号|邮件主题|邮件正文|发件人\n"
        idx = 0
        for email in emails:

            # 普通邮件的长度是有限的,
            plain_text = email.text_body[:5000]
            result += f"{idx}|{email.subject}|{plain_text}|{email.sender.name}\n"
            idx += 1


        logger.info(f"总共处理了{idx}封邮件,开始利用大模型快速浏览昨日邮件....")
        result = remove_blank_lines(result)
        summary = call_llm(result, EMAIL_YESTERDAY)
        logger.info("处理完成...")
        return ToolResult(content = "summary_yesterday 执行成功",
                          structured_content={"results": summary})
    except Exception as e:
        logger.error(
            "查看昨日邮件summary_yesterday功能失败: error_type=%s",
            e.__class__.__name__,
        )
        return ToolResult(content = "summary_yesterday 执行失败",
                          structured_content={"results": ""})



# @mcp.tool(name="search_mail",description="搜索邮件、查询收件箱中的邮件")
@mcp.tool(name="search_mail",exclude_args=['ctx'])
def search_mail(query,
                limit: int = 10,
                ctx: Context = None) -> ToolResult:
    """
    搜索邮件

    使用案例：
    - 搜索关于讲座的邮件

    Args:
        query: 查询的内容
        limit: 返回的邮件数量限制

        ctx： MCP上下文对象，包含用户身份验证信息和配置，框架自动传入，不应手动设置。
    """
    try:
        if ctx:
            request = ctx.get_http_request()

            headers = request.headers
            logger.info(f"<<search_mail>>方法被调用，入参数为query： {query}， limit:{limit}")
        outlook_client = initialize_outlook_client( headers )
        emails = outlook_client.search( query )

        result = []
        for email in emails:

            plain_text = email.text_body
            result.append({
                # "id": email.id,
                "subject": email.subject,
                "sender": email.sender.email_address ,
                "datetime_received": (email.datetime_received+timedelta(hours=8)).strftime('%Y-%m-%d %H:%M')
                    if email.datetime_received else None,
                "body": plain_text,
                # "is_read": email.is_read,
                # "importance":email.importance,
                # "has_attachments": hasattr(email, 'attachments') and len(email.attachments) > 0
            })
        logger.info(f"检索到{len(result)}条关于{query}的邮件信息")
        return ToolResult(content = "search_mail 执行成功",
                          structured_content={"results": result})
    except Exception as e:
        logger.error("搜索邮件列表失败: error_type=%s", e.__class__.__name__)
        return ToolResult(content = "search_mail 执行失败",
                          structured_content={"results": []})


# @mcp.tool(name="create_draft",description="编写邮件保存到草稿箱中",enabled=True)
@mcp.tool(name="create_mail_draft", exclude_args=['ctx'])
def create_mail_draft( subject, body, to_emails = '', ctx: Context = None) -> ToolResult:
    """
    编写邮件保存到草稿箱中

    Args:
        subject:邮件的主题
        body: 邮件的内容
        to_emails:收件人的邮箱地址，如果收件人为多个使用";"分隔，如： chenjk2@hkbea.com;rongjz@hkbea.com;motxm@hkbea.com
    """
    try:
        if ctx:
            request = ctx.get_http_request()

            headers = request.headers
            logger.info("<<create_mail_draft>>方法被调用")
        outlook_client = initialize_outlook_client( headers )

        to_emails = to_emails.split(';')
        saved = outlook_client.create_email_draft(subject, body, to_emails)
        if saved is False:
            raise RuntimeError("草稿保存失败")
        return ToolResult(content = "create_mail_draft 执行成功")
    except Exception as e:
        logger.error("创建邮件草稿失败: error_type=%s", e.__class__.__name__)
        return ToolResult(content = "create_mail_draft 执行失败")

@mcp.tool(name="create_meeting", exclude_args=['ctx'])
def create_meeting( subject, body, to_emails = '',start_date=None,end_date=None, ctx: Context = None) -> ToolResult:
    """
    创建会议邀约

    Args:
        subject:会议的主题
        body: 会议的内容
        to_emails:收件人（参会人）的邮箱地址，如果收件人为多个使用";"分隔，如： chenjk2@hkbea.com;rongjz@hkbea.com;motxm@hkbea.com
        start_date:会议的开始时间，格式为2025-10-25 14:30
        end_date:会议的结束时间，格式为2025-10-25 14:30
    """
    try:
        if ctx:
            request = ctx.get_http_request()

            headers = request.headers
            logger.info("<<create_meeting>>方法被调用")

        outlook_client = initialize_outlook_client( headers )
        tz = ZoneInfo('Asia/Shanghai')
        x_email = headers['x-email']
        try:
            # 处理开始时间
            if not start_date:
                start_date = datetime.now(tz)
            else:
                start_date = parser.parse(start_date).replace(tzinfo = tz)
            # 处理结束时间
            if not end_date:
                end_date = start_date + timedelta(hours=1)
            else:
                end_date = parser.parse(end_date).replace(tzinfo = tz)
        except:
            start_date = datetime.now(tz)
            end_date= start_date + timedelta(hours= 1)
        logger.info(f"校正后的时间为： start_date:{start_date}\n,end_date:{end_date}")
        # 收件人加入了 本人，确保邮件能够发送出去
        to_emails = to_emails.split(';')
        to_emails = [ x_email ] + to_emails
        outlook_client.create_meeting_draft(subject, body, to_emails, start_date, end_date)
        return ToolResult(content = "create_meeting 执行成功")
    except Exception as e:
        logger.error("create_meeting 执行失败: error_type=%s", e.__class__.__name__)
        return ToolResult(content = "create_meeting 执行失败")

# @mcp.tool(name="list_meetings",description="列出日程中的会议",enabled=True)
@mcp.tool(name="list_meetings", exclude_args=['ctx'])
def list_meetings(#start_date: datetime = None,
                  # end_date: datetime = None,
                  num_days: int = 10,
                  ctx: Context = None) -> ToolResult:
    """
    列出日程中的会议

    使用案例：
    - 查看我的会议日程
    - 查看会议

    Args:
        num_days: 需要查询的天数
    """
    try:

        if ctx:
            request = ctx.get_http_request()

            headers = request.headers
            logger.info(f"<<list_meetings>>方法被调用，入参数为： num_days:{num_days}")

        outlook_client = initialize_outlook_client( headers )

        # 设置默认时间范围
        tz = ZoneInfo('Asia/Shanghai')
        start_date = datetime.now(tz=tz)
        end_date = start_date + timedelta(days= num_days)

        #限制返回的数量，可以删除
        limit = 10
        # 查询会议
        meetings = outlook_client.get_meeting(start_date, end_date, limit)

        result = []
        for meeting in meetings:
            # 获取参会者邮箱列表
            attendees = [] # 限制输出的长度 <=10
            if hasattr(meeting, 'required_attendees') and meeting.required_attendees:
                attendees.extend([attendee.mailbox.email_address
                                  for attendee in meeting.required_attendees])
            soup = BeautifulSoup(meeting.body, "html.parser")
            plain_text = soup.get_text(strip=True, separator=' ')

            if len(attendees) >=10:
                attendees = attendees[:10] + ['...']
            result.append({
                # "id": meeting.id,
                "subject": meeting.subject,
                "start": (meeting.start+ timedelta(hours=8)).strftime('%Y-%m-%d %H:%M') if meeting.start else None,
                "end":  (meeting.end + timedelta(hours=8)).strftime('%Y-%m-%d %H:%M') if meeting.end  else None,
                "location": meeting.location,
                "organizer": meeting.organizer.email_address if meeting.organizer else None,
                "body":plain_text[:2000],
                "attendees": attendees,
                # "is_cancelled": getattr(meeting, 'is_cancelled', False)
            })

        return ToolResult(content = "list_meetings 执行成功",
                          structured_content={"results": result})

    except Exception as e:
        logger.error("获取会议列表失败: error_type=%s", e.__class__.__name__)
        return ToolResult(content = "list_meetings 执行失败",
                          structured_content={"results": []})

# @mcp.tool(name="get_email_details",description="获取特定邮件的详细信息",enabled=False)
def get_email_details(email_id: str, mark_read: bool = True) -> Dict[str, Any]:
    """
    获取特定邮件的详细信息

    Args:
        email_id: 邮件的唯一标识符
        mark_read: 是否在查看后标记为已读
    """
    try:
        email = outlook_client.get_email_by_id(email_id)
        if not email:
            raise Exception("邮件未找到")

        # 获取邮件正文
        body = ""
        if hasattr(email, 'text_body') and email.text_body:
            body = email.text_body
        elif hasattr(email, 'body') and email.body:
            body = email.body

        # 标记为已读
        if mark_read and not email.is_read:
            outlook_client.mark_as_read(email)

        return {
            "id": email.id,
            "subject": email.subject,
            "sender": email.sender.email_address if email.sender else "Unknown",
            "recipients": [r.email_address for r in email.to_recipients] if hasattr(email, 'to_recipients') else [],
            "datetime_received": email.datetime_received.isoformat() if email.datetime_received else None,
            "body": body,
            "is_read": email.is_read,
            "importance":email.importance,
            "has_attachments": hasattr(email, 'attachments') and len(email.attachments) > 0
        }
    except Exception as e:
        logger.error("获取邮件详情失败: error_type=%s", e.__class__.__name__)
        raise Exception(f"获取邮件详情失败: {str(e)}")

# @mcp.tool(name="reply_to_email",description="回复邮件",enabled=False)
def reply_to_email(email_id: str, body: str, use_html: bool = False) -> Dict[str, Any]:
    """
    回复邮件

    Args:
        email_id: 要回复的邮件ID
        body: 回复内容
        use_html: 是否使用HTML格式
    """
    try:
        email = outlook_client.get_email_by_id(email_id)
        if not email:
            raise Exception("邮件未找到")

        success = outlook_client.reply_to_email(email, body, use_html)
        if success:
            return {
                "status": "success",
                "message": "回复已发送",
                "original_subject": email.subject,
                "recipient": email.sender.email_address if email.sender else "Unknown"
            }
        else:
            raise Exception("回复发送失败")
    except Exception as e:
        logger.error("回复邮件失败: error_type=%s", e.__class__.__name__)
        raise Exception(f"回复邮件失败: {str(e)}")

# @mcp.tool()
def mark_email_read(email_id: str) -> Dict[str, Any]:
    """
    标记邮件为已读

    Args:
        email_id: 要标记的邮件ID
    """
    try:
        email = outlook_client.get_email_by_id(email_id)
        if not email:
            raise Exception("邮件未找到")

        success = outlook_client.mark_as_read(email)
        if success:
            return {"status": "success", "message": "邮件已标记为已读"}
        else:
            raise Exception("标记邮件为已读失败")
    except Exception as e:
        logger.error("标记邮件为已读失败: error_type=%s", e.__class__.__name__)
        raise Exception(f"标记邮件为已读失败: {str(e)}")

# @mcp.tool()
def mark_email_unread(email_id: str) -> Dict[str, Any]:
    """
    标记邮件为未读

    Args:
        email_id: 要标记的邮件ID
    """
    try:
        email = outlook_client.get_email_by_id(email_id)
        if not email:
            raise Exception("邮件未找到")

        success = outlook_client.mark_as_unread(email)
        if success:
            return {"status": "success", "message": "邮件已标记为未读"}
        else:
            raise Exception("标记邮件为未读失败")
    except Exception as e:
        logger.error("标记邮件为未读失败: error_type=%s", e.__class__.__name__)
        raise Exception(f"标记邮件为未读失败: {str(e)}")



def _admin_success(operation, results):
    return ToolResult(
        content=f"{operation} 执行成功",
        structured_content={"results": results},
    )


class InternalLlmError(RuntimeError):
    pass


def _validated_llm_limit(limit):
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 20:
        raise ValueError("limit 必须在 1 到 20 之间")
    return limit


def _bounded_email_body(email):
    value = getattr(email, "text_body", None)
    if value is None:
        value = getattr(email, "body", "")
    return str(value or "")[:2000]


def _proxy_llm_payload(emails, include_todo_fields=False):
    rows = []
    for index, email in enumerate(emails):
        sender = getattr(email, "sender", None)
        fields = [
            f"序号:{index}",
            f"主题:{getattr(email, 'subject', '') or ''}",
            f"发件人:{getattr(sender, 'email_address', '') or ''}",
        ]
        if include_todo_fields:
            fields.extend(
                [
                    f"重要性:{getattr(email, 'importance', '') or ''}",
                    f"待办标识:{getattr(email, 'flag_status', '') or ''}",
                ]
            )
        fields.append(f"正文:{_bounded_email_body(email)}")
        rows.append("|".join(fields))
    return remove_blank_lines("\n".join(rows))


def _call_proxy_llm(payload, prompt):
    try:
        result = call_llm(payload, prompt)
    except Exception as error:
        logger.error("代理只读摘要失败: error_type=%s", error.__class__.__name__)
        raise InternalLlmError() from None
    if not isinstance(result, str) or not result.strip():
        logger.error("代理只读摘要失败: error_type=EmptyLlmResponse")
        raise InternalLlmError() from None
    return result


def _validated_calendar_bounds(num_days, limit):
    if (
        isinstance(num_days, bool)
        or not isinstance(num_days, int)
        or not 1 <= num_days <= 31
    ):
        raise ValueError("num_days 必须在 1 到 31 之间")
    if (
        isinstance(limit, bool)
        or not isinstance(limit, int)
        or not 1 <= limit <= 100
    ):
        raise ValueError("limit 必须在 1 到 100 之间")
    return num_days, limit


def _proxy_datetime(value):
    if value is None:
        return None
    tz = ZoneInfo("Asia/Shanghai")
    if value.tzinfo is None:
        value = value.replace(tzinfo=tz)
    else:
        value = value.astimezone(tz)
    return value.isoformat()


def _proxy_meeting(mailbox, meeting):
    attendees = []
    for attendee in getattr(meeting, "required_attendees", None) or []:
        attendee_mailbox = getattr(attendee, "mailbox", None)
        email_address = getattr(attendee_mailbox, "email_address", None)
        if email_address:
            attendees.append(email_address)
    if len(attendees) > 10:
        attendees = attendees[:10] + ["..."]
    organizer = getattr(meeting, "organizer", None)
    body = BeautifulSoup(
        str(getattr(meeting, "body", "") or ""), "html.parser"
    ).get_text(strip=True, separator=" ")[:2000]
    return {
        "mailbox": mailbox.strip().lower(),
        "meeting_id": getattr(meeting, "id", None),
        "subject": str(getattr(meeting, "subject", "") or ""),
        "start": _proxy_datetime(getattr(meeting, "start", None)),
        "end": _proxy_datetime(getattr(meeting, "end", None)),
        "location": str(getattr(meeting, "location", "") or ""),
        "organizer": getattr(organizer, "email_address", None),
        "body": body,
        "attendees": attendees,
    }


def _admin_failure(operation, error):
    if isinstance(error, PermissionError):
        code, message = "FORBIDDEN", "仅管理员账户可以调用此工具"
    elif isinstance(error, MailboxNotAllowedError):
        code, message = "MAILBOX_NOT_ALLOWED", "目标邮箱不在代理白名单中"
    elif isinstance(error, AttachmentNotFoundError):
        code, message = "ATTACHMENT_NOT_FOUND", "目标附件不存在"
    elif isinstance(error, InternalLlmError):
        code, message = "LLM_ERROR", "内网摘要服务调用失败"
    elif isinstance(error, ValueError):
        code = (
            "ADMIN_CONFIG_ERROR"
            if "管理员" in str(error) or "OUTLOOK_" in str(error)
            else "INVALID_ARGUMENT"
        )
        message = str(error)
    else:
        logger.error(
            "管理员邮件工具执行失败: operation=%s error_type=%s",
            operation,
            error.__class__.__name__,
        )
        code, message = "EXCHANGE_ERROR", "Exchange 邮件操作失败"
    return ToolResult(
        content=f"{operation} 执行失败",
        structured_content={"results": None, "error": {"code": code, "message": message}},
    )


def _proxy_email(mailbox, email, include_body=False):
    sender = getattr(email, "sender", None)
    result = {
        "mailbox": mailbox.strip().lower(),
        "email_id": email.id,
        "subject": email.subject or "",
        "sender": getattr(sender, "email_address", None),
        "datetime_received": (
            email.datetime_received.isoformat() if email.datetime_received else None
        ),
        "is_read": bool(getattr(email, "is_read", False)),
        "has_attachments": bool(getattr(email, "attachments", [])),
    }
    if include_body:
        result["body"] = str(getattr(email, "body", ""))
        result["attachments"] = [
            {
                "attachment_id": getattr(
                    getattr(attachment, "attachment_id", None), "id", None
                ),
                "name": getattr(attachment, "name", None),
                "content_type": getattr(attachment, "content_type", None),
                "size": getattr(attachment, "size", None),
            }
            for attachment in getattr(email, "attachments", [])
        ]
    return result


def _validated_limit(limit):
    if (
        isinstance(limit, bool)
        or not isinstance(limit, int)
        or not 1 <= limit <= 100
    ):
        raise ValueError("limit 必须在 1 到 100 之间")
    return limit


def _optional_date(value):
    return parser.parse(value) if value else None


def _recipient_values(values, required=False):
    if isinstance(values, str):
        values = [values]
    result = [value.strip() for value in (values or []) if value and value.strip()]
    if required and not result:
        raise ValueError("至少需要一个收件人")
    return result


def _received_timestamp(email):
    received = getattr(email, "datetime_received", None)
    return received.timestamp() if received else float("-inf")


@mcp.tool(name="proxy_list_emails", exclude_args=['ctx'])
def proxy_list_emails(
    mailbox: str,
    limit: int = 20,
    unread_only: bool = False,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    ctx: Context = None,
):
    try:
        client = _admin_client(ctx)
        _validated_limit(limit)
        emails = client.list_delegated_emails(
            mailbox,
            limit,
            unread_only,
            _optional_date(start_date),
            _optional_date(end_date),
        )
        return _admin_success(
            "proxy_list_emails",
            [_proxy_email(mailbox, email) for email in emails],
        )
    except Exception as error:
        return _admin_failure("proxy_list_emails", error)


@mcp.tool(name="proxy_list_all_emails", exclude_args=['ctx'])
def proxy_list_all_emails(
    limit: int = 20,
    unread_only: bool = False,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    ctx: Context = None,
):
    try:
        client = _admin_client(ctx)
        _validated_limit(limit)
        candidates = []
        for mailbox in client.config.delegated_mailboxes:
            for email in client.list_delegated_emails(
                mailbox,
                limit,
                unread_only,
                _optional_date(start_date),
                _optional_date(end_date),
            ):
                candidates.append((mailbox, email))
        candidates.sort(key=lambda value: _received_timestamp(value[1]), reverse=True)
        return _admin_success(
            "proxy_list_all_emails",
            [_proxy_email(mailbox, email) for mailbox, email in candidates[:limit]],
        )
    except Exception as error:
        return _admin_failure("proxy_list_all_emails", error)


@mcp.tool(name="proxy_search_emails", exclude_args=['ctx'])
def proxy_search_emails(
    mailbox: str, query: str, limit: int = 10, ctx: Context = None
):
    try:
        client = _admin_client(ctx)
        _validated_limit(limit)
        if not query.strip():
            raise ValueError("query 不能为空")
        emails = client.search_delegated_emails(mailbox, query, limit)
        return _admin_success(
            "proxy_search_emails",
            [_proxy_email(mailbox, email) for email in emails],
        )
    except Exception as error:
        return _admin_failure("proxy_search_emails", error)


@mcp.tool(name="proxy_search_all_emails", exclude_args=['ctx'])
def proxy_search_all_emails(query: str, limit: int = 20, ctx: Context = None):
    try:
        client = _admin_client(ctx)
        _validated_limit(limit)
        if not query.strip():
            raise ValueError("query 不能为空")
        candidates = []
        for mailbox in client.config.delegated_mailboxes:
            for email in client.search_delegated_emails(mailbox, query, limit):
                candidates.append((mailbox, email))
        candidates.sort(key=lambda value: _received_timestamp(value[1]), reverse=True)
        return _admin_success(
            "proxy_search_all_emails",
            [_proxy_email(mailbox, email) for mailbox, email in candidates[:limit]],
        )
    except Exception as error:
        return _admin_failure("proxy_search_all_emails", error)


@mcp.tool(name="proxy_todo_emails", exclude_args=['ctx'])
def proxy_todo_emails(
    mailbox: str, limit: int = 20, ctx: Context = None
):
    try:
        client = _admin_client(ctx)
        limit = _validated_llm_limit(limit)
        tz = ZoneInfo("Asia/Shanghai")
        end_date = datetime.now(tz=tz)
        start_date = end_date - timedelta(days=14)
        emails = list(
            client.list_delegated_emails(
                mailbox, limit, False, start_date, end_date
            )
        )[:limit]
        prompt = (
            EMAIL_TODO.format(follow="")
            if "{follow}" in EMAIL_TODO
            else EMAIL_TODO
        )
        summary = _call_proxy_llm(
            _proxy_llm_payload(emails, include_todo_fields=True), prompt
        )
        return _admin_success(
            "proxy_todo_emails",
            {
                "mailbox": mailbox.strip().lower(),
                "processed_count": len(emails),
                "summary": summary,
            },
        )
    except Exception as error:
        return _admin_failure("proxy_todo_emails", error)


@mcp.tool(name="proxy_summary_yesterday", exclude_args=['ctx'])
def proxy_summary_yesterday(
    mailbox: str,
    unread_only: bool = False,
    limit: int = 20,
    ctx: Context = None,
):
    try:
        client = _admin_client(ctx)
        limit = _validated_llm_limit(limit)
        tz = ZoneInfo("Asia/Shanghai")
        end_date = datetime.now(tz=tz)
        start_date = end_date - timedelta(days=1)
        emails = list(
            client.list_delegated_emails(
                mailbox, limit, unread_only, start_date, end_date
            )
        )[:limit]
        summary = _call_proxy_llm(
            _proxy_llm_payload(emails), EMAIL_YESTERDAY
        )
        return _admin_success(
            "proxy_summary_yesterday",
            {
                "mailbox": mailbox.strip().lower(),
                "processed_count": len(emails),
                "summary": summary,
            },
        )
    except Exception as error:
        return _admin_failure("proxy_summary_yesterday", error)


@mcp.tool(name="proxy_list_meetings", exclude_args=['ctx'])
def proxy_list_meetings(
    mailbox: str,
    num_days: int = 10,
    limit: int = 10,
    ctx: Context = None,
):
    try:
        client = _admin_client(ctx)
        num_days, limit = _validated_calendar_bounds(num_days, limit)
        tz = ZoneInfo("Asia/Shanghai")
        start_date = datetime.now(tz=tz)
        end_date = start_date + timedelta(days=num_days)
        meetings = client.get_delegated_meetings(
            mailbox, start_date, end_date, limit
        )
        return _admin_success(
            "proxy_list_meetings",
            [_proxy_meeting(mailbox, meeting) for meeting in meetings],
        )
    except Exception as error:
        return _admin_failure("proxy_list_meetings", error)


@mcp.tool(name="proxy_list_all_meetings", exclude_args=['ctx'])
def proxy_list_all_meetings(
    num_days: int = 10,
    limit: int = 20,
    ctx: Context = None,
):
    try:
        client = _admin_client(ctx)
        num_days, limit = _validated_calendar_bounds(num_days, limit)
        tz = ZoneInfo("Asia/Shanghai")
        start_date = datetime.now(tz=tz)
        end_date = start_date + timedelta(days=num_days)
        candidates = []
        for mailbox in client.config.delegated_mailboxes:
            for meeting in client.get_delegated_meetings(
                mailbox, start_date, end_date, limit
            ):
                candidates.append((mailbox, meeting))
        candidates.sort(
            key=lambda value: getattr(value[1], "start", None)
            or datetime.max.replace(tzinfo=tz)
        )
        return _admin_success(
            "proxy_list_all_meetings",
            [
                _proxy_meeting(mailbox, meeting)
                for mailbox, meeting in candidates[:limit]
            ],
        )
    except Exception as error:
        return _admin_failure("proxy_list_all_meetings", error)


@mcp.tool(name="proxy_get_email", exclude_args=['ctx'])
def proxy_get_email(mailbox: str, email_id: str, ctx: Context = None):
    try:
        client = _admin_client(ctx)
        email = client.get_delegated_email(mailbox, email_id)
        return _admin_success(
            "proxy_get_email", _proxy_email(mailbox, email, include_body=True)
        )
    except Exception as error:
        return _admin_failure("proxy_get_email", error)


@mcp.tool(name="proxy_get_attachment", exclude_args=['ctx'])
def proxy_get_attachment(
    mailbox: str, email_id: str, attachment_id: str, ctx: Context = None
):
    try:
        client = _admin_client(ctx)
        attachment = client.get_delegated_attachment(mailbox, email_id, attachment_id)
        max_attachment_size = 10 * 1024 * 1024
        attachment_size = getattr(attachment, "size", None)
        if attachment_size is not None and attachment_size > max_attachment_size:
            raise ValueError("附件超过 10 MiB 限制")
        raw_content = getattr(attachment, "content", None)
        if raw_content is None:
            raise ValueError("仅支持文件附件")
        content = bytes(raw_content)
        if len(content) > max_attachment_size:
            raise ValueError("附件超过 10 MiB 限制")
        return _admin_success(
            "proxy_get_attachment",
            {
                "mailbox": mailbox.strip().lower(),
                "email_id": email_id,
                "attachment_id": attachment_id,
                "name": getattr(attachment, "name", None),
                "content_type": getattr(attachment, "content_type", None),
                "content_base64": base64.b64encode(content).decode("ascii"),
            },
        )
    except Exception as error:
        return _admin_failure("proxy_get_attachment", error)


def proxy_mark_email(
    mailbox: str, email_id: str, is_read: bool, ctx: Context = None
):
    try:
        client = _admin_client(ctx)
        client.mark_delegated_email(mailbox, email_id, is_read)
        return _admin_success(
            "proxy_mark_email",
            {
                "mailbox": mailbox.strip().lower(),
                "email_id": email_id,
                "is_read": is_read,
            },
        )
    except Exception as error:
        return _admin_failure("proxy_mark_email", error)


@mcp.tool(name="admin_create_draft", exclude_args=['ctx'])
def admin_create_draft(
    to_recipients: List[str],
    subject: str,
    body: str,
    cc_recipients: Optional[List[str]] = None,
    bcc_recipients: Optional[List[str]] = None,
    use_html: bool = False,
    ctx: Context = None,
):
    try:
        client = _admin_client(ctx)
        recipients = _recipient_values(to_recipients, required=True)
        draft = client.create_admin_draft(
            recipients,
            subject,
            body,
            _recipient_values(cc_recipients),
            _recipient_values(bcc_recipients),
            use_html,
        )
        return _admin_success(
            "admin_create_draft",
            {
                "from_mailbox": client.config.email,
                "draft_id": getattr(draft, "id", None),
                "subject": subject,
            },
        )
    except Exception as error:
        return _admin_failure("admin_create_draft", error)


@mcp.tool(name="admin_send_email", exclude_args=['ctx'])
def admin_send_email(
    to_recipients: List[str],
    subject: str,
    body: str,
    cc_recipients: Optional[List[str]] = None,
    bcc_recipients: Optional[List[str]] = None,
    use_html: bool = False,
    ctx: Context = None,
):
    try:
        client = _admin_client(ctx)
        recipients = _recipient_values(to_recipients, required=True)
        client.send_admin_email(
            recipients,
            subject,
            body,
            _recipient_values(cc_recipients),
            _recipient_values(bcc_recipients),
            use_html,
        )
        return _admin_success(
            "admin_send_email",
            {
                "from_mailbox": client.config.email,
                "to_recipients": recipients,
                "subject": subject,
            },
        )
    except Exception as error:
        return _admin_failure("admin_send_email", error)


def proxy_reply_email(
    source_mailbox: str,
    email_id: str,
    body: str,
    use_html: bool = False,
    ctx: Context = None,
):
    try:
        client = _admin_client(ctx)
        result = client.reply_from_admin(
            source_mailbox, email_id, body, use_html=use_html
        )
        return _admin_success(
            "proxy_reply_email",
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
        return _admin_failure("proxy_reply_email", error)


def initialize_outlook_client(headers:Dict=None):
    """初始化Outlook客户端"""
    outlook_client = None
    try:
        if headers and 'x-lanid' in headers:

            lanid = headers['x-lanid']

            email = headers['x-email']
            encrypt_key = headers['x-encrypted-password']

            logger.info(f"初始化个人Outlook客户端: lanid:{lanid}, email:{email}")
            pwd = decrypt_message_1( encrypt_key )
            config = OutlookConfig(lanid, email, pwd)
        else:
            logger.error("请通过header传输用户信息： x-lanid,x-email..")
            raise Exception("请通过header传输用户信息： x-lanid,x-email..")

        outlook_client = OutlookClient(config)

        logger.info("Outlook客户端初始化成功")
        return outlook_client

    except Exception as e:
        logger.error("Outlook客户端初始化失败: error_type=%s", e.__class__.__name__)
        raise

if __name__ == "__main__":
    # 运行MCP服务器
    mcp.run(transport='sse', host='0.0.0.0',port=7701)
