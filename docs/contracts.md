# Exchange 邮件 MCP Server V1 数据模型与接口契约

本文是 V1 的实现契约。实际 SQLite DDL 位于 `src/mail_mcp/storage/database.py`，Pydantic 模型位于 `src/mail_mcp/domain/models.py`。

## 1. SQLite 模型

### applications

| 字段 | 约束 |
|---|---|
| `id` | 文本主键 |
| `client_id` | 唯一、非空，对应 JWT `client_id` |
| `name` | 非空 |
| `super_mailbox` | 非空 |
| `allow_external_recipients` | 0/1，新应用默认 0 |
| `max_recipients` | 1–100，默认 20 |
| `rate_user_per_minute` | 正整数，默认 10 |
| `rate_user_per_day` | 正整数，默认 200 |
| `rate_app_per_minute` | 正整数，默认 30 |
| `rate_app_per_day` | 正整数，默认 1000 |
| `active` | 0/1，默认 1 |
| `created_at/updated_at` | RFC 3339 UTC |

### memberships

| 字段 | 约束 |
|---|---|
| `id` | 文本主键 |
| `application_id` | 外键到 applications |
| `user_sub` | 非空，对应 JWT `sub` |
| `role` | `ADMIN` 或 `USER` |
| `mailbox` | ADMIN 必须为空，USER 必须存在 |
| `active` | 0/1 |
| `created_at/updated_at` | RFC 3339 UTC |

唯一约束：`application_id + user_sub`；`application_id + mailbox`。同一应用内一个员工只有一条成员关系，一个普通邮箱只绑定一个 USER。数据库触发器同时阻止 USER 邮箱与该应用的 `super_mailbox` 相同，并覆盖成员新增、成员修改和超级邮箱修改三条路径；启动迁移还会检测历史冲突，发现后拒绝启动，必须先由管理员修复数据。

### idempotency

| 字段 | 含义 |
|---|---|
| `id` | 文本主键 |
| `application_id/user_sub/tool` | 幂等作用域，tool 仅为 `mail_send`、`mail_reply` |
| `idempotency_key_hash` | 调用方 key 的 SHA-256 |
| `request_hash` | 规范化安全请求的 SHA-256 |
| `status` | `PENDING/SUCCEEDED/FAILED/UNKNOWN` |
| `result_json` | 不含秘密和底层 ID 的安全结果 |
| `created_at/completed_at` | RFC 3339 UTC |

唯一约束：`application_id + user_sub + tool + idempotency_key_hash`。

状态机：

```mermaid
stateDiagram-v2
    [*] --> PENDING: 授权事务预占
    PENDING --> SUCCEEDED: Exchange 成功且结果审计成功
    PENDING --> FAILED: 确定失败且结果审计成功
    PENDING --> UNKNOWN: Exchange 结果不确定且结果审计成功
    PENDING --> PENDING: 结果审计失败，保持阻断
    SUCCEEDED --> SUCCEEDED: 同键同请求返回缓存
    FAILED --> FAILED: 同键同请求返回缓存
```

任何状态下同键不同 `request_hash` 返回 `IDEMPOTENCY_CONFLICT`。`PENDING/UNKNOWN` 返回 `IDEMPOTENCY_IN_DOUBT`。

### audit_events

关键字段：

- 顺序与标识：`id`、唯一 `chain_index`、唯一 `event_id`、`request_id`、`timestamp`。
- 主体：`application_id`、`client_id`、`user_sub`、`tool`、`phase`。
- 邮件上下文：`mailbox`、`sender_mailbox`、`recipients_json`、`external_domains_json`。
- 安全关联：`resource_hash`、`request_hash`、`idempotency_key_hash`。
- 结果：`decision`、`outcome`、`reason_code`、`duration_ms`。
- 完整性：`previous_hmac`、`event_hmac`、`hmac_key_id`。

phase 只允许 `RECEIVED`、`DENIED`、`AUTHORIZED`、`COMPLETED`、`FAILED`、`RECOVERED_RESULT`。Trigger 强制拒绝 UPDATE 和 DELETE。应用/用户/Tool/时间组合建有限流索引。

## 2. 统一响应

成功：

```json
{
  "request_id": "uuid",
  "audit_id": "uuid",
  "ok": true,
  "data": {},
  "warnings": [],
  "error": null
}
```

业务错误：

```json
{
  "request_id": "uuid",
  "audit_id": "uuid-or-null",
  "ok": false,
  "data": null,
  "warnings": [],
  "error": {
    "code": "PERMISSION_DENIED",
    "message": "安全且可展示的错误说明",
    "retryable": false
  }
}
```

不得返回异常栈、SOAP、EWS Endpoint、凭据、原始内部表 ID 或未签名 EWS ID。

## 3. 输出模型

- `MailSummary`：`message_ref`、`folder_ref`、`subject`、`sender`、`received_at`、`sent_at`、`is_read`、`has_attachments`、`size`。
- `MessageDetail`：MailSummary 加 `to`、`cc`、`body_text`、`body_truncated`、附件元数据。
- `FolderSummary`：`folder_ref`、`parent_ref`、`display_name`、`total_count`、`unread_count`。
- `AttachmentMetadata`：`attachment_ref`、`filename`、`media_type`、`size`、下载后可含 `sha256`。
- `SendReceipt`：`sender`、`to/cc/bcc`、`sent_at`、`idempotency_key_hash`、`status`。
- `Page[T]`：`items`、`next_cursor`。

## 4. MCP Tools

所有输入模型 `extra=forbid`，未知字段被拒绝。身份不在 Tool 参数中。

### mail_list

```text
mail_list(mailbox?, folder_ref?, page_size=20, cursor?)
```

- `page_size`：1–50。
- USER 的 `mailbox` 省略时为自己；ADMIN 省略时为超级邮箱。
- `folder_ref` 省略时使用 Inbox。
- 返回 `ToolEnvelope[Page[MailSummary]]`。

### mail_search

```text
mail_search(mailbox?, folder_ref?, text?, sender?, received_after?,
            received_before?, has_attachments?, page_size=20, cursor?)
```

- 至少一个搜索条件。
- `text` 去除首尾空白后 1–256 字符。
- 日期必须是 RFC 3339 UTC，after 不得晚于 before。
- Cursor 绑定完整规范化查询。
- 返回 `ToolEnvelope[Page[MailSummary]]`。

### mail_get

```text
mail_get(message_ref)
```

验证引用签名和当前应用/用户后，再执行业务邮箱授权。读取不修改已读状态。正文最多返回 100,000 字符，HTML 先转安全纯文本。

### mail_get_attachment

```text
mail_get_attachment(message_ref, attachment_ref)
```

Attachment 引用必须绑定本次 Message 引用。只支持最大 5 MiB 的 FileAttachment；ItemAttachment 返回 `UNSUPPORTED_ATTACHMENT_TYPE`。普通结构化 JSON 只含元数据，文件内容作为 MCP Embedded Blob Resource 返回。

### mail_list_folders

```text
mail_list_folders(mailbox?)
```

只返回 Inbox、Sent Items 和自建普通文件夹。排除 Drafts、Junk、Deleted、Recoverable 和 Archive。

### mail_send

```text
mail_send(to, cc?, bcc?, subject, body_text, idempotency_key)
```

- 不接受 `from`、`mailbox`、附件、HTML 或自定义 Header。
- 主题最多 998 字符，正文最多 100,000 字符。
- 收件人跨 To/Cc/Bcc 规范化去重，至少一个，拒绝 CR/LF。
- 调用前 Agent 必须展示预览并取得明确人工确认；确认不作为 Tool 参数。
- 实际发件人由权限策略决定。

### mail_reply

```text
mail_reply(message_ref, mode, body_text, idempotency_key)
```

- `mode` 为 `sender` 或 `all`。
- USER 只允许 `sender`；ADMIN 可使用两种模式。
- USER 回复自己的邮件、ADMIN 回复超级邮箱邮件：EWS 原生 Reply/ReplyAll。
- ADMIN 回复普通用户邮件：超级邮箱创建新邮件，线程字段按实际版本能力设置。

## 5. MCP 注解和 HTTP 契约

- 列表、搜索、读取、附件和文件夹 Tool：`readOnlyHint=true`。
- 发送和回复：`readOnlyHint=false`、有副作用、幂等 key 必填。
- 无效或缺失 Token：HTTP 401。
- 有效 Token 缺 scope：HTTP 403。
- 已认证业务错误：HTTP 通道正常，返回统一 ToolEnvelope。

## 6. 时间、邮箱和规范化

- 时间统一存储和返回 RFC 3339 UTC。
- 邮箱使用 `email-validator` 校验，禁止 SMTPUTF8 和 CR/LF，规范化为小写。
- canonical JSON 使用 UTF-8、键排序、紧凑分隔符、禁止 NaN。
- 引用、幂等 key 和敏感资源在审计中只保存稳定哈希，不保存原值。
