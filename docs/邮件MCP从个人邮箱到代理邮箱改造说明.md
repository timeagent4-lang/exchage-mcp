# 邮件 MCP 历史改造说明（已废弃）

更新日期：2026-08-21

> **状态：已被 2026-08-25 Params + OA 姓名校验方案取代。** 本文以下主体仅保留旧 `x-lanid` 请求头方案的演进记录，不得作为当前接入或部署依据。当前版本要求所有工具使用 `arguments.params`，其中 `lanid` 和 `name` 必填；MCP 只用 LANID 查询 OA，并把 OA `ChinNm1` 与显式姓名比较。当前接入说明见 `docs/邮件MCP前端接入示例.md`，安全边界见 `README.md`。

当前版本没有可信 Gateway/JWT 调用者认证；旧文中“Gateway 已认证且 `x-lanid` 可信”的描述不适用于本次发布，可靠身份来源留到下一版本。

## 1. 最终目标

最终方案不再提供管理员工具、代理工具、跨邮箱搜索或人工白名单。

系统继续对外提供最初版本的 7 个个人工具，但 Exchange 登录方式改为：

1. 用户先在智能体平台登录。
2. Gateway 完成身份认证，并覆盖写入可信 x-lanid。
3. MCP 只从当前 HTTP 请求读取该字段，不允许模型在工具参数中填写身份或邮箱。
4. MCP 使用服务器保存的固定 Exchange 服务账号凭据登录。
5. MCP 通过 OA/ESB 查询 x-lanid 唯一对应的邮箱；请求中的 x-email 被忽略。
6. 每个用户只能管理自己的邮件和日程，无管理员跨邮箱例外。

## 2. 最终调用链

    用户登录智能体平台
        ↓
    Gateway 验证用户身份
        ↓
    Gateway 覆盖 x-lanid
        ↓
    FastMCP 读取当前 HTTP 请求上下文
        ↓
    MCP 校验 x-lanid 并查询 OA/ESB
        ↓
    服务器固定 Exchange 凭据 + OA 返回的唯一 EmailAdr
        ↓
    Exchange DELEGATE 访问当前用户自己的邮箱

ctx: Context = None 只是 FastMCP 的上下文注入参数。真实 MCP 请求中 FastMCP 会注入 Context；等号后的 None 仅用于直接函数测试。x-lanid 不作为工具参数，避免模型或调用者自行指定别人的身份。

MCP 信任 Gateway，因此生产环境不能让用户绕过 Gateway 直接访问 7701 端口。Gateway 必须覆盖客户端自带的同名请求头。

## 3. 最终工具清单

MCP 最终只发现以下 7 个工具：

| 工具 | 功能范围 |
|---|---|
| list_emails | 查看当前登录用户邮件 |
| todo_emails | 提取当前登录用户邮件中的待办 |
| summary_yesterday | 总结当前登录用户最近一天邮件 |
| search_mail | 搜索当前登录用户邮件 |
| create_mail_draft | 在当前登录用户邮箱创建草稿 |
| create_meeting | 在当前登录用户日历创建会议草稿 |
| list_meetings | 查看当前登录用户日程 |

以下中间实现已经删除：

- 所有 proxy_ 工具；
- 所有 admin_ 工具；
- 跨全部代理邮箱查询；
- 任意 mailbox 工具参数；
- OUTLOOK_DELEGATED_MAILBOXES 人工白名单；
- 请求头 x-encrypted-password；
- 管理员身份特例和跨邮箱入口。

## 4. 身份与 Exchange 凭据

### 4.1 请求者身份

后台使用 Gateway 提供的 x-lanid 查询 OA/ESB。域前缀只在一个规范化函数中去除，OA 返回的唯一 EmailAdr 作为目标邮箱。缺少 x-lanid、联系人不唯一或邮箱无效时，MCP 在初始化 Exchange 客户端之前拒绝请求。

### 4.2 Exchange 登录凭据

Exchange/NTLM 仍然需要账号和密码。用户本人的密码不再经过浏览器、智能体、LLM 或 MCP 工具参数传递。

固定凭据只保存在服务器环境中：

    OUTLOOK_ADMIN_LANDID=
    OUTLOOK_ADMIN_PASSWORD=
    OUTLOOK_SERVER=

OUTLOOK_ADMIN_ 名称仅为兼容已经部署的环境变量，代码中不再存在管理员工具或管理员授权分支。

如果没有 OUTLOOK_SERVER，代码兼容读取原有 outlook_host。不得把真实账号、密码、邮箱、服务器地址或 Key 提交到 Git。

## 5. 文件改动

### config.py

- 删除硬编码账号、邮箱、密码和 Exchange 地址；
- 删除 from_admin_env、from_env 和代理邮箱白名单；
- 增加 from_service_env(target_email)；
- 固定服务凭据只从服务器环境读取；
- 请求目标只使用 x-lanid 查询得到的有效邮箱；
- OUTLOOK_ADMIN_EMAIL 不能覆盖请求目标。

### outlook_client.py

- 删除代理账户缓存和所有跨邮箱方法；
- 删除管理员草稿、管理员发送和管理员回复方法；
- 每次只创建一个 Account，目标是 OA 查询得到的当前用户邮箱；
- 凭据始终来自服务器固定服务账号；
- 保留个人邮件、草稿、会议和日程能力；
- 保留 HTMLBody 延迟导入兼容保护；
- Exchange 异常日志只记录异常类型，不记录异常正文或 traceback；
- 草稿和会议草稿保存结果明确返回 True/False。

### mcp_server.py

- 删除全部 proxy_、admin_ 和管理员校验代码；
- 删除密码解密和 x-encrypted-password；
- 使用 FastMCP 2.14.7 的 get_http_request() 读取真实请求；
- 不从普通 ctx 对象读取可伪造请求头；
- 所有 7 个工具统一经过相同身份和邮箱初始化路径；
- todo_emails 直接整理目标 mailbox 中的邮件，不再查询 LANID 或关注联系人数据库；
- 工具参数中没有 mailbox、LANID、邮箱身份或密码；
- 所有 Context 都保持精确类型 ctx: Context = None 并从模型参数中排除；
- 敏感输入和底层异常正文不写入日志。

### 测试

最终自动化测试文件：

    tests/test_config.py
    tests/test_outlook_personal.py
    tests/test_mcp_self_mailbox.py
    tests/conftest.py

旧的 tests/test_mcp_admin.py、tests/test_outlook_admin.py 已删除。

## 6. 中间代理版本说明

开发过程中曾完成并在测试服务器验证 19 个工具的管理员/代理版本，包括代理邮件、附件、日程、摘要和跨邮箱搜索。该版本帮助确认 Exchange 代理权限、FastMCP 请求头和真实环境依赖可用，但不满足最终“每人只能访问自己邮箱”的生产要求。

中间版本的功能截图只能作为开发过程记录，不能作为最终生产工具清单。最终生产合同以本文的 7 个工具为准。

最初照片版本三份源码仍保存在：

    archive/initial-photo-version/config.py
    archive/initial-photo-version/mcp_server.py
    archive/initial-photo-version/outlook_client.py

归档仅用于对比，不参与运行，也不能把其中的硬编码默认值复制回生产代码。

## 7. 验证结果与上线条件

本地自动化验证覆盖：

- 只发现 7 个工具；
- 所有工具隐藏并正确标注 FastMCP Context；
- 工具不接受邮箱选择或密码参数；
- 只使用可信 x-lanid 即可查询并初始化；
- 缺少可信身份时在 Exchange 初始化前拒绝；
- OA 返回的唯一 EmailAdr 决定 Exchange Account 的目标邮箱；
- 固定凭据来自服务器环境；
- OUTLOOK_ADMIN_EMAIL 不能覆盖请求邮箱；
- 个人草稿和会议草稿成功/失败状态正确；
- 敏感请求内容和异常正文不进入日志；
- 服务仍以 SSE 方式监听 0.0.0.0:7701。

当时本地完整测试为 59 项；当前版本测试数量以 `python -m pytest -q` 的实际全部通过结果为准。以下 Gateway 验收属于旧方案历史记录：

1. 用户 A 只能看到用户 A 的邮件和日程；
2. 用户 B 只能看到用户 B 的邮件和日程；
3. 两人的草稿分别只进入自己的邮箱；
4. 浏览器伪造 x-lanid 会被 Gateway 覆盖或拒绝，伪造 x-email 不生效；
5. 用户网络不能直接访问 MCP 的 7701 端口；
6. 请求与日志中没有用户 Exchange 密码。

只有以上隔离验证通过，才能确认生产身份边界成立。

## 8. 截图粘贴建议

可以保留以下脱敏截图：

- FastMCP 2.14.7、exchangelib 5.6.0 版本；
- 最终 7 个工具发现结果；
- 用户 A 邮件和日程调用成功；
- 用户 B 邮件和日程调用成功；
- 两个用户结果互不交叉；
- 缺少身份头或绕过 Gateway 请求被拒绝；
- 日志中没有密码、完整认证头和邮件正文。

截图必须遮盖邮箱、LANID、密码、服务器地址、API Key、邮件标题、正文、附件和日程内容。
