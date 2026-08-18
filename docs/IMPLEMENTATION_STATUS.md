# 邮件 MCP 实现状态

更新日期：2026-08-18

## 当前最终基线

- main 使用自邮箱二次鉴权方案。
- Gateway 认证用户并覆盖可信 x-lanid、x-email。
- MCP 不接收用户 Exchange 密码。
- 服务器固定 Exchange 服务凭据只从环境变量读取。
- x-email 是每次请求唯一允许访问的邮箱。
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

- config.py：固定服务凭据 + 可信请求邮箱。
- outlook_client.py：只创建当前请求邮箱的 Account。
- mcp_server.py：统一从真实 FastMCP 请求读取身份。
- archive/initial-photo-version：保留最初照片版三份源码，仅用于追溯。

## 当前自动化验证

- 完整 pytest：30 项。
- Python 编译检查覆盖 config.py、outlook_client.py、mcp_server.py。
- 工具发现必须精确等于 7 个。
- 运行代码中不允许出现 x-encrypted-password 或 OUTLOOK_DELEGATED_MAILBOXES。

## 上线前剩余验证

1. 通过 Gateway 使用用户 A 验证邮件、日程和草稿。
2. 通过 Gateway 使用用户 B 重复验证。
3. 确认 A、B 结果互不交叉。
4. 确认 Gateway 覆盖客户端伪造的 x-email。
5. 确认用户网络无法直接访问 MCP 7701 端口。
6. 确认日志和请求中没有用户 Exchange 密码。

代码测试不能替代这组真实身份隔离验证。
