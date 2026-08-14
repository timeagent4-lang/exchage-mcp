# Exchange 环境检查与验收清单

本清单由 Exchange 管理员与开发人员在真实环境接入时共同确认。任何未验证项目不得出现在兼容性声明中。

## 1. Exchange 与 EWS

- Exchange 产品版本、CU/SU、完整 Build Number 和操作系统版本。
- EWS 是否启用；固定 Endpoint 的准确 URL。
- Endpoint 是否经过反向代理或负载均衡，是否会改写认证或 SOAP 行为。
- 服务端协商得到的 EWS API/schema version。
- MCP 主机到 Endpoint 的 DNS、TCP 443 和网络访问策略。
- 是否存在请求大小、并发、节流或邮件大小限制。

## 2. TLS

- 服务器证书 Subject、SAN、签发链和到期时间。
- 内部根/中间 CA 的 PEM bundle。
- Endpoint 主机名是否与证书 SAN 匹配。
- 允许的 TLS 协议和密码套件是否符合公司基线。
- 是否存在 TLS inspection；如有，提供对应 CA 并记录责任边界。
- 禁止以关闭证书验证作为旧服务器兼容方案。

## 3. Service Account 与认证

- 专用 Service Account UPN/域账号格式。
- 支持 NTLM、Basic 还是后续 OAuth；V1 默认 NTLM。
- Basic 如必须启用，确认只通过 HTTPS，并完成显式风险批准。
- Service Account 是否限制交互式登录。
- 密码轮换周期、锁定策略、到期处置和应急联系人。
- 凭据注入方式和运行账户读取权限。
- Service Account 不应属于 Domain Admin、Organization Management 等无关高权限组。

## 4. Exchange Impersonation 与 Scope

- Management Role Assignment 名称、创建记录和负责人。
- Management Scope 的 RecipientFilter 或准确邮箱范围。
- 至少两个 scope 内测试邮箱：普通用户邮箱和应用超级邮箱。
- 一个 scope 外测试邮箱，用于验证 Exchange 侧拒绝。
- 普通用户邮箱与超级邮箱都存在 Inbox 和 Sent Items。
- Impersonation 下 SendAndSaveCopy 是否保存到实际发件邮箱的 Sent Items。
- Service Account 自身邮箱是否不在无关业务流程中使用。

## 5. 旧版本兼容信息

- 是否早于 Exchange 2013 SP1；这会影响 `text_body` 等字段。
- `Message.supported_fields(account.version)` 是否包含 `in_reply_to` 和 `references`。
- FindItem 对 Body contains、Sender 和日期过滤的实际支持。
- Indexed paging、排序和最大 page size 的实际行为。
- Archive、Recoverable Items 和自建文件夹树在该 Build 的返回方式。
- EWS ServerBusy/BackOff 返回的实际错误类型和建议等待值。
- NTLM 库与服务器域配置是否兼容。

## 6. 受控测试数据

- 普通测试邮箱的 Inbox、Sent Items、自建普通文件夹各至少一封邮件。
- 一封未读邮件，用于验证 FindItem/GetItem 前后 `is_read` 不变。
- 纯文本邮件和 HTML 邮件。
- 带 FileAttachment、ItemAttachment 和超过 5 MiB 附件的邮件。
- 具有 To/Cc 多收件人的邮件，用于 ReplyAll。
- 经批准的内部与外部测试收件人。
- 所有写测试主题使用唯一 POC 标记，便于人工核验。

## 7. 只读能力探测

只读探测先于任何写测试，并记录脱敏报告：

- 实际 Exchange Build 和 EWS API version。
- scope 内 Impersonation 成功，scope 外由 Exchange 拒绝。
- Inbox、Sent Items、自建文件夹的可见性。
- Drafts、Junk、Deleted、Recoverable、Archive 可被识别并在业务层排除。
- 列表、搜索、详情均不改变未读状态。
- 附件列表只读取元数据；只有显式下载才读取内容。
- 线程字段是否受实际版本支持。

报告不得包含密码、原始 SOAP、完整正文、附件内容、真实敏感收件人或 JWT。

## 8. 受控写入验收

所有写入必须由人员明确批准并在专用测试邮箱执行：

1. 普通 USER 发送，确认实际发件人为自己的邮箱，副本位于自己的 Sent Items。
2. 普通 USER 原生 Reply，确认只回复原发件人且未产生重复邮件。
3. ADMIN 从超级邮箱主动发送。
4. ADMIN 回复超级邮箱邮件并执行 ReplyAll。
5. ADMIN 查看普通用户邮件后，由超级邮箱执行跨邮箱关联回复。
6. 不支持线程字段的旧 Build 返回 `THREAD_LINK_BEST_EFFORT`，且只发送一次。
7. 相同幂等键重复调用不产生第二封邮件。
8. 模拟连接中断时不自动重发，结果进入 UNKNOWN/阻断流程。

## 9. MCP 与业务验收

- 无 Token 为 401，缺 scope 为 403。
- 普通用户读取其他邮箱被拒绝。
- ADMIN 只能选择本应用超级邮箱或启用 USER 邮箱。
- ADMIN 和 USER 均无法通过参数指定发件人。
- USER ReplyAll 被拒绝。
- 外发开关、收件人数和四级配额均生效。
- Message/Folder/Attachment/Cursor 引用无法跨应用、用户或邮箱复用。
- 审计链验证通过，准确记录收件人但不包含主题和正文。
- emergency 恢复只追加 `RECOVERED_RESULT`，不篡改历史。

## 10. 最终记录

上线记录必须包含：

- 实际验证日期、Exchange Build、EWS API version。
- 测试邮箱均为非生产专用邮箱的确认。
- 已通过和未通过的能力项。
- 已知限制及对应 warning/error。
- Exchange 管理员、应用负责人和安全审核人的确认记录。

缺少真实 EWS 环境时，自动化测试应跳过 `pytest.mark.ews`；“跳过”不等同于兼容性通过。
