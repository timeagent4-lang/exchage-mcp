# 邮件 MCP 实现状态

更新日期：2026-08-21

## 当前最终基线

- codex 使用自邮箱二次鉴权方案。
- Gateway 认证用户并覆盖可信 x-lanid。
- MCP 不接收用户 Exchange 密码。
- 服务器固定 Exchange 服务凭据只从环境变量读取。
- MCP 通过 OA/ESB 将 x-lanid 唯一解析为目标邮箱，忽略请求 x-email。
- 无代理邮箱白名单，无管理员例外，无跨邮箱入口。
- 用户不能通过工具参数选择 mailbox。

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
- mcp_server.py：统一从真实 FastMCP 请求读取可信 x-lanid。
- utils/lanid_email.py：查询 OA/ESB 并校验唯一 EmailAdr。
- archive/initial-photo-version：保留最初照片版三份源码，仅用于追溯。
- archive/lanid-email-lookup-photo-reconstruction.py：本次联系人查询照片还原文件。

## 当前自动化验证

- 完整 pytest：59 项。
- Python 编译检查覆盖 config.py、outlook_client.py、mcp_server.py。
- 工具发现必须精确等于 7 个。
- 运行代码中不允许出现 x-encrypted-password 或 OUTLOOK_DELEGATED_MAILBOXES。

## 上线前剩余验证

1. 通过 Gateway 使用用户 A 验证邮件、日程和草稿。
2. 通过 Gateway 使用用户 B 重复验证。
3. 确认 A、B 结果互不交叉。
4. 确认 Gateway 覆盖客户端伪造的 x-lanid，且伪造 x-email 不生效。
5. 确认用户网络无法直接访问 MCP 7701 端口。
6. 确认日志和请求中没有用户 Exchange 密码。

代码测试不能替代这组真实身份隔离验证。
