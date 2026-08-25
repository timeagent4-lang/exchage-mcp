# 任务目标、已知条件与验收标准

更新日期：2026-08-25

## 最终任务目标

使用一个在 Exchange 侧拥有代理权限的固定服务账号访问邮箱。本版本先实现显式请求者字段与 OA 联系人记录的一致性校验，并记录全部工具操作：

- 每次工具调用显式提供 `params.lanid` 和 `params.name`；
- 姓名与 OA 记录不一致时必须在访问 Exchange 前拒绝；
- 用户不向 MCP 传自己的 Exchange 密码；
- MCP 不允许调用者指定任意代理邮箱；
- 不维护人工邮箱白名单；
- 不提供管理员跨邮箱例外；
- 每次工具调用记录一条终态 JSON 审计。

当前版本没有可信 Gateway/JWT 调用者认证，因此不能仅凭 `lanid + name` 证明请求由本人发起。可信身份来源留到下一版本实现。

## 已确认设计

1. 七个工具的顶层公开参数统一为必填 `params`。
2. 每个 Params 必须包含去除首尾空白后非空的 `lanid` 和 `name`。
3. MCP 只把 `lanid` 放入 OA 请求的 `Body.LANIDCd`；`Body.ChinNm` 保持空字符串。
4. LANID 若带 DOMAIN\\ 前缀，只在 OA 查询入口去掉前缀；纯 LANID 保持不变。
5. OA 必须唯一返回一条联系人；其 `ChinNm1` 与显式 `name` 去除首尾空白后精确一致。
6. 姓名匹配后，目标邮箱只能取自同一 OA 记录的 `EmailAdr`。
7. Exchange/NTLM 登录仍使用保存在服务器环境中的固定服务账号凭据。
8. 固定服务账号在 Exchange 侧需要拥有目标邮箱的 DELEGATE 权限。
9. 最终只保留最初 7 个个人工具；proxy_、admin_、白名单和跨邮箱工具全部删除。
10. 每个 `tools/call` 向标准输出写一条单行 JSON 审计；搜索记录完整搜索词和 `limit`。
11. 当前参数校验不是可靠认证；Gateway/JWT 可信调用者身份来源延期到下一版本。

## 已知真实环境

- 真实测试 Python：3.12.13。
- FastMCP：2.14.7。
- MCP Python SDK：1.29.0。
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
- tool_params.py：七个工具的 Params 模型和请求者字段校验。
- utils/lanid_email.py：LANID 规范化、OA/ESB 请求、姓名和邮箱校验。
- utils/audit.py：单行 JSON 工具调用审计中间件。
- llm/：Anthropic-compatible 模型调用及提示词。
- utils/mysql.py：历史数据库适配，当前邮件 MCP 运行链路不使用。
- requirements.txt：锁定 Python 依赖。
- .env.example：不含秘密的配置模板。
- Dockerfile：容器复现入口。
- scripts/verify_reproduction.py：使用真实 FastMCP 注册表核对 7 个工具、顶层 `params` 和嵌套请求者字段。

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
- config.py、outlook_client.py、mcp_server.py、tool_params.py、utils/lanid_email.py、utils/audit.py 编译通过。
- 工具发现精确为 7 个。
- 所有工具顶层 Schema 只有必填 `params`，嵌套必填 `lanid` 和 `name`。
- 运行源码没有 x-encrypted-password、OUTLOOK_DELEGATED_MAILBOXES、proxy_ 或 admin_ 工具。

### 真实平台

- 用户 A 使用正确 LANID 和姓名可访问 OA 同一记录对应的邮件和日程。
- 用户 B 使用正确 LANID 和姓名可访问 OA 同一记录对应的邮件和日程。
- A、B 草稿分别只进入自己的邮箱。
- 任一用户传入与 OA `ChinNm1` 不一致的 `params.name` 时拒绝，且 Exchange 不被访问。
- OA 零条、多条、无效姓名或无效邮箱时拒绝。
- 每次成功、失败和拒绝调用均有且仅有一条终态 JSON 审计。
- 搜索审计包含完整搜索词；日志不包含邮件正文、草稿/会议内容、收件人原文、用户 Exchange 密码、Token 或底层异常正文。
- 在 Gateway/JWT 版本完成前，不把双用户参数测试表述为可靠调用者认证验收。

代码分支可以完整复现软件；真实 OA、Exchange、LLM、DNS 和网络授权属于外部系统，必须按本文件条件提供。可靠的 Gateway/JWT 调用者认证不属于本版本交付范围。
