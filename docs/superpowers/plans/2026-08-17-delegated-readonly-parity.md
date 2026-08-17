# Delegated Mailbox Read-Only Parity Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add administrator-only delegated todo extraction, rolling 24-hour summaries, and per-mailbox/all-mailbox calendar viewing while removing delegated write operations from the MCP tool surface.

**Architecture:** Preserve every personal tool and the existing delegated authentication/allowlist path. Add one read-only delegated calendar method to `OutlookClient`, then add four explicit proxy read tools in `mcp_server.py`; LLM-backed tools reuse the existing internal LLM with strict input bounds. Keep the existing Python write helpers if needed internally, but stop registering delegated mark and reply functions as MCP tools.

**Tech Stack:** Python 3.12, FastMCP 2.14.7, exchangelib 5.6.0, pytest, python-dateutil, BeautifulSoup4, existing internal `call_llm` integration.

## Global Constraints

- Personal tools and personal Outlook behavior must not change.
- Delegated accounts are read-only: no delegated message state changes, drafts, sends, replies, meeting creation, meeting changes, or deletion.
- `admin_create_draft` and `admin_send_email` remain registered because they act only on the administrator mailbox.
- Every new proxy tool must use typed `ctx: Context = None`, `exclude_args=["ctx"]`, `_admin_client(ctx)`, and the existing delegated allowlist.
- LLM-backed proxy tools process at most 20 messages and 2,000 body characters per message.
- Calendar `num_days` is 1-31; calendar `limit` is 1-100; all time boundaries use `Asia/Shanghai`.
- No dependency, configuration, database, Docker, or deployment-file change is allowed.
- Do not upgrade FastMCP or exchangelib.
- Do not log identity headers, mailbox addresses, subjects, message bodies, calendar content, credentials, or raw exception text.
- Preserve unrelated working-tree changes. If the execution checkout is already dirty in any target file, do not reset it and do not create a commit that silently absorbs the pre-existing diff; show the exact target-file diff and use `COMMIT_SKIPPED_DIRTY_BASELINE` instead.

## File Structure

- Modify `outlook_client.py`: one delegated calendar read method only.
- Modify `mcp_server.py`: bounded proxy LLM helpers, meeting serializer/validation, four read-only tools, and removal of two MCP decorators.
- Modify `tests/conftest.py`: record fake FastMCP tool registrations for discovery assertions.
- Modify `tests/test_outlook_admin.py`: delegated calendar client behavior.
- Modify `tests/test_mcp_admin.py`: LLM bounds/errors, calendar tools, authorization coverage, schemas, and read-only discovery contract.

---

### Task 1: Add the delegated calendar query to `OutlookClient`

**Files:**
- Modify: `outlook_client.py:68-110`
- Test: `tests/test_outlook_admin.py`

**Interfaces:**
- Consumes: `OutlookClient.get_delegated_account(mailbox: str) -> Account`
- Produces: `OutlookClient.get_delegated_meetings(mailbox, start_date, end_date, limit)` returning a bounded sequence of calendar items ordered by start.

- [ ] **Step 1: Add a failing delegated calendar query test**

Append this test to `tests/test_outlook_admin.py`:

```python
from datetime import datetime, timezone


def test_get_delegated_meetings_uses_allowlisted_account_calendar(monkeypatch):
    meeting = SimpleNamespace(id="meeting-1")
    calls = []

    class FakeCalendarQuery:
        def view(self, start, end):
            calls.append(("view", start, end))
            return self

        def order_by(self, field):
            calls.append(("order_by", field))
            return self

        def __getitem__(self, value):
            calls.append(("slice", value))
            return [meeting][value]

    account = SimpleNamespace(calendar=FakeCalendarQuery())
    client = bare_client()
    monkeypatch.setattr(client, "get_delegated_account", lambda mailbox: account)
    start = datetime(2026, 8, 17, 1, tzinfo=timezone.utc)
    end = datetime(2026, 8, 18, 1, tzinfo=timezone.utc)

    result = client.get_delegated_meetings(
        "user1@example.com", start, end, limit=1
    )

    assert result == [meeting]
    assert calls[0] == ("view", start, end)
    assert calls[1] == ("order_by", "start")
    assert calls[2][0] == "slice"
    assert calls[2][1] == slice(None, 1, None)
```

- [ ] **Step 2: Run the test and verify the missing method failure**

Run:

```bash
.venv/bin/python -m pytest tests/test_outlook_admin.py::test_get_delegated_meetings_uses_allowlisted_account_calendar -v
```

Expected: FAIL with `AttributeError: 'OutlookClient' object has no attribute 'get_delegated_meetings'`.

- [ ] **Step 3: Implement the minimum read-only client method**

Add immediately after `get_delegated_attachment` in `outlook_client.py`:

```python
    def get_delegated_meetings(
        self, mailbox, start_date, end_date, limit=10
    ):
        calendar = self.get_delegated_account(mailbox).calendar
        return (
            calendar.view(start=start_date, end=end_date)
            .order_by("start")[:limit]
        )
```

Do not catch Exchange exceptions here. Existing MCP error sanitization must receive the exception type.

- [ ] **Step 4: Run focused and client regression tests**

Run:

```bash
.venv/bin/python -m pytest tests/test_outlook_admin.py -q
```

Expected: all tests PASS.

- [ ] **Step 5: Commit the client slice when the baseline is clean**

```bash
git add outlook_client.py tests/test_outlook_admin.py
git commit -m "feat: query delegated calendars read only"
```

If either target file had a pre-existing diff, skip the commit and emit `COMMIT_SKIPPED_DIRTY_BASELINE` without resetting anything.

---

### Task 2: Add bounded delegated todo and rolling 24-hour summary tools

**Files:**
- Modify: `mcp_server.py:571-754`
- Test: `tests/test_mcp_admin.py`

**Interfaces:**
- Consumes: `OutlookClient.list_delegated_emails(mailbox, limit, unread_only, start_date, end_date)` and existing `call_llm(payload, prompt)`.
- Produces: `proxy_todo_emails(mailbox: str, limit: int = 20, ctx: Context = None)` and `proxy_summary_yesterday(mailbox: str, unread_only: bool = False, limit: int = 20, ctx: Context = None)`.
- Produces error code: `LLM_ERROR` for an internal LLM exception or empty/non-string response.

- [ ] **Step 1: Add failing tests for input bounds, query windows, and explicit LLM failure**

Append to `tests/test_mcp_admin.py`:

```python
def test_proxy_todo_and_summary_bound_internal_llm_input(
    monkeypatch, load_mcp_server
):
    server = load_mcp_server()
    body = "B" * 5000
    email = SimpleNamespace(
        subject="Test",
        sender=SimpleNamespace(email_address="sender@example.com"),
        text_body=body,
        body=body,
        importance="High",
        flag_status=2,
    )

    class LlmClient(FakeAdminClient):
        def __init__(self):
            super().__init__()
            self.calls = []

        def list_delegated_emails(
            self, mailbox, limit, unread_only, start_date, end_date
        ):
            self.calls.append(
                (mailbox, limit, unread_only, start_date, end_date)
            )
            return [email]

    client = LlmClient()
    captured = []
    monkeypatch.setattr(server, "_admin_client", lambda ctx: client)
    monkeypatch.setattr(
        server,
        "call_llm",
        lambda payload, prompt: captured.append((payload, prompt)) or "result",
    )

    todo = server.proxy_todo_emails("user1@example.com", limit=20)
    summary = server.proxy_summary_yesterday(
        "user1@example.com", unread_only=True, limit=20
    )

    assert todo.structured_content["results"]["processed_count"] == 1
    assert summary.structured_content["results"]["processed_count"] == 1
    assert len(captured) == 2
    assert captured[0][0].count("B") == 2000
    assert captured[1][0].count("B") == 2000
    assert client.calls[0][1:3] == (20, False)
    assert client.calls[1][1:3] == (20, True)
    assert (client.calls[0][4] - client.calls[0][3]).days == 14
    assert (client.calls[1][4] - client.calls[1][3]).days == 1


@pytest.mark.parametrize("function_name", ["proxy_todo_emails", "proxy_summary_yesterday"])
def test_proxy_llm_tools_reject_limits_above_twenty(
    monkeypatch, load_mcp_server, function_name
):
    server = load_mcp_server()

    class NoQueryClient:
        def list_delegated_emails(self, *args, **kwargs):
            pytest.fail("Exchange query must not run for invalid limit")

    monkeypatch.setattr(server, "_admin_client", lambda ctx: NoQueryClient())

    result = getattr(server, function_name)(
        "user1@example.com", limit=21
    )

    assert result.structured_content["error"]["code"] == "INVALID_ARGUMENT"


def test_proxy_llm_failure_is_explicit_and_sanitized(
    monkeypatch, caplog, load_mcp_server
):
    server = load_mcp_server()
    client = FakeAdminClient()
    client.email1.text_body = "safe input"
    monkeypatch.setattr(server, "_admin_client", lambda ctx: client)
    monkeypatch.setattr(
        server,
        "call_llm",
        lambda payload, prompt: (_ for _ in ()).throw(
            RuntimeError("LLM_SECRET_RESPONSE")
        ),
    )
    caplog.set_level(logging.ERROR, logger=server.__name__)

    result = server.proxy_todo_emails("user1@example.com")

    assert result.structured_content["error"]["code"] == "LLM_ERROR"
    assert "LLM_SECRET_RESPONSE" not in caplog.text
    assert "RuntimeError" in caplog.text
```

- [ ] **Step 2: Run the new tests and verify missing tool failures**

Run:

```bash
.venv/bin/python -m pytest \
  tests/test_mcp_admin.py::test_proxy_todo_and_summary_bound_internal_llm_input \
  tests/test_mcp_admin.py::test_proxy_llm_tools_reject_limits_above_twenty \
  tests/test_mcp_admin.py::test_proxy_llm_failure_is_explicit_and_sanitized -v
```

Expected: FAIL because the two proxy functions do not exist.

- [ ] **Step 3: Add bounded LLM helpers and error mapping**

Add near `_admin_success` in `mcp_server.py`:

```python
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
```

Add this branch before the `ValueError` branch in `_admin_failure`:

```python
    elif isinstance(error, InternalLlmError):
        code, message = "LLM_ERROR", "内网摘要服务调用失败"
```

- [ ] **Step 4: Add the two typed MCP tools**

Add after `proxy_search_all_emails`:

```python
@mcp.tool(name="proxy_todo_emails", exclude_args=["ctx"])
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


@mcp.tool(name="proxy_summary_yesterday", exclude_args=["ctx"])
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
```

- [ ] **Step 5: Run the focused tests, then all MCP administrator tests**

```bash
.venv/bin/python -m pytest tests/test_mcp_admin.py -q
```

Expected: all currently defined tests PASS. Task 4 will subsequently add the new tools to the shared authorization and schema matrix.

- [ ] **Step 6: Commit the LLM-backed read tools when the baseline is clean**

```bash
git add mcp_server.py tests/test_mcp_admin.py
git commit -m "feat: summarize delegated mail read only"
```

If either target file had a pre-existing diff, skip the commit and emit `COMMIT_SKIPPED_DIRTY_BASELINE`.

---

### Task 3: Add per-mailbox and all-mailbox delegated calendar tools

**Files:**
- Modify: `mcp_server.py:605-920`
- Test: `tests/test_mcp_admin.py`

**Interfaces:**
- Consumes: `OutlookClient.get_delegated_meetings(mailbox, start_date, end_date, limit)` from Task 1.
- Produces: `proxy_list_meetings(mailbox: str, num_days: int = 10, limit: int = 10, ctx: Context = None)`.
- Produces: `proxy_list_all_meetings(num_days: int = 10, limit: int = 20, ctx: Context = None)`.

- [ ] **Step 1: Extend the fake client with deterministic delegated meetings**

Add these values and method to `FakeAdminClient` in `tests/test_mcp_admin.py`:

```python
        self.meeting1 = SimpleNamespace(
            id="meeting-1",
            subject="First meeting",
            start=datetime(2026, 8, 17, 2, tzinfo=timezone.utc),
            end=datetime(2026, 8, 17, 3, tzinfo=timezone.utc),
            location="Room 1",
            organizer=SimpleNamespace(email_address="owner1@example.com"),
            body="<p>First body</p>",
            required_attendees=[],
        )
        self.meeting2 = SimpleNamespace(
            id="meeting-2",
            subject="Second meeting",
            start=datetime(2026, 8, 17, 1, tzinfo=timezone.utc),
            end=datetime(2026, 8, 17, 2, tzinfo=timezone.utc),
            location="Room 2",
            organizer=SimpleNamespace(email_address="owner2@example.com"),
            body="<p>Second body</p>",
            required_attendees=[],
        )

    def get_delegated_meetings(
        self, mailbox, start_date, end_date, limit
    ):
        values = (
            [self.meeting1]
            if mailbox == "user1@example.com"
            else [self.meeting2]
        )
        return values[:limit]
```

- [ ] **Step 2: Add failing calendar tool tests**

Append:

```python
def test_proxy_calendar_tools_are_read_only_sorted_and_bounded(
    monkeypatch, load_mcp_server
):
    server = load_mcp_server()
    client = FakeAdminClient()
    monkeypatch.setattr(server, "_admin_client", lambda ctx: client)
    monkeypatch.setattr(
        server,
        "BeautifulSoup",
        lambda value, parser: SimpleNamespace(
            get_text=lambda **kwargs: str(value).replace("<p>", "").replace("</p>", "")
        ),
    )

    one = server.proxy_list_meetings(
        "user1@example.com", num_days=10, limit=10
    )
    all_meetings = server.proxy_list_all_meetings(num_days=10, limit=1)

    assert one.structured_content["results"][0]["mailbox"] == "user1@example.com"
    assert one.structured_content["results"][0]["start"].endswith("+08:00")
    assert all_meetings.structured_content["results"][0]["mailbox"] == "user2@example.com"
    assert len(all_meetings.structured_content["results"]) == 1


@pytest.mark.parametrize(
    "kwargs",
    [
        {"num_days": 0, "limit": 10},
        {"num_days": 32, "limit": 10},
        {"num_days": 10, "limit": 0},
        {"num_days": 10, "limit": 101},
    ],
)
def test_proxy_calendar_tools_reject_invalid_bounds(
    monkeypatch, load_mcp_server, kwargs
):
    server = load_mcp_server()

    class NoCalendarQueryClient:
        def get_delegated_meetings(self, *args, **kwargs):
            pytest.fail("calendar query must not run for invalid bounds")

    monkeypatch.setattr(
        server, "_admin_client", lambda ctx: NoCalendarQueryClient()
    )

    result = server.proxy_list_meetings("user1@example.com", **kwargs)

    assert result.structured_content["error"]["code"] == "INVALID_ARGUMENT"


def test_proxy_list_all_meetings_fails_as_a_whole(
    monkeypatch, load_mcp_server
):
    server = load_mcp_server()

    class FailingCalendarClient(FakeAdminClient):
        def get_delegated_meetings(
            self, mailbox, start_date, end_date, limit
        ):
            if mailbox == "user2@example.com":
                raise RuntimeError("CALENDAR_SECRET")
            return super().get_delegated_meetings(
                mailbox, start_date, end_date, limit
            )

    monkeypatch.setattr(
        server, "_admin_client", lambda ctx: FailingCalendarClient()
    )

    result = server.proxy_list_all_meetings()

    assert result.structured_content["results"] is None
    assert result.structured_content["error"]["code"] == "EXCHANGE_ERROR"
```

- [ ] **Step 3: Run the new tests and verify missing tool failures**

```bash
.venv/bin/python -m pytest \
  tests/test_mcp_admin.py::test_proxy_calendar_tools_are_read_only_sorted_and_bounded \
  tests/test_mcp_admin.py::test_proxy_calendar_tools_reject_invalid_bounds \
  tests/test_mcp_admin.py::test_proxy_list_all_meetings_fails_as_a_whole -v
```

Expected: FAIL because the proxy calendar tools do not exist.

- [ ] **Step 4: Add calendar validation and serialization helpers**

Add near `_validated_limit` in `mcp_server.py`:

```python
def _validated_calendar_bounds(num_days, limit):
    if (
        isinstance(num_days, bool)
        or not isinstance(num_days, int)
        or not 1 <= num_days <= 31
    ):
        raise ValueError("num_days 必须在 1 到 31 之间")
    _validated_limit(limit)
    return num_days, limit


def _local_iso(value):
    if value is None:
        return None
    return value.astimezone(ZoneInfo("Asia/Shanghai")).isoformat()


def _proxy_meeting(mailbox, meeting):
    attendees = []
    for attendee in getattr(meeting, "required_attendees", None) or []:
        attendee_mailbox = getattr(attendee, "mailbox", None)
        address = getattr(attendee_mailbox, "email_address", None)
        if address:
            attendees.append(address)
    if len(attendees) > 10:
        attendees = attendees[:10] + ["..."]
    body = BeautifulSoup(
        str(getattr(meeting, "body", "") or ""), "html.parser"
    ).get_text(strip=True, separator=" ")[:2000]
    organizer = getattr(meeting, "organizer", None)
    return {
        "mailbox": mailbox.strip().lower(),
        "subject": getattr(meeting, "subject", "") or "",
        "start": _local_iso(getattr(meeting, "start", None)),
        "end": _local_iso(getattr(meeting, "end", None)),
        "location": str(getattr(meeting, "location", "") or ""),
        "organizer": getattr(organizer, "email_address", None),
        "body": body,
        "attendees": attendees,
    }
```

- [ ] **Step 5: Add the two typed calendar MCP tools**

Add after the LLM-backed proxy tools:

```python
@mcp.tool(name="proxy_list_meetings", exclude_args=["ctx"])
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


@mcp.tool(name="proxy_list_all_meetings", exclude_args=["ctx"])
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
```

- [ ] **Step 6: Run focused and administrator MCP tests**

```bash
.venv/bin/python -m pytest tests/test_mcp_admin.py -q
```

Expected: all currently defined tests PASS. Task 4 will subsequently add the new tools to the shared authorization and schema matrix.

- [ ] **Step 7: Commit the calendar MCP slice when the baseline is clean**

```bash
git add mcp_server.py tests/test_mcp_admin.py
git commit -m "feat: expose delegated calendars read only"
```

If either target file had a pre-existing diff, skip the commit and emit `COMMIT_SKIPPED_DIRTY_BASELINE`.

---

### Task 4: Enforce the read-only MCP discovery contract

**Files:**
- Modify: `mcp_server.py:801-913`
- Modify: `tests/conftest.py`
- Modify: `tests/test_mcp_admin.py`

**Interfaces:**
- Produces a registered MCP tool set containing all existing personal tools, retained delegated read tools, the four new read tools, `admin_create_draft`, and `admin_send_email`.
- Removes only `proxy_mark_email` and `proxy_reply_email` from MCP discovery; their Python helpers may remain.

- [ ] **Step 1: Make the fake FastMCP instance record tool discovery**

Update `FakeFastMCP` in `tests/conftest.py`:

```python
class FakeFastMCP:
    runs = []

    def __init__(self, name):
        self.name = name
        self.registered_tools = {}

    def tool(self, *args, **options):
        def decorate(function):
            function.__tool_options__ = options
            tool_name = options.get("name", function.__name__)
            self.registered_tools[tool_name] = function
            return function

        if args and callable(args[0]):
            return decorate(args[0])
        return decorate
```

- [ ] **Step 2: Add a failing tool discovery contract test**

Append to `tests/test_mcp_admin.py`:

```python
def test_mcp_discovery_exposes_only_approved_management_writes(load_mcp_server):
    server = load_mcp_server()
    registered = set(server.mcp.registered_tools)

    assert {
        "proxy_todo_emails",
        "proxy_summary_yesterday",
        "proxy_list_meetings",
        "proxy_list_all_meetings",
        "admin_create_draft",
        "admin_send_email",
        "list_emails",
        "list_meetings",
    } <= registered
    assert "proxy_mark_email" not in registered
    assert "proxy_reply_email" not in registered
```

Run:

```bash
.venv/bin/python -m pytest tests/test_mcp_admin.py::test_mcp_discovery_exposes_only_approved_management_writes -v
```

Expected: FAIL because the two delegated write tools are still registered.

- [ ] **Step 3: Stop registering delegated mark and reply functions**

In `mcp_server.py`, remove only these two decorator lines:

```python
@mcp.tool(name="proxy_mark_email", exclude_args=["ctx"])
@mcp.tool(name="proxy_reply_email", exclude_args=["ctx"])
```

Keep both Python function bodies unchanged. Do not remove the decorators from `admin_create_draft` or `admin_send_email`.

- [ ] **Step 4: Update the shared management tool matrix**

In `tests/test_mcp_admin.py`:

- Remove `proxy_mark_email` and `proxy_reply_email` from `MANAGEMENT_CALLS`.
- Add these exact entries:

```python
    ("proxy_todo_emails", {"mailbox": "user1@example.com"}),
    ("proxy_summary_yesterday", {"mailbox": "user1@example.com"}),
    ("proxy_list_meetings", {"mailbox": "user1@example.com"}),
    ("proxy_list_all_meetings", {}),
```

- Remove the direct `proxy_mark_email` call and mark assertions from `test_proxy_read_tools_return_mailbox_scoped_results`.
- Keep the existing `OutlookClient.mark_delegated_email` unit test because it documents an internal helper, not an exposed MCP tool.
- Remove the direct `proxy_reply_email` call and reply assertions from `test_admin_write_tools_always_report_fixed_sender`; retain the draft and send assertions.
- Keep the existing `OutlookClient.reply_from_admin` unit test as an internal compatibility test.

- [ ] **Step 5: Run discovery, authorization, schema, and complete unit tests**

```bash
.venv/bin/python -m pytest tests/test_mcp_admin.py -q
.venv/bin/python -m pytest -q
```

Expected: all tests PASS. The parameterized authorization, `ctx` exclusion, `Context` annotation, and schema-type tests must include all four new tools.

- [ ] **Step 6: Commit the read-only discovery contract when the baseline is clean**

```bash
git add mcp_server.py tests/conftest.py tests/test_mcp_admin.py
git commit -m "refactor: make delegated MCP tools read only"
```

If any target file had a pre-existing diff, skip the commit and emit `COMMIT_SKIPPED_DIRTY_BASELINE`.

---

### Task 5: Complete local and real-server read-only verification

**Files:**
- Verify only: `config.py`, `outlook_client.py`, `mcp_server.py`, `tests/`

**Interfaces:**
- Consumes the final MCP tool surface and the real test server's existing `.env`.
- Produces concise pass/fail evidence without mail or calendar content.

- [ ] **Step 1: Run the complete automated verification**

```bash
.venv/bin/python -m pytest -q
.venv/bin/python -m py_compile config.py outlook_client.py mcp_server.py
.venv/bin/python -m pip check
git diff --check
```

Expected: every command exits 0. Do not modify dependencies to force a pass.

- [ ] **Step 2: Verify the real FastMCP 2.14.7 discovery surface**

Restart the test MCP service from `/app/ai_assistant_mcp` using the existing command:

```bash
.venv/bin/python mcp_server.py
```

Use a separate temporary in-memory FastMCP SSE client with `x-lanid` and `x-email` loaded from `.env`. Call `list_tools` only and assert:

```text
proxy_todo_emails                 present
proxy_summary_yesterday           present
proxy_list_meetings               present
proxy_list_all_meetings           present
proxy_mark_email                  absent
proxy_reply_email                 absent
admin_create_draft                present
admin_send_email                  present
```

Use the installed 2.14.7 transport API; do not create a script file:

```python
import asyncio
import os

from dotenv import load_dotenv
from fastmcp import Client
from fastmcp.client.transports import SSETransport


async def main():
    load_dotenv(".env")
    headers = {
        "x-lanid": os.environ["OUTLOOK_ADMIN_LANDID"],
        "x-email": os.environ["OUTLOOK_ADMIN_EMAIL"],
    }
    transport = SSETransport(
        "http://127.0.0.1:7701/sse", headers=headers
    )
    async with Client(transport) as client:
        tools = await client.list_tools()
        names = {tool.name for tool in tools}
        required = {
            "proxy_todo_emails",
            "proxy_summary_yesterday",
            "proxy_list_meetings",
            "proxy_list_all_meetings",
            "admin_create_draft",
            "admin_send_email",
        }
        forbidden = {"proxy_mark_email", "proxy_reply_email"}
        assert required <= names
        assert not (forbidden & names)
        print("READ_ONLY_DISCOVERY_OK")


asyncio.run(main())
```

Pass this program to `.venv/bin/python -` over standard input. Do not print the complete tool schemas or identity values.

- [ ] **Step 3: Run read-only real Exchange smoke tests**

Using the same real SSE client and administrator headers:

1. Call `proxy_todo_emails` on one allowlisted test mailbox with `limit=1`.
2. Call `proxy_summary_yesterday` on that mailbox with `limit=1`.
3. Call `proxy_list_meetings` with `num_days=1`, `limit=1`.
4. Call `proxy_list_all_meetings` with `num_days=1`, `limit=1` only after every configured mailbox has Calendar read permission.

Within the `async with Client(transport) as client` block, use these exact calls and retain results only in memory:

```python
await client.call_tool(
    "proxy_todo_emails", {"mailbox": mailbox, "limit": 1}
)
await client.call_tool(
    "proxy_summary_yesterday", {"mailbox": mailbox, "limit": 1}
)
await client.call_tool(
    "proxy_list_meetings",
    {"mailbox": mailbox, "num_days": 1, "limit": 1},
)
await client.call_tool(
    "proxy_list_all_meetings", {"num_days": 1, "limit": 1}
)
```

Inspect results only in memory. Output only:

```text
PROXY_TODO_OK
PROXY_SUMMARY_OK
PROXY_CALENDAR_OK
PROXY_ALL_CALENDARS_OK
```

On failure, output only the tool name and sanitized error code. Do not print mailbox addresses, subjects, bodies, meeting details, attendees, IDs, headers, server addresses, or tracebacks. Do not create files and do not call any write tool.

- [ ] **Step 4: Verify Gateway behavior later on the intelligent-agent platform**

Confirm all four new tools succeed for the configured administrator, fail for a non-administrator, and reject a non-allowlisted mailbox. Confirm the Gateway overwrites browser-supplied `x-lanid` and `x-email` and that the MCP port is not directly reachable by ordinary platform users.

- [ ] **Step 5: Record final version-control state without broad cleanup**

```bash
git status --short
git log -5 --oneline
```

Do not run reset, checkout, clean, or broad deletion commands. If the baseline was dirty, leave unrelated and pre-existing changes untouched.
