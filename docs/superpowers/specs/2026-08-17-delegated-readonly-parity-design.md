# Delegated Mailbox Read-Only Parity Design

Date: 2026-08-17  
Status: Approved

## Objective

Extend the existing administrator-controlled delegated mailbox implementation so delegated mailboxes receive the active personal account's read-only capabilities, including calendar viewing, without changing existing personal account behavior or adding delegated write access.

## Current State

The delegated MCP surface already provides:

- Per-mailbox and all-mailbox email listing.
- Per-mailbox and all-mailbox email search.
- Email detail and attachment retrieval.
- Administrator-owned draft creation and sending.
- A reply flow that reads a delegated message but sends from the administrator account.
- A delegated read-state mutation tool.

The personal MCP surface also provides todo extraction, rolling 24-hour email summaries, and calendar listing. Those read-only capabilities are not yet available for delegated mailboxes.

## Scope

### Add

Add four administrator-only delegated read tools:

1. `proxy_todo_emails(mailbox: str, limit: int = 20)`
2. `proxy_summary_yesterday(mailbox: str, unread_only: bool = False, limit: int = 20)`
3. `proxy_list_meetings(mailbox: str, num_days: int = 10, limit: int = 10)`
4. `proxy_list_all_meetings(num_days: int = 10, limit: int = 20)`

### Preserve

- Existing personal MCP tools and personal Outlook behavior.
- Existing delegated list, search, detail, and attachment tools.
- `admin_create_draft` and `admin_send_email`, because they operate only on the administrator's mailbox.
- The existing administrator identity check and delegated mailbox allowlist.

### Remove From the MCP Surface

- `proxy_mark_email`
- `proxy_reply_email`

The underlying Python helpers may remain if existing internal code needs them, but these operations must not appear in MCP tool discovery and must not be callable as MCP tools.

### Explicit Non-Goals

- Creating, changing, accepting, declining, or deleting delegated meetings.
- Creating delegated drafts.
- Sending or replying from delegated mailboxes.
- Marking delegated messages read or unread.
- Adding database tables, a new configuration framework, impersonation, or Send As behavior.
- Refactoring unrelated personal mailbox code.

## Architecture and Data Flow

Every new tool follows the existing delegated path:

1. FastMCP injects the real HTTP `Context`.
2. `_admin_client(ctx)` validates `x-lanid` and `x-email` against the configured administrator identity.
3. `OutlookClient.get_delegated_account(mailbox)` validates the target against `OUTLOOK_DELEGATED_MAILBOXES`.
4. Exchange performs a read-only inbox or calendar query.
5. The result is bounded and converted to structured content.
6. Todo extraction and rolling 24-hour summary optionally call the existing internal LLM.

No new tool may call Exchange `save`, `send`, `send_and_save`, meeting response, or delete operations.

## Outlook Client Changes

Add a narrowly scoped delegated calendar query method, for example:

`get_delegated_meetings(mailbox, start_date, end_date, limit)`

It must:

- Resolve the account only through `get_delegated_account` so the allowlist is always enforced.
- Query `account.calendar.view(start=..., end=...)` and order by start time.
- Return at most the validated limit.
- Perform no mutation.

Existing delegated email query methods are reused for todo extraction and summary generation.

## Tool Semantics

### `proxy_todo_emails`

- Reads the target delegated inbox for the previous 14 days.
- Processes at most 20 messages, regardless of a larger requested value.
- Does not use the administrator's MySQL follow-contact list because those preferences belong to the administrator, not the delegated mailbox owner.
- Provides the internal LLM only the subject, sender, importance/flag indicators, and at most 2,000 characters of body text per message.
- Returns a structured todo summary and never changes message state.

### `proxy_summary_yesterday`

- Preserves the existing personal tool's meaning of "yesterday": the rolling 24 hours ending at the current time.
- Optionally filters unread messages but does not mark them read.
- Processes at most 20 messages and at most 2,000 body characters per message.
- Uses the existing internal LLM and returns a structured summary.

### `proxy_list_meetings`

- Queries one allowlisted delegated calendar from now through `num_days` in the future.
- Returns mailbox, subject, start, end, location, organizer, bounded body text, and at most 10 attendees.
- Uses `Asia/Shanghai` for query boundaries and output formatting.
- Does not change calendar items.

### `proxy_list_all_meetings`

- Queries every mailbox in `OUTLOOK_DELEGATED_MAILBOXES` using the same read-only calendar method.
- Includes the source mailbox in each result.
- Sorts all candidates by meeting start and returns the first validated `limit` results.
- Matches the existing all-mailbox tools: if any delegated mailbox query fails, the complete tool call fails rather than returning an undocumented partial result.

No all-mailbox todo or all-mailbox summary tool is added. The caller may invoke the per-mailbox tools explicitly, which avoids mixing multiple people's message content in a single LLM request.

## Validation and Data Limits

- Email `limit`: 1-20 for LLM-backed tools.
- Calendar `limit`: 1-100.
- `num_days`: 1-31.
- Email body supplied to the LLM: at most 2,000 characters per message.
- Calendar body returned: at most 2,000 characters.
- Meeting attendees returned: at most 10, followed by an ellipsis marker if truncated.
- Empty or malformed mailbox values are rejected through existing allowlist handling.

## Permissions

All new tools remain administrator-only at the application layer. Exchange must separately grant the administrator read access to each delegated Inbox and Calendar. Inbox access alone does not imply Calendar access. Missing Calendar permission must produce an Exchange access error; the implementation must not attempt impersonation or broaden permissions.

The MCP port must remain reachable only through the trusted Gateway in production. The Gateway must overwrite client-supplied `x-lanid` and `x-email` headers with the authenticated identity.

## Error and Logging Behavior

- Missing or mismatched administrator identity is rejected before Exchange access.
- A non-allowlisted mailbox maps to the existing `MAILBOX_NOT_ALLOWED` response.
- Exchange access failures use the existing sanitized delegated failure mapping.
- Internal LLM failures return an explicit failed tool result; an empty generated summary must not be presented as success.
- Logs may contain tool name, counts, and exception class only.
- Logs must not contain mailbox addresses, identity headers, subjects, bodies, calendar details, credentials, or raw Exchange exceptions.

## Files Expected to Change

- `outlook_client.py`: add one delegated calendar read method.
- `mcp_server.py`: add four tools and stop registering the two delegated write tools.
- `tests/test_outlook_admin.py`: cover delegated calendar querying and allowlist behavior.
- `tests/test_mcp_admin.py`: cover new tools, bounds, LLM input limits, tool discovery, write-tool absence, and regression of retained tools.

No configuration, database, dependency, or deployment file change is required.

## Verification and Acceptance Criteria

Automated verification must prove:

1. Personal tools and retained administrator tools remain registered and unchanged.
2. All four new delegated tools are registered with typed schemas and FastMCP `Context` injection.
3. `proxy_mark_email` and `proxy_reply_email` are absent from MCP tool discovery.
4. Missing administrator context and mismatched identities are rejected.
5. Non-allowlisted mailboxes are rejected.
6. Todo and summary queries enforce the date, message count, and body-size bounds.
7. Delegated calendar queries use the allowlisted account and perform no write operation.
8. All-calendar aggregation orders results and fails as a whole when any mailbox query fails.
9. Logs and tool errors do not expose protected content.
10. The existing test suite plus the new tests pass without changing dependency versions.

Real-server verification must be read-only and use dedicated test mail and test calendar entries. It must verify one permitted delegated calendar, one missing-permission or non-allowlisted case, and the four new tools through a real SSE request with Gateway-equivalent administrator headers. Final Gateway identity enforcement is verified later on the intelligent-agent platform.
