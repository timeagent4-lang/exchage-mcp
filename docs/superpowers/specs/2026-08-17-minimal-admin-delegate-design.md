# 最小管理员代理访问设计

日期：2026-08-17  
状态：已确认，待实现

## 背景

当前工作区根目录的 `config.py`、`outlook_client.py` 和 `mcp_server.py` 是实际运行代码。此前仓库中的 Impersonation 实现过于复杂；新增分支里的 `review/admin-proxy/after` 只作为功能参考，并且与真实文件在文件名、配置项、解密函数、会议接口和 FastMCP 装饰器等细节上存在偏差，不能整文件覆盖。

Gateway 已完成调用者身份校验，并强制覆盖 `x-lanid`、`x-email` 等请求头，外部调用者不能伪造。因此 MCP 不重复实现登录、JWT 或用户数据库，只消费 Gateway 提供的可信身份。

这里的管理员身份分为两层：Gateway 管理员调用者可以由现有应用账号系统维护；Exchange 服务账户及邮箱必须真实存在于 AD/Exchange 中，不能通过应用数据库创建或授权。

## 目标

在保留现有个人邮箱和会议能力的前提下，以最小改动增加一套固定管理员账户能力：

1. 只有 Gateway 认证出的指定管理员身份能够调用 `proxy_*` 和 `admin_*` 工具。
2. Exchange 管理员账户使用 `DELEGATE`/FullAccess 权限访问被授权邮箱，不使用 Impersonation。
3. 管理员凭据只来自服务端环境变量，不接受请求传入的管理员密码。
4. 目标邮箱还必须出现在应用白名单中，避免访问 Exchange 权限范围之外或误配置产生的任意邮箱。
5. 实现完成并验证后，删除工作区内拉取的旧 Impersonation 实现和审核快照，避免版本混用。

## 非目标

- 不改造或重新实现 Gateway。
- 不增加 JWT、数据库、权限后台、审计平台或独立管理员服务。
- 不改动现有个人邮箱工具的身份来源、调用方式或返回格式。
- 不增加代理会议、删除邮件、移动邮件、转发邮件或冒充员工发信。
- 不把新增分支的三个文件整份替换到真实代码中。

## 信任边界与身份

系统中有两个相关但不同的身份：

- **调用者管理员身份**：由 Gateway 认证，MCP 从可信的 `x-lanid` 和 `x-email` 请求头读取。
- **Exchange 管理员账户**：由 MCP 服务端环境变量配置，用于建立 EWS `DELEGATE` 连接。

每个管理工具在访问 Exchange 前都执行同一个小型校验：请求头必须同时存在，去除首尾空白并按不区分大小写的方式匹配 `OUTLOOK_ADMIN_LANDID` 与 `OUTLOOK_ADMIN_EMAIL`。缺失或不匹配时立即拒绝，不初始化管理员 Outlook 客户端。

该设计依赖一个已确认的前提：Gateway 校验后强制覆盖这些请求头，外部请求不能自行保留或伪造它们。

## 配置

在现有配置上只增加以下服务端环境变量：

- `OUTLOOK_ADMIN_LANDID`：管理员域账号，同时也是允许调用管理工具的 `x-lanid`。
- `OUTLOOK_ADMIN_EMAIL`：管理员邮箱，同时也是允许调用管理工具的 `x-email`。
- `OUTLOOK_ADMIN_PASSWORD`：管理员 Exchange 密码。
- `OUTLOOK_DELEGATED_MAILBOXES`：逗号分隔的代理邮箱白名单。

Exchange 服务器继续遵循真实项目的配置方式，复用 `outlook_host`，并兼容现有 `OUTLOOK_SERVER`。管理员配置缺失时，仅管理工具返回配置错误，不能影响个人邮箱工具启动或使用。

真实环境现有的 `agent_host`、`ba_*`、`knowledge_*`、`ppt_*` 等变量属于其他 Agent 集成，不参与管理员邮箱鉴权，本次不修改其读取方式。根目录 `.env.example` 只保存脱敏模板；真实服务器上的 `.env` 由 `load_dotenv()` 加载且不得提交 Git。

`OutlookConfig.from_admin_env()` 负责读取、规范化并验证管理员配置：必填项不能为空；白名单邮箱转为小写并去重；管理员邮箱本身不作为代理目标。

## 代码改动

### `config.py`

- 保留现有 `OutlookConfig` 字段和个人账户创建方式。
- 增加代理邮箱白名单字段和 `from_admin_env()`。
- 不引入新的配置框架或文件。

### `outlook_client.py`

- 保留现有个人邮件和会议方法，包括真实的会议函数签名和 `Attendee(Mailbox(...))` 行为。
- 复用管理员 `Account`，通过 `Account(..., access_type=DELEGATE)` 为白名单中的目标邮箱创建并缓存代理账户。
- 增加最少的方法，覆盖列出、搜索、读取、附件、已读状态、管理员草稿、管理员发信和基于代理邮件生成管理员回复。
- 访问代理账户前统一校验邮箱白名单。
- `proxy_reply_email` 读取原邮件，但新邮件由固定管理员邮箱发出；不尝试 Send As 或冒充员工。

### `mcp_server.py`

- 保留所有现有工具、`decrypt_message_1`、`outlook_host`、7701 端口以及 `exclude_args=['ctx']` 约定。
- 增加一个管理员配置/客户端的惰性缓存，个人工具仍按现有请求身份创建客户端。
- 增加统一的管理员请求头校验，并在所有新增工具的第一步调用。
- 不记录密码、加密密码或完整请求头；顺带移除现有初始化路径中对 `x-encrypted-password` 的日志输出。
- 删除服务启动时遍历并打印全部环境变量的逻辑，防止现有 Agent Secret 和新增管理员密码进入日志。
- 管理员配置或 EWS 连接失败不能在模块导入时导致个人工具不可用。

## 新增工具范围

| 工具 | 行为 | 使用邮箱 |
|---|---|---|
| `proxy_list_emails` | 列出一个白名单邮箱的邮件 | 代理邮箱 |
| `proxy_list_all_emails` | 汇总全部白名单邮箱的邮件 | 代理邮箱 |
| `proxy_search_emails` | 搜索一个白名单邮箱 | 代理邮箱 |
| `proxy_search_all_emails` | 搜索全部白名单邮箱 | 代理邮箱 |
| `proxy_get_email` | 获取一封代理邮件 | 代理邮箱 |
| `proxy_get_attachment` | 获取普通文件附件 | 代理邮箱 |
| `proxy_mark_email` | 设置已读/未读 | 代理邮箱 |
| `admin_create_draft` | 创建草稿 | 固定管理员邮箱 |
| `admin_send_email` | 发送新邮件 | 固定管理员邮箱 |
| `proxy_reply_email` | 读取代理邮件并由管理员邮箱发送回复 | 读取代理邮箱，发送管理员邮箱 |

所有新增工具都保留 `ctx` 参数并通过 `exclude_args=['ctx']` 对模型隐藏。

## 数据流

1. 调用者登录 Gateway。
2. Gateway 校验身份、覆盖可信的 `x-lanid` 和 `x-email`，然后转发 MCP 请求。
3. 个人工具继续使用请求中的员工身份和加密密码，行为不变。
4. 管理工具比较可信请求头与服务端管理员配置。
5. 校验通过后，MCP 使用服务端管理员凭据建立或复用 `DELEGATE` 客户端。
6. 代理类工具再校验目标邮箱是否处于 `OUTLOOK_DELEGATED_MAILBOXES`，之后访问 Exchange。

## 错误处理

保持真实项目现有的 `ToolResult` 风格，不建立新的错误框架：

- 身份头缺失或身份不匹配：返回明确的无权限错误。
- 管理员环境变量缺失：返回管理员配置错误。
- 目标邮箱不在白名单：返回代理邮箱未授权错误。
- 邮件、附件不存在或 Exchange 调用失败：返回现有风格的执行失败信息，同时服务端日志记录必要上下文但不记录凭据。

## 测试与验收

实现采用测试先行，至少覆盖：

1. 管理员身份完全匹配时允许调用；缺少任一 Header 或任一值不匹配时拒绝。
2. 被拒绝时不会初始化管理员客户端或发起 EWS 调用。
3. 管理员配置正常读取，缺失必填项时仅管理路径失败。
4. 白名单规范化、去重，以及非白名单邮箱拒绝。
5. 管理员 OutlookClient 使用 `DELEGATE` 而非 Impersonation。
6. 每个新增 MCP 工具先通过管理员校验，并调用正确的 OutlookClient 方法。
7. 管理员草稿/发送来自固定管理员邮箱；代理回复不冒充目标员工。
8. 现有个人工具和会议接口仍可导入，新增工具继续隐藏 `ctx`。
9. Python 语法检查和新增单元测试通过。

本机测试使用假的 EWS 对象，不访问真实 Exchange，也不要求真实管理员密码。最终联调在真实服务器环境执行；当前本机是否具备完整 `llm`、`utils` 或 FastMCP 运行依赖不作为服务器联调结论。

真实服务器联调前必须由 AD/Exchange 管理员提供一个专用服务账户及邮箱，并为至少一个测试邮箱授予 FullAccess/Delegate 和 EWS 访问能力。该账户不需要组织级 Exchange 管理员角色；本方案不使用 Send As。服务器测试依次验证非管理员拒绝、非白名单拒绝、代理读取/搜索/附件/标记，以及固定管理员邮箱的草稿、发送和回复。

## 清理范围

完成代码和测试验证后，删除以下已确认的下载/审核产物：

- `exchage-mcp/`
- `exchage-mcp-main/`
- `exchage-mcp-main.zip`
- `exchage-mcp-codex-admin-proxy-review/`
- `exchage-mcp-admin-proxy-review.zip`

根目录真实源文件及为本实现新增的测试、设计和计划文档保留。
