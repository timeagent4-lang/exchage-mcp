# Params、OA 姓名校验与调用审计 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 将七个邮件 MCP 工具迁移到统一 `params` 输入，以显式 LANID 查询 OA、用 OA `ChinNm1` 校验显式姓名，并为全部工具调用输出单行 JSON 审计日志。

**Architecture:** 新建 Pydantic 参数模型模块和独立审计中间件模块；`utils/lanid_email.py` 返回经过姓名与邮箱校验的不可变身份对象；`mcp_server.py` 只负责把 Params、身份解析、Exchange 客户端和原有业务逻辑串联起来。审计由 FastMCP `on_call_tool` 统一包围调用，生产代码保持真实环境驱动，测试只在外部依赖边界使用替身。

**Tech Stack:** Python 3.12.13、FastMCP 2.14.7、Pydantic 2.13.4、pytest 9.1.1、requests、exchangelib 5.6.0

**Spec:** `docs/superpowers/specs/2026-08-25-params-oa-name-audit-design.md`

## Global Constraints

- 只保留 `list_emails`、`todo_emails`、`summary_yesterday`、`search_mail`、`create_mail_draft`、`create_meeting`、`list_meetings` 七个工具。
- 每个工具的顶层公开 Schema 只有必填 `params`；`ctx` 继续排除在 Schema 外。
- 每个 Params 必须包含去除首尾空白后非空的 `lanid` 和 `name`；不得全局清理其他字符串，避免改变搜索词、标题或正文。
- OA 请求只设置 `Body.LANIDCd`；`Body.ChinNm` 保持空字符串，不发送 `params.name`。
- OA `ChinNm1` 与显式 `params.name` 去除首尾空白后精确比较；不进行大小写、拼音、繁简或内部空白归一化。
- 姓名校验成功且 `EmailAdr` 合法后才允许创建 Exchange 客户端。
- 本版本不实现 Gateway、JWT、OAuth、mTLS 或其他可靠调用者认证。
- 每个 `tools/call` 向标准输出写一条终态单行 JSON 审计记录；搜索记录完整 `query` 和 `limit`。
- 审计不得记录邮件正文、草稿/会议正文原文、收件人地址原文、密码、Token、完整请求头或底层异常正文。
- 不增加测试模式、`PYTEST_CURRENT_TEST` 判断、假 OA 响应、硬编码测试配置、默认秘密或仅为通过测试的生产降级路径。
- 本地单元测试不得访问真实 OA、Exchange 或模型服务；真实内网验收单独执行。
- 工作区已有未跟踪的 `docs/邮件MCP前端接入示例.md` 属于用户内容；只做本计划明确要求的 Params、姓名校验、工具名和审计说明更新，提交前单独检查其差异。

## File Structure

- Create `tool_params.py`: 公共请求者 Params 与七个工具的 Pydantic 输入模型。
- Create `utils/audit.py`: JSON 审计 logger、参数摘要、结果归类和 FastMCP 中间件。
- Create `tests/test_tool_params.py`: Params 类型、必填项、默认值和字符串保真测试。
- Create `tests/test_audit.py`: 参数脱敏、完整搜索词和中间件成功/失败审计测试。
- Modify `utils/lanid_email.py`: 新增解析身份对象、姓名错误类型和 OA `ChinNm1` 比较。
- Modify `mcp_server.py`: 迁移七个工具签名、使用解析身份、映射姓名错误并注册审计中间件。
- Modify `tests/conftest.py`: 让测试替身模拟生产接口，不改变生产代码。
- Modify `tests/test_lanid_email.py`: 覆盖仅按 LANID 查询和姓名比较。
- Modify `tests/test_mcp_self_mailbox.py`: 覆盖 Params 路由、姓名拒绝、旧请求头移除和业务回归。
- Modify `requirements.txt`: 显式锁定直接使用的 Pydantic 版本。
- Modify `scripts/verify_reproduction.py`: 用真实 FastMCP 验证嵌套 Params Schema。
- Modify `README.md`, `TASK_CONTEXT.md`, `docs/邮件MCP前端接入示例.md`: 同步实际接口、安全边界、错误码和审计说明。

---

### Task 1: 定义七个 Params 模型

**Files:**
- Create: `tool_params.py`
- Create: `tests/test_tool_params.py`
- Modify: `requirements.txt`

**Interfaces:**
- Consumes: Pydantic 2.13.4 `BaseModel`, `ConfigDict`, `field_validator`。
- Produces: `RequesterParams`, `ListEmailsParams`, `TodoEmailsParams`, `SummaryYesterdayParams`, `SearchMailParams`, `CreateMailDraftParams`, `CreateMeetingParams`, `ListMeetingsParams`。

- [ ] **Step 1: 写 Params 契约失败测试**

```python
import pytest
from pydantic import ValidationError

from tool_params import (
    CreateMailDraftParams,
    CreateMeetingParams,
    ListEmailsParams,
    ListMeetingsParams,
    SearchMailParams,
    SummaryYesterdayParams,
    TodoEmailsParams,
)


PARAM_TYPES = (
    ListEmailsParams,
    TodoEmailsParams,
    SummaryYesterdayParams,
    SearchMailParams,
    CreateMailDraftParams,
    CreateMeetingParams,
    ListMeetingsParams,
)


@pytest.mark.parametrize("model", PARAM_TYPES)
def test_every_params_model_requires_lanid_and_name(model):
    with pytest.raises(ValidationError):
        model()


@pytest.mark.parametrize("field", ["lanid", "name"])
@pytest.mark.parametrize("value", ["", "   "])
def test_requester_fields_reject_blank_values(field, value):
    values = {"lanid": "user01", "name": "张三", field: value}
    with pytest.raises(ValidationError):
        ListEmailsParams(**values)


def test_only_requester_fields_are_trimmed():
    params = CreateMailDraftParams(
        lanid=" DOMAIN\\user01 ",
        name=" 张三 ",
        subject="  subject  ",
        body="  body  ",
    )
    assert params.lanid == "DOMAIN\\user01"
    assert params.name == "张三"
    assert params.subject == "  subject  "
    assert params.body == "  body  "


def test_business_defaults_and_required_meeting_start():
    assert SummaryYesterdayParams(lanid="u", name="张三").unread_only is False
    assert SearchMailParams(lanid="u", name="张三", query="q").limit == 10
    assert CreateMailDraftParams(lanid="u", name="张三", subject="s", body="b").to_emails == ""
    assert ListMeetingsParams(lanid="u", name="张三").num_days == 10
    with pytest.raises(ValidationError):
        CreateMeetingParams(lanid="u", name="张三", subject="s", body="b")
```

- [ ] **Step 2: 运行测试并确认因模块不存在而失败**

Run: `python -m pytest tests/test_tool_params.py -q`

Expected: collection fails with `ModuleNotFoundError: No module named 'tool_params'`。

- [ ] **Step 3: 实现 Params 模型，不清理业务字符串**

```python
from typing import Optional

from pydantic import BaseModel, ConfigDict, field_validator


class RequesterParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lanid: str
    name: str

    @field_validator("lanid", "name")
    @classmethod
    def normalize_requester_field(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("requester field must not be empty")
        return normalized


class ListEmailsParams(RequesterParams):
    pass


class TodoEmailsParams(RequesterParams):
    pass


class SummaryYesterdayParams(RequesterParams):
    unread_only: bool = False


class SearchMailParams(RequesterParams):
    query: str
    limit: int = 10


class CreateMailDraftParams(RequesterParams):
    subject: str
    body: str
    to_emails: str = ""


class CreateMeetingParams(RequesterParams):
    subject: str
    body: str
    start_date: str
    to_emails: str = ""
    end_date: Optional[str] = None


class ListMeetingsParams(RequesterParams):
    num_days: int = 10
```

在 `requirements.txt` 的 FastMCP 依赖附近加入：

```text
pydantic==2.13.4
```

- [ ] **Step 4: 运行 Params 测试**

Run: `python -m pytest tests/test_tool_params.py -q`

Expected: PASS。

- [ ] **Step 5: 提交 Params 模型**

```bash
git add tool_params.py tests/test_tool_params.py requirements.txt
git commit -m "feat: define requester tool params"
```

### Task 2: 扩展 OA 解析为 LANID 与姓名一致性校验

**Files:**
- Modify: `utils/lanid_email.py:25-196`
- Modify: `tests/test_lanid_email.py:25-180`

**Interfaces:**
- Consumes: `landid: str`, `expected_name: str`，以及现有 OA 环境变量。
- Produces: `IdentityNameMismatchError`, `ResolvedIdentity`, `resolve_identity_by_lanid(landid: str, expected_name: str) -> ResolvedIdentity`。

- [ ] **Step 1: 将成功测试改为断言 OA 只收到 LANID 且返回完整身份**

将成功响应保留 `ChinNm1="测试用户"`，调用并断言：

```python
identity = module.resolve_identity_by_lanid(
    "DOMAIN\\user01",
    " 测试用户 ",
)

payload = json.loads(captured["data"].decode("utf-8"))
assert identity == module.ResolvedIdentity(
    lanid="user01",
    requested_name="测试用户",
    oa_name="测试用户",
    email="user@example.com",
)
assert payload["Body"] == {
    "EmlNm": "",
    "LANIDCd": "user01",
    "Email": "",
    "ChinNm": "",
}
```

新增姓名拒绝测试：

```python
@pytest.mark.parametrize("oa_name", [None, "", [], "李四"])
def test_resolver_rejects_missing_invalid_or_mismatched_name(
    monkeypatch,
    oa_name,
):
    module = _load_module()
    _set_oa_env(monkeypatch)

    class Response:
        status_code = 200

        def json(self):
            return {
                "Body": {
                    "CtclnfoArry": [
                        {
                            "LANIDCd1": "user01",
                            "ChinNm1": oa_name,
                            "EmailAdr": "user@example.com",
                        }
                    ]
                }
            }

    monkeypatch.setattr(module.requests, "post", lambda *args, **kwargs: Response())

    with pytest.raises(module.IdentityNameMismatchError):
        module.resolve_identity_by_lanid("user01", "张三")
```

将其余 resolver 测试调用统一改成 `resolve_identity_by_lanid("user01", "测试用户")`，并在用于邮箱测试的 OA 联系人中加入 `"ChinNm1": "测试用户"`。

- [ ] **Step 2: 运行 OA 测试并确认新接口不存在**

Run: `python -m pytest tests/test_lanid_email.py -q`

Expected: FAIL，指出 `resolve_identity_by_lanid` 或 `ResolvedIdentity` 不存在。

- [ ] **Step 3: 添加身份对象、姓名错误和规范化函数**

在 `utils/lanid_email.py` 中添加：

```python
from dataclasses import dataclass


class IdentityNameMismatchError(IdentityResolutionError):
    """显式姓名与 OA 联系人姓名不一致。"""


@dataclass(frozen=True)
class ResolvedIdentity:
    lanid: str
    requested_name: str
    oa_name: str
    email: str


def _normalize_expected_name(value: object) -> str:
    if not isinstance(value, str):
        raise IdentityNameMismatchError("请求者姓名无效")
    normalized = value.strip()
    if not normalized:
        raise IdentityNameMismatchError("请求者姓名无效")
    return normalized


def _normalize_oa_name(value: object) -> str:
    if not isinstance(value, str):
        raise IdentityNameMismatchError("OA 联系人姓名无效")
    normalized = value.strip()
    if not normalized:
        raise IdentityNameMismatchError("OA 联系人姓名无效")
    return normalized
```

- [ ] **Step 4: 用新解析函数替换只返回邮箱的函数**

保留现有 OA 请求构造不变，将底部解析函数改成：

```python
def resolve_identity_by_lanid(
    landid: str,
    expected_name: str,
) -> ResolvedIdentity:
    normalized_lanid = normalize_lanid(landid)
    normalized_expected_name = _normalize_expected_name(expected_name)
    settings = _load_settings()
    url = settings["OA_BASE_URL"].rstrip("/") + settings["OA_PATH"]
    request_body = _build_request_body(normalized_lanid, settings)
    request_bytes = json.dumps(request_body, ensure_ascii=False).encode("utf-8")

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
        raise IdentityResolutionError("LANID 未对应有效联系人")

    oa_name = _normalize_oa_name(contact.get("ChinNm1"))
    if oa_name != normalized_expected_name:
        raise IdentityNameMismatchError("请求者姓名与 OA 联系人不一致")

    return ResolvedIdentity(
        lanid=normalized_lanid,
        requested_name=normalized_expected_name,
        oa_name=oa_name,
        email=_normalize_email(contact.get("EmailAdr")),
    )
```

删除无姓名校验的 `resolve_email_by_lanid()`，避免留下可被误用的绕过入口。

- [ ] **Step 5: 运行 OA 测试和静态编译**

Run: `python -m pytest tests/test_lanid_email.py -q`

Expected: PASS。

Run: `python -m py_compile utils/lanid_email.py`

Expected: exit 0。

- [ ] **Step 6: 提交 OA 身份解析**

```bash
git add utils/lanid_email.py tests/test_lanid_email.py
git commit -m "feat: validate requester name against OA"
```

### Task 3: 实现单行 JSON 工具审计中间件

**Files:**
- Create: `utils/audit.py`
- Create: `tests/test_audit.py`

**Interfaces:**
- Consumes: FastMCP `MiddlewareContext[CallToolRequestParams]`、`ToolResult` 和 Context state。
- Produces: `AUDIT_IDENTITY_STATE_KEY`, `ToolAuditMiddleware`, `create_audit_logger()`, `summarize_arguments()`。

- [ ] **Step 1: 写参数摘要与中间件失败测试**

```python
import asyncio
import json
from types import SimpleNamespace

from fastmcp.tools.tool import ToolResult

from utils.audit import ToolAuditMiddleware, summarize_arguments


def test_search_summary_keeps_full_query():
    requester, summary = summarize_arguments(
        "search_mail",
        {
            "params": {
                "lanid": "user01",
                "name": "张三",
                "query": "项目验收\n第二行",
                "limit": 10,
            }
        },
    )
    assert requester == {"lanid": "user01", "name": "张三"}
    assert summary == {"query": "项目验收\n第二行", "limit": 10}


def test_draft_summary_does_not_include_content_or_addresses():
    _, summary = summarize_arguments(
        "create_mail_draft",
        {
            "params": {
                "lanid": "user01",
                "name": "张三",
                "subject": "secret subject",
                "body": "secret body",
                "to_emails": "one@example.com;two@example.com",
            }
        },
    )
    assert summary == {
        "subject_length": 14,
        "body_length": 11,
        "recipient_count": 2,
    }
    assert "secret" not in json.dumps(summary)
    assert "@example.com" not in json.dumps(summary)


def test_middleware_emits_one_terminal_json_record():
    messages = []

    class ListLogger:
        def info(self, message):
            messages.append(message)

    state = {}
    fastmcp_context = SimpleNamespace(
        set_state=lambda key, value: state.__setitem__(key, value),
        get_state=lambda key: state.get(key),
    )
    context = SimpleNamespace(
        message=SimpleNamespace(
            name="list_emails",
            arguments={"params": {"lanid": "user01", "name": "张三"}},
        ),
        fastmcp_context=fastmcp_context,
    )

    async def call_next(_context):
        fastmcp_context.set_state("mail_mcp.identity_assurance", "oa_name_match")
        return ToolResult(structured_content={"results": []})

    async def run_case():
        middleware = ToolAuditMiddleware(logger=ListLogger())
        await middleware.on_call_tool(context, call_next)

    asyncio.run(run_case())

    assert len(messages) == 1
    record = json.loads(messages[0])
    assert record["tool"] == "list_emails"
    assert record["identity_assurance"] == "oa_name_match"
    assert record["status"] == "success"
    assert record["result_count"] == 0
```

- [ ] **Step 2: 运行审计测试并确认模块不存在**

Run: `python -m pytest tests/test_audit.py -q`

Expected: FAIL with `ModuleNotFoundError: No module named 'utils.audit'`。

- [ ] **Step 3: 实现安全参数摘要**

在 `utils/audit.py` 顶部使用生产依赖：

```python
import json
import logging
import sys
import time
import uuid
from datetime import datetime, timezone

from fastmcp.server.middleware import Middleware
```

然后实现这些纯函数：

```python
def _params_dict(arguments):
    if not isinstance(arguments, dict):
        return {}
    params = arguments.get("params")
    return params if isinstance(params, dict) else {}


def _safe_string(value):
    return value if isinstance(value, str) else None


def _text_length(value):
    return len(value) if isinstance(value, str) else None


def _recipient_count(value):
    if not isinstance(value, str):
        return None
    return len([item for item in value.split(";") if item.strip()])


def summarize_arguments(tool_name, arguments):
    params = _params_dict(arguments)
    requester = {
        "lanid": _safe_string(params.get("lanid")),
        "name": _safe_string(params.get("name")),
    }
    if tool_name == "summary_yesterday":
        summary = {"unread_only": params.get("unread_only", False)}
    elif tool_name == "search_mail":
        summary = {
            "query": _safe_string(params.get("query")),
            "limit": params.get("limit", 10),
        }
    elif tool_name == "create_mail_draft":
        summary = {
            "subject_length": _text_length(params.get("subject")),
            "body_length": _text_length(params.get("body")),
            "recipient_count": _recipient_count(params.get("to_emails", "")),
        }
    elif tool_name == "create_meeting":
        summary = {
            "subject_length": _text_length(params.get("subject")),
            "body_length": _text_length(params.get("body")),
            "attendee_count": _recipient_count(params.get("to_emails", "")),
            "has_start_date": bool(params.get("start_date")),
            "has_end_date": bool(params.get("end_date")),
        }
    elif tool_name == "list_meetings":
        summary = {"num_days": params.get("num_days", 10)}
    else:
        summary = {}
    return requester, summary
```

- [ ] **Step 4: 实现独立标准输出 logger 和中间件**

实现 `create_audit_logger()`，使用独立 Handler，避免根 logger 前缀破坏 JSON：

```python
def create_audit_logger():
    logger = logging.getLogger("mail_mcp.audit")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    if not logger.handlers:
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(logging.Formatter("%(message)s"))
        logger.addHandler(handler)
    return logger
```

中间件必须：

```python
AUDIT_IDENTITY_STATE_KEY = "mail_mcp.identity_assurance"


class ToolAuditMiddleware(Middleware):
    def __init__(self, logger=None):
        self.logger = logger or create_audit_logger()

    async def on_call_tool(self, context, call_next):
        event_id = str(uuid.uuid4())
        started_at = datetime.now(timezone.utc)
        started = time.perf_counter()
        tool_name = context.message.name
        arguments = context.message.arguments or {}
        requester, input_summary = summarize_arguments(tool_name, arguments)
        fastmcp_context = context.fastmcp_context
        if fastmcp_context is not None:
            fastmcp_context.set_state(AUDIT_IDENTITY_STATE_KEY, "not_verified")

        result = None
        error_code = None
        status = "error"
        result_count = None
        try:
            result = await call_next(context)
            structured = getattr(result, "structured_content", None)
            if isinstance(structured, dict) and structured.get("ok") is False:
                error_code = structured.get("error_code")
                status = "rejected" if str(error_code).startswith("IDENTITY_") else "failure"
            else:
                status = "success"
                values = structured.get("results") if isinstance(structured, dict) else None
                if isinstance(values, list):
                    result_count = len(values)
            return result
        except Exception:
            error_code = "TOOL_CALL_ERROR"
            raise
        finally:
            assurance = (
                fastmcp_context.get_state(AUDIT_IDENTITY_STATE_KEY)
                if fastmcp_context is not None
                else "not_verified"
            )
            record = {
                "event_type": "mcp_tool_audit",
                "schema_version": 1,
                "event_id": event_id,
                "timestamp": started_at.isoformat(),
                "tool": tool_name,
                **requester,
                "identity_assurance": assurance or "not_verified",
                "status": status,
                "error_code": error_code,
                "duration_ms": round((time.perf_counter() - started) * 1000),
                "input_summary": input_summary,
            }
            if result_count is not None:
                record["result_count"] = result_count
            self.logger.info(json.dumps(record, ensure_ascii=False, separators=(",", ":")))
```

中间件不得记录异常对象、`repr(arguments)` 或返回内容原文。

- [ ] **Step 5: 运行审计测试和敏感信息扫描测试**

Run: `python -m pytest tests/test_audit.py -q`

Expected: PASS。

Run: `python -m py_compile utils/audit.py`

Expected: exit 0。

- [ ] **Step 6: 提交审计模块**

```bash
git add utils/audit.py tests/test_audit.py
git commit -m "feat: audit every MCP tool call"
```

### Task 4: 将七个工具迁移到 Params 和解析身份

**Files:**
- Modify: `mcp_server.py:1-450`
- Modify: `tests/conftest.py:1-115`
- Modify: `tests/test_mcp_self_mailbox.py:1-603`

**Interfaces:**
- Consumes: Task 1 的八个 Params 类型、Task 2 的 `resolve_identity_by_lanid`、Task 3 的 `ToolAuditMiddleware` 和 `AUDIT_IDENTITY_STATE_KEY`。
- Produces: `initialize_outlook_client(params: RequesterParams, ctx: Context | None = None) -> OutlookClient`，以及七个只公开 `params` 的 MCP 工具。

- [ ] **Step 1: 先更新测试替身以模拟真实生产接口**

在 `tests/conftest.py` 中给 `FakeFastMCP` 增加 `middlewares` 和
`add_middleware()`，并提供 `fastmcp.server.middleware.Middleware` 测试替身。
测试 OA 替身必须接收 `(landid, expected_name)` 并返回与生产一致的对象：

```python
class FakeFastMCP:
    runs = []

    def __init__(self, name):
        self.name = name
        self.registered_tools = {}
        self.middlewares = []

    def add_middleware(self, middleware):
        self.middlewares.append(middleware)


class ResolvedIdentity:
    def __init__(self, lanid, requested_name, oa_name, email):
        self.lanid = lanid
        self.requested_name = requested_name
        self.oa_name = oa_name
        self.email = email


lanid_email.resolve_identity_by_lanid = lambda landid, expected_name: ResolvedIdentity(
    lanid=landid,
    requested_name=expected_name,
    oa_name=expected_name,
    email="user@example.com",
)

class IdentityNameMismatchError(IdentityResolutionError):
    pass


lanid_email.IdentityNameMismatchError = IdentityNameMismatchError
lanid_email.ResolvedIdentity = ResolvedIdentity

audit = types.ModuleType("utils.audit")
audit.AUDIT_IDENTITY_STATE_KEY = "mail_mcp.identity_assurance"

class ToolAuditMiddleware:
    pass

audit.ToolAuditMiddleware = ToolAuditMiddleware
```

将 `audit` 作为 `"utils.audit"` 放入 fixture 的 `modules` 映射。测试替身只模拟
依赖接口；不要让生产代码检测这些类型。

将 `tests/test_mcp_self_mailbox.py` 中旧的请求头 FakeContext 替换为真实 Context
state 接口的最小替身，业务测试需要 `ctx` 时统一使用它：

```python
class FakeContext:
    def __init__(self):
        self.state = {}

    def set_state(self, key, value):
        self.state[key] = value

    def get_state(self, key):
        return self.state.get(key)
```

- [ ] **Step 2: 将旧请求头测试改成 Params 身份测试**

删除 `_request_headers()`、`get_http_request()` 和 `x-lanid` 作为身份来源的断言，新增：

```python
def test_client_initialization_resolves_explicit_lanid_and_name(
    monkeypatch,
    load_mcp_server,
):
    server = load_mcp_server()
    captured = {}

    monkeypatch.setattr(
        server,
        "resolve_identity_by_lanid",
        lambda landid, expected_name: captured.update(
            landid=landid,
            expected_name=expected_name,
        ) or server.ResolvedIdentity(
            lanid="user01",
            requested_name="张三",
            oa_name="张三",
            email="resolved@example.com",
        ),
    )
    monkeypatch.setattr(
        server.OutlookConfig,
        "from_service_env",
        lambda email: captured.update(email=email) or object(),
    )
    monkeypatch.setattr(server, "OutlookClient", lambda config: config)

    server.initialize_outlook_client(
        server.ListEmailsParams(lanid="DOMAIN\\user01", name="张三")
    )

    assert captured == {
        "landid": "DOMAIN\\user01",
        "expected_name": "张三",
        "email": "resolved@example.com",
    }
```

新增姓名不匹配不会初始化 Exchange 的测试，并断言返回
`IDENTITY_NAME_MISMATCH`。所有业务测试调用改成 `tool(params=...,
ctx=...)`，业务字段从原顶层参数原样移入对应 Params。

- [ ] **Step 3: 运行 server 测试确认旧实现失败**

Run: `python -m pytest tests/test_mcp_self_mailbox.py -q`

Expected: FAIL，指出工具没有 `params` 参数或仍读取请求头。

- [ ] **Step 4: 修改导入、注册审计中间件和错误映射**

`mcp_server.py` 导入 Params、身份类型和审计模块，删除
`get_http_request` 与 `_request_headers`：

```python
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
from utils.audit import AUDIT_IDENTITY_STATE_KEY, ToolAuditMiddleware
from utils.lanid_email import (
    IdentityNameMismatchError,
    IdentityResolutionError,
    ResolvedIdentity,
    resolve_identity_by_lanid,
)

mcp = FastMCP("OutlookMailServer")
mcp.add_middleware(ToolAuditMiddleware())
```

在 `_tool_failure()` 中先匹配更具体的姓名错误：

```python
if isinstance(exc, IdentityNameMismatchError):
    error_code = "IDENTITY_NAME_MISMATCH"
elif isinstance(exc, IdentityResolutionError):
    error_code = "IDENTITY_LOOKUP_FAILED"
```

- [ ] **Step 5: 实现 Params 身份初始化并标记审计状态**

```python
def _set_identity_assurance(ctx: Context, value: str) -> None:
    if ctx is not None:
        ctx.set_state(AUDIT_IDENTITY_STATE_KEY, value)


def initialize_outlook_client(
    params: RequesterParams,
    ctx: Context = None,
) -> OutlookClient:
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
```

不捕获 `OAServiceError` 为身份成功；它继续走现有上游错误映射，审计状态保持
`not_verified`。

- [ ] **Step 6: 一次性迁移七个工具签名和字段读取**

使用以下精确映射，除参数读取方式外不改业务代码：

```python
def list_emails(params: ListEmailsParams, ctx: Context = None):
    outlook_client = initialize_outlook_client(params, ctx)

def todo_emails(params: TodoEmailsParams, ctx: Context = None):
    outlook_client = initialize_outlook_client(params, ctx)

def summary_yesterday(params: SummaryYesterdayParams, ctx: Context = None):
    outlook_client = initialize_outlook_client(params, ctx)
    unread_only = params.unread_only

def search_mail(params: SearchMailParams, ctx: Context = None):
    outlook_client = initialize_outlook_client(params, ctx)
    emails = outlook_client.search(params.query, limit=params.limit)

def create_mail_draft(params: CreateMailDraftParams, ctx: Context = None):
    outlook_client = initialize_outlook_client(params, ctx)
    recipients = [value.strip() for value in params.to_emails.split(";") if value.strip()]

def create_meeting(params: CreateMeetingParams, ctx: Context = None):
    outlook_client = initialize_outlook_client(params, ctx)
    # 原业务代码继续使用 params.subject、params.body、params.to_emails、
    # params.start_date、params.end_date。

def list_meetings(params: ListMeetingsParams, ctx: Context = None):
    outlook_client = initialize_outlook_client(params, ctx)
    num_days = params.num_days
```

所有装饰器继续使用 `exclude_args=["ctx"]`。不得把 `lanid`、`name`、邮箱或
密码重新暴露为顶层参数。

- [ ] **Step 7: 运行 server 回归测试**

Run: `python -m pytest tests/test_mcp_self_mailbox.py -q`

Expected: PASS。

Run: `python -m pytest tests/test_tool_params.py tests/test_lanid_email.py tests/test_audit.py tests/test_mcp_self_mailbox.py -q`

Expected: PASS。

- [ ] **Step 8: 提交 MCP 集成**

```bash
git add mcp_server.py tests/conftest.py tests/test_mcp_self_mailbox.py
git commit -m "feat: route tools through verified params identity"
```

### Task 5: 用真实 FastMCP 验证嵌套 Schema 和中间件注册

**Files:**
- Modify: `scripts/verify_reproduction.py:12-51`
- Modify: `tests/test_runtime_support.py`

**Interfaces:**
- Consumes: 真实 FastMCP `mcp.get_tools()` 返回的工具注册表。
- Produces: 对七工具集合、顶层 `params`、嵌套 `lanid/name` 和无旧身份参数的发布检查。

- [ ] **Step 1: 先写可失败的嵌套 Schema 契约测试**

在 `tests/test_runtime_support.py` 添加：

```python
def test_reproduction_schema_requires_nested_requester_identity():
    from scripts.verify_reproduction import _verify_tool_schemas

    bad_tool = SimpleNamespace(
        parameters={
            "properties": {
                "params": {
                    "properties": {"lanid": {"type": "string"}},
                    "required": ["lanid"],
                    "type": "object",
                }
            },
            "required": ["params"],
            "type": "object",
        }
    )

    with pytest.raises(RuntimeError, match="params.lanid and params.name"):
        _verify_tool_schemas({"list_emails": bad_tool})
```

- [ ] **Step 2: 运行契约测试并确认验证函数不存在**

Run: `python -m pytest tests/test_runtime_support.py::test_reproduction_schema_requires_nested_requester_identity -q`

Expected: FAIL with `ImportError`，指出 `_verify_tool_schemas` 尚不存在。

- [ ] **Step 3: 写真实 Schema 验证逻辑**

在 `verify_reproduction.py` 新增函数，并从 `verify()` 调用：

```python
def _verify_tool_schemas(tools) -> None:
    for name, tool in tools.items():
        parameters = tool.parameters
        properties = parameters.get("properties", {})
        if set(properties) != {"params"}:
            raise RuntimeError(
                f"{name} top-level properties must be only params: "
                f"{sorted(properties)}"
            )
        if parameters.get("required") != ["params"]:
            raise RuntimeError(f"{name} must require params")

        params_schema = properties["params"]
        params_properties = params_schema.get("properties", {})
        required = set(params_schema.get("required", []))
        if not {"lanid", "name"}.issubset(required):
            raise RuntimeError(
                f"{name} must require params.lanid and params.name"
            )
        if {"ctx", "mailbox", "password"} & set(params_properties):
            raise RuntimeError(f"{name} exposes forbidden nested parameters")
```

- [ ] **Step 4: 运行契约测试和真实工具 Schema 验证**

Run: `python -m pytest tests/test_runtime_support.py::test_reproduction_schema_requires_nested_requester_identity -q`

Expected: PASS。

Run: `python scripts/verify_reproduction.py`

Expected: exit 0，精确发现七个工具；所有工具顶层只有 `params`，嵌套必需
`lanid` 和 `name`。

- [ ] **Step 5: 运行运行时支持测试并提交**

Run: `python -m pytest tests/test_runtime_support.py -q`

Expected: PASS。

```bash
git add scripts/verify_reproduction.py tests/test_runtime_support.py
git commit -m "test: verify nested requester params schema"
```

### Task 6: 同步部署与内网接入文档

**Files:**
- Modify: `README.md`
- Modify: `TASK_CONTEXT.md`
- Modify: `docs/邮件MCP前端接入示例.md`
- Modify: `docs/IMPLEMENTATION_STATUS.md`
- Modify: `docs/LANID邮箱解析需求与实现.md`

**Interfaces:**
- Consumes: Task 4 的最终工具 Schema、错误码和审计字段。
- Produces: 可直接复制到内网使用的调用示例、部署说明和验收清单。

- [ ] **Step 1: 更新 README 和任务上下文的安全边界**

明确写出：

```text
- 调用方在每个工具的 params 中显式提供 lanid 和 name。
- MCP 只用 lanid 查询 OA，再把 OA ChinNm1 与显式 name 比较。
- 本版本没有 Gateway/JWT 可靠认证；OA 字段匹配不能证明请求由本人发起。
- 姓名匹配后，目标邮箱只能来自同一条 OA 记录的 EmailAdr。
- 每次工具调用输出一条 JSON 审计日志；搜索日志包含完整搜索词。
```

错误码列表加入 `IDENTITY_NAME_MISMATCH`，移除把 `IDENTITY_MISSING` 描述成
缺请求头的当前行为。复现说明不要硬编码固定测试数量，改为“pytest 全部通过”。

- [ ] **Step 2: 更新前端接入文档的七个 JSON 示例**

每个示例改为 `arguments.params`，例如：

```json
{
  "name": "list_emails",
  "arguments": {
    "params": {
      "lanid": "user01",
      "name": "张三"
    }
  }
}
```

`search_mail` 示例必须包含 `lanid`、`name`、`query`、`limit`；会议工具名称修正
为源码真实名称 `create_meeting`。删除 Gateway 覆盖 `x-lanid`、禁止工具传 LANID
以及固定身份 SSE 会话等已过时说明。

- [ ] **Step 3: 更新审计与验收说明**

加入一条成功 JSON 和姓名不匹配 JSON，明确完整搜索词会进入受控日志，而邮件
正文、草稿/会议内容、收件人地址和秘密不会进入审计。双用户验收必须验证错误
姓名拒绝且 Exchange 未被访问。

- [ ] **Step 4: 检查用户文档差异并提交**

Run: `git diff -- README.md TASK_CONTEXT.md docs/邮件MCP前端接入示例.md docs/IMPLEMENTATION_STATUS.md docs/LANID邮箱解析需求与实现.md`

Expected: 只有本功能相关的身份、参数、错误码、审计、示例和验收说明变化；
不删除原有业务基准说明。

```bash
git add README.md TASK_CONTEXT.md docs/邮件MCP前端接入示例.md docs/IMPLEMENTATION_STATUS.md docs/LANID邮箱解析需求与实现.md
git commit -m "docs: document params identity and audit flow"
```

### Task 7: 完整验证与内网复制清单

**Files:**
- Verify: all modified production, test, script and documentation files

**Interfaces:**
- Consumes: Tasks 1-6 的完整实现。
- Produces: 本地验证证据和按文件组织的内网同步清单。

- [ ] **Step 1: 运行完整自动化测试**

Run: `python -m pytest -q`

Expected: 所有测试 PASS；测试期间不连接真实 OA、Exchange 或模型服务。

- [ ] **Step 2: 编译全部运行模块**

Run: `python -m py_compile config.py outlook_client.py mcp_server.py tool_params.py utils/lanid_email.py utils/audit.py`

Expected: exit 0。

- [ ] **Step 3: 运行真实 FastMCP 注册表验证**

Run: `python scripts/verify_reproduction.py`

Expected:

```text
REPRODUCTION_OK
TOOL_COUNT=7
```

- [ ] **Step 4: 运行格式与秘密边界检查**

Run: `git diff --check`

Expected: no output, exit 0。

Run: `rg -n "PYTEST_CURRENT_TEST|x-encrypted-password|OUTLOOK_DELEGATED_MAILBOXES|proxy_|admin_" mcp_server.py tool_params.py utils tests scripts`

Expected: 生产文件中没有测试分支、请求密码、白名单或管理员/代理工具；测试和历史
断言中若出现禁止词，只允许用于证明它们未进入运行接口。

- [ ] **Step 5: 审阅最终生产差异**

Run: `git diff origin/codex...HEAD -- mcp_server.py tool_params.py utils/lanid_email.py utils/audit.py requirements.txt`

Expected: 只有 Params、OA 姓名比较、审计和直接依赖声明；没有 Exchange 业务
重写、测试假数据或环境特判。

- [ ] **Step 6: 生成内网同步材料**

最终交付按文件列出：

```text
新增：tool_params.py
新增：utils/audit.py
修改：utils/lanid_email.py
修改：mcp_server.py
修改：requirements.txt
修改：scripts/verify_reproduction.py
修改：README.md
修改：TASK_CONTEXT.md
修改：docs/邮件MCP前端接入示例.md
修改：docs/IMPLEMENTATION_STATUS.md
修改：docs/LANID邮箱解析需求与实现.md
测试：tests/test_tool_params.py
测试：tests/test_audit.py
测试：tests/test_lanid_email.py
测试：tests/test_mcp_self_mailbox.py
测试：tests/test_runtime_support.py
测试替身：tests/conftest.py
```

对每个生产文件提供改动前/改动后代码块或完整文件内容，供用户复制到隔离内网。
明确标注本地验证不等于真实 OA/Exchange 验收。

- [ ] **Step 7: 提交仅在验证阶段发现的必要修正**

如果 Step 1-5 发现实现缺陷，只修正与已确认规格直接相关的缺陷，重新运行对应
验证后提交：

```bash
git add -- mcp_server.py tool_params.py utils/lanid_email.py utils/audit.py requirements.txt scripts/verify_reproduction.py tests/conftest.py tests/test_tool_params.py tests/test_lanid_email.py tests/test_audit.py tests/test_mcp_self_mailbox.py tests/test_runtime_support.py README.md TASK_CONTEXT.md docs/邮件MCP前端接入示例.md docs/IMPLEMENTATION_STATUS.md docs/LANID邮箱解析需求与实现.md
git commit -m "fix: complete params identity verification"
```

不得为了让测试变绿而增加生产环境分支、假响应或宽松默认值。
