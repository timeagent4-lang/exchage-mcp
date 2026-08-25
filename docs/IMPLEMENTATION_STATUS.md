# 邮件 MCP 实现状态

更新日期：2026-08-25

## 当前最终基线

- codex 使用显式 Params 与 OA 联系人记录一致性校验方案。
- 每个工具的 `params` 必填 `lanid` 和 `name`。
- MCP 不接收用户 Exchange 密码。
- 服务器固定 Exchange 服务凭据只从环境变量读取。
- MCP 只用 `lanid` 查询 OA/ESB；OA `ChinNm1` 与显式 `name` 精确匹配后，才使用同一记录的 `EmailAdr`。
- 无代理邮箱白名单，无管理员例外，无跨邮箱入口。
- 用户不能通过工具参数选择 mailbox。
- 每次工具调用输出一条终态单行 JSON 审计；搜索审计记录完整搜索词。
- 当前没有可靠 Gateway/JWT 调用者认证，字段匹配不能证明请求由本人发起。

## 当前工具

只注册 7 个原始个人工具：

1. list_emails
2. todo_emails
3. summary_yesterday
4. search_mail
5. create_mail_draft
6. create_meeting
7. list_meetings

所有 proxy_ 和 admin_ 工具已经删除。

## 当前代码状态

- config.py：固定服务凭据 + 已解析目标邮箱。
- outlook_client.py：只创建当前请求邮箱的 Account。
- tool_params.py：统一七个工具的 Params Schema。
- mcp_server.py：从显式 Params 解析身份，注册工具审计中间件及 FastMCP 早退审计补漏。
- utils/lanid_email.py：只按 LANID 查询 OA/ESB，并校验 `ChinNm1` 和 `EmailAdr`。
- utils/audit.py：安全摘要、单行 JSON 审计，以及 task/协议早退调用的低层补漏。
- archive/initial-photo-version：保留最初照片版三份源码，仅用于追溯。
- archive/lanid-email-lookup-photo-reconstruction.py：本次联系人查询照片还原文件。

## 当前自动化验证

- 完整 pytest：全部通过。
- Python 编译检查覆盖 config.py、outlook_client.py、mcp_server.py、tool_params.py、utils/lanid_email.py、utils/audit.py。
- 工具发现必须精确等于 7 个。
- 每个工具顶层 Schema 只有必填 `params`，嵌套必填 `lanid` 和 `name`。
- 运行代码中不允许出现 x-encrypted-password 或 OUTLOOK_DELEGATED_MAILBOXES。

## 上线前剩余验证

1. 使用用户 A 的正确 `lanid/name` 验证邮件、日程和草稿。
2. 使用用户 B 的正确 `lanid/name` 重复验证，并确认结果互不交叉。
3. 分别传入错误姓名，确认返回 `IDENTITY_NAME_MISMATCH` 且 Exchange 未被访问。
4. 验证 OA 零条、多条、无效姓名或邮箱时拒绝。
5. 验证每个工具调用只有一条终态 JSON 审计，搜索日志包含完整搜索词。
6. 确认日志不含邮件正文、草稿/会议内容、收件人原文、密码、Token、完整请求头或底层异常正文。
7. 下一版本再验收 Gateway/JWT 作为可信调用者身份来源，并阻止绕过入口直连 MCP。

代码测试不能替代这组真实 OA、Exchange 和审计验证，也不能替代下一版本的可靠认证验收。
