# MCP 工具统一 Params 与 LANID 设计

## 目标

保留现有 7 个 MCP 工具及其业务行为，将每个工具的顶层输入统一为一个 `params` 对象，并要求每次调用都在 `params` 中传入 `lanid` 和表示中文姓名的 `user_name`。本次不开启 OAuth 或其他传输层鉴权。

## 对外接口

工具名称保持不变：

1. `list_emails`
2. `todo_emails`
3. `summary_yesterday`
4. `search_mail`
5. `create_mail_draft`
6. `create_meeting`
7. `list_meetings`

所有工具只暴露一个顶层业务参数：

```json
{
  "params": {
    "lanid": "test-user01",
    "user_name": "张三"
  }
}
```

各工具的 `params` 字段如下：

| 工具 | 必填字段 | 选填字段及默认值 |
|---|---|---|
| `list_emails` | `lanid`, `user_name` | 无 |
| `todo_emails` | `lanid`, `user_name` | 无 |
| `summary_yesterday` | `lanid`, `user_name` | `unread_only=false` |
| `search_mail` | `lanid`, `user_name`, `query` | `limit=10` |
| `create_mail_draft` | `lanid`, `user_name`, `subject`, `body` | `to_emails=""` |
| `create_meeting` | `lanid`, `user_name`, `subject`, `body`, `start_date` | `to_emails=""`, `end_date=null` |
| `list_meetings` | `lanid`, `user_name` | `num_days=10` |

每个工具使用独立的 Pydantic 参数模型。顶层 MCP Schema 只出现 `params (object)`，对象内部仍保留字段类型、必填项和默认值信息。

## 身份解析

MCP 不再从 HTTP 请求头读取 `x-lanid`。每个工具从 `params.lanid` 和 `params.user_name` 取得调用者声明的身份。OA/ESB 按规范化后的 LANID 查询唯一联系人后，必须先校验返回的 `LANIDCd1` 与请求 LANID 一致，再校验返回的中文姓名 `ChinNm1` 与 `user_name` 一致，最后才接受 `EmailAdr` 作为目标邮箱并使用服务器固定的 Exchange 凭据访问。

LANID 比较前去除可选的 `DOMAIN\` 前缀、首尾空格，并按大小写不敏感比较；中文姓名只去除首尾空格后精确比较。每次工具调用都独立解析并校验这两个字段，不在 SSE 会话中缓存身份。空白 LANID 或中文姓名在进入业务逻辑前被参数模型拒绝；联系人不唯一、字段缺失或任一字段不一致时均返回固定的身份查询错误，并且不得初始化 Exchange 客户端。

## 业务行为

除参数读取位置外，现有行为保持不变：邮件查询范围、数量限制、LLM 总结、草稿创建、会议创建和会议查询逻辑均不调整。多个邮箱继续使用英文分号分隔，时间继续按 `Asia/Shanghai` 处理；`create_meeting.start_date` 在 Schema 中改为明确必填，`end_date` 缺省时默认延后一小时。

## 兼容性

这是不兼容的输入 Schema 变更。旧调用方式和 `x-lanid` 请求头不再作为身份来源；所有调用方必须改为 `arguments.params` 并同时传入 `lanid`、`user_name`。本次不保留双写兼容层，避免多套身份来源产生歧义。

## 错误与返回

工具成功返回结构保持不变。参数缺失或类型错误由 MCP/Pydantic 参数校验返回；OA 身份查询、配置、上游超时和 Exchange 写入失败继续使用现有固定错误码及结果结构。

## 测试

自动化测试覆盖：

- 仍只暴露原有 7 个工具。
- 每个工具的顶层 Schema 只有 `params`。
- 每个 `params` 模型都要求非空 `lanid` 和 `user_name`。
- 各工具业务字段、默认值和类型与表格一致。
- 每次调用使用 `params.lanid` 查询 OA，并同时校验 OA 的 `LANIDCd1` 与 `ChinNm1`，不读取请求头身份。
- LANID 或中文姓名不一致时拒绝，且不初始化 Exchange。
- 两组不同的 LANID 与中文姓名分别路由到各自邮箱。
- 原有查询、草稿、会议、错误码和日志安全测试继续通过。

## 文档

README 和任务上下文同步修改为 `params.lanid + params.user_name` 身份模式，并明确当前调用方直接声明 LANID 与中文姓名、服务端通过 OA 双字段校验。原有 Gateway 注入请求头的安全边界描述不再作为当前实现说明；OAuth 作为未来部署选项记录，但不在本次开启。
