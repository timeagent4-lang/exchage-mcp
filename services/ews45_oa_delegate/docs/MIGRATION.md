# 与现有 20 工具服务的关系

本实现是独立的 EWS MCP 4.5/OA/DELEGATE服务，不是将内网目录替换成公网代码。内网改动未全部回传，不能假定本分支包含内网最新补丁。

| 现有调用习惯 | 新服务对应 | 必须调整 |
| --- | --- | --- |
| list_emails / find_email | search_messages | query为AQS；也可用结构化过滤；不要同参数盲映射 |
| create_mail_draft | create_draft | 所有写入先预览；返回draft_id/changekey |
| send_draft | send_draft | params+OA；持久operation_id确认/查询；源草稿ID不是Sent/Inbox ID |
| create_meeting / list_meetings | create_event / list_events | 字段/返回结构以新tools/list为准，创建返回实际event_id |
| 既有short ID/confirmation_id | 新邮箱前缀ID、operation_id/confirm_token | 不可跨服务或跨员工复用 |
| todo_emails / summary_yesterday | 不注册 | 这是旧应用LLM流程，不在上游默认28工具中 |
| 通讯录、忙闲、任务、跟进、OOF | find_people/get_contact/check_availability/list_tasks/update_task/waiting_on/get_oof_settings/set_oof | 分别验收授权，不从Inbox成功推断 |

保留现有服务直至独立验收和调用端迁移完成。不要在同一聚合网关测试应用里加载冲突的裸工具名；优先分开测试应用或由网关提供服务命名空间，不再通过宽松schema接收未知业务字段。

未自动引入的上游/可选行为：永久删除、语义向量搜索、无OA入口、无确认的写入、全组织账户扫描、缓存越权兜底、未授权External OOF。默认28个名称均注册，这些限制是有意的适配，不是“所有上游行为原封不动启用”。

授权模式不变更成impersonation。OA保留、固定公邮DELEGATE、无应用Key，但依赖可信入口登录身份绑定。OA无法解决同名工具路由冲突，也不能解决Exchange服务器延迟或授予权限。

上游来源与原文件哈希见UPSTREAM.md、upstream-manifest.json及upstream-patches.json。新运行路径只分发到ews_oa处理器；原包用于SDK/DTO复用和回归，不使用其旧入口或全局写入去重状态。
