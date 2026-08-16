# 现有 Outlook MCP 管理员代理邮箱扩展设计

## 1. 设计目标

在不替换现有个人邮箱 MCP 的前提下，增加一条固定管理员路径，使指定 Agent 能够：

- 读取、搜索和汇总应用白名单中的代理邮箱；
- 获取邮件详情和普通文件附件；
- 标记代理邮件已读或未读；
- 在固定管理员邮箱创建草稿、发送新邮件；
- 读取代理邮箱中的原邮件，并由管理员邮箱发送简化回复。

审核代码以手机照片展示的 `config.py`、`outlook_client.py` 和 `mcpserver.py` 为基础进行推断。它不是原始内网源码的逐行还原，也不使用本仓库现有 JWT、SQLite、审计链和 EWS Impersonation 架构。

## 2. 保留与新增的两条调用链

### 现有个人路径

```text
HTTP 请求 Header
  -> x-lanid / x-email / x-encrypted-password
  -> 解密本次请求密码
  -> OutlookConfig(员工身份)
  -> OutlookClient
  -> self.account = 当前员工邮箱
  -> exchangelib / EWS / Exchange
```

这条路径继续服务个人搜索、详情、已读状态、草稿和原生回复。管理员配置不会覆盖员工请求 Header。

### 新增管理员路径

```text
服务器环境变量
  -> OutlookConfig.from_admin_env()
  -> initialize_admin_outlook_client() 缓存
  -> self.account = 固定管理员邮箱
  -> get_delegated_account(mailbox) = 白名单代理邮箱
  -> exchangelib / EWS / Exchange
```

管理员工具不接受登录名、密码或 `from_mailbox` 参数，Agent 不能通过工具参数改变管理员身份。

## 3. 配置产生、读取和消费

| 配置 | 谁产生 | 哪里读取 | 给谁使用 |
|---|---|---|---|
| `OUTLOOK_ADMIN_LANDID` | 部署人员或 Secret 注入 | `from_admin_env()` | `Credentials.username` |
| `OUTLOOK_ADMIN_PASSWORD` | 部署人员或 Secret 注入 | `from_admin_env()` | `Credentials.password` |
| `OUTLOOK_ADMIN_EMAIL` | 部署人员 | `from_admin_env()` | 管理员 `self.account` 和固定发件身份 |
| `OUTLOOK_SERVER` | 部署人员 | `from_admin_env()` | `Configuration.server` |
| `OUTLOOK_DELEGATED_MAILBOXES` | 部署人员维护 | `from_admin_env()` | 应用白名单与全邮箱聚合 |

白名单以逗号分隔，读取时去空格、转小写、按原顺序去重。允许空白名单启动；此时管理员仍可发件或建草稿，但代理工具返回 `NO_DELEGATED_MAILBOXES` 或 `MAILBOX_NOT_ALLOWED`。

## 4. 登录身份与目标邮箱

以下两个概念必须分开理解：

```python
credentials = Credentials(
    username=self.config.landid,
    password=self.config.password,
)
```

表示使用哪个账号登录 Exchange。

```python
Account(
    primary_smtp_address=mailbox,
    config=exchange_config,
    access_type=DELEGATE,
)
```

表示登录后尝试打开哪个邮箱。

因此：

- 个人客户端传入员工邮箱，`self.account` 是员工邮箱；
- 管理员客户端传入管理员邮箱，`self.account` 是管理员邮箱；
- 管理员客户端调用 `_create_account(employee@example.com)` 时，登录凭据不变，只改变目标邮箱。

应用白名单只是第一道门，Exchange FullAccess 是第二道门。白名单不会自动授予 Exchange 权限。

## 5. `OutlookClient` 改造

### `_connect()` 与 `_create_account()`

原 `_connect()` 内所有连接代码移动到 `_create_account(mailbox)`，`_connect()` 只调用：

```python
return self._create_account(self.config.email)
```

这保证现有个人行为不变，同时允许管理员客户端为白名单邮箱创建额外 Account。

### 代理 Account 缓存

```python
self._delegated_accounts: Dict[str, Account] = {}
```

`get_delegated_account(mailbox)`：

1. 规范化目标邮箱；
2. 在发出 EWS 请求前校验应用白名单；
3. 已缓存则复用 Account；
4. 未缓存则使用相同管理员凭据创建目标 Account；
5. Exchange 拒绝时将真实异常交给 MCP 层映射。

### 共用方法

个人和代理路径复用 Account 级内部方法：

- `_list_account_emails(account, ...)`
- `_search_account_emails(account, keyword, limit)`
- `_get_account_email(account, email_id)`

现有个人公共方法传入 `self.account`，代理公共方法传入 `get_delegated_account(mailbox)`。

### 管理员写操作

`create_admin_draft()` 和 `send_admin_email()` 永远使用管理员客户端 `self.account`。

`reply_from_admin()`：

1. 使用 `source_mailbox + email_id` 读取代理原邮件；
2. 提取原邮件发送者和主题；
3. 主题没有 `Re:` 时补充前缀；
4. 调用 `send_admin_email()`；
5. 不调用原邮件 `create_reply()`，因此不保留 Exchange 原生线程。

## 6. MCP 工具接口

| 工具 | 关键参数 | 行为 |
|---|---|---|
| `proxy_list_emails` | `mailbox`, `limit`, 未读与日期范围 | 列出一个代理邮箱 |
| `proxy_list_all_emails` | `limit`, 未读与日期范围 | 汇总全部白名单邮箱 |
| `proxy_search_emails` | `mailbox`, `query`, `limit` | 搜索一个代理邮箱 |
| `proxy_search_all_emails` | `query`, `limit` | 搜索全部白名单邮箱 |
| `proxy_get_email` | `mailbox`, `email_id` | 获取详情和附件元数据 |
| `proxy_get_attachment` | `mailbox`, `email_id`, `attachment_id` | 返回最大 10 MB 普通文件附件 |
| `proxy_mark_email` | `mailbox`, `email_id`, `is_read` | 设置已读状态 |
| `admin_create_draft` | 收件人、主题、正文、HTML 开关 | 管理员 Drafts 创建草稿 |
| `admin_send_email` | 收件人、主题、正文、HTML 开关 | 管理员发送新邮件 |
| `proxy_reply_email` | `source_mailbox`, `email_id`, 正文 | 管理员发送新邮件式回复 |

`ctx` 是 FastMCP 自动注入对象，不作为管理员身份来源。所有 `limit` 必须在 1 到 100 之间。

## 7. `mailbox`、`email_id` 与邮件内容

- `mailbox`：邮件属于哪个邮箱，也是白名单中的一个地址。
- `email_id`：Exchange EWS Item ID，后续详情、标记和附件操作使用。
- `internet_message_id`：邮件头中的 RFC Message-ID，只用于识别和诊断。
- `body`：邮件正文。

代理列表和搜索结果始终同时返回 `mailbox + email_id`。服务器不会拿整个白名单逐个寻找 ID；后续工具直接先打开返回结果中的 `mailbox`，再在该邮箱中读取 `email_id`。

## 8. 聚合规则

全部邮箱工具遍历 `OUTLOOK_DELEGATED_MAILBOXES`：

1. 每个邮箱最多取本次全局 `limit` 个候选结果；
2. 单邮箱失败时记录 `mailbox_errors` 并继续；
3. 所有候选邮件按真实 `datetime_received` 全局倒序；
4. 合并后只返回最终前 `limit` 项；
5. 同一业务邮件出现在不同邮箱时不去重，身份仍是 `(mailbox, email_id)`。

部分邮箱成功返回 `partial_success`；所有邮箱失败返回 `ALL_MAILBOXES_FAILED`；成功查询但无结果仍返回 `success` 和空列表。

## 9. 返回与错误

新增工具统一返回：

```json
{
  "status": "success | partial_success | error",
  "operation": "tool_name",
  "data": {},
  "error": {},
  "mailbox_errors": []
}
```

只返回与当前状态有关的字段。固定错误码包括：

- `INVALID_ARGUMENT`
- `ADMIN_CONFIG_ERROR`
- `NO_DELEGATED_MAILBOXES`
- `ALL_MAILBOXES_FAILED`
- `MAILBOX_NOT_ALLOWED`
- `MAILBOX_ACCESS_DENIED`
- `EMAIL_NOT_FOUND`
- `ATTACHMENT_NOT_FOUND`
- `ATTACHMENT_TOO_LARGE`
- `UNSUPPORTED_ATTACHMENT_TYPE`
- `EXCHANGE_TEMPORARY_ERROR`
- `SEND_STATUS_UNKNOWN`
- `EXCHANGE_ERROR`

查询和已读状态可以由调用方根据错误类型重试。草稿、发件和代理回复不做应用层自动重试；超时可能发生在 Exchange 已处理之后，返回 `SEND_STATUS_UNKNOWN`，应先检查管理员邮箱。

## 10. 日志与敏感信息

日志允许记录工具名、目标邮箱、数量、耗时和异常类名。不得记录：

- 管理员或员工密码；
- 加密密码 Header；
- 完整邮件正文或 HTML；
- 附件二进制；
- 任何真实 Secret。

未知异常堆栈只进入服务器日志，不返回给 Agent。

## 11. 常见问题解释

### 11.1 邮箱账号和密码存在哪里

这里需要区分照片中的个人邮箱路径、本次设计的管理员路径，以及仓库原有实现。

#### 本次设计的管理员路径

管理员登录信息不是由代码生成，也不保存到数据库，而是由服务器部署环境或 Secret 注入：

- `OUTLOOK_ADMIN_LANDID`
- `OUTLOOK_ADMIN_EMAIL`
- `OUTLOOK_ADMIN_PASSWORD`
- `OUTLOOK_SERVER`

完整消费链为：

```text
部署环境 / Secret / 未提交 Git 的 .env
  -> load_dotenv()
  -> OutlookConfig.from_admin_env()
  -> initialize_admin_outlook_client()
  -> OutlookClient._create_account()
  -> Credentials(username=landid, password=password)
  -> EWS
```

代码位置：

- [`after/config.py`](../../review/admin-proxy/after/config.py) 的 `from_admin_env()` 读取环境变量；
- [`after/mcpserver.py`](../../review/admin-proxy/after/mcpserver.py) 的 `initialize_admin_outlook_client()` 延迟创建并缓存管理员客户端；
- [`after/outlook_client.py`](../../review/admin-proxy/after/outlook_client.py) 的 `_create_account()` 把账号密码交给 `exchangelib.Credentials`。

审核分支没有包含任何真实账号或密码。因为这套推断代码保留了 `load_dotenv()`，服务器工作目录或父目录中的 `.env` 也可能被读取；`.env` 是明文文件，不得提交 Git。生产环境应由 Windows Service、受控启动脚本或 Secret 系统注入这些值。修改管理员账号、密码或白名单后必须重启进程，因为管理员客户端使用了进程内缓存。

#### 照片中的个人邮箱路径

个人邮箱路径从每次 HTTP 请求读取 `x-lanid`、`x-email` 和 `x-encrypted-password`，调用 `decrypt_message()` 后只在当前 MCP 进程内构造 `OutlookConfig` 和 `Credentials`。照片中的服务器代码没有展示调用方最初把员工密码保存在哪里，因此本设计不对此作额外假设。

#### 仓库原有复杂实现

仓库原实现从进程环境读取 `MAIL_MCP_EWS_USERNAME` 和 `MAIL_MCP_EWS_PASSWORD`。[`src/mail_mcp/config.py`](../../src/mail_mcp/config.py) 明确配置 `env_prefix="MAIL_MCP_"` 和 `env_file=None`，所以它不会自动读取仓库中的 `.env`；[`README.md`](../../README.md) 要求由 Windows Service、systemd 或受控启动脚本注入变量。

SQLite 保存应用、成员、邮箱归属、审计和幂等状态，不保存 Exchange Service Account 密码。`SecretStr` 主要避免密码被配置对象直接打印到日志，不等于密码已经做了持久化加密。

### 11.2 为什么代理查询有两个函数

两个新增工具对应不同查询范围，而不是两套重复的 EWS 搜索逻辑：

- `proxy_search_emails(mailbox, query, limit)`：只搜索调用方明确指定的一个白名单邮箱；
- `proxy_search_all_emails(query, limit)`：遍历 `OUTLOOK_DELEGATED_MAILBOXES`，汇总所有成功邮箱的结果，按 `datetime_received` 全局倒序，再截取最终 `limit` 项。

单邮箱调用链：

```text
proxy_search_emails
  -> search_delegated_emails(mailbox)
  -> get_delegated_account(mailbox)
  -> _search_account_emails(account)
  -> EWS
```

全部邮箱调用链：

```text
proxy_search_all_emails
  -> _aggregate_mailboxes()
  -> 对每个白名单邮箱调用同一个 search_delegated_emails()
  -> 汇总、排序、截取
```

真正构造 `Q(subject__icontains=...) | Q(body__icontains=...)` 的底层函数只有 `_search_account_emails()` 一份。`proxy_search_all_emails()` 只是编排循环、部分失败和全局排序。

另外，现有 `search_emails()` 仍保留用于员工个人邮箱。仓库原有复杂实现采用单一 `mail_search(mailbox?, ...)` 接口，由管理员指定一个邮箱，但没有一次搜索全部纳管邮箱的聚合语义。本次拆成两个代理工具，是为了让 Agent 明确选择“已知邮箱精确搜索”或“未知邮箱跨邮箱搜索”，并让两者的耗时、错误和返回结构保持清晰。

如果所谓“两个函数”是指 MCP Tool 和 `OutlookClient` 方法各有一层，它们的职责也不同：MCP 层负责参数校验、结果序列化和错误映射，`OutlookClient` 层只负责 Account 选择和 EWS 调用。

### 11.3 本次方法和仓库原实现的区别

两套方法的共同点是：都使用一个服务器端固定登录身份，通过 `exchangelib` 和 EWS 打开不同目标邮箱。区别主要在授权模型和工程边界：

| 方面 | 本次拟改造方案 | 仓库原有实现 |
|---|---|---|
| 目标 | 在照片中的个人邮箱 MCP 上小范围增加管理员代理能力 | 独立的企业邮件 MCP 安全体系 |
| Exchange 访问方式 | `DELEGATE` + 每个目标邮箱授予管理员 `FullAccess` | `IMPERSONATION` + Exchange Impersonation Scope |
| 邮箱范围 | 环境变量 `OUTLOOK_DELEGATED_MAILBOXES` | SQLite 中的 `applications` 和 `memberships` |
| 调用者身份 | 个人工具读取请求 Header；管理员工具使用服务器固定身份 | 通过 RS256 JWT 识别应用、员工和角色 |
| 邮件定位 | Agent 持有原始 `mailbox + email_id` | 返回带签名并绑定调用上下文的 `message_ref` |
| 管理员发件身份 | 固定 `OUTLOOK_ADMIN_EMAIL` | 固定应用 `super_mailbox` |
| 查询 | 单邮箱工具加全部白名单聚合工具 | `mail_search(mailbox?, ...)` 搜索一个授权邮箱 |
| 写操作保护 | 不自动重试不确定的草稿、发件和回复 | 审批约束、幂等状态机、配额和追加式审计 |
| 代码结构 | `mcpserver.py -> OutlookClient -> EWS` | MCP -> Domain Service -> Authorization -> Adapter -> EWS |

因此，仓库原实现并不是没有实现“一个账号操作多个邮箱”，而是通过更通用、治理更完整的架构实现。本次方案是为了贴近现有照片代码、减少内网落地改动而选择的简化版本，代价是暂时没有仓库原实现那样完整的 JWT 鉴权、数据库授权、签名引用、审计、幂等和配额保护。

### 11.4 为什么当前不使用 Microsoft Graph

本设计的前提是邮箱实际存放在企业内网的 Exchange Server，而不是 Exchange Online。Microsoft 当前官方说明：Microsoft Graph 不支持直接访问 Exchange on-premises 邮箱；历史上的 Hybrid REST 集成也已从 2023 年 7 月起不可用。因此，对真正的本地 Exchange 邮箱，EWS 仍是当前可行接口：

- [Migrate Exchange Web Services apps to Microsoft Graph](https://learn.microsoft.com/en-us/graph/migrate-exchange-web-services-overview)
- [Use REST APIs to access mailboxes in Exchange hybrid deployments（deprecated）](https://learn.microsoft.com/en-us/graph/hybrid-rest-support)

如果邮箱实际已经位于 Exchange Online，只是 MCP 部署在内网，则应重新评估 Graph。届时需要把邮箱用户名密码改成 Entra Application 的 OAuth2 客户端凭据或证书，并重做 Graph 权限/RBAC、Message ID、分页、查询、附件和回复调用，不是简单更换请求 URL。

Exchange Online 从 2026 年 10 月开始淘汰 EWS 的计划不适用于本地 Exchange Server。Microsoft Exchange Team 明确说明本地 Exchange 的 EWS 不在这次退役范围内：

- [Exchange Online EWS, Your Time is Almost Up](https://techcommunity.microsoft.com/blog/exchange/exchange-online-ews-your-time-is-almost-up/4492361)

结论：邮箱确实位于本地 Exchange Server 时继续使用 EWS；邮箱位于 Exchange Online 时优先考虑 Graph。

## 12. 明日内网验收

1. 核对真实 Header、解密函数和依赖版本。
2. 配置一个管理员测试邮箱和至少两个已授权代理测试邮箱。
3. 再配置一个白名单内但没有 Exchange FullAccess 的邮箱验证权限错误。
4. 验证单邮箱列表、搜索、详情、附件和已读状态恢复。
5. 验证全邮箱结果排序、最终 `limit` 和部分失败。
6. 验证草稿只在管理员 Drafts。
7. 验证新邮件与代理回复的 From 均为管理员。
8. 验证代理回复收件人来自原邮件发送者，且不要求原生线程关系。
