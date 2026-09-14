# 阶段 1：邮件只读查询，整批适配

执行前完整阅读 [共同约束](README.md)。只在用户指定执行阶段 1 后开始。本批结束后停下汇报，不自动进入阶段 2。

## 目标与范围

在现场 0.2 的独立开发副本上一次新增以下 5 个工具，保留原有 7 个工具，预期共 **12 个**：

| 工具 | 主要参数（均继承 lanid/name） | 返回能力 |
| --- | --- | --- |
| `list_folders` | 无额外参数 | inbox、drafts、sent 的 ID、显示名、总数、未读数 |
| `get_message` | message_id；clean_body=false；max_body_chars=10000；body_offset=0 | 本人邮件详情、会话 ID、附件元数据、受限正文及后续正文偏移 |
| `get_thread` | message_id；offset=0；limit=20 | 本人 inbox/sent 内同一会话的分页邮件 |
| `get_attachment` | message_id；可选 attachment_id；mode=auto/info/text | 附件清单、单附件元数据或受限文本 |
| `get_mailbox_overview` | limit=5 | 收件箱总数、未读数、最近未读邮件元数据；不调用 LLM |

范围包含必要的邮件 ID 衔接和来源 `search_mail` 的可选查询扩展，不包含发送、移动、删除、标记已读或任何日历变更。

## 第一步：一次性核对，随后直接实现

- [ ] 确认独立开发目录，读取现场 `mcp_server.py`、`tool_params.py`、`outlook_client.py`、`utils/audit.py` 及相关测试。复用已有版本对照结果，只核对本批实际用到的接口。
- [ ] 从 README 指定的来源提交读取上述文件，以及 `mail_operations.py`、`tool_support.py`、`tests/test_mail_operations.py`、`tests/test_tool_extensions.py`、`tests/test_tool_runtime_extensions.py`、`tests/test_legacy_scoped_reads.py`。
- [ ] 核对运行时 Python、FastMCP、exchangelib、Pydantic 版本及真实方法签名。不要为了匹配来源直接升级生产依赖；开发副本中如确需依赖变化，先说明范围。
- [ ] 记录原有 7 个工具的名称、输入 schema、代表性旧调用和返回形状。先跑现有离线测试作为基线；已知既有失败单独列出，新增失败不得混入基线。

## 第二步：先写整批失败测试

新增或扩展 `tests/test_mail_read_batch.py`、`tests/test_mcp_mail_read_batch.py`。测试命名应能说明它拦截的错误，至少覆盖下面这些可观察行为；先运行看到预期失败，再接入实现，不通过删除断言或返回固定样例转绿。

- [ ] `test_tools_keep_original_seven_and_add_five_reads`：真实 FastMCP 内存客户端调用 tools/list，原有 7 个名称仍在，新增 5 个名称恰好各一次，合计 12；ctx 不出现在客户端输入 schema。
- [ ] `test_oa_name_mismatch_stops_before_exchange`：对 5 个新工具参数化，经 MCP 入口触发 OA 姓名不匹配，断言身份失败结果和审计；Exchange 操作调用数为 0。
- [ ] `test_two_requesters_do_not_share_mailbox_state`：顺序调用两位假身份，第二次只能使用第二位的账户和文件夹；拒绝请求体注入 email/server/credentials。
- [ ] `test_out_of_scope_id_does_not_fetch_body`：先返回范围外 parent_folder_id，确认仅做必要元数据定位，不继续获取正文或附件；第二次读取期间父文件夹改变时也拒绝返回内容。
- [ ] `test_folder_permission_error_is_not_zero_count`：文件夹解析权限失败不伪装为该文件夹 0 封邮件；正常返回的 None 计数不擅自改为 0。
- [ ] `test_search_id_opens_same_message`：从旧调用形状的 list_emails/search_mail 结果取得 id，再调用 get_message，返回同一假邮件。保留旧结果字段及其类型。
- [ ] `test_body_pagination_has_correct_end_and_next_offset`：覆盖空正文、正好到末尾、跨末尾、中文与 HTML 清理；偏移非负，正文单次请求上限 100000 字符。
- [ ] `test_thread_is_scoped_sorted_and_paginated`：来自 inbox/sent 的样例合并后稳定排序，offset/limit 和 next_offset 正确；不依赖主题相同来冒充同一会话；无 conversation_id 返回明确失败。
- [ ] `test_attachment_id_must_belong_to_message`：另一个邮件的附件 ID 被拒绝；info 模式不打开内容流；不支持的类型只给元数据。
- [ ] `test_attachment_stream_stops_at_size_limit`：声明大小过大、实际流超过 5 MiB 均拒绝，声明大小缺失时仍受流式上限限制；文本最多 20000 字符；无宏执行、文件自动落盘或外链请求。
- [ ] `test_overview_is_bounded_and_does_not_call_llm`：limit 默认 5、范围 1..50；仅返回元数据，不提取正文、附件内容，不调用 LLM。
- [ ] `test_read_batch_has_no_write_side_effects`：把 save/send/delete/bulk_delete/move 以及日历响应等写边界设为一调用即失败，遍历本批正常和异常入口；确认读取不改变已读状态。
- [ ] `test_read_failure_reaches_existing_audit_without_private_content`：通过真实 MCP 中间件路径验证成功/失败及业务错误码，审计不出现构造的正文、附件文本、凭据或完整 ID。

OA、Exchange 和 LLM 均使用受控外部边界替身；真实 FastMCP、参数模型、业务代码和审计分类器不替换为固定结果。该层证明离线契约，不证明真实 Exchange 权限。

## 第三步：共享依赖一次接入

- [ ] 适配 `mail_operations.py` 的文件夹定位、父文件夹范围校验、序列化、受限查询与正文/附件分页。可用 mixin 或现有项目习惯的小模块接入 `OutlookClient`，不得替换账户初始化。
- [ ] 邮件范围固定本人 inbox/drafts/sent；会话聚合只用 inbox/sent。不递归扫描整个邮箱树，不为读取普通邮件额外要求日历权限。
- [ ] 适配 `tool_support.py` 中本批必需的异常和时间函数。业务异常映射须先于普通 ValueError 的配置错误映射，避免将 ITEM_OUT_OF_SCOPE 等错误误记为 CONFIG_ERROR。
- [ ] 在 `tool_params.py` 增加上述 5 个参数模型。message_id 去空白且非空；offset 非负；get_thread 的 limit 范围 1..50；body_offset 非负；max_body_chars 范围 1..100000；attachment mode 限定枚举值。
- [ ] 在 `mcp_server.py` 增量注册 5 个工具，全部复用 `initialize_outlook_client(params, ctx)` 和现有审计路径。若引入来源 `_invoke_tool`，同时移植并测试其直接依赖，不假设现场已经存在。
- [ ] 成功与失败明确分开：新工具可用 `ok: true/false` 供现有审计分类；失败保留安全 error_code，不返回原始异常文本。`results` 的内容形状在 schema/描述和测试中一致。
- [ ] 给现有 list_emails/search_mail 返回项补充真实 id，必要时补 changekey/conversation_id；不得用主题或伪造 ID 代替。保持旧调用参数、原字段类型、排序、默认查询范围和正文截断行为。
- [ ] 适配来源 search_mail 的可选 folder、offset、时间和未读/附件过滤、include_body、AQS 功能时，旧的 query/limit 调用须保持原行为；AQS 不能与 query 或结构化过滤混用。新增路径必须受分页限制。若来源默认值与现场旧契约冲突，保留旧契约并说明适配，不覆盖旧调用。
- [ ] 不修改 create_mail_draft、todo_emails、summary_yesterday、create_meeting 的业务行为；不移入阶段 2/3 的工具注册或应用 Key 认证。

## 第四步：统一离线验证和收尾

- [ ] 用现场现有测试运行器执行新批次测试与完整回归，记录真实命令及退出码；不要假定测试目录只能由某一种发现方式加载。
- [ ] 再通过 FastMCP 内存客户端核对 12 个工具和实际输入 schema，串联“旧搜索 → get_message → get_attachment”，并覆盖授权失败和上游失败路径。
- [ ] 对照变更前的 7 个旧工具样例调用，核对字段与默认行为；保留 LLM 工具的代码与注册，其外部 LLM 请求在测试中替换。
- [ ] 检查生产目录无变更、没有对真实服务的请求、没有邮箱写操作；有确切相反证据必须如实报告。
- [ ] 按 README 报告模板一次汇总，结论限于“阶段 1 离线通过/未通过”。待用户确认后才进入下一批或提供指定测试账号进行有限真实只读联调。
