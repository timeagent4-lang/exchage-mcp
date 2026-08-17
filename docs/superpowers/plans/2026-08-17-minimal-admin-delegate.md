# Minimal Admin Delegate Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在真实的现有邮件 MCP 上，以最小改动增加仅 Gateway 管理员可调用的 Exchange DELEGATE 代理邮箱能力，并彻底移除旧 Impersonation 审核实现。

**Architecture:** 个人工具继续使用 Gateway 请求头中的员工身份和加密密码。管理工具先比较 Gateway 强制注入的 `x-lanid`/`x-email` 与服务端管理员配置，再惰性复用固定 Exchange 服务账户；代理邮箱同时受到 `OUTLOOK_DELEGATED_MAILBOXES` 和 Exchange FullAccess 两层限制。

**Tech Stack:** Python 3、FastMCP、exchangelib 5.6、python-dotenv、pytest 9。

## Global Constraints

- 只修改根目录真实文件，不整份复制 `review/admin-proxy/after`。
- 保留现有个人邮件、MySQL、LLM 和会议能力及其函数签名。
- 保留 `decrypt_message_1`、`outlook_host`、SSE 端口 7701 和 `exclude_args=['ctx']`。
- 不使用 Impersonation，不增加 JWT、数据库权限表、审计平台或独立管理员服务。
- `agent_host`、`ba_*`、`knowledge_*`、`ppt_*` 不参与管理员邮箱鉴权。
- 管理员密码只来自真实服务器环境变量，不进入请求、返回值、日志或 Git。
- 本机执行单元测试和语法检查；最终 EWS 联调在真实服务器执行。
- 真实服务器必须由 AD/Exchange 管理员提供专用服务邮箱、EWS 能力及测试邮箱 FullAccess；应用数据库不能替代该授权。
- 所有生产代码遵循 RED → GREEN → REFACTOR；每个测试必须先观察到因目标能力缺失而失败。

## File Map

- Modify: `config.py` — 个人与管理员 Outlook 配置及代理白名单。
- Modify: `outlook_client.py` — 复用 DELEGATE 登录身份打开白名单邮箱并执行邮件操作。
- Modify: `mcp_server.py` — Gateway 管理员校验、管理客户端缓存、10 个最小管理工具和敏感日志清理。
- Modify: `.env.example` — 脱敏的现有配置模板及新增管理员变量。
- Create: `.gitignore` — 阻止 `.env`、缓存和虚拟环境进入 Git。
- Create: `tests/conftest.py` — 只替代本机缺失的 FastMCP、LLM、MySQL、RSA 外部运行依赖。
- Create: `tests/test_config.py` — 管理员配置契约。
- Create: `tests/test_outlook_admin.py` — DELEGATE、白名单、读写与回复行为。
- Create: `tests/test_mcp_admin.py` — Gateway 身份门禁、工具路由、返回结构和敏感日志行为。

---

### Task 1: Environment Contract and Admin Configuration

**Files:**
- Create: `.gitignore`
- Modify: `.env.example`
- Modify: `config.py:1-25`
- Create: `tests/test_config.py`

**Interfaces:**
- Consumes: `outlook_host` from the real server environment, with `OUTLOOK_SERVER` as compatibility fallback.
- Produces: `OutlookConfig.from_admin_env() -> OutlookConfig` and `delegated_mailboxes: Tuple[str, ...]`.

- [ ] **Step 1: Protect real secrets before any configuration work**

Create `.gitignore` with this exact content:

```gitignore
.env
.venv/
__pycache__/
.pytest_cache/
.mypy_cache/
*.py[cod]
```

Append these entries to the existing sanitized `.env.example`:

```dotenv

# Outlook admin delegate account (server-side only)
OUTLOOK_ADMIN_LANDID=<redacted>
OUTLOOK_ADMIN_EMAIL=<redacted>
OUTLOOK_ADMIN_PASSWORD=<redacted>
OUTLOOK_DELEGATED_MAILBOXES=<redacted>
```

- [ ] **Step 2: Write failing configuration tests**

Create `tests/test_config.py`:

```python
import pytest

from config import OutlookConfig


ADMIN_KEYS = (
    "OUTLOOK_ADMIN_LANDID",
    "OUTLOOK_ADMIN_EMAIL",
    "OUTLOOK_ADMIN_PASSWORD",
    "OUTLOOK_DELEGATED_MAILBOXES",
    "outlook_host",
    "OUTLOOK_SERVER",
)


def clear_admin_env(monkeypatch):
    for key in ADMIN_KEYS:
        monkeypatch.delenv(key, raising=False)


def test_admin_config_uses_real_outlook_host_and_normalizes_allowlist(monkeypatch):
    clear_admin_env(monkeypatch)
    monkeypatch.setenv("OUTLOOK_ADMIN_LANDID", "DOMAIN\\Admin01")
    monkeypatch.setenv("OUTLOOK_ADMIN_EMAIL", " Admin@Example.com ")
    monkeypatch.setenv("OUTLOOK_ADMIN_PASSWORD", "server-secret")
    monkeypatch.setenv("outlook_host", "ews.internal.example")
    monkeypatch.setenv(
        "OUTLOOK_DELEGATED_MAILBOXES",
        " User1@Example.com, user2@example.com,USER1@example.com ",
    )

    config = OutlookConfig.from_admin_env()

    assert config.server == "ews.internal.example"
    assert config.email == "admin@example.com"
    assert config.delegated_mailboxes == (
        "user1@example.com",
        "user2@example.com",
    )


def test_admin_config_falls_back_to_outlook_server(monkeypatch):
    clear_admin_env(monkeypatch)
    monkeypatch.setenv("OUTLOOK_ADMIN_LANDID", "DOMAIN\\Admin01")
    monkeypatch.setenv("OUTLOOK_ADMIN_EMAIL", "admin@example.com")
    monkeypatch.setenv("OUTLOOK_ADMIN_PASSWORD", "server-secret")
    monkeypatch.setenv("OUTLOOK_SERVER", "legacy-ews.internal.example")

    assert OutlookConfig.from_admin_env().server == "legacy-ews.internal.example"


def test_admin_config_rejects_missing_credentials_or_server(monkeypatch):
    clear_admin_env(monkeypatch)

    with pytest.raises(ValueError, match="OUTLOOK_ADMIN_LANDID"):
        OutlookConfig.from_admin_env()


def test_admin_mailbox_cannot_be_a_delegated_target(monkeypatch):
    clear_admin_env(monkeypatch)
    monkeypatch.setenv("OUTLOOK_ADMIN_LANDID", "DOMAIN\\Admin01")
    monkeypatch.setenv("OUTLOOK_ADMIN_EMAIL", "admin@example.com")
    monkeypatch.setenv("OUTLOOK_ADMIN_PASSWORD", "server-secret")
    monkeypatch.setenv("outlook_host", "ews.internal.example")
    monkeypatch.setenv("OUTLOOK_DELEGATED_MAILBOXES", "admin@example.com")

    with pytest.raises(ValueError, match="管理员邮箱"):
        OutlookConfig.from_admin_env()
```

- [ ] **Step 3: Run the tests and verify RED**

Run:

```bat
.venv\Scripts\python.exe -m pytest tests\test_config.py -q
```

Expected: failures report that `OutlookConfig` has no `from_admin_env` or `delegated_mailboxes`.

- [ ] **Step 4: Implement the minimal configuration behavior**

Keep the current personal fields and `from_env()`. Add `Tuple` to the typing import, add this field, and add this classmethod:

```python
delegated_mailboxes: Tuple[str, ...] = ()

@classmethod
def from_admin_env(cls):
    landid = os.getenv("OUTLOOK_ADMIN_LANDID")
    email = os.getenv("OUTLOOK_ADMIN_EMAIL")
    password = os.getenv("OUTLOOK_ADMIN_PASSWORD")
    server = os.getenv("outlook_host") or os.getenv("OUTLOOK_SERVER")
    required = {
        "OUTLOOK_ADMIN_LANDID": landid,
        "OUTLOOK_ADMIN_EMAIL": email,
        "OUTLOOK_ADMIN_PASSWORD": password,
        "outlook_host/OUTLOOK_SERVER": server,
    }
    missing = [name for name, value in required.items() if not value]
    if missing:
        raise ValueError("缺少管理员邮箱配置: " + ", ".join(missing))

    normalized_email = email.strip().lower()
    delegated_mailboxes = tuple(
        dict.fromkeys(
            value.strip().lower()
            for value in os.getenv("OUTLOOK_DELEGATED_MAILBOXES", "").split(",")
            if value.strip()
        )
    )
    if normalized_email in delegated_mailboxes:
        raise ValueError("管理员邮箱不应出现在代理邮箱白名单中")

    return cls(
        landid=landid.strip(),
        email=normalized_email,
        password=password,
        server=server,
        autodiscover=False,
        access_type="delegate",
        delegated_mailboxes=delegated_mailboxes,
    )
```

- [ ] **Step 5: Verify GREEN and commit**

Run:

```bat
.venv\Scripts\python.exe -m pytest tests\test_config.py -q
.venv\Scripts\python.exe -m py_compile config.py
git diff --check
git add .gitignore .env.example config.py tests/test_config.py
git commit -m feat-admin-outlook-config
```

Expected: four tests pass and `config.py` compiles.

---

### Task 2: DELEGATE Outlook Client

**Files:**
- Modify: `outlook_client.py:25-212`
- Create: `tests/test_outlook_admin.py`

**Interfaces:**
- Consumes: `OutlookConfig.delegated_mailboxes`, existing `Credentials`, `Configuration`, `Account`, `Message`, and `DELEGATE`.
- Produces: `MailboxNotAllowedError`, `AttachmentNotFoundError`, `get_delegated_account()`, `list_delegated_emails()`, `search_delegated_emails()`, `get_delegated_email()`, `get_delegated_attachment()`, `mark_delegated_email()`, `create_admin_draft()`, `send_admin_email()`, and `reply_from_admin()`.

- [ ] **Step 1: Write failing DELEGATE and whitelist tests**

Create `tests/test_outlook_admin.py` with fakes at the EWS boundary and these behaviors:

```python
from types import SimpleNamespace

import pytest

import outlook_client as module
from config import OutlookConfig
from outlook_client import OutlookClient


def admin_config(mailboxes=("user1@example.com",)):
    return OutlookConfig(
        landid="DOMAIN\\Admin01",
        email="admin@example.com",
        password="server-secret",
        server="ews.internal.example",
        autodiscover=False,
        delegated_mailboxes=mailboxes,
    )


def bare_client(mailboxes=("user1@example.com",)):
    client = object.__new__(OutlookClient)
    client.config = admin_config(mailboxes)
    client.account = SimpleNamespace(drafts=object())
    client._delegated_accounts = {}
    return client


def test_delegated_account_rejects_non_allowlisted_mailbox_before_ews(monkeypatch):
    client = bare_client()
    monkeypatch.setattr(
        client,
        "_create_account",
        lambda mailbox: pytest.fail("EWS must not be called"),
        raising=False,
    )

    with pytest.raises(module.MailboxNotAllowedError):
        client.get_delegated_account("other@example.com")


def test_delegated_account_uses_delegate_and_is_cached(monkeypatch):
    created = []

    class FakeAccount:
        def __init__(self, **kwargs):
            created.append(kwargs)

    monkeypatch.setattr(module, "Credentials", lambda **kwargs: kwargs)
    monkeypatch.setattr(module, "Configuration", lambda **kwargs: kwargs)
    monkeypatch.setattr(module, "Account", FakeAccount)

    client = OutlookClient(admin_config())
    first = client.get_delegated_account(" USER1@example.com ")
    second = client.get_delegated_account("user1@example.com")

    assert first is second
    assert created[1]["primary_smtp_address"] == "user1@example.com"
    assert created[1]["access_type"] == module.DELEGATE
    assert len(created) == 2
```

Add focused tests in the same file that use complete fake email objects and assert observable results:

```python
def test_mark_delegated_email_changes_and_saves_real_message_state(monkeypatch):
    saved = []
    message = SimpleNamespace(is_read=False, save=lambda: saved.append(True))
    inbox = SimpleNamespace(get=lambda **kwargs: message)
    account = SimpleNamespace(inbox=inbox)
    client = bare_client()
    monkeypatch.setattr(client, "get_delegated_account", lambda mailbox: account)

    assert client.mark_delegated_email("user1@example.com", "item-1", True) is True
    assert message.is_read is True
    assert saved == [True]


def test_get_delegated_attachment_returns_matching_attachment(monkeypatch):
    expected = SimpleNamespace(attachment_id=SimpleNamespace(id="attachment-2"))
    message = SimpleNamespace(
        attachments=[
            SimpleNamespace(attachment_id=SimpleNamespace(id="attachment-1")),
            expected,
        ]
    )
    client = bare_client()
    monkeypatch.setattr(client, "get_delegated_email", lambda mailbox, item_id: message)

    assert client.get_delegated_attachment(
        "user1@example.com", "item-1", "attachment-2"
    ) is expected


def test_reply_from_admin_sends_new_message_from_admin_account(monkeypatch):
    sender = SimpleNamespace(email_address="sender@example.com")
    original = SimpleNamespace(sender=sender, author=None, subject="Question")
    client = bare_client()
    sent = []
    monkeypatch.setattr(client, "get_delegated_email", lambda mailbox, item_id: original)
    monkeypatch.setattr(
        client,
        "send_admin_email",
        lambda recipients, subject, body, **kwargs: sent.append(
            (recipients, subject, body, kwargs)
        ),
        raising=False,
    )

    result = client.reply_from_admin(
        "user1@example.com", "item-1", "Answer", use_html=False
    )

    assert sent == [(["sender@example.com"], "Re: Question", "Answer", {"use_html": False})]
    assert result["source_mailbox"] == "user1@example.com"
```

Add these concrete tests for list/search/get, draft creation, new-message sending, and missing attachment:

```python
class FakeQuerySet:
    def __init__(self, values):
        self.values = values

    def all(self):
        return self

    def filter(self, *args, **kwargs):
        return self

    def order_by(self, field):
        assert field == "-datetime_received"
        return self

    def __getitem__(self, value):
        return self.values[value]


def test_list_search_and_get_stay_in_selected_delegated_account(monkeypatch):
    email = SimpleNamespace(id="item-1")
    query = FakeQuerySet([email])
    inbox = SimpleNamespace(
        all=query.all,
        filter=query.filter,
        get=lambda **kwargs: email,
    )
    account = SimpleNamespace(inbox=inbox)
    client = bare_client()
    monkeypatch.setattr(client, "get_delegated_account", lambda mailbox: account)

    assert client.list_delegated_emails("user1@example.com", limit=1) == [email]
    assert client.search_delegated_emails("user1@example.com", "needle", 1) == [email]
    assert client.get_delegated_email("user1@example.com", "item-1") is email


def test_missing_attachment_raises_specific_error(monkeypatch):
    message = SimpleNamespace(attachments=[])
    client = bare_client()
    monkeypatch.setattr(client, "get_delegated_email", lambda mailbox, item_id: message)

    with pytest.raises(module.AttachmentNotFoundError):
        client.get_delegated_attachment(
            "user1@example.com", "item-1", "attachment-missing"
        )


def test_admin_draft_and_send_use_admin_primary_account(monkeypatch):
    created = []

    class FakeMessage:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            self.id = "draft-1"
            self.saved = False
            self.sent = False
            created.append(self)

        def save(self):
            self.saved = True

        def send_and_save(self):
            self.sent = True

    monkeypatch.setattr(module, "Message", FakeMessage)
    client = bare_client()

    draft = client.create_admin_draft(
        ["to@example.com"], "Draft", "Body", use_html=False
    )
    assert draft.saved is True
    assert draft.kwargs["account"] is client.account

    assert client.send_admin_email(
        ["to@example.com"], "Message", "Body", use_html=False
    ) is True
    assert created[-1].sent is True
    assert created[-1].kwargs["account"] is client.account
```

- [ ] **Step 2: Run the Outlook tests and verify RED**

Run:

```bat
.venv\Scripts\python.exe -m pytest tests\test_outlook_admin.py -q
```

Expected: collection or test failures name the missing exceptions and methods.

- [ ] **Step 3: Refactor only the account factory and add minimal proxy methods**

Add the exception types before `OutlookClient`, initialize `_delegated_accounts` in `__init__`, and replace `_connect()` with a call to this exact account factory:

```python
class MailboxNotAllowedError(Exception):
    pass


class AttachmentNotFoundError(Exception):
    pass


def _connect(self) -> Account:
    return self._create_account(self.config.email)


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
```

Add the proxy methods without changing any existing personal or meeting signature:

```python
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


def mark_delegated_email(self, mailbox, email_id, is_read):
    message = self.get_delegated_email(mailbox, email_id)
    message.is_read = is_read
    message.save()
    return True
```

Import `HTMLBody`, then add these exact write methods using `self.account` only:

```python
@staticmethod
def _recipients(values):
    return [Mailbox(email_address=value) for value in (values or [])]


@staticmethod
def _body(body, use_html):
    return HTMLBody(body) if use_html else body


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
```

- [ ] **Step 4: Verify GREEN and existing interface preservation**

Run:

```bat
.venv\Scripts\python.exe -m pytest tests\test_config.py tests\test_outlook_admin.py -q
.venv\Scripts\python.exe -m py_compile outlook_client.py
```

Expected: all tests pass. Confirm `create_meeting_draft(subject, body, to_emails, start_date=None, end_date=None)` and `get_meeting()` still exist unchanged.

- [ ] **Step 5: Commit**

```bat
git add outlook_client.py tests/test_outlook_admin.py
git commit -m feat-delegated-outlook-client
```

---

### Task 3: Gateway Admin Gate and Secret-Safe Runtime

**Files:**
- Create: `tests/conftest.py`
- Create: `tests/test_mcp_admin.py`
- Modify: `mcp_server.py:1-40,533-566`

**Interfaces:**
- Consumes: trusted lowercase-insensitive `x-lanid` and `x-email` headers; `OutlookConfig.from_admin_env()`.
- Produces: `_request_headers(ctx)`, `_require_admin(headers)`, `initialize_admin_outlook_client()`, and `_admin_client(ctx)`.

- [ ] **Step 1: Create runtime-import test stubs**

Create `tests/conftest.py` with this fixture. It does not replace `config.py`, `outlook_client.py`, authorization helpers, serializers, or tool functions:

```python
import importlib
import sys
import types

import pytest


class FakeToolResult:
    def __init__(self, content=None, structured_content=None):
        self.content = content
        self.structured_content = structured_content


class FakeFastMCP:
    runs = []

    def __init__(self, name):
        self.name = name

    def tool(self, *args, **options):
        def decorate(function):
            function.__tool_options__ = options
            return function

        if args and callable(args[0]):
            return decorate(args[0])
        return decorate

    def run(self, **kwargs):
        self.runs.append(kwargs)


def package(name):
    value = types.ModuleType(name)
    value.__path__ = []
    return value


@pytest.fixture
def load_mcp_server(monkeypatch):
    def load():
        fastmcp = package("fastmcp")
        fastmcp.FastMCP = FakeFastMCP
        fastmcp.Context = object

        dependencies = types.ModuleType("fastmcp.server.dependencies")
        dependencies.get_http_request = lambda: None
        tool_module = types.ModuleType("fastmcp.tools.tool")
        tool_module.ToolResult = FakeToolResult
        prompt_module = types.ModuleType("fastmcp.prompts.prompt")
        prompt_module.TextContent = SimpleNamespace

        llm_utils = types.ModuleType("llm.utils")
        llm_utils.call_llm = lambda value, prompt: value
        llm_utils.remove_blank_lines = lambda value: value
        llm_prompts = types.ModuleType("llm.prompts")
        llm_prompts.EMAIL_SUMMARY = "summary"
        llm_prompts.EMAIL_TODO = "todo"
        llm_prompts.EMAIL_YESTERDAY = "yesterday"

        rsa = types.ModuleType("utils.rsa")
        rsa.decrypt_message_1 = lambda value: value

        class FakeMySQL:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def select_by_id(self, landid):
                return []

        mysql = types.ModuleType("utils.mysql")
        mysql.MySQLOperations = FakeMySQL

        modules = {
            "fastmcp": fastmcp,
            "fastmcp.server": package("fastmcp.server"),
            "fastmcp.server.dependencies": dependencies,
            "fastmcp.tools": package("fastmcp.tools"),
            "fastmcp.tools.tool": tool_module,
            "fastmcp.prompts": package("fastmcp.prompts"),
            "fastmcp.prompts.prompt": prompt_module,
            "llm": package("llm"),
            "llm.utils": llm_utils,
            "llm.prompts": llm_prompts,
            "utils": package("utils"),
            "utils.rsa": rsa,
            "utils.mysql": mysql,
        }
        for name, value in modules.items():
            monkeypatch.setitem(sys.modules, name, value)

        sys.modules.pop("mcp_server", None)
        FakeFastMCP.runs.clear()
        return importlib.import_module("mcp_server")

    return load
```

Also import `SimpleNamespace` from `types` at the top of this file.

- [ ] **Step 2: Write failing authorization and secret-output tests**

Add these tests to `tests/test_mcp_admin.py`:

```python
from types import SimpleNamespace

import pytest


class FakeContext:
    def __init__(self, headers):
        self.headers = headers

    def get_http_request(self):
        return SimpleNamespace(headers=self.headers)


def set_admin_identity(monkeypatch):
    monkeypatch.setenv("OUTLOOK_ADMIN_LANDID", "DOMAIN\\Admin01")
    monkeypatch.setenv("OUTLOOK_ADMIN_EMAIL", "admin@example.com")


def test_matching_gateway_identity_gets_cached_admin_client(
    monkeypatch, load_mcp_server
):
    server = load_mcp_server()
    set_admin_identity(monkeypatch)
    sentinel = object()
    monkeypatch.setattr(server, "initialize_admin_outlook_client", lambda: sentinel)

    result = server._admin_client(
        FakeContext({"X-LanId": "domain\\admin01", "X-Email": "ADMIN@example.com"})
    )

    assert result is sentinel


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"x-lanid": "DOMAIN\\Admin01"},
        {"x-email": "admin@example.com"},
        {"x-lanid": "DOMAIN\\Other", "x-email": "admin@example.com"},
        {"x-lanid": "DOMAIN\\Admin01", "x-email": "other@example.com"},
    ],
)
def test_non_admin_identity_is_rejected_before_client_initialization(
    monkeypatch, load_mcp_server, headers
):
    server = load_mcp_server()
    set_admin_identity(monkeypatch)
    monkeypatch.setattr(
        server,
        "initialize_admin_outlook_client",
        lambda: pytest.fail("EWS client must not initialize"),
    )

    with pytest.raises(PermissionError):
        server._admin_client(FakeContext(headers))


def test_personal_client_initialization_does_not_log_encrypted_password(
    monkeypatch, caplog, load_mcp_server
):
    server = load_mcp_server()
    encrypted = "encrypted-value-that-must-not-enter-logs"
    monkeypatch.setattr(server, "decrypt_message_1", lambda value: "plain-password")
    monkeypatch.setattr(server, "OutlookClient", lambda config: config)

    server.initialize_outlook_client(
        {
            "x-lanid": "DOMAIN\\User01",
            "x-email": "user@example.com",
            "x-encrypted-password": encrypted,
        }
    )

    assert encrypted not in caplog.text
    assert "plain-password" not in caplog.text
```

Add this executable module behavior test:

```python
def test_main_does_not_dump_environment_and_keeps_production_port(
    monkeypatch, capsys, load_mcp_server
):
    import runpy

    server = load_mcp_server()
    sentinel = "environment-secret-that-must-not-enter-stdout"
    monkeypatch.setenv("OUTLOOK_ADMIN_PASSWORD", sentinel)
    server.FastMCP.runs.clear()

    runpy.run_module("mcp_server", run_name="__main__")

    assert sentinel not in capsys.readouterr().out
    assert server.FastMCP.runs[-1] == {
        "transport": "sse",
        "host": "0.0.0.0",
        "port": 7701,
    }
```

- [ ] **Step 3: Run the tests and verify RED**

Run:

```bat
.venv\Scripts\python.exe -m pytest tests\test_mcp_admin.py -q
```

Expected: `_admin_client` is missing and current code leaks the encrypted-password sentinel or environment sentinel.

- [ ] **Step 4: Implement the gate before any management tool**

Add `lru_cache` and these helpers near the MCP instance:

```python
from functools import lru_cache


def _request_headers(ctx):
    if ctx is None:
        return {}
    request = ctx.get_http_request()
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
```

Remove all log interpolation of complete `headers` and `encrypt_key`. Keep operation names and non-secret `lanid`/`email` only when useful. Delete the `for key, value in os.environ.items(): print(...)` loop under `if __name__ == "__main__"`; retain the exact SSE run configuration.

- [ ] **Step 5: Verify GREEN and commit**

Run:

```bat
.venv\Scripts\python.exe -m pytest tests\test_mcp_admin.py -q
.venv\Scripts\python.exe -m py_compile mcp_server.py
git diff --check
git add mcp_server.py tests/conftest.py tests/test_mcp_admin.py
git commit -m feat-gateway-admin-gate
```

Expected: identity tests and both secret-output tests pass; SSE remains on port 7701.

---

### Task 4: Minimal Admin and Proxy MCP Tools

**Files:**
- Modify: `mcp_server.py:before initialize_outlook_client`
- Modify: `tests/test_mcp_admin.py`

**Interfaces:**
- Consumes: `_admin_client(ctx)` and the Task 2 OutlookClient methods.
- Produces: `proxy_list_emails`, `proxy_list_all_emails`, `proxy_search_emails`, `proxy_search_all_emails`, `proxy_get_email`, `proxy_get_attachment`, `proxy_mark_email`, `admin_create_draft`, `admin_send_email`, and `proxy_reply_email`.

- [ ] **Step 1: Write one parameterized failing test proving every tool is gated**

Add this literal table and test:

```python
MANAGEMENT_CALLS = [
    ("proxy_list_emails", {"mailbox": "user1@example.com"}),
    ("proxy_list_all_emails", {}),
    (
        "proxy_search_emails",
        {"mailbox": "user1@example.com", "query": "needle"},
    ),
    ("proxy_search_all_emails", {"query": "needle"}),
    (
        "proxy_get_email",
        {"mailbox": "user1@example.com", "email_id": "item-1"},
    ),
    (
        "proxy_get_attachment",
        {
            "mailbox": "user1@example.com",
            "email_id": "item-1",
            "attachment_id": "attachment-1",
        },
    ),
    (
        "proxy_mark_email",
        {
            "mailbox": "user1@example.com",
            "email_id": "item-1",
            "is_read": True,
        },
    ),
    (
        "admin_create_draft",
        {"to_recipients": ["to@example.com"], "subject": "Draft", "body": "Body"},
    ),
    (
        "admin_send_email",
        {"to_recipients": ["to@example.com"], "subject": "Message", "body": "Body"},
    ),
    (
        "proxy_reply_email",
        {"source_mailbox": "user1@example.com", "email_id": "item-1", "body": "Answer"},
    ),
]


@pytest.mark.parametrize("function_name,kwargs", MANAGEMENT_CALLS)
def test_every_management_tool_rejects_before_ews(
    monkeypatch, load_mcp_server, function_name, kwargs
):
    server = load_mcp_server()
    set_admin_identity(monkeypatch)
    monkeypatch.setattr(
        server,
        "initialize_admin_outlook_client",
        lambda: pytest.fail("EWS client must not initialize"),
    )

    result = getattr(server, function_name)(
        ctx=FakeContext(
            {"x-lanid": "DOMAIN\\Other", "x-email": "other@example.com"}
        ),
        **kwargs,
    )

    assert result.structured_content["error"]["code"] == "FORBIDDEN"
```

- [ ] **Step 2: Write failing observable behavior tests for each tool group**

Add this complete fake and the observable assertions below:

```python
from datetime import datetime, timezone


class FakeAdminClient:
    def __init__(self):
        self.config = SimpleNamespace(
            email="admin@example.com",
            delegated_mailboxes=("user1@example.com", "user2@example.com"),
        )
        self.marked = []
        self.sent = []
        self.email1 = SimpleNamespace(
            id="item-1",
            subject="First",
            sender=SimpleNamespace(email_address="sender@example.com"),
            datetime_received=datetime(2026, 8, 17, 10, tzinfo=timezone.utc),
            is_read=False,
            attachments=[],
            body="Full body",
        )
        self.email2 = SimpleNamespace(
            id="item-2",
            subject="Second",
            sender=SimpleNamespace(email_address="sender2@example.com"),
            datetime_received=datetime(2026, 8, 17, 11, tzinfo=timezone.utc),
            is_read=True,
            attachments=[],
            body="Second body",
        )

    def list_delegated_emails(self, mailbox, *args):
        return [self.email1] if mailbox == "user1@example.com" else [self.email2]

    def search_delegated_emails(self, mailbox, query, limit):
        return self.list_delegated_emails(mailbox)

    def get_delegated_email(self, mailbox, email_id):
        return self.email1

    def get_delegated_attachment(self, mailbox, email_id, attachment_id):
        return SimpleNamespace(
            name="report.txt",
            content_type="text/plain",
            content=b"attachment-data",
        )

    def mark_delegated_email(self, mailbox, email_id, is_read):
        self.marked.append((mailbox, email_id, is_read))
        return True

    def create_admin_draft(self, *args):
        return SimpleNamespace(id="draft-1")

    def send_admin_email(self, *args):
        self.sent.append(args)
        return True

    def reply_from_admin(self, source_mailbox, email_id, body, use_html=False):
        return {
            "source_mailbox": source_mailbox,
            "source_email_id": email_id,
            "recipient": "sender@example.com",
            "subject": "Re: First",
        }


def test_proxy_read_tools_return_mailbox_scoped_results(monkeypatch, load_mcp_server):
    server = load_mcp_server()
    client = FakeAdminClient()
    monkeypatch.setattr(server, "_admin_client", lambda ctx: client)

    listed = server.proxy_list_emails("user1@example.com")
    searched = server.proxy_search_emails("user1@example.com", "First")
    detail = server.proxy_get_email("user1@example.com", "item-1")
    marked = server.proxy_mark_email("user1@example.com", "item-1", True)

    assert listed.structured_content["results"][0]["mailbox"] == "user1@example.com"
    assert searched.structured_content["results"][0]["email_id"] == "item-1"
    assert detail.structured_content["results"]["body"] == "Full body"
    assert marked.structured_content["results"]["is_read"] is True
    assert client.marked == [("user1@example.com", "item-1", True)]


def test_aggregate_tools_globally_sort_and_limit(monkeypatch, load_mcp_server):
    server = load_mcp_server()
    client = FakeAdminClient()
    monkeypatch.setattr(server, "_admin_client", lambda ctx: client)

    listed = server.proxy_list_all_emails(limit=1)
    searched = server.proxy_search_all_emails("subject", limit=1)

    assert listed.structured_content["results"][0]["email_id"] == "item-2"
    assert searched.structured_content["results"][0]["email_id"] == "item-2"


def test_attachment_is_base64_and_never_writes_a_server_path(
    monkeypatch, load_mcp_server
):
    import base64

    server = load_mcp_server()
    monkeypatch.setattr(server, "_admin_client", lambda ctx: FakeAdminClient())

    result = server.proxy_get_attachment(
        "user1@example.com", "item-1", "attachment-1"
    )

    encoded = result.structured_content["results"]["content_base64"]
    assert base64.b64decode(encoded) == b"attachment-data"


def test_admin_write_tools_always_report_fixed_sender(monkeypatch, load_mcp_server):
    server = load_mcp_server()
    client = FakeAdminClient()
    monkeypatch.setattr(server, "_admin_client", lambda ctx: client)

    draft = server.admin_create_draft(["to@example.com"], "Draft", "Body")
    sent = server.admin_send_email(["to@example.com"], "Message", "Body")
    reply = server.proxy_reply_email("user1@example.com", "item-1", "Answer")

    assert draft.structured_content["results"]["from_mailbox"] == "admin@example.com"
    assert sent.structured_content["results"]["from_mailbox"] == "admin@example.com"
    assert reply.structured_content["results"]["send_mode"] == "new_message"
    assert reply.structured_content["results"]["from_mailbox"] == "admin@example.com"


def test_all_management_tools_hide_context_from_the_model(load_mcp_server):
    server = load_mcp_server()
    for function_name, _ in MANAGEMENT_CALLS:
        assert getattr(server, function_name).__tool_options__["exclude_args"] == ["ctx"]
```

- [ ] **Step 3: Run only the new tool tests and verify RED**

Run:

```bat
.venv\Scripts\python.exe -m pytest tests\test_mcp_admin.py -q
```

Expected: failures name the missing ten MCP functions.

- [ ] **Step 4: Add minimal shared result and serialization helpers**

Add these small helpers; do not import the review branch's error framework:

```python
def _admin_success(operation, results):
    return ToolResult(
        content=f"{operation} 执行成功",
        structured_content={"results": results},
    )


def _admin_failure(operation, error):
    if isinstance(error, PermissionError):
        code, message = "FORBIDDEN", "仅管理员账户可以调用此工具"
    elif isinstance(error, MailboxNotAllowedError):
        code, message = "MAILBOX_NOT_ALLOWED", "目标邮箱不在代理白名单中"
    elif isinstance(error, AttachmentNotFoundError):
        code, message = "ATTACHMENT_NOT_FOUND", "目标附件不存在"
    elif isinstance(error, ValueError):
        code = (
            "ADMIN_CONFIG_ERROR"
            if "管理员" in str(error) or "OUTLOOK_" in str(error)
            else "INVALID_ARGUMENT"
        )
        message = str(error)
    else:
        logger.exception("管理员邮件工具执行失败: operation=%s", operation)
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
    return result


def _validated_limit(limit):
    if not 1 <= limit <= 100:
        raise ValueError("limit 必须在 1 到 100 之间")
    return limit


def _optional_date(value):
    return parser.parse(value) if value else None


def _recipient_values(values, required=False):
    result = [value.strip() for value in (values or []) if value and value.strip()]
    if required and not result:
        raise ValueError("至少需要一个收件人")
    return result


def _received_timestamp(email):
    received = getattr(email, "datetime_received", None)
    return received.timestamp() if received else float("-inf")
```

- [ ] **Step 5: Add the ten tools with the real decorator contract**

Import `base64`, `MailboxNotAllowedError`, and `AttachmentNotFoundError`. Add the exact tool bodies below. Each one calls `_admin_client(ctx)` before argument validation or EWS work:

```python
@mcp.tool(name="proxy_list_emails", exclude_args=['ctx'])
def proxy_list_emails(
    mailbox, limit=20, unread_only=False, start_date=None, end_date=None, ctx=None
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
    limit=20, unread_only=False, start_date=None, end_date=None, ctx=None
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
def proxy_search_emails(mailbox, query, limit=10, ctx=None):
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
def proxy_search_all_emails(query, limit=20, ctx=None):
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


@mcp.tool(name="proxy_get_email", exclude_args=['ctx'])
def proxy_get_email(mailbox, email_id, ctx=None):
    try:
        client = _admin_client(ctx)
        email = client.get_delegated_email(mailbox, email_id)
        return _admin_success(
            "proxy_get_email", _proxy_email(mailbox, email, include_body=True)
        )
    except Exception as error:
        return _admin_failure("proxy_get_email", error)


@mcp.tool(name="proxy_get_attachment", exclude_args=['ctx'])
def proxy_get_attachment(mailbox, email_id, attachment_id, ctx=None):
    try:
        client = _admin_client(ctx)
        attachment = client.get_delegated_attachment(mailbox, email_id, attachment_id)
        content = bytes(getattr(attachment, "content", b""))
        if len(content) > 10 * 1024 * 1024:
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


@mcp.tool(name="proxy_mark_email", exclude_args=['ctx'])
def proxy_mark_email(mailbox, email_id, is_read, ctx=None):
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
    to_recipients,
    subject,
    body,
    cc_recipients=None,
    bcc_recipients=None,
    use_html=False,
    ctx=None,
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
    to_recipients,
    subject,
    body,
    cc_recipients=None,
    bcc_recipients=None,
    use_html=False,
    ctx=None,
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


@mcp.tool(name="proxy_reply_email", exclude_args=['ctx'])
def proxy_reply_email(source_mailbox, email_id, body, use_html=False, ctx=None):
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
```

Attachment content stays in `structured_content` as base64; no tool accepts a filesystem destination. Write tools expose no `from_mailbox` argument.

- [ ] **Step 6: Verify GREEN, decorator compatibility, and regression suite**

Run:

```bat
.venv\Scripts\python.exe -m pytest tests -q
.venv\Scripts\python.exe -m py_compile config.py outlook_client.py mcp_server.py
git diff --check
```

Expected: all tests pass; the fake FastMCP metadata test confirms all ten tools have `exclude_args == ['ctx']`; existing personal and meeting functions still import.

- [ ] **Step 7: Commit**

```bat
git add mcp_server.py tests/test_mcp_admin.py
git commit -m feat-minimal-admin-proxy-tools
```

---

### Task 5: Remove Impersonation Artifacts and Prepare Real-Server Verification

**Files:**
- Delete: `exchage-mcp/`
- Delete: `exchage-mcp-main/`
- Delete: `exchage-mcp-main.zip`
- Delete: `exchage-mcp-codex-admin-proxy-review/`
- Delete: `exchage-mcp-admin-proxy-review.zip`
- Verify: all retained source, tests, docs, `.env.example`, `.gitignore`

**Interfaces:**
- Consumes: completed local implementation and the user's explicit cleanup authorization.
- Produces: one unambiguous minimal implementation plus a real-server test checklist.

- [ ] **Step 1: Re-run all non-destructive verification before cleanup**

```bat
.venv\Scripts\python.exe -m pytest tests -q
.venv\Scripts\python.exe -m py_compile config.py outlook_client.py mcp_server.py
git diff --check
git status --short
```

Expected: tests and compilation pass; only intended files are changed or untracked.

- [ ] **Step 2: Resolve and verify every deletion target**

Confirm each resolved absolute path is directly under `C:\Users\Administrator\Documents\ChatGPT\邮件mcp开发` and exactly matches the five paths listed above. Do not use a wildcard, environment variable, workspace root, or recursive operation until all five targets are verified.

- [ ] **Step 3: Delete only the verified artifacts**

Use native PowerShell `Remove-Item -LiteralPath` with the five explicit absolute paths; use `-Recurse` only for the three verified directories. If the execution policy blocks deletion, stop and report the exact remaining targets rather than substituting a broader command.

- [ ] **Step 4: Commit cleanup and final local state**

```bat
git add -A
git commit -m chore-remove-impersonation-artifacts
git status --short
```

Expected: working tree is clean; none of the five artifacts remain.

- [ ] **Step 5: Perform read-only real-server smoke tests after deployment**

On the real server, inject the four `OUTLOOK_ADMIN_*`/`OUTLOOK_DELEGATED_MAILBOXES` values via the existing secret mechanism and keep existing `outlook_host`. Restart the MCP process so the lazy client cache uses the new configuration. Through the real Gateway:

1. Call `proxy_list_emails` as a non-admin identity and confirm `FORBIDDEN` without an Exchange connection attempt.
2. Call it as the configured admin against an address not in the allowlist and confirm `MAILBOX_NOT_ALLOWED`.
3. Call it as the configured admin against the Exchange-approved test mailbox and confirm summary results contain that mailbox and EWS item IDs.
4. Exercise `proxy_search_emails`, `proxy_get_email`, `proxy_get_attachment`, and `proxy_mark_email` against designated test data.
5. Confirm server logs contain neither environment values, full headers, `x-encrypted-password`, attachment content, nor message bodies.

Do not invoke `admin_send_email` or `proxy_reply_email` on the real server until the user explicitly authorizes those external write actions. Once authorized, send only to the designated test recipient and confirm the From address is the fixed admin mailbox, never the delegated employee mailbox.

- [ ] **Step 6: Record verification evidence**

Capture command exit codes, pytest totals, Python compilation result, deployed commit SHA, the tested mailbox aliases with addresses redacted, and each Gateway tool's success/error code. Do not copy credentials, secrets, complete headers, message bodies, or attachment bytes into the record.
