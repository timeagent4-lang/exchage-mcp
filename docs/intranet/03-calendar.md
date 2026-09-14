# 阶段 3：日历详情与操作，整批适配

执行前完整阅读 [共同约束](README.md)，检查阶段 1/2 的离线报告。只有用户指定执行本阶段时开始，仍只授权隔离副本内的实现与离线验证。

## 目标与范围

在前两批基础上一次新增以下 4 个工具，完整目标为 **22 个**：

| 工具 | 主要输入 | 行为 |
| --- | --- | --- |
| `get_event` | event_id | 读取本人 Calendar 内日程详情及参与者响应 |
| `update_event` | event_id；可选 subject/body/start/end/location；notify_attendees=false；confirm/confirmation_id | 更新指定字段，通知参会者时先预览确认 |
| `respond_to_event` | event_id；response=accept/tentative/decline；可选 message；confirm/confirmation_id | 预览后确认，响应本人收到的会议邀请 |
| `cancel_event` | event_id；可选 message；confirm/confirmation_id | 当前员工是组织者时，预览后确认取消并发送通知 |

所有参数继续包含 lanid/name。保留原有 create_meeting/list_meetings，不能因为引入本批而自动发送测试邀请。

## 第一步：核对新增依赖与字段语义

- [ ] 读取来源 `calendar_operations.py`、对应参数模型和 MCP 入口，以及 `tests/test_calendar_operations.py`、`tests/test_tool_runtime_extensions.py`。复用前两批的账号初始化、范围检查、异常和确认机制。
- [ ] 核对实际 SDK 中 CalendarItem、EWSDate、EWSDateTime、会议响应/取消方法、发送邀请参数和返回值。不能添加 SDK 不支持的 author/From 字段。
- [ ] 核对现场 list_meetings 返回数据，确定如何向后兼容地追加真实 event id/changekey；不依赖主题和时间猜测某个日程的 ID。
- [ ] 明确普通事件、全天事件、循环主事件及单次 occurrence 的范围。未能验证的循环系列修改/取消必须明确拒绝，而不是从一个 occurrence 静默扩展到整系列。

## 第二步：整批失败测试

在 `tests/test_calendar_batch.py` 和 `tests/test_mcp_calendar_batch.py` 中先编写并运行预期失败测试：

- [ ] 真实 FastMCP 内存客户端列出前 18 个工具与本批 4 个工具，恰好 22 个；原有 todo_emails/summary_yesterday 仍存在。
- [ ] 对 4 个入口参数化验证 OA 失败时不触发 Exchange；范围外邮箱/邮件文件夹的 ID 不能被当作本人日程读取或更新。
- [ ] list_meetings 返回的真实样例 id 可用于 get_event，旧字段、日期格式和默认数量不受破坏。
- [ ] 时间覆盖带时区、无时区（沿用现场 Asia/Shanghai 约定）、只改开始、只改结束、非法区间、全天同一天、跨天事件。不能将 SDK 全天结束日期语义误当普通 datetime 结束时刻。
- [ ] get_event 返回必要字段而不写入；事件不存在、权限不足、非 CalendarItem、读取时父文件夹变化分别返回明确失败。
- [ ] update_event 默认 notify_attendees=false 时仅保存指定字段，明确使用不通知参数；不存在修改项或值未变化时不发通知、不做多余保存。
- [ ] notify_attendees=true 时默认只预览；confirm 缺失/错误/过期快照时不保存、不发通知；预览须绑定目标、拟变更字段和通知选项。
- [ ] respond_to_event 的 accept/tentative/decline 分别映射到实际 SDK 方法；无效枚举被拒绝。默认预览不响应，确认后恰好一次目标操作，不额外创建会议。
- [ ] cancel_event 验证当前员工等于 organizer；不是组织者、缺失组织者、错误确认时不调用 cancel。不能用删除参会者副本代替取消组织者会议。
- [ ] 日程内容、参与者、时间或 changekey 变化后，旧 confirmation_id 不能执行响应、取消或带通知更新。
- [ ] 循环主事件和 occurrence 的测试明确影响范围；未支持范围被拒绝，不把单次更新变成整个系列更新。
- [ ] 任何有副作用调用后的超时都不自动重试，也不声称服务端肯定未执行；MCP 文本、结构化结果与审计不谎报成功。
- [ ] 真实 MCP 审计测试不记录正文、参会人列表、备注、凭据或完整事件 ID。离线测试阻断真实 OA/Exchange/LLM 网络调用。

## 第三步：增量实现

- [ ] 接入 `calendar_operations.py`，所有事件通过当前员工账户和 calendar 文件夹进行定位；不得给普通邮件查询扩大到任意文件夹的权限。
- [ ] 添加 4 个参数模型与注册入口，复用现有初始化及工具审计。不要额外注册别名，也不删除现有同类工具。
- [ ] list_meetings 仅追加后续 get_event 必需的真实标识，不整体更改返回结构、旧默认时间范围或过滤行为。
- [ ] 默认更新不通知与显式通知预览必须区分。notify_attendees=false 仍是实际写入，不把它称作 dry-run；真正预览不能调用 SDK 保存。
- [ ] 响应与取消沿用业务确认快照；确认码不是身份认证，也不是可在不核对当前事件情况下重复使用的凭证。
- [ ] 输出事件详情时区分组织者与参与者角色，保留全天和循环信息。对于无法安全限定影响范围的系列操作，返回明确的不支持结果，报告能力差距。
- [ ] 不改变原有 create_meeting 的发送邀请语义，不为跑通本批而修改生产权限、服务器设置、TLS 或超时配置。

## 第四步：全量回归和最终交付

- [ ] 运行本批业务测试、MCP 内存客户端测试及全部阶段离线回归，实际列出 22 个工具；记录失败和跳过项，不引用来源测试数冒充本地结果。
- [ ] 对照下面的最终清单逐项核对存在性及代表性调用，而不仅是数量：

```text
原有 7 个：
list_emails
todo_emails
summary_yesterday
search_mail
create_mail_draft
create_meeting
list_meetings

阶段 1 新增 5 个：
list_folders
get_message
get_thread
get_attachment
get_mailbox_overview

阶段 2 新增 6 个：
update_draft
delete_draft
update_messages
move_messages
send_draft
delete_messages

阶段 3 新增 4 个：
get_event
update_event
respond_to_event
cancel_event
```

- [ ] 输出每个工具的旧参数兼容情况、新参数、结果字段、是否有副作用、是否默认预览、失败/未知结果语义。特别说明同名 search_mail/create_mail_draft 的扩展和未迁移差异。
- [ ] 检查未引入应用 Key 鉴权，未改生产目录/进程/服务，未自动调用实际发送、删除、移动或日历变更。
- [ ] 按 README 模板汇总。结论仅为“三批离线适配完成/仍有缺口”；真实邮件/日历联调、部署配置、回滚演练和生产发布分别待用户授权。
