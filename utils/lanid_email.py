"""通过 OA/ESB 联系人接口把可信 LANID 解析为邮箱。"""

import itertools
import json
import os
import random
import re
from datetime import datetime
from typing import Any, Dict

import requests


HEADERS = {
    "Content-Type": "application/json; charset=utf-8",
}

_sequence = itertools.count(1)
_LOCAL_PART_PATTERN = re.compile(
    r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+$"
)
_DOMAIN_LABEL_PATTERN = re.compile(r"^[A-Za-z0-9-]+$")


class IdentityResolutionError(PermissionError):
    """LANID 无法唯一解析为有效邮箱。"""


class OAServiceError(RuntimeError):
    """OA/ESB 联系人服务返回了不可用的响应。"""


def normalize_lanid(value: str) -> str:
    """兼容纯 LANID 和 DOMAIN\\LANID，OA 请求只发送 LANID。"""

    normalized = str(value or "").strip()
    if "\\" in normalized:
        normalized = normalized.rsplit("\\", 1)[-1].strip()
    if not normalized:
        raise IdentityResolutionError("LANID 为空")
    return normalized


def _load_settings() -> Dict[str, Any]:
    names = (
        "OA_BASE_URL",
        "OA_PATH",
        "OA_SVC_CD",
        "OA_SVC_SCN",
        "OA_CNSMR_SYS_ID",
        "OA_TLR_NO",
        "OA_TIMEOUT",
    )
    settings = {
        name: str(os.getenv(name) or "").strip()
        for name in names
    }
    missing = [name for name, value in settings.items() if not value]
    if missing:
        raise ValueError("缺少 OA 联系人查询配置: " + ", ".join(missing))

    timeout_text = settings["OA_TIMEOUT"]
    try:
        timeout = int(timeout_text)
    except ValueError as exc:
        raise ValueError("OA_TIMEOUT 必须是正整数") from exc
    if timeout <= 0:
        raise ValueError("OA_TIMEOUT 必须是正整数")
    settings["OA_TIMEOUT"] = timeout
    return settings


def _build_request_body(landid: str, settings: Dict[str, Any]) -> dict:
    now = datetime.now()
    txn_dt = now.strftime("%Y%m%d")
    txn_tm = now.strftime("%H%M%S")
    timestamp = int(now.timestamp())
    cnsmr_seq_no = f"{timestamp}{random.randint(1000, 9999)}"
    sequence_number = next(_sequence)
    sequence_number_text = f"{sequence_number:012d}"
    glbl_seq_no = (
        f"{settings['OA_CNSMR_SYS_ID']}{txn_dt}{txn_tm}"
        f"{sequence_number_text}"
    )

    return {
        "Head": {
            "SvcCd": settings["OA_SVC_CD"],
            "SvcScn": settings["OA_SVC_SCN"],
            "CnlTp": "",
            "CnsmrSysId": settings["OA_CNSMR_SYS_ID"],
            "CnsmrSeqNo": cnsmr_seq_no,
            "SrcCnsmrSysId": "",
            "GlblSeqNo": glbl_seq_no,
            "TxnDt": txn_dt,
            "TxnTm": txn_tm,
            "CnsmrSvrId": "",
            "SvcVerNo": "",
            "InstId": "",
            "TlrNo": settings["OA_TLR_NO"],
            "TmNo": "",
            "IPAdr": "",
            "LangCode": "",
        },
        "Body": {
            "EmlNm": "",
            "LANIDCd": landid,
            "Email": "",
            "ChinNm": "",
        },
    }


def _normalize_email(value: object) -> str:
    """只接受 OA 返回的单个、格式明确的邮箱字符串。"""

    if not isinstance(value, str):
        raise IdentityResolutionError("LANID 未对应有效邮箱")

    email = value.strip().lower()
    if (
        not email
        or len(email) > 254
        or email.count("@") != 1
        or any(
            character.isspace()
            or ord(character) < 32
            or ord(character) == 127
            for character in email
        )
    ):
        raise IdentityResolutionError("LANID 未对应有效邮箱")

    local_part, domain = email.split("@", 1)
    if (
        not local_part
        or len(local_part) > 64
        or local_part.startswith(".")
        or local_part.endswith(".")
        or ".." in local_part
        or not _LOCAL_PART_PATTERN.fullmatch(local_part)
    ):
        raise IdentityResolutionError("LANID 未对应有效邮箱")

    labels = domain.split(".")
    if (
        not domain
        or len(domain) > 253
        or any(
            not label
            or label.startswith("-")
            or label.endswith("-")
            or not _DOMAIN_LABEL_PATTERN.fullmatch(label)
            for label in labels
        )
    ):
        raise IdentityResolutionError("LANID 未对应有效邮箱")

    return email


def resolve_email_by_identity(landid: str, user_name: str) -> str:
    """查询唯一联系人并校验 LANID、中文姓名和邮箱。"""

    normalized_lanid = normalize_lanid(landid)
    normalized_user_name = str(user_name or "").strip()
    if not normalized_user_name:
        raise IdentityResolutionError("中文姓名为空")
    settings = _load_settings()
    url = settings["OA_BASE_URL"].rstrip("/") + settings["OA_PATH"]
    request_body = _build_request_body(normalized_lanid, settings)
    request_bytes = json.dumps(
        request_body,
        ensure_ascii=False,
    ).encode("utf-8")

    response = requests.post(
        url,
        data=request_bytes,
        headers=HEADERS,
        timeout=settings["OA_TIMEOUT"],
    )
    if response.status_code != 200:
        raise OAServiceError("OA 联系人查询失败")

    try:
        response_json = response.json()
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise OAServiceError("OA 联系人响应不是有效 JSON") from exc

    body = response_json.get("Body", {})
    contacts = body.get("CtclnfoArry", []) if isinstance(body, dict) else []
    if not isinstance(contacts, list) or len(contacts) != 1:
        raise IdentityResolutionError("LANID 未唯一对应联系人")

    contact = contacts[0]
    if not isinstance(contact, dict):
        raise IdentityResolutionError("LANID 未对应有效邮箱")

    contact_lanid = normalize_lanid(contact.get("LANIDCd1"))
    if contact_lanid.casefold() != normalized_lanid.casefold():
        raise IdentityResolutionError("OA 联系人 LANID 不一致")

    contact_user_name = contact.get("ChinNm1")
    if (
        not isinstance(contact_user_name, str)
        or contact_user_name.strip() != normalized_user_name
    ):
        raise IdentityResolutionError("OA 联系人中文姓名不一致")

    return _normalize_email(contact.get("EmailAdr"))
