# 管理员代理邮箱审核包

这个目录用于审核“在现有个人邮箱 MCP 上增加固定管理员代理邮箱能力”的设计和代码，不是当前仓库 `src/mail_mcp` 复杂实现的替代入口。

## 目录说明

- `before/`：根据手机照片复原的最小现有流程，仅覆盖本次改动相关代码。
- `after/`：在上述最小流程上加入管理员代理邮箱能力的完整建议代码。
- `changes.diff`：`before/` 与 `after/` 的统一差异，便于逐段审核。

两组文件都包含：

- `config.py`
- `outlook_client.py`
- `mcpserver.py`

## 重要边界

1. 原始软件禁止下载、复制和截图，`before/` 不是生产源码的逐行备份。
2. 照片未覆盖的 MySQL、LLM 总结、日历和其他 MCP 工具没有复原。
3. Header 名、密码解密函数 import、FastMCP 版本相关 import 和部分 `exchangelib` 字段根据照片与常见用法推断。
4. `after/` 是供合并到内网源码的审核实现，不会被当前仓库入口自动加载。
5. 没有连接内网 Exchange，也没有运行功能测试；只做 Python 语法和 Git 差异检查。

## 建议审核顺序

1. 先看 `../../docs/review/conversation-summary.md` 了解需求演变和已经批准的选择。
2. 再看 `../../docs/review/admin-proxy-design.md` 了解最终架构、接口和权限边界。
3. 查看 `before/mcpserver.py` 中个人请求 Header 到 `OutlookClient` 的现有链路。
4. 查看 `after/config.py` 中管理员凭据和代理邮箱白名单从哪里产生、在哪里读取。
5. 查看 `after/outlook_client.py` 中 `_connect()`、`_create_account()` 和 `get_delegated_account()`，理解登录身份与目标邮箱的区别。
6. 查看 `after/mcpserver.py` 中 `proxy_*`、`admin_*` 工具参数、返回结构和聚合逻辑。
7. 最后用 `changes.diff` 对照所有新增与修改。

## 内网合并前必须核对

- 真实文件名是否是 `outlook_client.py`，以及 import 的大小写。
- 密码解密函数是否确实为 `utils.rsa.decrypt_message`。
- 请求 Header 是否确实为 `x-lanid`、`x-email`、`x-encrypted-password`。
- 真实 FastMCP 是否支持 `ToolResult.structured_content` 和 MCP `EmbeddedResource`。
- `exchangelib` 版本是否具有本文使用的异常类和附件字段。
- 生产 Exchange 是否给管理员登录账号授予目标邮箱 FullAccess。
- 如果登录账号与管理员发件邮箱不同，是否另行授予管理员邮箱 FullAccess 和 Send As。

## 两条身份链

个人工具仍然使用：

```text
请求 Header -> 员工 OutlookConfig -> 员工 self.account
```

新增工具使用：

```text
服务器环境变量 -> 管理员 OutlookConfig -> 管理员 self.account
                                      -> 白名单代理 Account
```

应用白名单只决定 MCP 是否允许尝试访问；最终能否打开目标邮箱仍由 Exchange 权限决定。
