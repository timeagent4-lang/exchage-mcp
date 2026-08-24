# 邮件 MCP 当前实现说明

更新时间：2026-08-24

## 当前目标

邮件 MCP 保持现有 7 个工具名称不变。前端每次调用工具时，统一通过顶层 `params` 对象传入：

- `lanid`：用户 LANID；
- `user_name`：用户中文姓名；
- 当前工具需要的其他业务参数。

服务端使用 LANID 查询 OA 通讯录。只有查询结果唯一，并且返回记录中的 `LANIDCd1` 与请求 LANID 一致、`ChinNm1` 与请求中文姓名一致后，才读取 `EmailAdr` 并继续访问该用户的 Exchange 邮箱。

## 身份校验规则

1. `params.lanid` 和 `params.user_name` 都是必填非空字符串。
2. LANID 去除首尾空格和可选的 `DOMAIN\\` 前缀后，按不区分大小写比较。
3. 中文姓名只去除首尾空格，之后进行精确比较。
4. OA 查询无结果、多结果、缺少身份字段、LANID 不一致或中文姓名不一致时，立即拒绝请求。
5. 身份校验通过前，不创建 Exchange 配置，也不调用 Exchange。

## 安全边界

当前版本暂不开启 OAuth。LANID 与中文姓名的双字段比对只能确认“请求参数和 OA 记录一致”，不能证明调用者本人身份，因此：

- 仅允许在受控测试网络中使用；
- 应限制 MCP 端口的访问来源，不能直接暴露到公网；
- 不再使用 `x-lanid`、`x-email` 或密码请求头决定邮箱身份；
- 正式环境应在确认令牌签发方、验签方式、身份声明和 MCP 客户端 Bearer Token 能力后再开启 OAuth。

## 工具接口

工具总数固定为 7 个：

1. `list_emails`
2. `todo_emails`
3. `summary_yesterday`
4. `search_mail`
5. `create_mail_draft`
6. `create_meeting`
7. `list_meetings`

所有工具的顶层输入结构都只有一个 `params` 字段。`params` 中必须包含 `lanid` 和 `user_name`；其余字段由具体工具决定。

## 关键文件

- `mcp_server.py`：定义 7 个工具的 `params` 模型和工具入口。
- `utils/lanid_email.py`：查询 OA，并校验 `LANIDCd1`、`ChinNm1`、`EmailAdr`。
- `tests/test_mcp_self_mailbox.py`：验证工具参数、身份路由和错误处理。
- `tests/test_lanid_email.py`：验证 OA 身份匹配与不匹配场景。
- `tests/test_real_mcp_schema.py`：从真实 FastMCP 服务读取工具 schema。
- `scripts/verify_reproduction.py`：部署后检查工具数量和 `params` schema。

## 验收标准

- 真实 MCP schema 中每个工具的顶层参数只能是 `params`。
- 每个 `params` 对象都要求 `lanid` 和 `user_name`。
- OA 返回 LANID 和中文姓名均匹配时，使用 OA 返回邮箱访问 Exchange。
- LANID 或中文姓名任一不匹配时，在访问 Exchange 前拒绝请求。
- 工具参数和请求头中不接收邮箱账号或密码。
- 当前不启用 OAuth，测试环境对 MCP 端口实施网络访问限制。
