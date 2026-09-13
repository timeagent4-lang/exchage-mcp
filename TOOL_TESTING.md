# 工具扩展与联调说明

本版基于 `codex-params-oa-name-audit`，仅扩展工具及对应逻辑。固定公邮凭据、DELEGATE、OA 工号/姓名校验、依赖版本、SSE 启动方式保持不变。没有新增异步改造、线程池或跨请求邮件缓存。

自动化验证全部离线，替换 OA/Exchange 调用边界，使用已安装的 exchangelib 5.6.0 构造和序列化真实 SDK 对象。实际内网权限、Exchange 索引、代理发送结果由部署方联调确认。

## 调用格式

每次工具调用仍需 `arguments.params.lanid`、`arguments.params.name`，下文表格只列业务字段。员工邮箱始终取 OA 校验后的 EmailAdr，不能另传 mailbox/email/password。

```json
{
  "name": "search_mail",
  "arguments": {
    "params": {
      "lanid": "员工工号",
      "name": "员工姓名",
      "aqs": "subject:联调",
      "folder": "inbox",
      "limit": 10
    }
  }
}
```

## 邮件读取与搜索

| 工具 | 业务参数示例 | 核对结果 |
| --- | --- | --- |
| `list_emails` | `{}` | 最近七天最多五封，原有结果字段保留，增加 id |
| `list_folders` | `{}` | 仅 inbox、drafts、sent，含 ID、显示名、总数、未读数 |
| `search_mail` | `{"query":"联调","folder":"inbox","limit":10}` | query 仍是主题关键词 |
| `search_mail` | `{"aqs":"body:预算","folder":"sent","offset":0,"limit":10}` | AQS 在指定本人文件夹内执行，依赖 Exchange 索引/语法 |
| `get_message` | `{"message_id":"邮件ID","clean_body":true}` | 正文、From、Sender、收件人、抄送、附件元数据等 |
| `get_thread` | `{"message_id":"邮件ID","limit":20}` | 按 conversation ID 合并本人 Inbox/Sent 会话，不以主题猜测 |
| `get_attachment` | `{"message_id":"邮件ID"}` | 列出附件 ID 和元数据 |
| `get_attachment` | `{"message_id":"邮件ID","attachment_id":"附件ID","mode":"text"}` | 返回支持的文本或明确的类型/大小/编码说明 |
| `get_mailbox_overview` | `{"limit":5}` | 收件箱计数和最近未读邮件，不调用 LLM |

search_mail 另支持 `since`（包含）、`until`（不包含）、`is_unread`、`has_attachments`、`include_body`。收件箱按接收时间、已发送按发送时间、草稿按创建时间筛选和排序。时间无时区时按 Asia/Shanghai；支持带偏移 ISO 时间。

`aqs` 不能与非空 `query` 或上述时间/未读/附件筛选混用；可与 folder、分页和 include_body 组合。不要把 AQS 写入 query。搜索和会话 limit 最大 50；返回 `next_offset`，为 null 表示没有下一页。邮件同时变化时，基于 offset 的分页不是快照。

get_message 正文默认最多 10,000 字符；`max_body_chars` 最大 100,000，`body_offset` 非负，可按 `next_body_offset` 继续。搜索/会话正文也会返回截断标记。`clean_body=true` 提取 HTML 文本。普通列表保持原有正文展示约定。

附件基础版支持 TXT/CSV/TSV/LOG/MD/JSON/XML 等文本及相应文本 MIME 类型。读取前检查大小，流式读取时再检查实际文件字节，最多 5 MiB；解码支持 UTF-8、带 BOM 的 UTF-16 和 GB18030，输出最多 20,000 字符。超过输出上限返回 `truncated=true`。字节上限指附件内容，不包含 SOAP/Base64 开销。PDF、Word、Excel、图片及嵌套邮件仅列元数据；不解析正文，不返回服务器路径，不落盘，不提供上传或下载工具。

## 草稿和邮件修改

| 工具 | 业务参数示例 | 行为 |
| --- | --- | --- |
| `create_mail_draft` | `{"subject":"联调","body":"正文","to_emails":"a@example.com;b@example.com"}` | 仅存入员工草稿箱，返回草稿 ID |
| `create_mail_draft` | `{"mode":"reply","reply_to":"原邮件ID","body":"回复正文"}` | 回复草稿，优先 Reply-To，否则原邮件 From |
| `create_mail_draft` | `{"mode":"reply_all","reply_to":"原邮件ID","body":"回复正文"}` | 全部回复，去重/排除员工自身，不自动复制原 Bcc |
| `create_mail_draft` | `{"mode":"forward","reply_to":"原邮件ID","body":"转发说明","to_emails":"a@example.com"}` | 转发草稿 |
| `update_draft` | `{"draft_id":"草稿ID","body":"新正文","cc_emails":"a@example.com"}` | 只修改传入的字段，返回新 changekey |
| `send_draft` | `{"draft_id":"草稿ID"}` | 预览后确认，按 Send on Behalf 发送，显式保存副本到员工 Sent |
| `delete_draft` | `{"draft_id":"草稿ID"}` | 预览后普通删除至 Deleted Items |
| `update_messages` | `{"ids":["邮件ID"],"set_read":true,"categories_add":["跟进"],"categories_remove":["旧分类"]}` | 修改已读/分类，逐封返回结果 |
| `move_messages` | `{"ids":["邮件ID"],"to_folder":"sent"}` | 仅 Inbox/Sent 间移动普通邮件，返回 new_id；不改变草稿/发送状态 |
| `delete_messages` | `{"ids":["邮件ID"]}` | 预览后普通删除，逐封返回结果 |

收件人字段为地址字符串，以分号或逗号分隔；新建和更新支持 to_emails、cc_emails、bcc_emails。更新时省略字段表示不修改，空字符串表示清空，空列表不是地址字符串。创建回复/转发时可指定 subject；留空时自动加 RE:/FW: 前缀。修改 HTML 草稿的 body 会按传入的普通文本保存。

批量最多 50 个不同 ID。结构化结果为 `results` 数组，每项有 success；顶层有 ok、success_count、failed_count。部分失败返回 `BATCH_PARTIAL_FAILURE`，全部失败返回 `BATCH_FAILED`；不要因为工具调用完成就认为每封都成功。

只有公邮服务凭据参与认证；新草稿 From 设为员工，Sender 由 Exchange 决定，不提供 Send As 参数。已存在草稿如果 From 不匹配当前员工，send_draft 会拒绝，需 update_draft 修正后重新预览。真实发件显示形式和 Sent 副本必须在内网验证。

## 预览与确认

send_draft、delete_draft、delete_messages、respond_to_event、cancel_event，以及 `notify_attendees=true` 的 update_event，首次不传 confirm 或设为 false。

MCP JSON 响应在 `structuredContent.results` 中包含以下内容（Python ToolResult 属性名为 `structured_content`）：

```json
{
  "confirmation_required": true,
  "confirmation_id": "本次返回的确认码",
  "action": "send_draft",
  "preview": {"mailbox": "员工邮箱", "action": "send_draft", "items": [], "details": null}
}
```

调用方展示完整预览，获得操作确认后，用**同样的工号、姓名、项目 ID 和业务参数**再调用，增加：

```json
{"confirm": true, "confirmation_id": "刚才返回的确认码"}
```

确认时重新读取项目并比较当前快照，内容、changekey 或参数变化返回 `CONFIRMATION_MISMATCH`，需要重新预览。草稿预览展示正文前 2,000 字符，并用完整正文哈希和附件元数据参与校验。

确认码用于绑定操作内容，是无状态摘要，不是身份凭据，也不是幂等锁。校验和 EWS 写入之间不是原子事务。超时后不自动重试发送；返回 `SEND_FAILED_OR_UNKNOWN` 时应先检查 Sent。会议响应/取消结果不明时也先在 Outlook 核实状态。

## 日历与会议

| 工具 | 业务参数示例 | 行为 |
| --- | --- | --- |
| `create_meeting` | `{"subject":"联调会议","body":"说明","to_emails":"a@example.com","start_date":"2026-09-15T10:00:00+08:00","end_date":"2026-09-15T11:00:00+08:00"}` | 保持原有行为：创建即发送邀请；不是预览工具 |
| `list_meetings` | `{"num_days":10}` | 保留原有列表，增加事件 id |
| `get_event` | `{"event_id":"事件ID"}` | 详情、组织者、参会人响应、全天/重复/取消标志 |
| `update_event` | `{"event_id":"事件ID","subject":"新标题","location":"会议室"}` | 默认仅修改当前日历副本，不发送通知 |
| `update_event` | `{"event_id":"事件ID","start":"2026-09-15T14:00:00+08:00","end":"2026-09-15T15:00:00+08:00","notify_attendees":true}` | 预览确认后，更新并由 Exchange 发送通知 |
| `respond_to_event` | `{"event_id":"事件ID","response":"accept","message":"收到"}` | 预览确认后响应；可用 accept/tentative/decline |
| `cancel_event` | `{"event_id":"事件ID","message":"会议取消"}` | 仅允许员工是组织者，预览确认后取消 |

update_event 支持 subject/body/start/end/location，省略的字段不变；不修改参会人或重复规则。详情不展开整个重复序列。操作实例 ID 只针对该实例，主事件 ID 可能影响整个序列，确认前检查 type、is_recurring 和日期。全天事件按 SDK 的日期约定返回，end 包含当天；修改全天事件用日期或当地午夜，不能传非午夜时刻。

会议响应和取消使用 SDK 的原生响应对象，参照当前员工日历项目；这类 SDK 对象不支持自行指定 From，不额外构造 author 参数。参会人权限能否更新并通知、是否能响应/取消，由现有 Exchange 授权和服务端规则决定，不能从三个邮件文件夹的 Owner 权限推定日历权限。

## 明天的实际验证顺序

1. 启动后发现工具，确认正好 20 个，两个 LLM 汇总工具已消失。先运行 list_folders、list_emails、list_meetings。
2. 选两名测试员工 A/B。正确工号/姓名进入自己的邮箱；姓名不符在 Exchange 初始化前拒绝。拿 B 的邮件/日历 ID 配 A 的参数，结果必须是范围拒绝或服务端拒绝，不能读正文或执行修改。
3. 搜索已知标题和正文，分别验证 query/AQS、三个文件夹、时间范围、未读、附件筛选及下一页。AQS 结果与 Outlook/服务端索引情况核对。
4. 测试邮件详情、同一 conversation 的收发会话；用 TXT/CSV/JSON 验证文本，PDF/嵌套邮件只给元数据，超 5 MiB 拒绝，超过 20,000 字符标截断。
5. 创建新建/回复/全部回复/转发草稿，核对草稿箱、From、Reply-To、To/Cc/Bcc、正文；更新后通过详情读取确认。只使用测试收件人。
6. send_draft 首次只预览；修改正文后用旧确认码应失败，重新预览确认后再发。收件端核对“公邮代表员工”及员工 Sent 副本。
7. 修改已读/分类、Inbox/Sent 移动（后续使用 new_id），用一组有效/无效 ID 验证部分失败。普通删除检查 Deleted Items；若权限不足应报错，不能永久删除。
8. 用专用测试会议验证详情、单字段/时间修改、不通知/通知区别、接受/暂定/拒绝。取消本人组织会议；非组织者取消应返回 NOT_ORGANIZER。重复会议先测试单次实例。
9. 核对一条调用对应一条既有审计日志，身份校验状态和批量失败状态正确；日志不能含邮件正文、收件人原文或底层异常正文。

只要真实权限、索引、邮件/会议显示与预期不同，保留工具名、参数形状、error_code 和测试步骤供定位；无需提供公邮密码或原始邮件正文。
