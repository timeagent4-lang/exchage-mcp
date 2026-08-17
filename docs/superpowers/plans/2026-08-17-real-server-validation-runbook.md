# 真实服务器验证与操作手册实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 补齐代理邮件附件发现能力，并交付一份从进入真实服务器到安全验证、功能验收、排错和回滚均可逐项执行的中文操作手册。

**Architecture:** 保持现有 Gateway 管理员校验和 Exchange `DELEGATE` 客户端不变，只在邮件详情序列化时附加轻量附件元数据。操作手册以真实服务器截图中的目录结构为基线，同时为 Git 部署和手工文件替换提供互斥流程；所有现场未知值都先采集再使用。

**Tech Stack:** Python 3、pytest、FastMCP SSE、exchangelib/EWS、python-dotenv、Windows cmd、Markdown。

## Global Constraints

- 生产代码只允许修改 `mcp_server.py`；不得为附件发现修改 `outlook_client.py`、`config.py` 或增加新工具。
- 邮件详情只能读取附件元数据，不得访问附件 `content`、不得写入服务器文件系统。
- `proxy_get_attachment` 继续使用现有 `attachment_id` 入参、10 MiB 限制和 base64 返回。
- 服务器部署只替换 `config.py`、`outlook_client.py`、`mcp_server.py`，不得覆盖现场 `llm/`、`utils/`、资源目录、`mcp_chatbi.py`、`README.md`、`requirements.txt` 或 `.env`。
- 真实 `.env`、密码、Secret、认证头、内部 IP 和邮件内容不得进入 Git、聊天、手册示例或测试报告。
- 真实服务器测试通过前不得声称 Exchange/Gateway 联调成功。
- `proxy_reply_email` 按当前实现验收为管理员邮箱发送的 `send_mode=new_message`，不承诺原会话线程或同事身份发信。

---

### Task 1: 让邮件详情返回可下载附件的元数据

**Files:**
- Modify: `tests/test_mcp_admin.py:297-374`
- Modify: `mcp_server.py:603-618`

**Interfaces:**
- Consumes: `proxy_get_email(mailbox, email_id, ctx=None)` 与 exchangelib 附件对象的 `attachment_id.id`、`name`、`content_type`、`size` 属性。
- Produces: `structured_content.results.attachments: list[dict]`；每个字典固定包含 `attachment_id`、`name`、`content_type`、`size`。

- [ ] **Step 1: 在测试夹具中加入只允许读取元数据的附件对象**

在 `FakeAdminClient` 前增加：

```python
class MetadataOnlyAttachment:
    attachment_id = SimpleNamespace(id="attachment-1")
    name = "report.txt"
    content_type = "text/plain"
    size = 23

    @property
    def content(self):
        pytest.fail("proxy_get_email must not download attachment content")
```

将 `FakeAdminClient.email1.attachments` 从空列表改为 `[MetadataOnlyAttachment()]`。该属性陷阱保证邮件详情若读取二进制内容会直接失败。

- [ ] **Step 2: 写出附件发现失败测试**

在 `test_proxy_read_tools_return_mailbox_scoped_results` 中加入手工推导的精确断言：

```python
assert detail.structured_content["results"]["attachments"] == [
    {
        "attachment_id": "attachment-1",
        "name": "report.txt",
        "content_type": "text/plain",
        "size": 23,
    }
]
```

该测试捕获的生产缺陷是：详情返回只有 `has_attachments`，调用者无法获得 `proxy_get_attachment` 所需 ID。

- [ ] **Step 3: 运行单个测试并确认 RED**

Run:

```cmd
.venv\Scripts\python.exe -m pytest tests\test_mcp_admin.py::test_proxy_read_tools_return_mailbox_scoped_results -q
```

Expected: FAIL，错误为详情结果不存在 `attachments`；不得是导入错误或夹具构造错误。

- [ ] **Step 4: 实现最小附件元数据序列化**

在 `_proxy_email()` 的 `if include_body:` 分支中，保留正文赋值并增加：

```python
result["attachments"] = [
    {
        "attachment_id": getattr(
            getattr(attachment, "attachment_id", None), "id", None
        ),
        "name": getattr(attachment, "name", None),
        "content_type": getattr(attachment, "content_type", None),
        "size": getattr(attachment, "size", None),
    }
    for attachment in getattr(email, "attachments", [])
]
```

不得在此分支读取 `attachment.content`，也不得改变列表/搜索结果。

- [ ] **Step 5: 运行 GREEN 与相关回归测试**

Run:

```cmd
.venv\Scripts\python.exe -m pytest tests\test_mcp_admin.py::test_proxy_read_tools_return_mailbox_scoped_results tests\test_mcp_admin.py::test_attachment_is_base64_and_never_writes_a_server_path -q
```

Expected: 2 passed，且无警告或错误输出。

- [ ] **Step 6: 运行管理工具测试文件**

Run:

```cmd
.venv\Scripts\python.exe -m pytest tests\test_mcp_admin.py -q
```

Expected: 全部通过。

- [ ] **Step 7: 提交附件修复**

```cmd
git add mcp_server.py tests\test_mcp_admin.py
git commit -m fix-proxy-attachment-discovery
```

---

### Task 2: 编写真实服务器部署与 MCP 验证主手册

**Files:**
- Create: `docs/真实服务器部署与MCP验证操作手册.md`
- Reference: `.env.example`
- Reference: `config.py:29-67`
- Reference: `mcp_server.py:44-69, 569-864, 896`
- Reference: `outlook_client.py:37-172`

**Interfaces:**
- Consumes: 当前代码的四个管理员环境变量、7701/SSE 启动方式、十个管理工具、统一错误码和附件 10 MiB 限制。
- Produces: 单一、顺序化、可打印的服务器操作手册；不产生自动部署脚本或修改服务器配置。

- [ ] **Step 1: 建立文档头部、版本记录与安全红线**

文档开头必须包含：适用提交记录方式、适用环境、操作者/同事/Exchange 管理员/Gateway 管理员职责、测试窗口、变更单号、回滚负责人、开始/结束时间记录框。明确禁止记录密码、完整认证头、真实邮件正文、附件内容、内部 Secret 和未脱敏截图。

- [ ] **Step 2: 写“从浏览器进入服务器”的分支流程**

同时覆盖以下入口，不猜测组织产品名称：

1. 浏览器访问组织提供的堡垒机或远程运维入口，核对 HTTPS 域名和证书，再用本人账号和 MFA 登录。
2. 若组织直接使用 Windows 远程桌面，则从已批准入口启动 RDP；不得把密码保存到共享电脑。
3. 登录 Windows 后记录服务器主机名、当前账号、日期时间；确认这是测试/目标服务器而非个人电脑。
4. 找不到入口、主机名不符、权限超出变更单时立即停止并联系现场管理员。

给出只读采集命令：

```cmd
hostname
whoami
date /T
time /T
```

- [ ] **Step 3: 写代码目录识别与误操作防护**

根据截图列出识别特征：同一目录应同时出现 `assert/`（以现场实际名称为准）、`llm/`、`utils/`、`.env`、`config.py`、`mcp_chatbi.py`、`mcp_server.py`、`outlook_client.py`、`README.md`、`requirements.txt`。说明截图路径疑似位于“文档 → wzh → daima → ai_assistant_mcp → ai_assistant_mcp”，但必须以资源管理器地址栏复制出的真实绝对路径为准。

提供目录确认命令：

```cmd
cd /d "从资源管理器地址栏复制的代码目录"
dir /a
where python
python --version
```

只有文件清单匹配后才能继续；父目录、下载目录和本地开发目录都不得作为部署目标。

- [ ] **Step 4: 写部署前现状采集与备份流程**

手册要求记录但不向聊天粘贴以下输出：当前进程/端口、Python 路径、包版本、Git 状态、当前提交、服务启动方式和日志位置。给出命令：

```cmd
where python
python --version
python -m pip show fastmcp exchangelib python-dotenv
git status --short --branch
git log -1 --oneline
netstat -ano | findstr :7701
```

若不是 Git 目录，`git` 命令失败是允许的，转入手工替换路径。备份必须创建独立带时间戳目录，复制三个生产文件和 `.env`；`.env` 备份只留在受控服务器，不进入 Git或截图。文档同时给出资源管理器复制步骤和 `copy` 命令模板，并要求备份后逐个确认文件存在且大小非零。

- [ ] **Step 5: 写 Exchange/Outlook 权限准备流程**

覆盖：同事准备三封无敏感数据的唯一主题测试邮件；同事或管理员授予你的账号 Inbox `Reviewer`/`Editor` 或临时受控 FullAccess；不授予 Send As；在 Outlook/OWA 手工验证读取、附件和已读状态；记录授权时间并等待同步。明确 Outlook 成功但 EWS 失败时由 Exchange 管理员检查 `Get-CASMailbox`、组织 EWS 策略和应用允许列表，应用数据库不得作为绕过手段。

- [ ] **Step 6: 写 Git 与手工替换两条部署路径**

Git 路径要求先确认工作树无现场未提交修改；有修改则停止，由负责人判断，不执行 reset/checkout 覆盖。无远端或服务器不是 Git 仓库时走手工路径。

手工路径只允许复制以下三个已审核文件：

- `config.py`
- `outlook_client.py`
- `mcp_server.py`

明确禁止复制本地整个仓库，因为本地没有服务器的 `llm/`、`utils/`、`mcp_chatbi.py`、资源和依赖清单。

- [ ] **Step 7: 写 `.env` 编辑与复核流程**

要求使用现有编辑器打开服务器原 `.env`，保留所有现有值，仅在文件末尾追加：

```env
# Outlook admin delegate account (server-side only)
OUTLOOK_ADMIN_LANDID=由本人现有个人邮箱工具验证可登录 EWS 的域账号格式
OUTLOOK_ADMIN_EMAIL=本人真实邮箱
OUTLOOK_ADMIN_PASSWORD=由服务器现场安全输入的本人密码
OUTLOOK_DELEGATED_MAILBOXES=已获授权的同事测试邮箱
```

说明 `outlook_host`、数据库、LLM、Agent、`ba_*`、knowledge 和 ppt 配置保持原值；不得从照片重新录入。保存后只检查变量名是否存在，不在屏幕共享、命令回显或截图中显示变量值。

- [ ] **Step 8: 写停服、静态检查、导入检查与启动流程**

服务停止/启动方式按现场现状分为命令窗口、Windows 服务、任务计划或其他进程管理器；在没有确认现有方式前不得 `taskkill`。停服后依次执行：

```cmd
python -m py_compile config.py outlook_client.py mcp_server.py
python -c "import config; print('CONFIG_IMPORT_OK')"
python -c "import outlook_client; print('OUTLOOK_IMPORT_OK')"
python -c "import mcp_server; print('MCP_IMPORT_OK')"
```

若 `python -c` 的引号受现场 shell 影响，改在同一解释器的交互模式逐条导入。启动后用 `netstat -ano | findstr :7701` 确认监听，并检查日志只有固定错误类型，不含密码、Secret、完整头或测试正文。

- [ ] **Step 9: 写 Gateway 安全验收**

按顺序覆盖四项并提供结果记录表：

1. 非管理员通过真实 Gateway 调用任一 `proxy_*`，预期 `FORBIDDEN`。
2. 管理员访问未列入白名单的邮箱，预期 `MAILBOX_NOT_ALLOWED`。
3. 管理员访问已授权邮箱，预期成功。
4. 浏览器开发者工具自行添加伪造身份头时，Gateway 必须删除或覆盖；若后端收到伪造值，立即停止全部测试。

禁止把直接请求 MCP 且手工伪造管理员头的成功结果作为安全验收通过。

- [ ] **Step 10: 写十个工具的逐项功能验收**

每项必须给出工具名、最小参数、数据来源、预期结果、Exchange/Outlook 复核方式和失败停止条件，顺序如下：

1. `proxy_list_emails(mailbox, limit=5)`：找到唯一测试主题并记录 `email_id`。
2. `proxy_search_emails(mailbox, query, limit=5)`：按唯一主题搜索。
3. `proxy_get_email(mailbox, email_id)`：核对正文并取得 `attachments[].attachment_id`。
4. `proxy_get_attachment(mailbox, email_id, attachment_id)`：仅使用小于 10 MiB 的无敏感附件，验证 base64 解码后的测试内容；不要求服务器写盘。
5. `proxy_mark_email(mailbox, email_id, true)`：让同事在 Outlook 确认专用邮件已读，再恢复为 `false` 或记录不恢复的原因。
6. `proxy_list_all_emails(limit=5)`：若白名单只有一个邮箱，也要确认返回 mailbox 字段正确。
7. `proxy_search_all_emails(query, limit=5)`：确认只搜索白名单邮箱。
8. `admin_create_draft(...)`：草稿必须出现在本人邮箱，`from_mailbox` 为本人。
9. `admin_send_email(...)`：只发到批准的内部测试收件人，发件人为本人。
10. `proxy_reply_email(source_mailbox, email_id, body)`：结果必须是 `send_mode=new_message`、发件人为本人；不以是否进入原会话线程作为通过条件。

- [ ] **Step 11: 写错误码、排查树和停止条件**

错误码表必须包含 `FORBIDDEN`、`ADMIN_CONFIG_ERROR`、`MAILBOX_NOT_ALLOWED`、`INVALID_ARGUMENT`、`ATTACHMENT_NOT_FOUND`、`EXCHANGE_ERROR`。排查顺序固定为：身份头 → 环境变量名/重启 → 白名单 → 本人 EWS 登录 → 目标 Inbox 委派权限 → EWS 组织/用户/应用策略 → FastMCP/依赖版本 → 网络/TLS。禁止通过扩大白名单、授予 Send As、关闭 Gateway 校验或把密码写日志来排错。

- [ ] **Step 12: 写回滚与测试收尾**

回滚顺序固定为：停止服务 → 从本机服务器备份恢复三个文件和 `.env` → 执行语法/导入检查 → 按原方式启动 → 验证 7701 与原个人工具 → 记录回滚结果。成功验收后撤销临时同事邮箱权限（若只是临时测试）、删除无敏感测试邮件、保留脱敏验收表，不删除服务器备份直至变更负责人确认。

- [ ] **Step 13: 手册自审**

逐项核对：四个环境变量、端口 7701、十个工具名及参数、六个错误码、三文件部署范围、附件 ID/10 MiB/base64、管理员固定发件人、重启缓存要求、Gateway 覆盖头、EWS 与 Outlook 双重验证、回滚顺序。检查全文不存在照片中的内部 IP、密码、Secret 值或真实邮箱。

- [ ] **Step 14: 提交操作手册**

```cmd
git add docs\真实服务器部署与MCP验证操作手册.md
git commit -m docs-real-server-deployment-validation-manual
```

---

### Task 3: 全量验证与交付审计

**Files:**
- Verify: `config.py`
- Verify: `outlook_client.py`
- Verify: `mcp_server.py`
- Verify: `tests/`
- Verify: `docs/真实服务器部署与MCP验证操作手册.md`

**Interfaces:**
- Consumes: Tasks 1–2 的代码、测试和手册。
- Produces: 可交付的干净 `main`、验证证据和明确的真实服务器待执行项。

- [ ] **Step 1: 运行全量自动化测试**

```cmd
.venv\Scripts\python.exe -m pytest tests -q
```

Expected: 现有 44 项加新增附件发现覆盖全部通过。

- [ ] **Step 2: 运行语法和差异检查**

```cmd
.venv\Scripts\python.exe -m py_compile config.py outlook_client.py mcp_server.py
git diff --check HEAD~2..HEAD
git status --short --branch
```

Expected: 编译与 diff 检查退出码 0；工作树干净且位于 `main`。

- [ ] **Step 3: 做敏感信息审计**

检查新增提交不存在真实凭据模式、照片中的内部 IP、完整认证头值或邮件内容。允许文档出现环境变量名称和 `<redacted>`，不允许出现可用值。

- [ ] **Step 4: 做手册与代码逐项对照**

人工核对 `mcp_server.py` 中十个工具装饰器、函数签名、错误码、7701/SSE、附件限制和 `config.py` 的环境变量读取，与手册完全一致。任何不一致都修正文档，不为迁就文档扩大代码。

- [ ] **Step 5: 记录交付边界**

最终说明必须区分：本地自动化测试已通过；真实服务器尚未执行；需要现场补充的内容是远程入口、绝对代码路径、Python 解释器、FastMCP 版本、服务管理方式、Gateway 页面/调用方法、日志位置、Exchange 类型与委派权限级别。
