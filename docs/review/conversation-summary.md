# 管理员代理邮箱 MCP 对话与决策整理

## 1. 背景

用户的内网已经有一套个人邮箱 MCP 服务，源文件位于受限手机软件中。软件禁止下载、复制和截图，电脑摄像头拍摄的代码存在模糊、反光和画面不完整问题，因此本次工作不能得到生产源码的精确副本。

用户同时已有一套本地实现，但该实现使用新的 JWT、数据库、审计和 Impersonation 体系，结构偏复杂，没有沿用现有个人邮箱 MCP。用户明确要求不采用那套架构，而是在现有服务上做小范围扩展。

最终交付被定义为“供明日内网审核和手工合并的推断代码”，而不是声称已经恢复或测试了生产源码。

## 2. 从照片确认的现有结构

### `config.py`

照片显示存在 `OutlookConfig` dataclass，包含：

- `landid`
- `email`
- `password`
- `server`
- `autodiscover`
- `access_type`
- `from_env()`

`landid` 被理解为员工的唯一编号或域登录名。它主要用于 Exchange 登录，不是邮箱内容，也不是邮件 ID。

### `outlook_client.py`

照片显示：

- 使用 `exchangelib` 和 EWS；
- `_connect()` 创建 `Credentials`、`Configuration` 和 `Account`；
- `Account.primary_smtp_address` 使用 `self.config.email`；
- `access_type=DELEGATE`；
- 存在 Inbox、日历、搜索、邮件列表、按 ID 获取、已读/未读、草稿和回复方法；
- 原回复通过 `original_email.create_reply()` 执行 Exchange 原生回复；
- 使用扩展属性 `flag_status` 读取 Outlook 跟进标记。

### `mcpserver.py`

照片显示：

- 使用 FastMCP、Context 和 ToolResult；
- `initialize_outlook_client(headers)` 读取员工 Header；
- Header 中包含员工 landid、email 和加密密码；
- 密码解密后构造个人 `OutlookConfig`；
- 每次请求创建当前员工的 `OutlookClient`；
- MySQL 在 `todo_emails` 中查询关注联系人，不是邮箱白名单；
- 现有 `search_emails(query, limit)` 可能没有继续把 `limit` 传给客户端搜索。

## 3. 关键概念解释

### EWS 是什么

EWS 是 Exchange Web Services，不是“Exchange Web Server”。`exchangelib` 把 Python 方法转换成 EWS 请求，再通过内网 HTTPS Endpoint 与 Exchange 通信。

调用链被确认如下：

```text
Agent -> MCP Tool -> OutlookClient -> exchangelib -> EWS -> Exchange
```

### `Credentials` 是什么

`Credentials(username, password)` 只是打包“使用哪个账号登录 Exchange”的凭据。它本身不会产生权限，也不会选择目标邮箱。

### `Account` 是什么

`Account(primary_smtp_address=mailbox, ...)` 表示使用前面的登录身份打开哪个邮箱。Exchange 会检查登录身份是否对这个邮箱有权限。

### `email_id` 是什么

`email_id` 是一封邮件的 EWS Item ID，不是邮件正文。邮件正文通常在 `email.body`；整封邮件在 Python 中是 `Message` 对象。

### `mailbox` 是什么

`mailbox` 是邮件所属邮箱，例如 `user1@example.com`。应用白名单是多个 mailbox 的集合。后续代理操作必须同时携带 `mailbox + email_id`。

## 4. 对白名单的讨论与结论

用户最初不确定现有实现是数据库白名单还是环境变量白名单。照片确认 MySQL 只服务关注联系人，不承担邮箱授权。

最终决定：

- 新代理白名单使用环境变量 `OUTLOOK_DELEGATED_MAILBOXES`；
- 值由部署人员设置，程序不会从 Exchange 自动产生；
- `OutlookConfig.from_admin_env()` 读取并规范化；
- `OutlookClient.get_delegated_account()` 消费并校验；
- 全邮箱工具遍历这份白名单；
- 白名单为空允许服务启动。

白名单与 Exchange 权限被明确为两道独立门：

```text
MCP 应用白名单允许
        +
Exchange FullAccess 允许
        =
代理访问成功
```

## 5. 架构方案选择

讨论过“重新实现完整管理员系统”和“扩展现有 OutlookClient”两类思路。用户批准方案一：最小扩展现有结构。

结论：

- 现有个人工具保持不变；
- 新增缓存管理员客户端；
- 不引入数据库授权、JWT 或复杂审计；
- 不替换现有 `mcpserver.py`；
- 使用新的 `proxy_*` 和 `admin_*` 工具区分用途。

## 6. `self.account` 看起来相同，如何区分

用户提出：

```text
个人客户端 self.account = 当前员工邮箱
管理员客户端 self.account = 管理员邮箱
```

两边代码形式相同，区别来自构造客户端时传入的配置：

```text
个人 OutlookClient(config_from_headers)
管理员 OutlookClient(config_from_admin_env)
```

因此相同属性名表示“这个客户端实例的主邮箱”，不是全局唯一邮箱。管理员客户端还会额外缓存代理 Account。

## 7. `_connect()` 与 `_create_account()` 的确定结构

用户多次要求确认这两个方法是修改还是新增，以及是否同时保留。最终结论：

- `_connect()` 是现有方法，保留但缩短；
- `_create_account(mailbox)` 是新增方法；
- 原 `_connect()` 中 Credentials、Configuration 和 Account 创建代码移动到 `_create_account()`；
- `_connect()` 调用 `_create_account(self.config.email)`；
- `get_delegated_account(mailbox)` 调用 `_create_account(mailbox)`。

这样不会复制两套连接代码。

## 8. 代理范围与发件身份

用户希望 Agent 能操作管理员被授权的所有邮箱。经过确认，第一版能力包括：

- 列表和搜索；
- 读取详情；
- 获取普通文件附件；
- 标记已读或未读；
- 创建管理员草稿；
- 管理员发送新邮件；
- 针对代理邮件，由管理员邮箱发送回复。

明确不允许：

- 使用员工代理邮箱身份发件；
- Agent 传入任意 `from_mailbox`；
- Send As 员工邮箱；
- 删除、移动、转发或日历代理。

## 9. 代理回复方案

用户选择简化方案 B：

1. 根据 `source_mailbox + email_id` 读取原邮件；
2. 提取原发送者和主题；
3. 管理员邮箱发送一封主题为 `Re:` 的新邮件；
4. 不调用 `original.create_reply()`；
5. 不要求保留 Exchange 原生会话线程。

此方案复杂度低，且能保证所有对外回复来自固定管理员邮箱。

## 10. 全邮箱查询

用户确认增加全邮箱工具。最终规则：

- 单邮箱工具由 Agent 显式传 `mailbox`；
- 全邮箱工具读取环境变量白名单；
- 每个邮箱取得候选邮件；
- 统一按 `datetime_received` 全局倒序；
- `limit` 作用于最终合并总数；
- 一个邮箱失败不影响其他邮箱；
- 返回项保留所属 mailbox。

服务不会为了定位一个已知 `email_id` 再遍历所有邮箱。列表或搜索先返回 `(mailbox, email_id)`，详情工具直接使用这对值。

## 11. MCP 工具和返回结构

已确认工具：

- `proxy_list_emails`
- `proxy_list_all_emails`
- `proxy_search_emails`
- `proxy_search_all_emails`
- `proxy_get_email`
- `proxy_get_attachment`
- `proxy_mark_email`
- `admin_create_draft`
- `admin_send_email`
- `proxy_reply_email`

工具统一使用 `ToolResult`，同时提供人类可读 `content` 和机器可读 `structured_content`。

邮件摘要必须包含：

- `mailbox`
- `email_id`
- `internet_message_id`
- `subject`
- `sender`
- `datetime_received`
- `is_read`
- `importance`
- `has_attachments`
- `body_preview`

## 12. 错误与重试决策

已确认错误策略：

- 单邮箱业务错误返回稳定错误码；
- 聚合查询部分失败返回 `partial_success`；
- 所有邮箱失败返回 `ALL_MAILBOXES_FAILED`；
- 空白名单返回 `NO_DELEGATED_MAILBOXES`；
- 白名单外返回 `MAILBOX_NOT_ALLOWED`；
- Exchange 权限不足返回 `MAILBOX_ACCESS_DENIED`。

发送、回复和创建草稿不做应用层自动重试。原因是 Exchange 可能已经成功处理请求，只是在返回响应时网络中断；自动重试会制造重复邮件或草稿。此时返回 `SEND_STATUS_UNKNOWN`。

## 13. 交付方式决策

用户最终同意不再要求三份生产文件的完整照片，允许按照片和已确认逻辑生成推断版，也明确表示功能测试将在次日内网完成。

远端仓库确认：

```text
https://github.com/timeagent4-lang/exchage-mcp.git
```

为了不破坏该仓库当前复杂实现，用户选择：

- 使用远端审核分支 `codex/admin-proxy-review`；
- 在独立 `review/admin-proxy/before` 和 `after` 目录保存三文件；
- 不覆盖 `main`；
- 上传设计文档、详细注释、对话决策摘要和前后 diff；
- 不运行功能测试或连接内网 Exchange。

## 14. 尚需内网确认的推断点

- 三个原文件的真实路径和大小写；
- 密码解密函数的模块与函数名；
- 三个请求 Header 的精确名称；
- FastMCP、MCP、Python 和 `exchangelib` 真实版本；
- `ToolResult` 和二进制 EmbeddedResource 构造是否与内网版本一致；
- `NoVerifyHTTPAdapter` 是否仍是生产必须配置；
- Exchange 管理员账号与管理员发件邮箱的真实权限；
- 原项目是否还有统一日志、异常包装或收件人转换函数需要复用。

这些不确定项已经集中记录，不会在交付说明中被描述为已验证事实。

