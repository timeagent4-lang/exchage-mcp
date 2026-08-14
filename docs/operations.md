# 内网部署与运维

## 部署约束

- V1 仅支持一个进程、一个 Uvicorn worker、一个实例。
- 默认绑定 `127.0.0.1`；内网客户端通过受控反向代理 TLS 访问。
- 禁止生产使用 `--reload`，禁止设置 `WEB_CONCURRENCY` 为非 `1`。
- 运行账户只授予程序目录读取、SQLite 数据目录读写、密钥目录只读权限。
- EWS 出站仅允许访问管理员确认的固定 HTTPS Endpoint；运行时不需要公网。
- JWT 公钥、两套 HMAC keyring、Service Account 密码和内部 CA 不进入仓库。
- `MAIL_MCP_DEV_AUTH_ENABLED` 在生产必须保持 `false`。开发模式也只能监听回环地址，并使用至少 32 字符的随机 Token；不得将该 Token 写入仓库或日志。

## SQLite 备份

服务运行时 SQLite 使用 WAL。推荐通过 SQLite 在线备份 API或停服后同时备份主库、`-wal` 和 `-shm`。最稳妥的维护窗口流程：

1. 从反向代理摘除实例并停止服务。
2. 确认进程锁已释放。
3. 复制数据库、emergency JSONL 和当前/历史审计 keyring 到受控备份位置。
4. 校验备份文件哈希和访问权限。
5. 启动单实例并执行审计验证。

不要只在运行中复制主 `.db` 文件，否则可能遗漏 WAL 中尚未 checkpoint 的提交。

## 审计验证与应急恢复

```powershell
.venv\Scripts\mail-mcp.exe audit-verify `
  --database C:\mail-mcp\data\mail.db `
  --keyring C:\mail-mcp\secrets\audit-keyring.json

.venv\Scripts\mail-mcp.exe emergency-verify `
  --file C:\mail-mcp\data\emergency-audit.jsonl `
  --keyring C:\mail-mcp\secrets\audit-keyring.json

.venv\Scripts\mail-mcp.exe emergency-recover `
  --database C:\mail-mcp\data\mail.db `
  --file C:\mail-mcp\data\emergency-audit.jsonl `
  --keyring C:\mail-mcp\secrets\audit-keyring.json
```

恢复命令只会把已验证事件作为新的 `RECOVERED_RESULT` 追加到主审计链，不修改历史事件，也不删除 emergency 文件。`UNKNOWN` 幂等记录仍禁止自动重试，必须由管理员先在 Exchange 中核对实际结果。

## HMAC 密钥轮换

1. 分别为引用和审计生成至少 32 字节的独立随机密钥。
2. 将新 key ID 和密钥加入对应 keyring，并把 `current_kid` 指向新 key。
3. 原子替换受权限保护的 keyring 文件并重启单实例。
4. 保留旧引用密钥至少 30 分钟以上，覆盖最长引用 TTL。
5. 审计旧密钥必须随历史审计保留，否则历史链无法验证。
6. 轮换后执行审计验证，并用 Mock 或测试身份验证新引用。

## JWT 公钥与 Exchange 凭据轮换

- JWT 公钥轮换需要与签发方协调窗口。V1 使用单个离线公钥文件；切换期间应短暂停服或由签发方避免新旧令牌重叠。
- Exchange 密码通过进程环境更新，重启后生效。不要把密码写入命令行、日志或 `.env.example`。
- 内部 CA 更新后先在测试主机验证证书链；禁止临时关闭 TLS 校验。

## 故障处置

- 401：检查 Token 签名、有效期、issuer 和 audience；日志中不得记录 Token。
- 403：检查 JWT 是否包含 `mail:mcp` scope。
- `PERMISSION_DENIED`：检查 application/membership 是否启用及邮箱是否纳管。
- `EXCHANGE_UNAVAILABLE`：检查 DNS、TCP 443、TLS 链、认证和 EWS 服务；只读请求可由客户端按策略重试。
- `OPERATION_OUTCOME_UNKNOWN` 或 `IDEMPOTENCY_IN_DOUBT`：禁止自动重发，先核对 Sent Items 和审计。
- 审计链验证失败：立即停止写操作，保存数据库和 keyring 的只读副本并升级安全事件。
- 第二实例启动失败：检查是否已有服务；确认后再处理遗留锁，不能直接删除正在被持有的锁文件。
