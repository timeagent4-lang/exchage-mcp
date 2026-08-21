# 任务目标、已知条件与验收标准

更新日期：2026-08-21

## 最终任务目标

使用一个在 Exchange 侧拥有代理权限的固定服务账号访问邮箱，但在 MCP 侧进行二次身份隔离：

- 每个登录用户只能查看和管理自己的邮件、草稿、会议和日程；
- 用户不向 MCP 传自己的 Exchange 密码；
- MCP 不允许调用者指定任意代理邮箱；
- 不维护人工邮箱白名单；
- 不提供管理员跨邮箱例外。

## 已确认设计

1. 原有 Gateway 已完成用户登录认证。
2. Gateway 会向后端传当前登录用户的可信 x-lanid，不保证提供 x-email。
3. Gateway 必须覆盖客户端伪造的同名请求头。
4. MCP 将 x-lanid 传给 OA/ESB 联系人接口，并从唯一结果的 EmailAdr 得到目标邮箱。
5. x-lanid 若带 DOMAIN\\ 前缀，只在 OA 查询入口去掉前缀；纯 LANID 保持不变。
6. 客户端传入的 x-email 不参与目标邮箱选择。
7. Exchange/NTLM 登录仍需要账号密码。
8. 固定服务账号凭据保存在服务器环境，不来自用户请求。
9. 固定服务账号在 Exchange 侧需要拥有目标邮箱的 DELEGATE 权限。
10. 最终只保留最初 7 个个人工具。
11. 中间实现的 proxy_、admin_、白名单和跨邮箱工具全部删除。

## 已知真实环境

- 真实测试 Python：3.12.13。
- FastMCP：2.14.7。
- exchangelib：5.6.0。
- MCP 传输：SSE。
- 监听地址：0.0.0.0。
- 端口：7701。
- Exchange 地址以服务器 OUTLOOK_SERVER 为准，兼容原 outlook_host。
- 模型服务使用 Anthropic-compatible base URL。
- 模型名和 API Key 从服务器环境读取。
- 服务器固定 Exchange 凭据使用现有 OUTLOOK_ADMIN_LANDID、OUTLOOK_ADMIN_PASSWORD 变量名，仅为兼容旧部署。

## 运行文件

- config.py：服务凭据与请求目标配置。
- outlook_client.py：当前用户邮箱 Exchange 客户端。
- mcp_server.py：7 个 MCP 工具和身份入口。
- utils/lanid_email.py：LANID 规范化、OA/ESB 请求和唯一邮箱校验。
- llm/：Anthropic-compatible 模型调用及提示词。
- utils/mysql.py：历史数据库适配，当前邮件 MCP 运行链路不使用。
- requirements.txt：锁定 Python 依赖。
- .env.example：不含秘密的配置模板。
- Dockerfile：容器复现入口。
- scripts/verify_reproduction.py：使用真实 FastMCP 注册表核对 7 个工具及公开参数边界。

## 历史与参考

archive/initial-photo-version 保存最初照片版三份源码，只用于追溯，不能直接运行，也不能把其中的硬编码默认值复制回生产。

archive/lanid-email-lookup-photo-reconstruction.py 保存本次五张照片还原的 OA 联系人查询代码。照片未展示的真实常量已替换为环境变量占位，该文件不参与生产运行。

开发过程中曾验证 19 工具代理版本，证明 Exchange 代理权限和真实 FastMCP 请求头可用。该版本不满足最终每人只能访问自己邮箱的要求，已被最终 7 工具方案取代。

## 验收标准

### 代码分支

- 远端存在 codex 分支。
- 另一台机器能只检出 codex 分支。
- 分支包含源码、运行支持模块、依赖锁定、配置模板、任务条件和复现说明。

### 自动化

- python -m pytest -q 全部通过。
- config.py、outlook_client.py、mcp_server.py 编译通过。
- 工具发现精确为 7 个。
- 运行源码没有 x-encrypted-password、OUTLOOK_DELEGATED_MAILBOXES、proxy_ 或 admin_ 工具。

### 真实平台

- 用户 A 只能访问 A 的邮件和日程。
- 用户 B 只能访问 B 的邮件和日程。
- A、B 草稿分别只进入自己的邮箱。
- 伪造 x-lanid 被 Gateway 覆盖或拒绝。
- 伪造 x-email 不影响 OA 查询得到的目标邮箱。
- 用户网络不能直连 MCP 7701。
- 日志和请求中没有用户 Exchange 密码。

代码分支可以完整复现软件；真实 Exchange、Gateway、LLM、DNS 和网络授权属于外部系统，必须按本文件条件提供。
