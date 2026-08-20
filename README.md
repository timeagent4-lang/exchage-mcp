# 邮件 MCP：自邮箱访问方案

本分支是可复现的最终实现。它只暴露 7 个原始个人工具，使用服务器固定 Exchange 服务凭据，并把 Gateway 注入的可信 x-email 作为每次请求唯一允许访问的邮箱。

## 安全边界

- Gateway 先认证用户，并覆盖可信 x-email。
- MCP 不接收用户 Exchange 密码。
- 工具参数不能指定 mailbox、LANID、身份邮箱或密码。
- 服务器固定 Exchange 凭据仅从 .env 读取。
- 无 proxy_、admin_ 工具，无白名单，无跨邮箱例外。
- 生产网络必须阻止用户绕过 Gateway 直连 7701。

## 最终工具

1. list_emails
2. todo_emails
3. summary_yesterday
4. search_mail
5. create_mail_draft
6. create_meeting
7. list_meetings

工具失败时仍保留原有“执行失败”文本，并在 structured_content 中返回 `ok=false` 和固定 `error_code`。当前错误码包括 `IDENTITY_MISSING`、`CONFIG_ERROR`、`UPSTREAM_TIMEOUT`、`UPSTREAM_ERROR`、`INVALID_MEETING_TIME`、`EXCHANGE_WRITE_FAILED`，不返回底层异常正文。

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

填写服务器固定 Exchange 凭据、Exchange 地址和 Anthropic-compatible 模型服务。不要提交 .env。

### 5. 运行自动化验证

    python -m pytest -q
    python -m py_compile config.py outlook_client.py mcp_server.py
    python scripts/verify_reproduction.py

预期：42 项测试通过，三份运行源码编译通过，并输出 REPRODUCTION_OK、TOOL_COUNT=7。

### 6. 启动

    python mcp_server.py

服务通过 SSE 监听 0.0.0.0:7701。真实调用必须从 Gateway 进入并携带其覆盖后的 x-email。

## Docker 复现

    docker build -t mail-mcp:codex .
    docker run --rm --env-file .env -p 7701:7701 mail-mcp:codex

Docker 只能复现代码和依赖环境；Exchange、Gateway、LLM、DNS、网络授权仍是外部系统前提。

## 外部系统前提

- Python 3.12.13。
- FastMCP 2.14.7。
- exchangelib 5.6.0。
- 固定服务账号已被 Exchange 授予目标用户邮箱的 DELEGATE 权限。
- Gateway 保证 x-email 来自真实认证结果。
- Gateway 覆盖客户端伪造的同名请求头。
- Anthropic-compatible Messages API 可从运行服务器访问。

完整目标、已知条件和真实双用户验收标准见 TASK_CONTEXT.md。
