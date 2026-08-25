# MCP Params、OA 姓名校验与调用审计设计

## 状态

本文记录 2026-08-25 已确认的本版本设计，并取代
`2026-08-24-tool-params-lanid-design.md` 作为后续实现依据。

本版本不实现 Gateway、JWT、OAuth 或其他密码学身份认证。调用者显式提供
LANID 和姓名，MCP 通过 OA 返回的联系人记录校验二者是否一致。该机制只能
证明输入字段与 OA 记录匹配，不能证明请求确实由该员工本人发起。

## 目标

- 保留现有七个邮件 MCP 工具及其业务行为。
- 每个工具的顶层业务参数统一为一个 `params` 对象。
- 每个 `params` 必须包含非空 `lanid` 和非空 `name`。
- OA 查询只使用 LANID；姓名只在 OA 返回后由 MCP 本地比较。
- 姓名校验成功后才允许创建 Exchange 客户端和访问邮箱。
- 使用 FastMCP `on_call_tool` 中间件统一审计全部工具调用。
- 每次工具调用向标准输出写一条单行 JSON 审计记录。
- 测试通过边界 mock 隔离外部系统，不为测试修改生产行为。

## 非目标

- 本版本不实现可信 Gateway 请求头、JWT、OAuth、mTLS 或登录会话认证。
- 不声称 `params.lanid + params.name` 是可靠身份认证。
- 不增加邮箱白名单、管理员工具或跨邮箱入口。
- 不改变 Exchange 固定服务账号、OA 地址或模型服务的配置方式。
- 不改变邮件、草稿、会议和摘要的既有业务语义。
- 不在生产代码中加入测试模式、假数据、默认秘密或环境探测分支。

## 对外工具接口

工具名称保持不变：

1. `list_emails`
2. `todo_emails`
3. `summary_yesterday`
4. `search_mail`
5. `create_mail_draft`
6. `create_meeting`
7. `list_meetings`

所有工具的顶层 Schema 只暴露 `params`。各 Params 字段如下：

| 工具 | 必填字段 | 选填字段及默认值 |
|---|---|---|
| `list_emails` | `lanid`, `name` | 无 |
| `todo_emails` | `lanid`, `name` | 无 |
| `summary_yesterday` | `lanid`, `name` | `unread_only=false` |
| `search_mail` | `lanid`, `name`, `query` | `limit=10` |
| `create_mail_draft` | `lanid`, `name`, `subject`, `body` | `to_emails=""` |
| `create_meeting` | `lanid`, `name`, `subject`, `body`, `start_date` | `to_emails=""`, `end_date=null` |
| `list_meetings` | `lanid`, `name` | `num_days=10` |

示例：

```json
{
  "name": "search_mail",
  "arguments": {
    "params": {
      "lanid": "user01",
      "name": "张三",
      "query": "项目验收",
      "limit": 10
    }
  }
}
```

每个工具使用独立的 Pydantic 参数模型，并复用包含 `lanid`、`name` 的公共
请求者模型。`lanid` 和 `name` 去除首尾空白后必须非空。

这是不兼容的 Schema 变更。旧顶层业务参数和 `x-lanid` 请求头不再作为身份
来源，不提供双写兼容路径。

## OA 查询与身份一致性校验

### 请求

`params.lanid` 兼容纯 LANID 和 `DOMAIN\\LANID`。去除可选域前缀后，OA
请求只将 LANID 写入 `Body.LANIDCd`。`params.name` 不发送给 OA。

```json
{
  "Body": {
    "EmlNm": "",
    "LANIDCd": "user01",
    "Email": "",
    "ChinNm": ""
  }
}
```

### 响应与比较

OA 必须返回一个列表且列表中恰好有一条联系人记录。MCP 从该记录读取：

- `ChinNm1`：OA 登记姓名；
- `EmailAdr`：目标邮箱。

校验顺序固定为：

1. 规范化并校验 `params.lanid`。
2. 仅用 LANID 查询 OA。
3. 要求 OA 唯一返回一条联系人。
4. 要求 `ChinNm1` 是非空字符串。
5. 将 `params.name` 与 `ChinNm1` 各自去除首尾空白后精确比较。
6. 要求 `EmailAdr` 是格式有效的单一邮箱。
7. 只有全部成功后，才使用 `EmailAdr` 创建 Exchange 客户端。

不进行大小写折叠、拼音转换、繁简转换或内部空白归一化。姓名缺失、空值、
类型错误或比较不一致都拒绝请求，并且不得初始化 Exchange 客户端。

身份解析结果使用明确的数据对象表达，例如：

```python
@dataclass(frozen=True)
class ResolvedIdentity:
    lanid: str
    requested_name: str
    oa_name: str
    email: str
```

## 组件边界

### Params 模型

独立模块保存七个 Pydantic Params 模型和公共请求者字段，负责公开 Schema、
必填项、类型、默认值和非空校验，不执行 OA 或 Exchange 网络调用。

### OA 身份解析器

`utils/lanid_email.py` 继续负责 OA 配置、请求体、响应结构和邮箱格式校验，
扩展为接收期望姓名并返回 `ResolvedIdentity`。它不读取 FastMCP 请求上下文，
不创建 Exchange 客户端，也不写业务审计记录。

### MCP 工具

`mcp_server.py` 中每个工具只接收自己的 `params` 和被排除在 Schema 外的
`ctx`。公共初始化函数先解析身份，再使用服务端固定 Exchange 凭据连接解析
出的邮箱。七个工具的业务查询和写入逻辑保持原样。

### 审计中间件

自定义 FastMCP `on_call_tool` 中间件包围每次 `tools/call`。中间件在调用前
生成事件 ID 和开始时间，在调用结束、返回固定失败结果或抛出异常后生成一条
终态审计记录。因此参数校验失败、身份拒绝、上游失败和成功调用都纳入审计。

## 错误处理

| 场景 | 对外处理 |
|---|---|
| `params`、`lanid` 或 `name` 缺失、为空或类型错误 | MCP/Pydantic 参数校验失败 |
| OA 返回零条或多条联系人 | `IDENTITY_LOOKUP_FAILED` |
| `ChinNm1` 缺失、为空或类型错误 | `IDENTITY_NAME_MISMATCH` |
| `params.name` 与 `ChinNm1` 不一致 | `IDENTITY_NAME_MISMATCH` |
| `EmailAdr` 缺失或格式错误 | `IDENTITY_LOOKUP_FAILED` |
| OA 超时 | `UPSTREAM_TIMEOUT` |
| OA 或 Exchange 其他异常 | 保留现有固定错误码映射 |
| 草稿或会议写入失败 | `EXCHANGE_WRITE_FAILED` |

姓名校验失败时，响应不得包含 OA 中实际登记的姓名、邮箱或原始异常正文。

## 审计日志

### 输出方式

审计使用独立 logger 和仅包含 `%(message)s` 的标准输出 Handler，关闭向根
logger 传播，确保每个审计事件是一行完整 JSON，而不是带普通日志前缀的文本。
JSON 使用 UTF-8/Unicode 可读形式输出。

### 公共字段

每条记录至少包含：

- `event_type="mcp_tool_audit"`
- `schema_version=1`
- `event_id`
- `timestamp`
- `tool`
- `lanid`
- `name`
- `identity_assurance`
- `status`
- `error_code`
- `duration_ms`
- `input_summary`
- 适用时的 `result_count`

本版本成功身份校验使用 `identity_assurance="oa_name_match"`。失败时使用明确
状态，例如 `oa_name_mismatch`、`oa_lookup_failed` 或 `not_verified`。日志和
文档不得把该值描述为真实用户认证。

### 工具参数摘要

- `list_emails`、`todo_emails`：记录工具名和请求者字段。
- `summary_yesterday`：记录 `unread_only`。
- `search_mail`：按确认要求记录完整 `query` 和 `limit`。
- `create_mail_draft`：记录标题长度、正文长度和收件人数。
- `create_meeting`：记录标题长度、正文长度、参会人数，以及是否提供开始和结束时间。
- `list_meetings`：记录 `num_days`。

搜索词属于业务数据。记录完整搜索词是本版本明确要求，部署方需要按包含敏感
信息的审计日志进行访问控制和留存管理。JSON 序列化必须转义换行和控制字符，
避免日志注入。

审计不得包含：

- 邮件标题或正文；
- 草稿标题或正文原文；
- 收件人、参会人邮箱原文；
- 会议标题或正文原文；
- 密码、API Key、Token 或完整请求头；
- OA、Exchange 或模型服务的原始异常正文。

## 测试策略与环境独立性

测试验证生产契约，但不得驱动生产代码增加测试专用行为。

- 单元测试在 `requests.post`、Exchange 客户端和 LLM 调用边界使用 monkeypatch
  或测试替身，不调用真实内网系统。
- 测试通过 monkeypatch 提供所需环境变量，不在生产代码中加入默认 OA 地址、
  默认 Exchange 凭据或测试密钥。
- 生产代码不得检查 `PYTEST_CURRENT_TEST`、测试模块是否已加载或其他测试环境
  标志来改变行为。
- 不增加仅为本机测试而存在的降级路径、放宽校验、假 OA 响应或假邮箱。
- 内网运行继续完全依赖真实环境变量、网络、OA 响应和 Exchange 权限。
- 如果本机测试替身与真实依赖接口不一致，应修正测试替身，而不是扭曲生产代码。

自动化测试覆盖：

- 七个工具顶层 Schema 只有 `params`。
- 所有 Params 要求非空 `lanid` 和 `name`。
- OA 请求只设置 `Body.LANIDCd`，`Body.ChinNm` 保持空字符串。
- `ChinNm1` 与显式 `params.name` 一致时返回解析身份。
- 姓名不一致、缺失、空值或类型错误时拒绝。
- 拒绝时没有创建 Exchange 客户端。
- OA 唯一联系人和邮箱格式校验继续有效。
- 七个工具成功与失败都产生可解析的单行 JSON 审计记录。
- 搜索审计记录完整 `query` 和 `limit`。
- 其他审计记录不泄露受保护的业务正文、秘密或底层异常。
- 原有邮件、草稿、会议、摘要和固定错误返回测试继续通过。

## 文件影响

- 新增 Params 模型模块：公共请求者字段和七个工具参数模型。
- 新增审计模块：FastMCP 中间件、参数摘要和 JSON logger。
- 修改 `utils/lanid_email.py`：返回邮箱和 OA 姓名，并执行姓名比较。
- 修改 `mcp_server.py`：接收 `params`、移除请求头身份读取、注册审计中间件。
- 修改 `tests/test_lanid_email.py`：覆盖 `ChinNm1` 校验及 OA 请求边界。
- 修改 `tests/test_mcp_self_mailbox.py`：覆盖新 Schema、路由、错误和审计。
- 修改 README、任务上下文和前端接入文档，使其与实际 Schema 一致。

不修改 `outlook_client.py` 的 Exchange 业务实现，除非测试证明现有接口无法在
不改变业务语义的前提下接收解析后的目标邮箱。

## 验收标准

- 七个工具均要求 `params.lanid` 和 `params.name`。
- OA 请求只按 LANID 查询。
- OA 返回姓名与显式姓名不一致时，Exchange 完全不被访问。
- 校验成功时只访问 OA 返回 `EmailAdr` 对应的邮箱。
- 每次工具调用都产生一条单行 JSON 审计记录。
- 搜索日志包含完整搜索词，其他受保护业务内容不进入审计。
- 运行代码不存在测试专用分支、硬编码测试配置或为通过测试放宽的校验。
- 本地自动化验证通过，真实内网验收仍以真实 OA、Exchange、模型服务和容器
  日志环境为准。
