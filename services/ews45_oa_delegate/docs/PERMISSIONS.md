# 授权方向及 28 工具验收表

只使用固定服务账号登录 Exchange。**每一个待使用的员工邮箱，把所需权限授予该服务账号**。员工不交出密码，本服务不修改权限。OA 负责身份匹配，不会赋予 Exchange 权限；可信网关还须验证真实登录身份。

文件夹委托控制能在该文件夹进行的操作，代发权限不能仅从可读/可写文件夹推导。微软说明参见 [Delegate access and EWS](https://learn.microsoft.com/en-us/exchange/client-developer/exchange-web-services/delegate-access-and-ews-in-exchange) 和 [Access email as a delegate](https://learn.microsoft.com/en-us/exchange/client-developer/exchange-web-services/how-to-access-email-as-a-delegate-by-using-ews-in-exchange)。下面是**本实现需要测试的能力**，不是自动授予权限的脚本。

| 工具 | 要核实的访问能力 | 验收重点 |
| --- | --- | --- |
| list_folders | 当前员工各已授权目录可见/可读 | Inbox成功而其他目录拒绝时返回partial，不整体失败 |
| search_messages | 所选邮件目录可见、读取/搜索 | 单目录查询，不先遍历未授权Drafts/Sent |
| get_message | 原邮件所在目录读取 | 原始ID跨邮箱不得返回正文 |
| get_thread | Inbox、Sent读取 | 缺一方明确覆盖不完整 |
| get_attachment | 原邮件及其附件读取 | 无跨邮箱读取；超限拒绝 |
| get_mailbox_overview | Inbox读取；Calendar独立读取 | 日历拒绝不能当作日历为空 |
| create_draft | Drafts创建；回复/转发还需原邮件读取 | 原生关联、employee From、实际草稿ID |
| update_draft | Drafts读取/编辑 | 未指定字段不改；旧ChangeKey拒绝 |
| delete_draft | Drafts删除、DeletedItems目标能力 | 已删除目录可见并能落地，不永久删除 |
| send_draft | Drafts读取、代发、employee Sent保存副本 | Send on Behalf和Sent分别核实；只发一次 |
| update_messages | 源邮件读取/编辑 | 普通邮件有效；会议类对象拒绝 |
| move_messages | 源目录读取/删除/移动，目标目录创建/移动 | 新ID、生效目录及每项状态 |
| delete_messages | 源目录删除，DeletedItems目标能力 | MoveToDeletedItems；不可读垃圾箱不降级 |
| list_events | Calendar读取 | 时间窗、时区、实例展开 |
| get_event | Calendar读取 | organizer/attendees/实例信息 |
| create_event | Calendar创建；有邀请时需代发 | 实际ID；预览无写入；通知仅指定测试参与者 |
| update_event | Calendar读取/编辑；通知时需代发 | 组织者限制，silent不发通知 |
| respond_to_event | Calendar相应读取/处理、代发、employee Sent | 本人应为参会者，不能答复自己组织的会议 |
| cancel_event | Calendar相应处理、代发、employee Sent | 原生取消；本人组织；明确范围 |
| check_availability | 组织忙闲可见性/共享策略 | 未知参会者不得判为有空 |
| find_people | GAL组织目录；Contacts员工联系人独立权限 | source=gal不要求Contacts；auto报告分源状态 |
| get_contact | 指定Contacts项读取，或GAL精确地址解析 | 目录地址不能用于切换目标邮箱 |
| list_tasks | Tasks读取 | 不擅自创建/完成任务 |
| update_task | Tasks读取/编辑 | complete、due正确，预览确认 |
| waiting_on | 明确启用镜像；Inbox+Sent当前读取 | 未同步/截断/撤权不返回“没有回复”的成功结论 |
| get_oof_settings | 员工邮箱级OOF读取能力 | 需单独实测，不从文件夹授权推断 |
| set_oof | 员工邮箱级OOF设置能力 | 内外受众确认，不保证DELEGATE在现场支持 |
| get_server_status | OA身份有效；不因此探测全部邮箱目录 | 只返回当前邮箱安全状态 |

常见误区：

- 一个员工只给 Inbox，不能用他的账号测试草稿、发送、Contacts、Tasks全套功能；也不应因无关目录无权而破坏Inbox读取。
- “Editor”需要核实授予的是哪个目标目录、哪个服务账号、是否允许操作他人创建项目，不能只看角色中文名称。
- FullAccess/文件夹权限和代发是不同概念。不能为了方便自行提权；发送按既有 Send on Behalf 策略验收，不擅自切换 Send As。
- OOF 是指定邮箱的邮箱级设置，[GetUserOofSettings 操作](https://learn.microsoft.com/en-us/exchange/client-developer/web-service-reference/getuseroofsettings-operation)并不能证明现场固定委托账号有权限。若被拒绝，记录“受现场策略限制”，不要改成模拟身份或取消OA来绕过。
- **28项注册不等于只给一个Inbox权限就能全部使用。** 不具备权限的工具可以保留发现能力，但执行应明确拒绝。
