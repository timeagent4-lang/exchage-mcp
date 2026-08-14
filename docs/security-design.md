# Exchange 邮件 MCP Server V1 安全设计

## 1. 信任边界与总体架构

本地模型可视为受控组件，但模型生成的 Tool 参数仍不是授权依据。可信身份只来自 MCP HTTP 边界验证后的 JWT；邮箱、邮件、文件夹、附件、分页游标和发件人均由服务端授权或签名绑定。

```mermaid
flowchart LR
    A["内网 Agent"] -->|"Bearer JWT + Tool Call"| M["MCP SDK Streamable HTTP"]
    M --> J["RS256 TokenVerifier"]
    J --> P["Principal: sub + client_id"]
    P --> Z["AuthorizationService"]
    Z --> S["MailService"]
    S --> D[("SQLite：授权、审计、幂等、配额")]
    S --> X["ExchangePort"]
    X --> K["MockExchangeAdapter"]
    X --> E["EwsAdapter"]
    E -->|"Service Account + Impersonation"| W["Exchange EWS"]
```

固定原则：默认拒绝、最小权限、身份与业务授权分离、写操作幂等、所有已认证操作可审计、任何秘密不进入 Tool 输出或普通日志。

## 2. JWT 与 HTTP 边界

- 使用 MCP Python SDK 2.0 的 `TokenVerifier`、`AuthSettings` 和原生 Bearer 中间件，不再增加第二套 FastAPI 认证层。
- 只接受 RS256；PyJWT 显式传入 `algorithms=["RS256"]`。
- 必须验证 `iss`、`aud`、`exp`、`nbf`、`sub` 和 `client_id`。
- `sub` 表示员工身份，`client_id` 表示应用身份，默认必须包含 `mail:mcp` scope。
- 禁止 `alg=none`、HS256 混淆、公钥作为 HMAC 密钥、在线 JWKS 和未验证 Claim。
- JWT 公钥从本地文件读取。服务端不保存 JWT 私钥。
- Tool 从 SDK 认证上下文构建 Principal，不接受参数中的用户 ID 或应用 ID。

错误边界：

| 条件 | 结果 |
|---|---|
| Token 缺失、无效或过期 | HTTP 401 |
| Token 有效但缺少 `mail:mcp` | HTTP 403 |
| 已认证但不是应用成员或访问未授权邮箱 | Tool `PERMISSION_DENIED` |

JWT 验证失败时主体尚不可信，因此不进入业务审计链，只允许写不包含 Token、完整 Claim 和异常栈的结构化安全日志。

MCP 原生 Tool 中间件位于参数校验外侧：已认证的七个邮件 Tool 会先使用与领域层相同的 Pydantic 输入模型校验原始参数。校验失败时追加不含原始参数的 `RECEIVED` 与 `DENIED` 事件，并返回统一 `INVALID_ARGUMENT`。调用后若 SDK 返回非结构化执行错误，中间件会追加不含原始参数和异常文本的 `RECEIVED` 与 `FAILED/INTERNAL_ERROR` 事件，并只返回脱敏的 `INTERNAL_ERROR`，不把它误判为参数错误。已经由服务层生成的结构化业务错误不重复审计。

本地开发认证不是生产后门：仅当 `environment=development/test`、监听地址为回环地址、并同时提供至少 32 字符的随机 Token、固定 `sub` 与 `client_id` 时才能启用。它使用常量时间精确比较，不解析调用方传入的身份；生产环境或非回环监听会在启动前失败。默认关闭。

## 3. 应用级权限

授权实体只有 Application 和 Membership。

USER：

- 必须绑定一个邮箱。
- 只能查看该邮箱的 Inbox、Sent Items 和自建普通文件夹。
- 可以列表、搜索、读取和下载该邮箱附件。
- 主动发送和回复只能使用自己的邮箱。
- 只能回复原发件人，不能 ReplyAll。

ADMIN：

- 不绑定个人邮箱。
- 可逐个选择应用超级邮箱或应用内启用 USER 的邮箱，不提供跨邮箱聚合。
- 所有主动发送和回复都只能使用应用超级邮箱。
- 管理员查看普通用户邮件后回复时，由超级邮箱创建新邮件；不使用普通用户 SEND_AS。

Service Account 的 Impersonation 只解决 Exchange 底层访问，不能替代上述业务授权。

## 4. 签名引用与分页游标

EWS ID 不直接暴露为可信参数。引用格式：

```text
base64url(canonical_json_payload).base64url(HMAC-SHA256(key, payload_bytes))
```

公共字段：`v`、`kid`、`typ`、`app_id`、`sub`、`mailbox`、`iat`、`exp`、`jti`。

| 类型 | 私有字段 | TTL |
|---|---|---|
| Message | `ews_item_id`、可选 `change_key` | 30 分钟 |
| Folder | `ews_folder_id` | 30 分钟 |
| Attachment | `ews_attachment_id`、`message_ref_hash` | 5 分钟 |
| Cursor | `folder_ref_hash`、`query_hash`、`offset`、`page_size` | 10 分钟 |

引用绑定当前应用、用户和邮箱；管理员之间也不能互换。Cursor 绑定规范化查询哈希，不能移用于其他查询。`jti` 只用于关联，不承诺一次性使用。签名错误、过期、类型或上下文不符统一返回 `INVALID_REFERENCE`，具体内部原因只进审计。

引用 keyring 使用 HMAC-SHA256，每个解码后密钥至少 32 字节。签发只用当前 key，验证接受仍保留的历史 key。

## 5. 发送策略、限流与幂等

- 发件人永远由角色和成员关系推导，`mail_send` 不接受 `from` 或 `mailbox`。
- 收件人规范化、跨 To/Cc/Bcc 去重并拒绝 CR/LF 注入。
- 单封收件人数默认不超过 20。
- 新应用默认禁止外发；当前 POC 必须显式开启外发。
- `INTERNAL_MAIL_DOMAINS` 仅用于外发判断和审计，不是收件人白名单。
- 用户默认每分钟 10、24 小时 200；应用默认每分钟 30、24 小时 1000。
- 发送和回复共享配额。`AUTHORIZED` 事件即完成配额预占，失败尝试也计入。

写请求必须携带不含秘密的 `idempotency_key`，服务端只保存 SHA-256：

- 同键同请求且已成功或确定失败：返回保存的安全结果，不再调用 Adapter。
- 同键不同请求：`IDEMPOTENCY_CONFLICT`。
- `PENDING` 或 `UNKNOWN`：`IDEMPOTENCY_IN_DOUBT`，禁止自动重试。
- 新键：授权、配额预占、`AUTHORIZED` 审计和 `PENDING` 创建在同一 `BEGIN IMMEDIATE` 事务完成。

写 EWS Account 使用 FailFast，发送和回复不会被底层自动重试。读取 Account 可使用受限 FaultTolerance 并尊重 EWS BackOff。

## 6. 审计链与故障一致性

`audit_events` 是 INSERT-only 事件流，Trigger 拒绝 UPDATE/DELETE。每条事件使用稳定排序、无空白的 canonical JSON 计算 HMAC-SHA256，并包含上一条 `event_hmac`。`BEGIN IMMEDIATE` 串行分配 `chain_index`，防止并发分叉。

标准流程：

1. 已认证请求进入时追加 `RECEIVED`。
2. 业务授权失败时追加 `DENIED`。
3. 写操作在事务中检查策略和配额、追加 `AUTHORIZED`、创建 `PENDING`。
4. Adapter 结束后追加 `COMPLETED` 或 `FAILED`，并完成幂等记录。
5. 请求前审计失败时不调用 Exchange。
6. Exchange 已可能产生结果但主审计事务失败时，将独立 HMAC 签名事件 `fsync` 到 emergency JSONL，返回 `OPERATION_OUTCOME_UNKNOWN`，相同 key 继续阻断。
7. emergency 也无法持久化时，当前进程熔断所有后续写操作。
8. 恢复命令只追加新的 `RECOVERED_RESULT`，不修改历史事件，也不自动解除 `UNKNOWN`。

审计记录准确收件人和外部域名；不记录主题、正文、附件内容、JWT、密码、SOAP Fault、EWS Endpoint 或异常栈。资源和请求使用稳定 SHA-256 关联。

## 7. EWS 与旧版本兼容边界

- 固定 HTTPS Endpoint，关闭 Autodiscover，始终验证证书；内部 CA 通过标准 CA bundle 注入。
- 默认 NTLM；Basic 只有在 HTTPS 且显式配置时允许。认证被隔离在 Account Provider。
- 每个目标邮箱、每种读写策略拥有隔离 Account，禁止共享可变“当前邮箱”。
- 不写死 Exchange 版本；以服务端协商得到的实际 Build 和 `account.version` 判断字段。
- 列表请求使用旧版普遍支持的最小字段。缺少 `text_body` 时回退普通 `body`。
- 跨邮箱回复仅在 `Message.supported_fields(account.version)` 同时支持 `in_reply_to` 和 `references` 时设置线程头；否则发送普通 `Re:` 邮件并返回 `THREAD_LINK_BEST_EFFORT`。
- 不采用“先发送，失败后换方式再发”的兼容降级。
- 读取不修改 `is_read`。Drafts、Junk、Deleted、Recoverable 和 Archive 不暴露给业务层。
- 只有明确识别的 Inbox、Sent Items，或容器类为 `IPF.Note` 的普通 `Folder` 才进入可读集合。Calendar、Contacts、Tasks、Outbox、根目录和未知类型默认拒绝；判定不依赖本地化显示名称，以兼容旧版和中文目录名。
- FileAttachment 最大 5 MiB；ItemAttachment 拒绝。附件文件名永远不拼接为服务端路径。

未经真实能力探测，不声明支持某个具体 Exchange Build。

## 8. 内容安全

HTML 正文使用 BeautifulSoup 在内存解析，不发起网络请求。删除 `script/style/iframe/object/embed/svg`，将段落、换行和列表转为文本，图片仅保留清洗后的 alt 或 `[image]`，解码 entity，清理危险控制字符，最后执行长度限制。

发送只接受纯文本正文，不接受 HTML、附件、草稿或自定义邮件头。

## 9. 部署约束

- 单进程、`workers=1`、禁止生产 reload。
- 启动时要求 `WEB_CONCURRENCY=1` 并持有数据库旁跨平台进程锁。
- SQLite：WAL、`foreign_keys=ON`、`busy_timeout=5000`、`synchronous=FULL`。
- 默认监听回环地址。内网开放必须经过反向代理 TLS 并限制来源。
- 运行时不访问公网；依赖由联网机下载 wheel 后离线安装。
- V1 不支持水平扩展；多副本前必须迁移 PostgreSQL 并重新设计分布式审计和幂等。

## 10. 安全错误码

Tool 只返回稳定、安全的业务错误码：

`PERMISSION_DENIED`、`INVALID_ARGUMENT`、`INVALID_REFERENCE`、`MESSAGE_NOT_FOUND`、`ATTACHMENT_TOO_LARGE`、`UNSUPPORTED_ATTACHMENT_TYPE`、`IDEMPOTENCY_CONFLICT`、`IDEMPOTENCY_IN_DOUBT`、`RATE_LIMITED`、`EXTERNAL_RECIPIENT_DENIED`、`EXCHANGE_BUSY`、`EXCHANGE_UNAVAILABLE`、`OPERATION_OUTCOME_UNKNOWN`、`INTERNAL_ERROR`。

`OPERATION_OUTCOME_UNKNOWN` 和 `IDEMPOTENCY_IN_DOUBT` 永远不可由 Agent 自动重试。
