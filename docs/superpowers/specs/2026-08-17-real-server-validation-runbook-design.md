# 真实服务器验证与操作手册设计

日期：2026-08-17  
状态：用户已批准范围，待实施

## 背景

管理员代理邮箱功能已经合并到 `main`。用户计划先以自己的域账号作为临时管理员账号，由同事在 Exchange/Outlook 中授予邮箱代理权限，在真实服务器上验证 MCP。当前本地仓库只有本次变更涉及的核心文件和测试；服务器截图显示真实目录还包含 `llm/`、`utils/`、资源目录、`mcp_chatbi.py`、`requirements.txt`、真实 `.env` 等文件，因此禁止整目录覆盖。

端到端核对发现一个实际缺口：`proxy_get_attachment` 需要 `attachment_id`，但 `proxy_get_email` 目前只返回 `has_attachments`，调用者无法从 MCP 输出获得附件 ID。单元测试使用预设 ID，未覆盖发现过程。

## 目标

1. 用最小代码改动让邮件详情返回可下载附件的元数据。
2. 生成一份可从服务器登录开始逐步执行的中文 Markdown 手册。
3. 明确区分本地单元测试、服务器导入/启动测试、Gateway 安全测试和真实 Exchange 功能测试。
4. 对未知的服务器入口、精确路径、Python 解释器、服务管理方式和 Gateway 页面名称提供现场确认方法，而不是假设具体值。
5. 不记录或复制真实密码、Secret、认证头、邮件正文和截图中的内部 IP。

## 方案选择

采用“最小附件修复 + 单份主手册 + 两种部署路径”：

- Git 管理的服务器目录：记录当前提交和状态，拉取或检出已审核提交。
- 非 Git 服务器目录：先备份，再只替换 `config.py`、`outlook_client.py`、`mcp_server.py`，保留真实服务器的其他目录和文件。

不采用“只写手册”方案，因为附件步骤不可执行；不拆成多份主文档，因为现场操作需要连续顺序和统一验收记录。

## 代码设计

仅修改 `mcp_server.py` 中代理邮件序列化逻辑：

- 列表和搜索返回保持不变，仍只返回 `has_attachments`，避免批量请求加载不必要信息。
- `proxy_get_email` 在现有正文结果中新增 `attachments` 数组。
- 每个附件仅返回 `attachment_id`、`name`、`content_type` 和可用时的 `size`。
- 序列化过程不读取 `content`，不下载附件，不写文件。
- `proxy_get_attachment` 的入参、10 MiB 限制和 base64 返回保持不变。
- 不修改 `outlook_client.py`、配置、权限模型或新增 MCP 工具。

新增测试先证明当前邮件详情缺少附件元数据，再验证字段和值来自真实邮件对象；同时断言详情序列化没有读取附件内容，避免详情接口意外下载附件。

## 操作手册设计

手册保存为 `docs/真实服务器部署与MCP验证操作手册.md`，包含以下连续阶段：

1. 适用范围、角色分工、术语和安全红线。
2. 现场信息采集表及已知/未知项。
3. 从打开浏览器、登录堡垒机或远程入口，到进入 Windows 服务器桌面的分支步骤。
4. 找到代码目录并用文件清单确认目标项目，防止进入同名父目录。
5. 记录当前进程、端口、Python 路径、包版本、Git 状态、启动命令和日志位置。
6. 创建可恢复备份，且备份不得包含向聊天或 Git 传播的真实 `.env` 内容。
7. Exchange/Outlook 委派授权、权限同步和 EWS 访问前置检查。
8. Git 更新与手工替换两条互斥部署路径。
9. 只追加四个管理员环境变量，原有数据库、Outlook host、LLM、Agent 和 BA Secret 保持原值。
10. 语法检查、模块导入、配置检查、服务启动、端口与健康状态确认。
11. 通过真实 Gateway 依次执行非管理员、非白名单、管理员读取、搜索、详情、附件、标记、草稿、发送和回复验证。
12. 验收证据模板、敏感信息脱敏规则、失败停止条件、错误码映射、排查决策树。
13. 文件回滚、环境变量回滚、权限撤销和服务恢复步骤。

所有命令以 Windows `cmd` 为主，并在命令可能因现场服务管理方式不同而变化时提供 GUI 替代路径和“现场确认”提示。手册不会包含可直接使用的真实密码、邮箱、IP 或 Secret。

## 真实环境风险清单

- Outlook 客户端能打开邮箱不等于 EWS 一定允许该账号访问；还可能受组织、用户或应用级 EWS 策略限制。
- `Reviewer` 适合读取；修改同事创建的项目需要 `Editor` 或等效权限。为减少不确定性，可由 Exchange 管理员临时授予受控邮箱的 FullAccess，但不授予 Send As。
- 当前代码使用 `DELEGATE` 并以管理员自己的邮箱发送；`proxy_reply_email` 是主题加 `Re:` 的新邮件，不保证保留原会话线程。
- 本地测试替换了 FastMCP、`llm`、`utils` 等服务器依赖，不能证明真实服务器可导入；服务器必须执行单独的 import smoke test。
- FastMCP 版本必须支持当前 `Context.get_http_request()`、`ToolResult` 导入路径和 SSE 启动方式；部署前记录现有版本，不盲目升级。
- 服务必须从正确解释器和项目目录启动，否则可能加载错误 `.env` 或缺少 `llm/`、`utils/`。
- 管理客户端使用进程内缓存；修改 `.env` 后必须重启进程才能使用新账号或白名单。
- 当前 Exchange 连接使用 `NoVerifyHTTPAdapter`，属于既有 TLS 风险；本次不扩大代码范围，但手册会要求记录证书现状并避免把它误认为安全验证通过。
- Gateway 必须删除外部传入的身份头并写入可信 `x-lanid`、`x-email`；只在 MCP 内比较请求头不能替代 Gateway 信任边界。
- 附件下载最大 10 MiB，以 base64 返回，不落盘；测试附件必须小于限制且不含敏感信息。
- 若 `OUTLOOK_ADMIN_LANDID` 的 Gateway 身份格式与 EWS 登录用户名格式不同，真实测试会失败；先使用现有个人邮箱工具成功登录时采用的账号格式，只有现场证明确有差异时再设计独立凭据用户名变量。

## 官方依据

- Microsoft 对 EWS 委派访问的定义与权限级别：<https://learn.microsoft.com/en-us/exchange/client-developer/exchange-web-services/delegate-access-and-ews-in-exchange>
- 使用 EWS 以委派身份访问邮件：<https://learn.microsoft.com/en-us/exchange/client-developer/exchange-web-services/how-to-access-email-as-a-delegate-by-using-ews-in-exchange>
- EWS 组织、用户和应用访问控制：<https://learn.microsoft.com/en-us/exchange/client-developer/exchange-web-services/how-to-control-access-to-ews-in-exchange>
- Full Access 与 Send As/Send on Behalf 的区别：<https://learn.microsoft.com/en-us/exchange/recipients-in-exchange-online/manage-permissions-for-recipients>

## 验收标准

- 新测试先在旧实现上因缺少 `attachments` 失败，再在最小实现后通过。
- 全部现有测试通过，三个生产文件可编译，Git 差异检查无错误。
- 手册中的文件名、环境变量、端口、工具名、参数、错误码和当前代码一致。
- 手册明确标出所有现场未知项、停止条件和回滚路径。
- 文档和测试中不存在真实密码、Secret、内部 IP、认证头或真实邮件内容。

## 非目标

- 不代替 Exchange 管理员创建账号、分配组织权限或修改 EWS 策略。
- 不实现 Send As、Send on Behalf、Impersonation、邮件删除、移动或转发。
- 不重新设计 Gateway、数据库、LLM、Agent 或 ChatBI。
- 不修改服务器 `requirements.txt`，除非现场 import 检查证明现有环境缺少本来就应存在的依赖，并由现场负责人另行批准。
- 不在本地模拟或声称真实 Exchange/Gateway 验证通过。
