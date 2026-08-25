# 邮件 MCP：自邮箱访问方案

本分支只暴露 7 个原始个人工具。调用方在每个工具的 `params` 中显式提供 `lanid` 和 `name`；MCP 只用 `lanid` 查询 OA/ESB，再把 OA 返回的 `ChinNm1` 与显式 `name` 精确比较。匹配后，Exchange 目标邮箱只能来自同一条 OA 记录的 `EmailAdr`。

## 安全边界

- 每个工具的顶层公开参数只有必填 `params`，其中 `lanid`、`name` 必填。
- OA 请求只填写 `Body.LANIDCd`，`Body.ChinNm` 保持空字符串。
- `params.name` 与 OA `ChinNm1` 去除首尾空白后必须精确一致，否则在访问 Exchange 前拒绝。
- 目标邮箱只能来自通过姓名校验的同一条 OA 记录的 `EmailAdr`。
- MCP 不接收用户 Exchange 密码。
- 工具参数不能指定 mailbox、身份邮箱或密码。
- 服务器固定 Exchange 凭据仅从 .env 读取。
- 无 proxy_、admin_ 工具，无白名单，无跨邮箱例外。
- 每次工具调用向标准输出写一条单行 JSON 审计日志；搜索审计包含完整搜索词和 `limit`。
- 审计不记录邮件正文、草稿/会议内容原文、收件人地址原文、凭据、Token、完整请求头或底层异常正文。
- **本版本尚未实现可信 Gateway/JWT 调用者认证。** LANID 与姓名字段匹配只能校验参数与 OA 记录一致，不能证明请求确由本人发起；可信调用者身份来源留到下一版本。

## 最终工具

1. list_emails
2. todo_emails
3. summary_yesterday
4. search_mail
5. create_mail_draft
6. create_meeting
7. list_meetings

工具失败时仍保留原有“执行失败”文本，并在 structured_content 中返回 `ok=false` 和固定 `error_code`。当前错误码包括 `IDENTITY_NAME_MISMATCH`、`IDENTITY_LOOKUP_FAILED`、`CONFIG_ERROR`、`UPSTREAM_TIMEOUT`、`UPSTREAM_ERROR`、`INVALID_MEETING_TIME`、`EXCHANGE_WRITE_FAILED`，不返回底层异常正文。

## 从零复现

### 1. 检出分支

    git clone --branch codex --single-branch 远端仓库地址 mail-mcp
    cd mail-mcp

### 2. 创建 Python 3.12 环境

Linux：

    python3.12 -m venv .venv
    . .venv/bin/activate

Windows：

    py -3.12 -m venv .venv
    .venv\Scripts\activate

### 3. 安装锁定依赖

    python -m pip install --upgrade pip
    python -m pip install -r requirements.txt

### 4. 创建本地配置

    copy .env.example .env

Linux 使用：

    cp .env.example .env

填写服务器固定 Exchange 凭据、Exchange 地址、OA/ESB 联系人查询参数和 Anthropic-compatible 模型服务。不要提交 .env。

### 5. 运行自动化验证

    python -m pytest -q
    python -m py_compile config.py outlook_client.py mcp_server.py tool_params.py utils/lanid_email.py utils/audit.py
    python scripts/verify_reproduction.py

预期：pytest 全部通过，运行源码编译通过，并输出 REPRODUCTION_OK、TOOL_COUNT=7。

### 6. 启动

    python mcp_server.py

服务通过 SSE 监听 0.0.0.0:7701。调用方按真实 FastMCP Schema 在 `arguments.params` 中传入 `lanid`、`name` 和业务字段。

## Docker 复现

    docker build -t mail-mcp:codex .
    docker run --rm --env-file .env -p 7701:7701 mail-mcp:codex

Docker 只能复现代码和依赖环境；OA、Exchange、LLM、DNS、网络授权仍是外部系统前提。

## 外部系统前提

- Python 3.12.13。
- FastMCP 2.14.7。
- MCP Python SDK 1.29.0。
- exchangelib 5.6.0。
- 固定服务账号已被 Exchange 授予目标用户邮箱的 DELEGATE 权限。
- Pydantic 2.13.4。
- OA/ESB 联系人接口可从运行服务器访问，并能按 LANID 唯一返回有效 `ChinNm1` 和 `EmailAdr`。
- Anthropic-compatible Messages API 可从运行服务器访问。
- 若生产环境需要证明真实调用者身份，必须在下一版本增加可信 Gateway/JWT，并阻止绕过该入口直连 MCP。

完整目标、已知条件和真实双用户验收标准见 TASK_CONTEXT.md。
