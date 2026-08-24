# Tool Params LANID Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Change all seven mail MCP tools to expose one top-level `params` object whose required `lanid` and Chinese `user_name` fields must both match the unique OA contact before selecting a mailbox.

**Architecture:** Define one Pydantic model per tool, sharing a strict identity base model, so FastMCP publishes a single object-valued `params` property while retaining nested validation. Remove HTTP-header identity extraction, query OA by `params.lanid`, validate the returned `LANIDCd1` and Chinese name `ChinNm1` against `params`, and only then accept `EmailAdr`; keep all existing mail, LLM, draft, meeting, return, and fixed-error behavior unchanged.

**Tech Stack:** Python 3.12, FastMCP 2.14.7, Pydantic v2, pytest 9.1.1

**Spec:** `docs/superpowers/specs/2026-08-24-tool-params-lanid-design.md`

## Global Constraints

- Keep exactly these seven tool names: `list_emails`, `todo_emails`, `summary_yesterday`, `search_mail`, `create_mail_draft`, `create_meeting`, `list_meetings`.
- Every tool exposes exactly one top-level MCP input property named `params`; injected `ctx` remains excluded from the Schema.
- Every `params` object requires non-blank strings `lanid` and `user_name` and rejects unknown fields.
- `params.lanid` and `params.user_name` are the only identity inputs; `x-lanid` and `x-email` HTTP headers are not read.
- OA must return exactly one contact whose `LANIDCd1` matches normalized LANID and whose trimmed `ChinNm1` exactly matches trimmed `user_name`; otherwise Exchange initialization is forbidden.
- OAuth and other transport authentication remain disabled in this change.
- Old flat argument calls are intentionally incompatible.
- Existing business result shapes and fixed operational error codes remain unchanged.
- Preserve unrelated untracked files in the original checkout.

---

### Task 1: Migrate the complete tool interface and identity flow

**Files:**
- Modify: `tests/test_mcp_self_mailbox.py`
- Create: `tests/test_real_mcp_schema.py`
- Modify: `tests/test_lanid_email.py`
- Modify: `mcp_server.py`
- Modify: `utils/lanid_email.py`

**Interfaces:**
- Produces: `IdentityParams` with stripped, non-empty `lanid` and Chinese `user_name`, plus `extra="forbid"`.
- Produces: `ListEmailsParams`, `TodoEmailsParams`, `SummaryYesterdayParams`, `SearchMailParams`, `CreateMailDraftParams`, `CreateMeetingParams`, `ListMeetingsParams`.
- Produces: `resolve_email_by_identity(landid: str, user_name: str) -> str` that validates OA `LANIDCd1`, `ChinNm1`, and `EmailAdr`.
- Produces: `initialize_outlook_client(landid: str, user_name: str) -> OutlookClient`.
- Produces: `_client_for_params(params: IdentityParams) -> OutlookClient`.
- Produces: seven tools called as `tool(params=<ToolParams>, ctx=...)`.

- [ ] **Step 1: Write failing contract and behavior tests**

Replace header/context identity tests and old flat-argument calls with tests for the desired API:

```python
EXPECTED_PARAM_MODELS = {
    "list_emails": "ListEmailsParams",
    "todo_emails": "TodoEmailsParams",
    "summary_yesterday": "SummaryYesterdayParams",
    "search_mail": "SearchMailParams",
    "create_mail_draft": "CreateMailDraftParams",
    "create_meeting": "CreateMeetingParams",
    "list_meetings": "ListMeetingsParams",
}

def test_all_tools_expose_one_params_object(load_mcp_server):
    server = load_mcp_server()
    for name, model_name in EXPECTED_PARAM_MODELS.items():
        tool = server.mcp.registered_tools[name]
        parameters = inspect.signature(tool).parameters
        assert set(parameters) == {"params", "ctx"}
        assert parameters["params"].annotation is getattr(server, model_name)
        assert tool.__tool_options__["exclude_args"] == ["ctx"]
```

Add a real FastMCP Schema assertion in `tests/test_real_mcp_schema.py`. Run it in a child Python process so `tests/conftest.py`'s fake FastMCP registry cannot mask the generated production Schema:

```python
def test_real_fastmcp_schema_nests_every_input_under_params():
    probe = """
import asyncio
import mcp_server

async def main():
    tools = await mcp_server.mcp.get_tools()
    for tool in tools.values():
        properties = tool.parameters["properties"]
        assert set(properties) == {"params"}
        assert properties["params"]["type"] == "object"
        assert set(properties["params"]["required"]) >= {"lanid", "user_name"}

asyncio.run(main())
"""
    completed = subprocess.run(
        [sys.executable, "-c", probe],
        cwd=REPOSITORY_ROOT,
        text=True,
        capture_output=True,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
```

Import `ValidationError` from Pydantic in the test module and add model-validation assertions:

```python
with pytest.raises(ValidationError):
    server.ListEmailsParams(lanid="   ", user_name="张三")

params = server.SearchMailParams(
    lanid=" user01 ",
    user_name=" 张三 ",
    query="Project",
)
assert params.lanid == "user01"
assert params.user_name == "张三"
assert params.limit == 10
```

In `tests/test_lanid_email.py`, add OA boundary tests with literal contacts covering: matching `LANIDCd1` and `ChinNm1` returns normalized `EmailAdr`; mismatched LANID, mismatched Chinese name, missing identity fields, zero contacts, and multiple contacts each raise `IdentityResolutionError`.

Change direct behavior calls to construct the correct model, for example:

```python
result = server.search_mail(
    server.SearchMailParams(
        lanid="user01",
        user_name="张三",
        query="Project",
        limit=5,
    ),
    ctx=object(),
)
```

Add a two-identity test that calls `list_emails` twice and asserts the initializer receives `("user01", "张三")` and `("user02", "李四")` in order. Update draft and meeting tests to pass identity, subject, body, recipients, and times through their nested models. Change identity-lookup failure tests so the patched initializer accepts LANID plus Chinese name.

- [ ] **Step 2: Run the complete target test file and verify RED**

Run:

```powershell
& 'C:\Users\Administrator\Documents\ChatGPT\邮件mcp开发\.venv\Scripts\python.exe' -m pytest tests/test_mcp_self_mailbox.py tests/test_lanid_email.py tests/test_real_mcp_schema.py -q
```

Expected: FAIL because the seven parameter models do not exist and the registered tools still expose flat arguments/header identity.

- [ ] **Step 3: Implement the models, parameter reads, and identity resolver**

Import `BaseModel`, `ConfigDict`, and `Field` from Pydantic. Define the exact models:

```python
class IdentityParams(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    lanid: str = Field(min_length=1)
    user_name: str = Field(min_length=1)

class ListEmailsParams(IdentityParams):
    pass

class TodoEmailsParams(IdentityParams):
    pass

class SummaryYesterdayParams(IdentityParams):
    unread_only: bool = False

class SearchMailParams(IdentityParams):
    query: str
    limit: int = 10

class CreateMailDraftParams(IdentityParams):
    subject: str
    body: str
    to_emails: str = ""

class CreateMeetingParams(CreateMailDraftParams):
    start_date: str
    end_date: Optional[str] = None

class ListMeetingsParams(IdentityParams):
    num_days: int = 10
```

In `utils/lanid_email.py`, replace the email-only resolver with `resolve_email_by_identity(landid, user_name)`. Query by normalized LANID, require exactly one contact, compare `normalize_lanid(contact["LANIDCd1"]).casefold()` with the normalized request LANID using `casefold()`, compare `str(contact["ChinNm1"]).strip()` with the trimmed request `user_name`, and only then normalize and return `EmailAdr`.

Change server identity helpers to:

```python
def initialize_outlook_client(landid: str, user_name: str) -> OutlookClient:
    normalized_lanid = str(landid or "").strip()
    normalized_user_name = str(user_name or "").strip()
    if not normalized_lanid or not normalized_user_name:
        raise PermissionError("缺少 LANID 或中文姓名工具参数")
    email = resolve_email_by_identity(normalized_lanid, normalized_user_name)
    config = OutlookConfig.from_service_env(email)
    return OutlookClient(config)

def _client_for_params(params: IdentityParams) -> OutlookClient:
    return initialize_outlook_client(params.lanid, params.user_name)
```

Remove `get_http_request` and `_request_headers`. Change every tool signature to one typed `params` plus excluded `ctx`, call `_client_for_params(params)`, and replace flat reads with `params.<field>`. Keep all result-building and external-service calls unchanged.

- [ ] **Step 4: Run the target test file and verify GREEN**

Run the same pytest command. Expected: every test in `tests/test_mcp_self_mailbox.py` passes with zero failures.

- [ ] **Step 5: Commit the complete interface migration**

```bash
git add mcp_server.py utils/lanid_email.py tests/test_mcp_self_mailbox.py tests/test_lanid_email.py tests/test_real_mcp_schema.py
git commit -m "feat: accept LANID in nested tool params"
```

### Task 2: Update reproduction verification and documentation

**Files:**
- Modify: `scripts/verify_reproduction.py`
- Modify: `tests/test_mcp_self_mailbox.py`
- Modify: `README.md`
- Modify: `TASK_CONTEXT.md`

**Interfaces:**
- Consumes: real `FastMCP.get_tools()` schemas.
- Produces: a reproduction check that requires exactly one top-level `params` object and nested required `lanid` for all seven tools.

- [ ] **Step 1: Update the reproduction verifier**

Replace the obsolete top-level forbidden-LANID logic in `scripts/verify_reproduction.py` with:

```python
properties = tool.parameters.get("properties", {})
if set(properties) != {"params"}:
    raise RuntimeError(
        f"{name} must expose only params: {sorted(properties)}"
    )
params_schema = properties["params"]
if params_schema.get("type") != "object":
    raise RuntimeError(f"{name}.params must be an object")
required = set(params_schema.get("required", []))
if not {"lanid", "user_name"}.issubset(required):
    raise RuntimeError(f"{name}.params must require lanid and user_name")
```

- [ ] **Step 2: Rewrite identity documentation**

Rewrite README and TASK_CONTEXT so the documented call shape is:

```json
{
  "name": "search_mail",
  "arguments": {
    "params": {
      "lanid": "test-user01",
      "user_name": "张三",
      "query": "项目验收",
      "limit": 10
    }
  }
}
```

Remove claims that Gateway header injection is the active identity path. State explicitly that this mode accepts caller-supplied `params.lanid` and `params.user_name`, validates both against OA/ESB `LANIDCd1` and `ChinNm1`, and must not be exposed to untrusted production clients without an authentication layer.

- [ ] **Step 3: Run Schema verification, docs scan, and the complete suite**

Run:

```powershell
& 'C:\Users\Administrator\Documents\ChatGPT\邮件mcp开发\.venv\Scripts\python.exe' scripts/verify_reproduction.py
rg -n "不能指定.*LANID|Gateway.*覆盖|可信 x-lanid" README.md TASK_CONTEXT.md
& 'C:\Users\Administrator\Documents\ChatGPT\邮件mcp开发\.venv\Scripts\python.exe' -m pytest -q
```

Expected: verifier prints `REPRODUCTION_OK` and `TOOL_COUNT=7`; ripgrep returns no stale active-contract matches; the complete suite passes with zero failures.

- [ ] **Step 4: Commit verifier and documentation changes**

```bash
git add scripts/verify_reproduction.py tests/test_mcp_self_mailbox.py README.md TASK_CONTEXT.md
git commit -m "docs: describe caller supplied tool LANID"
```

### Task 3: Final verification

**Files:**
- Verify only; any discovered defect starts a new failing regression test before production code changes.

**Interfaces:**
- Produces: fresh evidence for tests, compilation, real FastMCP Schema, diff quality, and branch preservation.

- [ ] **Step 1: Run the complete test suite**

```powershell
& 'C:\Users\Administrator\Documents\ChatGPT\邮件mcp开发\.venv\Scripts\python.exe' -m pytest -q
```

Expected: all tests pass with zero failures.

- [ ] **Step 2: Compile production sources**

```powershell
& 'C:\Users\Administrator\Documents\ChatGPT\邮件mcp开发\.venv\Scripts\python.exe' -m py_compile config.py outlook_client.py mcp_server.py utils/lanid_email.py
```

Expected: exit code 0 with no output.

- [ ] **Step 3: Run real FastMCP reproduction verification**

```powershell
& 'C:\Users\Administrator\Documents\ChatGPT\邮件mcp开发\.venv\Scripts\python.exe' scripts/verify_reproduction.py
```

Expected: `REPRODUCTION_OK`, `TOOL_COUNT=7`, and the seven expected names.

- [ ] **Step 4: Inspect final diff and branch status**

```bash
git diff codex...HEAD --check
git status --short --branch
git log --oneline --decorate -5
git rev-parse codex
```

Expected: no whitespace errors, only intended feature files changed, the feature branch is clean, and `codex` remains at preserved commit `d19cb8c066dee3cba3adbf8b5046dfc1944814a9`.
