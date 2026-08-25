# 邮件 MCP 前端接入示例

## 1. 文档用途

本文档用于指导智能体平台和前端接入邮件 MCP。

当前实现使用服务器中的固定 Exchange 服务凭据连接 Exchange。调用方在每次工具调用的 `params` 中显式传入请求者 `lanid` 和 `name`；MCP 只用 LANID 查询 OA，再把 OA 返回的 `ChinNm1` 与显式姓名比较。姓名匹配后，目标邮箱只能取自同一条 OA 记录的 `EmailAdr`。

前端不传用户 Exchange 密码，也不能指定任意邮箱。

> 当前版本没有可信 Gateway/JWT 调用者认证。`lanid + name` 与 OA 字段一致只能证明参数组合存在，不能证明请求由本人发起；可信调用者身份来源留到下一版本。

## 2. MCP 连接信息

| 配置项 | 值 |
|---|---|
| 传输方式 | SSE |
| MCP 地址 | `http://10.192.68.219:7710/sse` |
| 容器内端口 | `7701` |
| 宿主机端口 | `7710` |

`/sse` 是 MCP 长连接入口，不是普通 REST 接口。前端不应直接向 `/sse` POST 工具参数，应由智能体平台或 MCP 客户端管理 SSE 会话和工具调用。

## 3. 请求者字段与 OA 校验

### 3.1 当前链路

```text
调用方在 arguments.params 显式提供 lanid 和 name
  → MCP 仅把去除域前缀的 lanid 放入 OA Body.LANIDCd
  → OA 必须唯一返回一条联系人记录
  → MCP 比较 params.name 与 OA ChinNm1
  → 姓名匹配后读取同一记录的 EmailAdr
  → MCP 使用固定服务凭据访问该邮箱
```

OA 请求中的 `Body.ChinNm` 保持空字符串，`params.name` 不发送给 OA。两侧姓名只去除首尾空白后精确比较，不做拼音、繁简、大小写或内部空白归一化。

### 3.2 所有工具必填的请求者字段

| 参数 | 类型 | 说明 |
|---|---|---|
| `params.lanid` | string | 请求者 LANID；允许 `user01` 或 `DOMAIN\user01` |
| `params.name` | string | 请求者姓名；必须与 OA `ChinNm1` 精确一致 |

### 3.3 禁止由前端提供的字段

工具参数和自定义请求头中都不应包含：

```text
目标邮箱 email
mailbox
Exchange 账号
Exchange 密码
管理员账号
代理邮箱白名单
```

## 4. MCP 工具参数示例

以下 JSON 表示逻辑上的 MCP `call_tool` 调用内容。每个工具的顶层 `arguments` 只有 `params`；具体 SDK 调用方式以智能体平台为准。

### 4.1 `list_emails`：查询最近邮件

```json
{
  "name": "list_emails",
  "arguments": {
    "params": {
      "lanid": "user001",
      "name": "张三"
    }
  }
}
```

### 4.2 `todo_emails`：提取待办邮件

```json
{
  "name": "todo_emails",
  "arguments": {
    "params": {
      "lanid": "user001",
      "name": "张三"
    }
  }
}
```

### 4.3 `summary_yesterday`：总结最近一天邮件

```json
{
  "name": "summary_yesterday",
  "arguments": {
    "params": {
      "lanid": "user001",
      "name": "张三",
      "unread_only": false
    }
  }
}
```

`unread_only` 默认为 `false`；设置为 `true` 时只总结未读邮件。

### 4.4 `search_mail`：搜索邮件

```json
{
  "name": "search_mail",
  "arguments": {
    "params": {
      "lanid": "user001",
      "name": "张三",
      "query": "项目验收",
      "limit": 10
    }
  }
}
```

| 参数 | 类型 | 说明 |
|---|---|---|
| `params.query` | string | 搜索词，必填；会完整写入受控审计日志 |
| `params.limit` | integer | 最大返回数，默认为 `10` |

### 4.5 `create_mail_draft`：创建邮件草稿

```json
{
  "name": "create_mail_draft",
  "arguments": {
    "params": {
      "lanid": "user001",
      "name": "张三",
      "subject": "会议资料",
      "body": "请查收会议资料。",
      "to_emails": "user1@example.com;user2@example.com"
    }
  }
}
```

| 参数 | 类型 | 说明 |
|---|---|---|
| `params.subject` | string | 邮件标题，必填 |
| `params.body` | string | 邮件正文，必填 |
| `params.to_emails` | string | 收件人；多个地址用英文分号分隔，默认空字符串 |

该工具只在通过 OA 校验的邮箱草稿箱中创建草稿，不直接发送邮件。

### 4.6 `create_meeting`：创建并发送会议邀请

```json
{
  "name": "create_meeting",
  "arguments": {
    "params": {
      "lanid": "user001",
      "name": "张三",
      "subject": "项目沟通会",
      "body": "讨论项目当前进度。",
      "to_emails": "user1@example.com;user2@example.com",
      "start_date": "2026-08-25 14:30",
      "end_date": "2026-08-25 15:30"
    }
  }
}
```

| 参数 | 类型 | 说明 |
|---|---|---|
| `params.subject` | string | 会议主题，必填 |
| `params.body` | string | 会议内容，必填 |
| `params.to_emails` | string | 参会人；多个地址用英文分号分隔 |
| `params.start_date` | string | 开始时间，必填，建议格式 `YYYY-MM-DD HH:mm` |
| `params.end_date` | string 或 null | 结束时间；不传时默认为开始后一小时 |

时间按当前部署约定使用上海时区。结束时间必须晚于开始时间。

### 4.7 `list_meetings`：查询日程

```json
{
  "name": "list_meetings",
  "arguments": {
    "params": {
      "lanid": "user001",
      "name": "张三",
      "num_days": 10
    }
  }
}
```

`params.num_days` 表示从当前时间起查询的天数，默认为 `10`。

## 5. 成功返回示例

### 5.1 邮件列表

```json
{
  "content": [
    {
      "type": "text",
      "text": "list_emails 执行成功"
    }
  ],
  "structuredContent": {
    "results": [
      {
        "subject": "邮件标题",
        "sender": "sender@example.com",
        "datetime_received": "2026-08-24 10:30",
        "body": "邮件正文",
        "is_read": true
      }
    ]
  }
}
```

邮箱中没有符合条件的邮件时，`results` 可以是空数组；空数组不等于调用失败。摘要和待办工具的 `results` 是字符串。写入成功时返回例如：

```json
{
  "content": [
    {
      "type": "text",
      "text": "create_mail_draft 执行成功"
    }
  ]
}
```

## 6. 失败返回示例

姓名不一致时：

```json
{
  "content": [
    {
      "type": "text",
      "text": "list_emails 执行失败"
    }
  ],
  "structuredContent": {
    "ok": false,
    "error_code": "IDENTITY_NAME_MISMATCH",
    "results": null
  }
}
```

前端应以 `structuredContent.ok === false` 判断失败，不得只根据 `results` 是否为空判断。

| `error_code` | 建议前端文案 |
|---|---|
| `IDENTITY_NAME_MISMATCH` | 请求者姓名与 OA 记录不一致 |
| `IDENTITY_LOOKUP_FAILED` | 无法唯一查询请求者 OA 邮箱信息 |
| `CONFIG_ERROR` | 邮件服务配置异常，请联系管理员 |
| `UPSTREAM_TIMEOUT` | 邮件服务响应超时，请稍后重试 |
| `UPSTREAM_ERROR` | 邮件服务暂时不可用 |
| `INVALID_MEETING_TIME` | 会议时间格式不正确 |
| `EXCHANGE_WRITE_FAILED` | 草稿或会议创建失败 |

未知错误码统一显示“邮件服务暂时不可用，请稍后重试”。前端不应显示底层异常正文、堆栈、Exchange 凭据或 OA 接口配置。

## 7. 前端返回处理伪代码

```javascript
const response = await mcpClient.callTool({
  name: "search_mail",
  arguments: {
    params: {
      lanid: currentUser.lanid,
      name: currentUser.name,
      query: "项目验收",
      limit: 10,
    },
  },
});

const structured = response.structuredContent ?? {};

if (structured.ok === false) {
  showError(mapErrorCode(structured.error_code));
} else {
  renderMailList(structured.results ?? []);
}
```

`mcpClient.callTool` 仅为示意名称；请使用智能体平台实际提供的 MCP 调用 API。

## 8. 审计日志

每次 `tools/call` 向标准输出写一条终态单行 JSON。成功示例：

```json
{"event_type":"mcp_tool_audit","schema_version":1,"event_id":"示例事件ID","timestamp":"2026-08-25T10:00:00+00:00","tool":"search_mail","lanid":"user001","name":"张三","identity_assurance":"oa_name_match","status":"success","error_code":null,"duration_ms":25,"input_summary":{"query":"项目验收","limit":10},"result_count":2}
```

姓名不一致示例：

```json
{"event_type":"mcp_tool_audit","schema_version":1,"event_id":"示例事件ID","timestamp":"2026-08-25T10:01:00+00:00","tool":"list_emails","lanid":"user001","name":"错误姓名","identity_assurance":"oa_name_mismatch","status":"rejected","error_code":"IDENTITY_NAME_MISMATCH","duration_ms":8,"input_summary":{}}
```

搜索审计记录完整 `query` 和 `limit`。其他工具只记录安全摘要，例如标题/正文长度、收件人或参会人数、是否提供时间。审计不记录邮件正文、草稿或会议内容原文、收件人地址原文、密码、API Key、Token、完整请求头、OA/Exchange 原始响应或底层异常正文。

## 9. 联调验收清单

### 9.1 连通性与 Schema

- 平台服务器可访问 `10.192.68.219:7710`，SSE 连接可建立。
- 平台精确发现 7 个工具。
- 每个工具顶层参数只有必填 `params`，嵌套必填 `lanid` 和 `name`。
- 会议工具名为源码真实名称 `create_meeting`。

### 9.2 OA 姓名与邮箱边界

- 正确 `lanid/name` 时，访问同一 OA 记录 `EmailAdr` 对应的邮箱。
- 错误、缺失或无效姓名返回 `IDENTITY_NAME_MISMATCH`，且 Exchange 未被访问。
- OA 零条、多条或无效邮箱时返回身份查询失败，且不回退到请求邮箱或管理员邮箱。
- OA 请求只有 `Body.LANIDCd` 有查询值，`Body.ChinNm` 为空。

### 9.3 双用户业务验证

- 用户 A、B 分别使用各自正确 `lanid/name`，邮件、日程和草稿结果互不交叉。
- 前端和工具参数都不能指定对方邮箱。
- 这组测试验证 OA 路由和业务隔离，不等同于可靠调用者认证。

### 9.4 日志

- 每次成功、失败或拒绝调用都只有一条终态 JSON 审计。
- 搜索审计包含完整搜索词。
- 日志不包含邮件正文、草稿/会议内容、收件人地址原文、密码、Token、完整请求头或底层异常正文。

## 10. 实现基准与技术路径确认规则

### 10.1 原始个人 7 工具版本的定位

项目最开始的“个人 7 工具”版本不是方案草稿，而是已经实现并运行过的 MCP。它是以下内容的参考基准：

- 7 个人工具的原始职责和业务语义；
- Exchange 邮件、草稿、会议和日程的原始调用方式；
- 工具业务参数的原始定义；
- 时间解析、收件人分隔和返回数据的原始处理方式；
- 其他本次改造没有明确要求变更的既有行为。

本次改造只替换身份、参数封装和审计链路，不代表可以任意重写原有 7 个工具的业务逻辑。

### 10.2 当前内网版本的定位

当前内网容器中的代码是本次发布基线，用于确定：

- 当前实际发布的源码；
- `params.lanid/name → OA ChinNm1/EmailAdr → Exchange` 一致性校验链路；
- 当前环境变量名、容器启动方式和端口映射；
- 当前平台实际发现到的工具名和 JSON Schema。

### 10.3 出现不确定项时的处理顺序

1. 先查看当前内网容器中正在发布的真实源码和工具 Schema。
2. 如果当前代码的技术路径不完整、有疑问，或无法确定原有业务行为，必须直接参考最开始的个人 7 工具实现。
3. 不能根据推测、照片中的局部代码或已过时的中间方案自行发明新路径。
4. 如果当前内网版本与原始个人 7 工具版本存在差异，必须先向项目负责人说明差异位置、两个版本各自行为、影响和建议。
5. 在差异未被确认前，不得擅自删除、改名或重写原有工具。

### 10.4 不应恢复的旧行为

参考原始个人 7 工具版本时，只参考已有工具的业务实现，不得恢复：

- 从前端请求中接收用户 Exchange 密码；
- 使用请求中的邮箱决定目标邮箱；
- 允许工具参数直接指定 `mailbox`；
- 恢复 `proxy_`、`admin_` 或人工邮箱白名单；
- 恢复任意跨用户邮箱访问入口。

可信 Gateway/JWT 作为调用者身份来源属于下一版本，不应在本版本通过隐式请求头或宽松默认值临时模拟。
