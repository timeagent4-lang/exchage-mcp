# MCP 工具统一 Params 与 LANID 设计

## 目标

保留现有 7 个 MCP 工具及其业务行为，将每个工具的顶层输入统一为一个 `params` 对象，并要求每次调用都在 `params` 中传入 `lanid`。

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
    "lanid": "test-user01"
  }
}
```

各工具的 `params` 字段如下：

| 工具 | 必填字段 | 选填字段及默认值 |
|---|---|---|
| `list_emails` | `lanid` | 无 |
| `todo_emails` | `lanid` | 无 |
| `summary_yesterday` | `lanid` | `unread_only=false` |
| `search_mail` | `lanid`, `query` | `limit=10` |
| `create_mail_draft` | `lanid`, `subject`, `body` | `to_emails=""` |
| `create_meeting` | `lanid`, `subject`, `body`, `start_date` | `to_emails=""`, `end_date=null` |
| `list_meetings` | `lanid` | `num_days=10` |

每个工具使用独立的 Pydantic 参数模型。顶层 MCP Schema 只出现 `params (object)`，对象内部仍保留字段类型、必填项和默认值信息。

## 身份解析

MCP 不再从 HTTP 请求头读取 `x-lanid`。每个工具从 `params.lanid` 取得身份标识，传给现有 OA/ESB 联系人查询逻辑，解析出本次操作的目标邮箱，再使用服务器固定的 Exchange 凭据访问该邮箱。

每次工具调用都独立解析 `lanid`，不在 SSE 会话中缓存身份。空白 LANID 在进入业务逻辑前被参数模型拒绝；无法解析到唯一邮箱时继续返回固定的身份查询错误。

## 业务行为

除参数读取位置外，现有行为保持不变：邮件查询范围、数量限制、LLM 总结、草稿创建、会议创建和会议查询逻辑均不调整。多个邮箱继续使用英文分号分隔，时间继续按 `Asia/Shanghai` 处理；`create_meeting.start_date` 在 Schema 中改为明确必填，`end_date` 缺省时默认延后一小时。

## 兼容性

这是不兼容的输入 Schema 变更。旧调用方式和 `x-lanid` 请求头不再作为身份来源；所有调用方必须改为 `arguments.params`。本次不保留双写兼容层，避免请求头 LANID 与参数 LANID 不一致时产生身份歧义。

## 错误与返回

工具成功返回结构保持不变。参数缺失或类型错误由 MCP/Pydantic 参数校验返回；OA 身份查询、配置、上游超时和 Exchange 写入失败继续使用现有固定错误码及结果结构。

## 测试

自动化测试覆盖：

- 仍只暴露原有 7 个工具。
- 每个工具的顶层 Schema 只有 `params`。
- 每个 `params` 模型都要求非空 `lanid`。
- 各工具业务字段、默认值和类型与表格一致。
- 每次调用使用 `params.lanid` 解析目标邮箱，不读取请求头身份。
- 两个不同 LANID 分别路由到各自邮箱。
- 原有查询、草稿、会议、错误码和日志安全测试继续通过。

## 文档

README 和任务上下文同步修改为 `params.lanid` 身份模式，并明确当前调用方可直接指定 LANID。原有 Gateway 注入请求头的安全边界描述不再作为当前实现说明。
