"""根据 2026-08-20 提供的五张代码照片还原。

此文件只用于保存原始实现思路，不是生产 MCP 入口。照片没有包含顶部常量的
真实值，因此这里统一改为从环境变量读取；照片未完整覆盖的零结果分支按上下文
补齐。照片中的完整请求/响应打印和 7703 启动入口出于安全考虑未保留，生产实现
不会直接 import 本文件。
"""

import json
import os
import random
from datetime import datetime
from typing import Any, Dict, Optional

import requests
from fastmcp import FastMCP
from fastmcp.tools.tool import ToolResult


mcp = FastMCP("OAContactSearch")

# 照片未展示这些常量的原始赋值。
OA_BASE_URL = os.getenv("OA_BASE_URL", "")
OA_PATH = os.getenv("OA_PATH", "")
SVC_CD = os.getenv("OA_SVC_CD", "")
SVC_SCN = os.getenv("OA_SVC_SCN", "")
CNSMR_SYS_ID = os.getenv("OA_CNSMR_SYS_ID", "")
TLR_NO = os.getenv("OA_TLR_NO", "")

# 请求头配置
HEADERS = {
    "Content-Type": "application/json; charset=utf-8",
}


@mcp.tool(
    name="search_user_information_by_name",
    description=(
        "通过传入 English_Name（英文名）或 Chinese_Name（中文名）"
        "搜索用户邮箱、电话、部门等信息"
    ),
    enabled=True,
)
def search_user_information_by_name(
    English_Name: Optional[str] = None,
    Chinese_Name: Optional[str] = None,
) -> ToolResult:
    """通过英文名或中文名搜索用户信息。"""

    # 参数验证
    provided_params = [English_Name, Chinese_Name]
    if not any(provided_params):
        return ToolResult(
            content="必须提供以下参数之一：English_Name、Chinese_Name",
            structured_content={},
        )

    # 只能提供一个参数
    if sum(1 for p in provided_params if p is not None and p.strip() != "") > 1:
        return ToolResult(
            content="只能提供以下参数之一：English_Name、Chinese_Name",
            structured_content={},
        )

    # 构建请求体
    request_body = build_request_body(
        EmlNm=English_Name,
        LANIDCd="",
        Email="",
        ChinNm=Chinese_Name,
    )

    # 请求超时时间（秒）
    timeout = 30
    # 调用 ESB 接口
    url = OA_BASE_URL.rstrip("/") + OA_PATH
    json_str = json.dumps(request_body, ensure_ascii=False, indent=2)
    json_bytes = json_str.encode("utf-8")

    try:
        response = requests.post(
            url,
            data=json_bytes,
            headers=HEADERS,
            timeout=timeout,
        )

        # 处理响应
        if response.status_code == 200:
            try:
                response_json = response.json()
                parsed_data = response_json.get("Body", {})

                if not parsed_data:
                    return ToolResult(
                        content="未查询到数据",
                        structured_content={},
                    )

                # 获取联系人数组
                contact_list = parsed_data.get("CtclnfoArry", [])

                # 定义 ESB 字段及返回映射关系
                field_mapping = {
                    "Nm": "EnglishName",
                    "LANIDCd1": "Lanid",
                    "FixTelNo": "Telephone",
                    "PstDsc": "Position",
                    "ChinNm1": "ChineseName",
                    "EmailAdr": "Email",
                    "BlngInstNo": "Institution",
                    "StfBlngDeptDsc": "Department",
                    "DrctSpvsrNm": "Sleader",
                }

                # 重命名字段
                renamed_contacts = []
                for contact in contact_list:
                    renamed_contact = {
                        field_mapping[key]: value
                        for key, value in contact.items()
                        if key in field_mapping
                    }
                    renamed_contacts.append(renamed_contact)

                # 判断是单个还是多个联系人
                if isinstance(renamed_contacts, list) and len(renamed_contacts) > 1:
                    return ToolResult(
                        content=(
                            "根据参数查询出多个联系人信息，联系人信息结果如下："
                            f"\n{renamed_contacts}"
                        ),
                        structured_content={
                            "联系人结果信息如下": renamed_contacts,
                        },
                    )
                if len(renamed_contacts) == 1:
                    contact = renamed_contacts[0]
                    if not contact.get("Email", "").strip():
                        return ToolResult(
                            content="未查询到此联系人邮箱信息",
                            structured_content={},
                        )

                    return ToolResult(
                        content=f"查询到联系人信息：\n{renamed_contacts[0]}",
                        structured_content=renamed_contacts[0],
                    )

                return ToolResult(
                    content="未查询到联系人信息",
                    structured_content={},
                )
            except json.JSONDecodeError as exc:
                return ToolResult(
                    content=f"响应不是有效的 JSON 格式：{exc}",
                    structured_content={},
                )

        return ToolResult(
            content=(
                f"请求失败，状态码：{response.status_code}，"
                f"响应内容：{response.text}"
            ),
            structured_content={},
        )
    except requests.exceptions.Timeout:
        return ToolResult(
            content=f"请求超时（{timeout}秒）",
            structured_content={},
        )
    except requests.exceptions.ConnectionError as exc:
        return ToolResult(
            content=f"连接失败，请检查网络或服务器地址：{exc}",
            structured_content={},
        )
    except requests.exceptions.RequestException as exc:
        return ToolResult(
            content=f"请求异常：{exc}",
            structured_content={},
        )
    except Exception as exc:
        return ToolResult(
            content=f"未知错误：{exc}",
            structured_content={},
        )


# 全局变量用于拼接全局流水号
glblSeqNo = 1


def build_request_body(
    EmlNm: Optional[str] = None,
    LANIDCd: Optional[str] = None,
    Email: Optional[str] = None,
    ChinNm: Optional[str] = None,
) -> Dict[str, Any]:
    global glblSeqNo

    now = datetime.now()
    txn_dt = now.strftime("%Y%m%d")
    txn_tm = now.strftime("%H%M%S")
    timestamp = int(now.timestamp())
    random_number = random.randint(1000, 9999)
    cnsmr_seq_no = f"{timestamp}{random_number}"
    sequence_number_str = f"{glblSeqNo:012d}"
    glblSeqNo += 1

    # 生成全局流水号
    glbl_seq_no = f"{CNSMR_SYS_ID}{txn_dt}{txn_tm}{sequence_number_str}"

    head = {
        "SvcCd": SVC_CD,
        "SvcScn": SVC_SCN,
        "CnlTp": "",
        "CnsmrSysId": CNSMR_SYS_ID,
        "CnsmrSeqNo": cnsmr_seq_no,
        "SrcCnsmrSysId": "",
        "GlblSeqNo": glbl_seq_no,
        "TxnDt": txn_dt,
        "TxnTm": txn_tm,
        "CnsmrSvrId": "",
        "SvcVerNo": "",
        "InstId": "",
        "TlrNo": TLR_NO,
        "TmNo": "",
        "IPAdr": "",
        "LangCode": "",
    }

    body = {
        "EmlNm": EmlNm if EmlNm is not None else "",
        "LANIDCd": LANIDCd if LANIDCd is not None else "",
        "Email": Email if Email is not None else "",
        "ChinNm": ChinNm if ChinNm is not None else "",
    }

    return {
        "Head": head,
        "Body": body,
    }
