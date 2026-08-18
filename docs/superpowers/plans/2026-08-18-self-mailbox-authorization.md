# Self-Mailbox Authorization Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the proxy/admin implementation with the original seven personal MCP tools, while using one server-side Exchange delegate credential and restricting every request to the trusted Gateway `x-email` mailbox.

**Architecture:** Gateway remains the only login boundary and overwrites `x-lanid` and `x-email`. MCP validates that both trusted headers exist, uses `x-email` as the sole target mailbox, and creates an `exchangelib.Account` for that mailbox with fixed server-side credentials. The public MCP surface contains no mailbox selector, no password header, no whitelist, and no admin bypass.

**Tech Stack:** Python 3.12, FastMCP 2.14.7, exchangelib 5.6.0, pytest

**Spec:** `docs/superpowers/specs/2026-08-18-self-mailbox-authorization-design.md`

## Global Constraints

- Treat `archive/initial-photo-version/` as structural reference only. Do not copy its hard-coded account, password, host, or sensitive logging.
- Preserve exactly these seven registered tools: `list_emails`, `todo_emails`, `summary_yesterday`, `search_mail`, `create_mail_draft`, `create_meeting`, `list_meetings`.
- Remove all `proxy_*` and `admin_*` tools, helpers, error types, tests, and mailbox-list configuration.
- Do not read `x-encrypted-password`, `x-password`, or any other requester password header.
- Do not accept a public `mailbox` argument. The normalized trusted `x-email` value is always the Exchange target.
- Keep the existing server environment variable names `OUTLOOK_ADMIN_LANDID` and `OUTLOOK_ADMIN_PASSWORD` for deployment compatibility; in the new code they are fixed service credentials, not an admin authorization mechanism.
- `OUTLOOK_SERVER` is authoritative, with `outlook_host` accepted only as a compatibility fallback.
- Retain relevant personal-path fixes already verified: lazy `HTMLBody` import, draft-save failure propagation, and sanitized logging.
- Do not expose the MCP SSE port directly to end users. Only the Gateway may reach it, because MCP trusts the Gateway identity headers.

---

## Task 1: Lock the final identity and tool-surface contract with failing tests

**Files:**

- Create: `tests/test_mcp_self_mailbox.py`
- Modify: `tests/conftest.py`
- Reference: `archive/initial-photo-version/mcp_server.py`
- Test: `tests/test_mcp_self_mailbox.py`

- [ ] **Step 1: Update the FastMCP fixture for the final runtime imports**

Keep `FakeFastMCP.registered_tools`, `fastmcp.server.dependencies.get_http_request`, and `FakeToolResult`. Remove the obsolete `utils.rsa.decrypt_message_1` stub only after `mcp_server.py` no longer imports it. Continue to let individual tests monkeypatch `mcp_server.get_http_request`.

- [ ] **Step 2: Add a failing exact-tool-set test**

```python
EXPECTED_TOOLS = {
    "list_emails",
    "todo_emails",
    "summary_yesterday",
    "search_mail",
    "create_mail_draft",
    "create_meeting",
    "list_meetings",
}


def test_discovery_exposes_only_original_personal_tools(load_mcp_server):
    server = load_mcp_server()

    assert set(server.mcp.registered_tools) == EXPECTED_TOOLS
```

- [ ] **Step 3: Add failing tests proving requester passwords and mailbox selectors are absent**

```python
import inspect


def test_public_tools_do_not_accept_mailbox_or_password(load_mcp_server):
    server = load_mcp_server()

    for name in EXPECTED_TOOLS:
        parameters = inspect.signature(server.mcp.registered_tools[name]).parameters
        assert "mailbox" not in parameters
        assert "password" not in parameters
        assert "encrypted_password" not in parameters


def test_personal_client_uses_identity_headers_without_password_header(
    monkeypatch, load_mcp_server
):
    server = load_mcp_server()
    captured = {}

    config = object()

    monkeypatch.setattr(
        server.OutlookConfig,
        "from_service_env",
        lambda target_email: captured.update(target_email=target_email) or config,
    )
    monkeypatch.setattr(server, "OutlookClient", lambda config: config)

    result = server.initialize_outlook_client(
        {"x-lanid": "DOMAIN\\User01", "x-email": "User@Example.com"}
    )

    assert captured == {"target_email": "user@example.com"}
    assert result is config
```

- [ ] **Step 4: Add failing missing-identity tests**

```python
import pytest


@pytest.mark.parametrize(
    "headers",
    [{}, {"x-lanid": "DOMAIN\\User01"}, {"x-email": "user@example.com"}],
)
def test_client_initialization_rejects_missing_gateway_identity(
    monkeypatch, load_mcp_server, headers
):
    server = load_mcp_server()
    monkeypatch.setattr(
        server.OutlookConfig,
        "from_service_env",
        lambda email: pytest.fail("Exchange configuration must not initialize"),
    )

    with pytest.raises(PermissionError, match="x-lanid|x-email"):
        server.initialize_outlook_client(headers)
```

- [ ] **Step 5: Add a failing header-source test for FastMCP 2.14.7**

Use `get_http_request()` as the production source and `ctx.get_http_request()` only as a direct-unit-test fallback:

```python
from types import SimpleNamespace


def test_tool_reads_gateway_headers_from_fastmcp_request(
    monkeypatch, load_mcp_server
):
    server = load_mcp_server()
    captured = {}
    monkeypatch.setattr(
        server,
        "get_http_request",
        lambda: SimpleNamespace(
            headers={"X-LanId": "DOMAIN\\User01", "X-Email": "User@Example.com"}
        ),
    )
    monkeypatch.setattr(
        server,
        "initialize_outlook_client",
        lambda headers: captured.update(headers=headers) or FakePersonalClient(),
    )

    server.list_emails(ctx=object())

    assert captured["headers"]["x-lanid"] == "DOMAIN\\User01"
    assert captured["headers"]["x-email"] == "User@Example.com"
```

Define `FakePersonalClient.get_emails1()` in the test to return an empty list so the tool performs no external call.

- [ ] **Step 6: Run the new tests and confirm the expected red state**

Run:

```powershell
.venv\Scripts\python.exe -m pytest tests/test_mcp_self_mailbox.py -q
```

Expected: failures showing 19 registered tools, missing `from_service_env`, and the old password-header dependency.

- [ ] **Step 7: Commit the contract tests**

```powershell
git add tests/conftest.py tests/test_mcp_self_mailbox.py
git commit -m "test: define self-mailbox MCP contract"
```

---

## Task 2: Replace admin/whitelist configuration with one fixed service credential

**Files:**

- Modify: `config.py`
- Rewrite: `tests/test_config.py`
- Test: `tests/test_config.py`

- [ ] **Step 1: Rewrite config tests around the service credential and request target**

Replace the current admin/allowlist tests with:

```python
import pytest

from config import OutlookConfig


SERVICE_KEYS = (
    "OUTLOOK_ADMIN_LANDID",
    "OUTLOOK_ADMIN_PASSWORD",
    "OUTLOOK_SERVER",
    "outlook_host",
)


def clear_service_env(monkeypatch):
    for key in SERVICE_KEYS:
        monkeypatch.delenv(key, raising=False)


def test_service_config_targets_request_email(monkeypatch):
    clear_service_env(monkeypatch)
    monkeypatch.setenv("OUTLOOK_ADMIN_LANDID", " DOMAIN\\Service01 ")
    monkeypatch.setenv("OUTLOOK_ADMIN_PASSWORD", "service-secret")
    monkeypatch.setenv("OUTLOOK_SERVER", "ews.internal.example")

    config = OutlookConfig.from_service_env(" User@Example.com ")

    assert config.landid == "DOMAIN\\Service01"
    assert config.password == "service-secret"
    assert config.server == "ews.internal.example"
    assert config.email == "user@example.com"
    assert config.autodiscover is False


def test_service_config_falls_back_to_existing_outlook_host(monkeypatch):
    clear_service_env(monkeypatch)
    monkeypatch.setenv("OUTLOOK_ADMIN_LANDID", "DOMAIN\\Service01")
    monkeypatch.setenv("OUTLOOK_ADMIN_PASSWORD", "service-secret")
    monkeypatch.setenv("outlook_host", "legacy-ews.internal.example")

    assert (
        OutlookConfig.from_service_env("user@example.com").server
        == "legacy-ews.internal.example"
    )


@pytest.mark.parametrize(
    "missing_key",
    ["OUTLOOK_ADMIN_LANDID", "OUTLOOK_ADMIN_PASSWORD", "OUTLOOK_SERVER"],
)
def test_service_config_rejects_missing_values(monkeypatch, missing_key):
    clear_service_env(monkeypatch)
    values = {
        "OUTLOOK_ADMIN_LANDID": "DOMAIN\\Service01",
        "OUTLOOK_ADMIN_PASSWORD": "service-secret",
        "OUTLOOK_SERVER": "ews.internal.example",
    }
    values[missing_key] = " "
    for key, value in values.items():
        monkeypatch.setenv(key, value)

    with pytest.raises(ValueError, match=missing_key):
        OutlookConfig.from_service_env("user@example.com")


@pytest.mark.parametrize("target", ["", " ", "not-an-email"])
def test_service_config_rejects_invalid_target_email(monkeypatch, target):
    clear_service_env(monkeypatch)
    monkeypatch.setenv("OUTLOOK_ADMIN_LANDID", "DOMAIN\\Service01")
    monkeypatch.setenv("OUTLOOK_ADMIN_PASSWORD", "service-secret")
    monkeypatch.setenv("OUTLOOK_SERVER", "ews.internal.example")

    with pytest.raises(ValueError, match="x-email"):
        OutlookConfig.from_service_env(target)
```

- [ ] **Step 2: Run the config tests and confirm they fail**

Run:

```powershell
.venv\Scripts\python.exe -m pytest tests/test_config.py -q
```

Expected: `AttributeError` because `from_service_env` does not yet exist.

- [ ] **Step 3: Simplify `OutlookConfig`**

Remove `Tuple`, `delegated_mailboxes`, `from_env`, and `from_admin_env`. Add this single constructor:

```python
@classmethod
def from_service_env(cls, target_email: str) -> "OutlookConfig":
    landid = os.getenv("OUTLOOK_ADMIN_LANDID")
    password = os.getenv("OUTLOOK_ADMIN_PASSWORD")
    server = os.getenv("OUTLOOK_SERVER") or os.getenv("outlook_host")
    email = (target_email or "").strip().lower()

    required = {
        "OUTLOOK_ADMIN_LANDID": landid,
        "OUTLOOK_ADMIN_PASSWORD": password,
        "OUTLOOK_SERVER": server,
    }
    missing = [
        name for name, value in required.items() if not value or not value.strip()
    ]
    if missing:
        raise ValueError("缺少 Exchange 服务账号配置: " + ", ".join(missing))
    if not email or "@" not in email:
        raise ValueError("缺少或无效的可信 x-email")

    return cls(
        landid=landid.strip(),
        email=email,
        password=password,
        server=server.strip(),
        autodiscover=False,
        access_type="delegate",
    )
```

Do not provide hard-coded credential, mailbox, or server defaults.

- [ ] **Step 4: Run config tests green**

Run:

```powershell
.venv\Scripts\python.exe -m pytest tests/test_config.py -q
```

Expected: all config tests pass.

- [ ] **Step 5: Commit the configuration change**

```powershell
git add config.py tests/test_config.py
git commit -m "refactor: configure Exchange service identity"
```

---

## Task 3: Reduce the Exchange client to the personal mailbox implementation

**Files:**

- Modify: `outlook_client.py`
- Create: `tests/test_outlook_personal.py`
- Delete: `tests/test_outlook_admin.py`
- Reference: `archive/initial-photo-version/outlook_client.py`
- Test: `tests/test_outlook_personal.py`

- [ ] **Step 1: Move the still-relevant client regression tests to the personal test file**

Preserve and adapt these tests from `tests/test_outlook_admin.py`:

- module import succeeds when module-level `HTMLBody` is unavailable;
- constructor creates `Account(primary_smtp_address=config.email, access_type=DELEGATE)`;
- Exchange exception logs contain only the exception class, not SOAP bodies, credentials, authorization headers, or traceback;
- failed draft save returns `False` and is not reported as success by the caller.

Add the target-account test:

```python
def test_client_connects_service_credentials_to_requested_mailbox(monkeypatch):
    created = []
    monkeypatch.setattr(module, "Credentials", lambda **kwargs: kwargs)
    monkeypatch.setattr(module, "Configuration", lambda **kwargs: kwargs)
    monkeypatch.setattr(
        module,
        "Account",
        lambda **kwargs: created.append(kwargs) or SimpleNamespace(),
    )
    config = OutlookConfig(
        landid="DOMAIN\\Service01",
        email="user@example.com",
        password="service-secret",
        server="ews.internal.example",
        autodiscover=False,
    )

    OutlookClient(config)

    assert len(created) == 1
    assert created[0]["primary_smtp_address"] == "user@example.com"
    assert created[0]["access_type"] == module.DELEGATE
```

- [ ] **Step 2: Run the personal client tests before cleanup**

Run:

```powershell
.venv\Scripts\python.exe -m pytest tests/test_outlook_personal.py -q
```

Expected: the personal regression tests pass or identify any signature drift that must be preserved during cleanup.

- [ ] **Step 3: Remove the proxy/admin client surface**

Delete:

- `MailboxNotAllowedError`;
- `AttachmentNotFoundError` if it is referenced only by proxy attachment tools;
- `_delegated_accounts` cache;
- `get_delegated_account`;
- every `*_delegated_*`, `create_admin_draft`, `send_admin_email`, and `reply_from_admin` method;
- all reads of `config.delegated_mailboxes`.

Keep one account construction path using the service credentials and `config.email` as target. Retain the original personal methods used by the seven tools: inbox/search/calendar reads, draft creation, and meeting draft creation.

- [ ] **Step 4: Preserve compatibility and safe failure behavior**

Keep `HTMLBody` as a lazy import inside the HTML body helper. Keep sanitized exception logging in this form:

```python
except Exception as exc:
    logger.error("Exchange 操作失败: error_type=%s", exc.__class__.__name__)
```

Do not log `str(exc)`, traceback, email body, recipient list, credentials, or raw headers.

- [ ] **Step 5: Delete the obsolete admin client tests and run the replacement suite**

Run:

```powershell
.venv\Scripts\python.exe -m pytest tests/test_outlook_personal.py -q
```

Expected: all personal client tests pass.

- [ ] **Step 6: Commit the client reduction**

```powershell
git add outlook_client.py tests/test_outlook_personal.py
git rm tests/test_outlook_admin.py
git commit -m "refactor: target requester mailbox with service account"
```

---

## Task 4: Rebuild `mcp_server.py` around the original seven tools

**Files:**

- Modify: `mcp_server.py`
- Modify: `tests/test_mcp_self_mailbox.py`
- Delete: `tests/test_mcp_admin.py`
- Reference: `archive/initial-photo-version/mcp_server.py`
- Test: `tests/test_mcp_self_mailbox.py`

- [ ] **Step 1: Add the normalized trusted-header helper**

Use FastMCP 2.14.7 request injection first, with a direct-test fallback:

```python
def _request_headers(ctx: Context = None) -> dict[str, str]:
    request = None
    try:
        request = get_http_request()
    except RuntimeError:
        pass
    if request is None and ctx is not None and hasattr(ctx, "get_http_request"):
        request = ctx.get_http_request()
    raw_headers = getattr(request, "headers", {}) if request is not None else {}
    return {
        str(key).lower(): str(value).strip()
        for key, value in raw_headers.items()
    }
```

Do not accept identity from tool arguments or environment variables.

- [ ] **Step 2: Replace password-based client initialization**

```python
def initialize_outlook_client(headers: dict[str, str]) -> OutlookClient:
    landid = headers.get("x-lanid", "").strip()
    email = headers.get("x-email", "").strip().lower()
    missing = [
        name
        for name, value in (("x-lanid", landid), ("x-email", email))
        if not value
    ]
    if missing:
        raise PermissionError("缺少可信身份请求头: " + ", ".join(missing))

    config = OutlookConfig.from_service_env(email)
    return OutlookClient(config)
```

Remove the `decrypt_message_1` import and every reference to `x-encrypted-password`.

- [ ] **Step 3: Remove every proxy/admin registration and helper**

Delete `_require_admin`, `initialize_admin_outlook_client`, `_admin_client`, all management result/error serializers used only by those tools, and every function beginning with `proxy_` or `admin_`.

Rebuild the public section from `archive/initial-photo-version/mcp_server.py`, but retain the current fixes for typed `ctx: Context = None`, `exclude_args=["ctx"]`, sanitized logging, and draft-save result handling.

- [ ] **Step 4: Route all seven tools through the same identity path**

At the beginning of every registered tool:

```python
headers = _request_headers(ctx)
outlook_client = initialize_outlook_client(headers)
```

No registered tool may accept `mailbox`. `OutlookClient` must therefore operate only on the account created for the trusted `x-email`.

- [ ] **Step 5: Preserve the original functional behavior**

Verify the mapping:

| MCP tool | Personal client operation |
|---|---|
| `list_emails` | current user inbox listing |
| `todo_emails` | current user mail retrieval plus TODO LLM prompt |
| `summary_yesterday` | current user previous-day mail plus summary LLM prompt |
| `search_mail` | current user inbox search |
| `create_mail_draft` | create draft in current user mailbox |
| `create_meeting` | create meeting draft in current user mailbox |
| `list_meetings` | current user calendar listing |

Do not add attachment, mark-read, reply, send, cross-mailbox, or aggregate tools in this change.

- [ ] **Step 6: Move the relevant personal regressions and delete the management test file**

Move these cases from `tests/test_mcp_admin.py` into `tests/test_mcp_self_mailbox.py`, adjusted to omit password headers:

- main starts SSE on `0.0.0.0:7701` without dumping environment;
- draft routes to the real client method;
- draft save failure is reported as failure;
- draft/meeting request content is not logged;
- exception text and traceback are not logged;
- all seven `ctx` parameters are typed and excluded from model schemas.

Delete all proxy/admin/allowlist/attachment/aggregate tests with `tests/test_mcp_admin.py`.

- [ ] **Step 7: Run focused tests green**

Run:

```powershell
.venv\Scripts\python.exe -m pytest tests/test_mcp_self_mailbox.py tests/test_config.py tests/test_outlook_personal.py -q
```

Expected: all focused tests pass and discovery returns exactly seven tools.

- [ ] **Step 8: Commit the server reduction**

```powershell
git add mcp_server.py tests/test_mcp_self_mailbox.py tests/conftest.py
git rm tests/test_mcp_admin.py
git commit -m "refactor: expose self-mailbox personal tools only"
```

---

## Task 5: Align deployment documentation and remove obsolete configuration

**Files:**

- Modify: `.env.example`
- Modify: `docs/邮件MCP从个人邮箱到代理邮箱改造说明.md`
- Modify: `README.md` if it contains the old password-header or 19-tool contract
- Test: repository scans

- [ ] **Step 1: Update `.env.example` without adding secrets**

Replace the old delegate block with:

```dotenv
# Exchange service/delegate credential (server-side only)
OUTLOOK_ADMIN_LANDID=<redacted>
OUTLOOK_ADMIN_PASSWORD=<redacted>
OUTLOOK_SERVER=<redacted>
```

Remove `OUTLOOK_ADMIN_EMAIL` and `OUTLOOK_DELEGATED_MAILBOXES`. Explain in a comment that the legacy `OUTLOOK_ADMIN_*` names are retained only for deployment compatibility.

- [ ] **Step 2: Rewrite the feature description to match the final architecture**

Document all of the following:

- Gateway authenticates the person and overwrites `x-lanid` and `x-email`;
- backend confirms request identity through those two trusted fields;
- MCP never receives the person's Exchange password;
- fixed service credentials remain only in the server environment;
- `x-email` is the only target mailbox and is not a tool parameter;
- there is no whitelist and no cross-mailbox admin exception;
- direct access to port 7701 is forbidden;
- only the seven personal tools are exposed.

Mark the earlier proxy/admin/19-tool design as superseded so screenshots from the intermediate test stage are not mistaken for the production contract.

- [ ] **Step 3: Scan the runtime for forbidden paths**

Run:

```powershell
git grep -n -E "x-encrypted-password|OUTLOOK_DELEGATED_MAILBOXES" -- config.py mcp_server.py outlook_client.py .env.example
git grep -n -E "def (proxy_|admin_)|name=\"(proxy_|admin_)" -- mcp_server.py outlook_client.py
```

Expected: both commands return no matches.

- [ ] **Step 4: Scan for accidental credentials and sensitive logging**

Run:

```powershell
git grep -n -E "BEACN\\\\|10\.192\.|password=.*[^<]" -- config.py mcp_server.py outlook_client.py .env.example
git grep -n -E "logger\.(info|error).*headers|logger\.(info|error).*password|traceback" -- config.py mcp_server.py outlook_client.py
```

Expected: no hard-coded account/server/password and no raw-header/password/traceback logging. Review every match rather than blindly accepting grep output.

- [ ] **Step 5: Commit deployment/documentation alignment**

```powershell
git add .env.example docs/邮件MCP从个人邮箱到代理邮箱改造说明.md README.md
git commit -m "docs: align deployment with self-mailbox access"
```

If `README.md` needs no change, omit it from `git add`.

---

## Task 6: Verify the complete change, prepare one deployment copy, and publish

**Files:**

- Verify: `config.py`
- Verify: `outlook_client.py`
- Verify: `mcp_server.py`
- Verify: `tests/`
- Update: the single existing Desktop deployment folder only after the repository is green

- [ ] **Step 1: Run the full local suite**

Run:

```powershell
.venv\Scripts\python.exe -m pytest -q
.venv\Scripts\python.exe -m py_compile config.py outlook_client.py mcp_server.py
git diff --check
```

Expected: all tests pass, compilation exits 0, and `git diff --check` prints nothing.

- [ ] **Step 2: Verify the final discovery surface using the test fixture**

Run:

```powershell
.venv\Scripts\python.exe -m pytest tests/test_mcp_self_mailbox.py::test_discovery_exposes_only_original_personal_tools -q
```

Expected: one passing test proving the exact seven-tool set.

- [ ] **Step 3: Review the complete diff against the design**

Run:

```powershell
git status --short
git diff --stat origin/main...HEAD
git diff origin/main...HEAD -- config.py outlook_client.py mcp_server.py .env.example tests
```

Confirm:

- the only mailbox source is trusted `x-email`;
- the only Exchange credential source is the server environment;
- requester password headers are absent;
- no whitelist or admin bypass remains;
- the seven original capabilities remain registered;
- no unrelated LLM behavior or non-mail code changed.

- [ ] **Step 4: Perform a local no-EWS smoke test**

Use the test doubles to invoke one read tool and one draft tool with only `x-lanid/x-email`. Confirm the constructed target email equals the request email and no network call occurs.

- [ ] **Step 5: Update the one Desktop deployment folder**

Copy only the final verified runtime files needed for replacement—at minimum `config.py`, `outlook_client.py`, and `mcp_server.py`—into the single existing Desktop deployment folder. Remove duplicate obsolete deployment folders only after resolving their exact absolute paths and confirming they contain no unique files. Do not include `.env`, credentials, caches, virtual environments, or test screenshots.

- [ ] **Step 6: Publish the verified main branch**

Run:

```powershell
git status --short
git push origin main
```

Expected: clean worktree and successful push. Do not force-push unless the remote rejects because history was intentionally rewritten and the exact remote state has been reviewed.

- [ ] **Step 7: Hand off the real-server verification boundary**

On the server, replace the three source files, retain the tested `fastmcp==2.14.7` and `exchangelib==5.6.0`, restart the MCP service, and verify through Gateway/platform rather than direct SSE:

1. identity headers are injected by Gateway;
2. no requester password is sent;
3. `list_emails` returns only the signed-in user's mailbox;
4. `list_meetings` returns only the signed-in user's calendar;
5. draft operations write only to the signed-in user's mailbox;
6. a second user sees only the second user's mailbox;
7. direct access to port 7701 is blocked from user networks.

The implementation is not production-complete until both-user isolation is demonstrated through the real Gateway.
