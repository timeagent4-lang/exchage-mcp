# MCP 本人邮箱二次鉴权设计

> 本文是历史设计，已被 [LANID 邮箱解析需求与实现](../../LANID邮箱解析需求与实现.md) 取代。当前实现只信任 `x-lanid`，邮箱由 OA/ESB 查询获得，不再读取请求中的 `x-email`。

## 目标

以仓库保存的最初个人工具版本为代码基线。MCP 使用服务器保存的固定 Exchange 服务账号凭据连接 Exchange，但每个请求只能操作 Gateway 已认证身份对应的本人邮箱。普通请求不得指定或访问其他邮箱。

## 已确认前提

- Gateway 已完成用户登录认证。
- Gateway 会覆盖客户端自行提交的 `x-lanid`、`x-email`，并注入真实值。
- MCP 服务端口只接受 Gateway 转发的请求。
- 固定 Exchange 服务账号已由 Exchange 管理员授予所需邮箱权限。
- 不保留管理员跨邮箱例外。

## 非目标

- 不增加应用侧代理邮箱白名单。
- 不增加数据库、LDAP 或员工目录同步。
- 不实现新的 JWT、OAuth 或 Kerberos 认证流程。
- 不修改 Exchange 服务端的认证方式和权限配置。
- 不重构与本次权限边界无关的邮件、LLM 或数据库代码。
- 不保留或改造后续增加的 `proxy_*` 和 `admin_*` 工具。

## 信任边界

### 请求者身份

- `x-lanid` 是请求者的稳定身份字段。
- `x-email` 是请求者本人邮箱地址。
- 两个字段只能由 Gateway 注入。
- MCP 不读取 `x-encrypted-password`，也不接受其他用户密码字段。

### Exchange 身份

- Exchange 登录用户名和密码从服务器环境配置加载。
- 固定服务账号凭据只用于向 Exchange 认证，不代表请求者身份。
- 目标邮箱始终来自当前请求的可信 `x-email`。

## 授权规则

MCP 对每次工具调用执行以下顺序：

1. 读取当前 FastMCP HTTP 请求。
2. 提取并标准化 `x-lanid`、`x-email`。
3. 任一字段缺失时拒绝请求。
4. 将 `x-email` 固定为本次调用的唯一目标邮箱。
5. 使用服务器保存的固定服务账号凭据创建该目标邮箱的 Exchange `DELEGATE` Account。
6. 由 Exchange 判断固定服务账号是否具备目标邮箱权限。
7. 不允许工具参数覆盖目标邮箱。

授权关系为：

```text
Gateway 身份 x-lanid/x-email
        ↓
MCP 强制 target_mailbox = x-email
        ↓
固定服务账号登录 Exchange
        ↓
Exchange 校验目标邮箱代理权限
```

## 工具接口

最终只保留最初个人版本已有的 7 个 MCP 工具：

- `list_emails`
- `todo_emails`
- `summary_yesterday`
- `search_mail`
- `create_mail_draft`
- `create_meeting`
- `list_meetings`

这 7 个工具继续保留原名称与业务参数，但初始化 Exchange 客户端时不再读取请求密码。工具内部使用：

- 服务端固定账号的 LANID 和密码；
- 当前请求的 `x-email` 作为目标邮箱。

后续新增的全部 `proxy_*` 和 `admin_*` 工具、辅助函数、错误类型和测试均从运行版本中移除。最终 MCP 不提供跨邮箱搜索、任意邮箱参数或管理员例外。

草稿和会议创建继续调用最初个人工具的业务逻辑，目标邮箱固定为当前请求的 `x-email`。以用户本人身份发送或邀请仍受 Exchange `Send As` 或 `Send on Behalf` 权限约束；无权限时返回权限错误，不回退为固定服务账号发件。

## 配置变化

删除：

- `OUTLOOK_DELEGATED_MAILBOXES`
- `OutlookConfig.delegated_mailboxes`
- `MailboxNotAllowedError` 及其本地白名单判断
- Outlook 初始化链路中的 `x-encrypted-password`
- Outlook 初始化链路中的请求密码解密
- 所有 `proxy_*` 和 `admin_*` 工具注册及实现

保留：

- `OUTLOOK_ADMIN_LANDID`
- `OUTLOOK_ADMIN_EMAIL`
- `OUTLOOK_ADMIN_PASSWORD`
- `OUTLOOK_SERVER`

为保持最小改动，本次不重命名这些变量；它们在新流程中表示固定 Exchange 服务账号配置。

## 错误处理

- 身份头缺失：`IDENTITY_REQUIRED`
- 邮箱格式错误：`INVALID_MAILBOX`
- Exchange 无目标邮箱访问权限：`MAILBOX_ACCESS_DENIED`
- Exchange 无发送权限：`SEND_PERMISSION_DENIED`
- Exchange 连接失败：`EXCHANGE_ERROR`

响应和日志不得包含：

- 用户密码或历史 `x-encrypted-password`；
- 固定服务账号密码；
- 完整认证请求头；
- Exchange 原始异常正文；
- 不必要的邮件正文和附件内容。

## 涉及文件

- `archive/initial-photo-version/`：只作为最初个人版本的结构参考，不复制其中的硬编码默认值和敏感日志。
- `config.py`：恢复为最初个人版本的精简结构，改为从服务器环境读取固定服务账号配置，不保留代理白名单。
- `outlook_client.py`：恢复为最初个人版本的单目标 Account 结构，使用固定凭据访问当前请求的本人邮箱。
- `mcp_server.py`：恢复最初 7 个工具，统一提取可信身份并移除请求密码；删除全部代理和管理员工具。
- `.env.example`：删除白名单配置，说明固定服务账号用途。
- `tests/test_config.py`：覆盖固定服务账号配置。
- `tests/test_self_mailbox.py`：覆盖身份绑定、无密码请求、本人邮箱目标和最终工具集合。
- `tests/test_outlook_admin.py`、`tests/test_mcp_admin.py`：随代理和管理员实现一起删除。

## 测试标准

### 身份与越权

- 缺少 `x-lanid` 或 `x-email` 时拒绝。
- 请求中不提供 `x-encrypted-password` 时工具能够初始化。
- 即使请求携带 `x-encrypted-password`，代码也不读取该字段。
- 仅发现最初个人版本的 7 个工具，不发现任何 `proxy_*` 或 `admin_*` 工具。
- 所有公开工具的 schema 不包含 `mailbox` 参数。
- 模型无法要求工具访问另一个邮箱。
- 目标 Account 的邮箱始终等于当前请求的 `x-email`。

### Exchange 行为

- 固定服务账号有权限时，本人邮件和日程读取成功。
- 固定服务账号无权限时，返回统一权限错误。
- 草稿和邮件状态修改只作用于本人邮箱。
- 无 `Send As` 或 `Send on Behalf` 权限时不冒用固定服务账号发送。

### 回归

- 7 个个人工具仍能被 FastMCP 正常发现。
- 邮件列表、搜索、待办、摘要、草稿、会议创建和日程查询保持可用。
- LLM 摘要处理、现有数据库待办配置和错误脱敏保持不变。
- 完整 pytest、Python 编译检查和 `git diff --check` 通过。

## 部署要求

- 先确认 Gateway 会覆盖身份头，用户不能直连 MCP 端口。
- 服务器保留固定 Exchange 服务账号配置，不再配置邮箱白名单。
- 平台调用不再传递 `x-encrypted-password`。
- 先用两个不同用户验证各自只能读取本人邮箱，再验证跨邮箱请求在工具接口层无法表达。
- 发送类功能单独验证 Exchange 的 `Send As` 或 `Send on Behalf` 权限。

## 验收标准

- 请求者无需提交 Exchange 密码。
- 服务器只维护一套固定 Exchange 服务账号凭据。
- 应用侧不维护代理邮箱白名单。
- 普通用户只能操作 Gateway 身份对应的本人邮箱和日程。
- MCP 不存在可由普通调用者指定任意邮箱的公开工具参数。
- MCP 最终只暴露最初个人版本的 7 个工具。
- 不保留任何 `proxy_*`、`admin_*` 或管理员跨邮箱调用入口。
