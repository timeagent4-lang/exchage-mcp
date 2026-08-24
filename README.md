# 邮件 MCP：参数身份校验方案

本分支保留 7 个个人邮件工具。每个工具只暴露一个 `params` 对象，调用方每次传入 LANID 和中文姓名；MCP 按 LANID 查询 OA/ESB，并在访问 Exchange 前校验 OA 返回的 LANID、中文姓名和邮箱。

## 当前身份边界

- 所有工具要求 `params.lanid` 和 `params.user_name`，其中 `user_name` 表示中文姓名。
- OA 查询结果必须唯一。
- OA 返回的 `LANIDCd1` 必须与请求 LANID 一致；比较前去除可选域前缀和首尾空格，大小写不敏感。
- OA 返回的 `ChinNm1` 必须与请求中文姓名去除首尾空格后完全一致。
- 两项一致后，才接受 OA 返回的 `EmailAdr` 并初始化 Exchange 客户端。
- MCP 不接收用户 Exchange 密码、目标邮箱或服务账号凭据。
- 服务器固定 Exchange 凭据仅从 `.env` 读取。
- OAuth 当前未开启，`lanid + user_name` 的 OA 一致性校验不等同于登录认证；本模式只能用于受控测试网络或可信调用方。
- 未接入 OAuth 或可信 Gateway 前，不得把 7701 暴露给普通用户或公网。

## 最终工具

1. `list_emails`
2. `todo_emails`
3. `summary_yesterday`
4. `search_mail`
5. `create_mail_draft`
6. `create_meeting`
7. `list_meetings`

所有工具的调用参数统一放在 `arguments.params`。例如：

```json
{
  "name": "search_mail",
  "arguments": {
    "params": {
      "lanid": "user01",
      "user_name": "张三",
      "query": "项目验收",
      "limit": 10
    }
  }
}
```

无额外业务参数的工具也要传身份对象：

```json
{
  "name": "list_emails",
  "arguments": {
    "params": {
      "lanid": "user01",
      "user_name": "张三"
    }
  }
}
```

工具失败时保留“执行失败”文本，并在 `structured_content` 中返回 `ok=false` 和固定 `error_code`。当前错误码包括 `IDENTITY_MISSING`、`IDENTITY_LOOKUP_FAILED`、`CONFIG_ERROR`、`UPSTREAM_TIMEOUT`、`UPSTREAM_ERROR`、`INVALID_MEETING_TIME`、`EXCHANGE_WRITE_FAILED`，不返回底层异常正文。

## 从零复现

### 1. 检出改版分支

```bash
git clone --branch codex-params-lanid --single-branch 远端仓库地址 mail-mcp
cd mail-mcp
```

原有请求头身份实现保留在 `codex` 分支。

### 2. 创建 Python 3.12 环境

Linux：

```bash
python3.12 -m venv .venv
. .venv/bin/activate
```

Windows：

```powershell
py -3.12 -m venv .venv
.venv\Scripts\activate
```

### 3. 安装锁定依赖

```bash
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

### 4. 创建本地配置

Windows：

```powershell
Copy-Item .env.example .env
```

Linux：

```bash
cp .env.example .env
```

填写服务器固定 Exchange 凭据、Exchange 地址、OA/ESB 联系人查询参数和 Anthropic-compatible 模型服务。不要提交 `.env`。

### 5. 运行自动化验证

```bash
python -m pytest -q
python -m py_compile config.py outlook_client.py mcp_server.py utils/lanid_email.py
python scripts/verify_reproduction.py
```

预期：测试全部通过，源码编译通过，并输出 `REPRODUCTION_OK`、`PARAMS_SCHEMA_OK`、`TOOL_COUNT=7`。

### 6. 启动

```bash
python mcp_server.py
```

服务通过 SSE 监听 `0.0.0.0:7701`。测试调用方直接在每次工具调用的 `params` 中传 LANID 和中文姓名。

## Docker 复现

```bash
docker build -t mail-mcp:params-lanid .
docker run --rm --env-file .env -p 127.0.0.1:7701:7701 mail-mcp:params-lanid
```

Docker 只能复现代码和依赖环境；Exchange、OA/ESB、LLM、DNS、网络授权仍是外部系统前提。

## 外部系统前提

- Python 3.12.13。
- FastMCP 2.14.7。
- exchangelib 5.6.0。
- 固定服务账号已被 Exchange 授予目标用户邮箱的 DELEGATE 权限。
- OA/ESB 联系人接口可从运行服务器访问。
- OA 唯一联系人结果包含 `LANIDCd1`、`ChinNm1` 和有效的 `EmailAdr`。
- Anthropic-compatible Messages API 可从运行服务器访问。

完整目标、已知条件和验收标准见 `TASK_CONTEXT.md`。
