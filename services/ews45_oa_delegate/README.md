# EWS MCP 4.5：OA + DELEGATE 独立测试服务

保留 OA 工号/姓名校验，用固定服务公邮凭据，以 `DELEGATE` 访问 OA 解析出的员工邮箱。基于固定上游 `4.5.0a1`，提供 **28 个工具名**，不覆盖现有 0.2 或内网 20 工具服务。

**这是供内网验收的候选代码，不是生产上线包。** 当前证据是离线测试、真实 SDK 服务边界测试以及本机回环 MCP/SSE 握手；没有连接真实 OA/Exchange。Linux/Docker 尚未执行验证。上游名称、字段不等于生产兼容保证，限制见下文。

## 先确认授权与入口

- **员工邮箱 → 固定服务公邮**：员工邮箱授予该服务账号所需文件夹权限；不是只给公邮自身授权，也不是修改 `access_type` 就自动获得权限。不需要员工密码、不新增 impersonation 权限。
- 只读/编辑/删除/移动/代发分别核实。发件箱副本、DeletedItems、Calendar、Contacts、Tasks 不能由 Inbox 权限推定；Send on Behalf 单独确认。[完整权限表](docs/PERMISSIONS.md)。
- **OA 是“工号和姓名匹配并解析邮箱”，不是登录认证。** 本服务不验证请求人的登录会话。只允许已认证的可信网关访问，且网关必须绑定登录用户与 `params.lanid/name`，禁止模型或调用方冒填他人身份。缺这一层不得用于多用户真实邮箱。
- 默认只监听 `127.0.0.1:7805`。Host/Origin 检查不能代替鉴权，不能直接暴露公网/普通内网用户。没有新增应用 API Key/JWT 鉴权。

## 拉取与离线验证

仓库：`https://github.com/timeagent4-lang/exchage-mcp.git`，分支：`codex-ews45-oa-delegate`。

独立分支发布已获用户确认；不合并旧分支、不创建 PR、不部署。
拉取时应核对交付回执中经远端读回确认的精确提交号，不能只凭本地检查点判断版本。
见 [接续记录](docs/RESUMPTION.md) 和 [验证记录](docs/VALIDATION.md)。

在**新的本地目录**执行，禁止覆盖正在运行的服务：

```bash
git clone --branch codex-ews45-oa-delegate https://github.com/timeagent4-lang/exchage-mcp.git ews45-oa-test
cd ews45-oa-test/services/ews45_oa_delegate
git rev-parse HEAD
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.lock
.venv/bin/python -m pip install --no-deps -e .
.venv/bin/python -m pytest tests -q
.venv/bin/python scripts/verify_contract.py
```

Windows 使用 `python` 创建虚拟环境，后续解释器换为 `.venv/Scripts/python.exe`。源码溯源测试需要完整 Git 历史，请勿 shallow clone。安装失败须报告具体依赖，不要偷偷换版本或借用生产 venv。锁定环境与验证记录见 [VALIDATION](docs/VALIDATION.md)。

## 配置及启动

把 `.env.example` 复制到新的、仅服务账号可读的 `.env`，在内网填写本地已有 OA 参数和服务账号凭据。示例均为假值；不要上传 `.env`、员工资料或邮箱内容。`EWS_OA_DATA_DIR` 必须是新建的本机绝对路径，非共享盘、云同步目录，服务用户独占。

```bash
.venv/bin/python -m ews_oa --env-file .env --check-config
.venv/bin/python -m ews_oa --env-file .env
```

`--check-config` 不联网，仅检查配置并打印无凭据开关。没有自动加载老服务 `.env`。进程已有环境变量优先于显式 `.env`。

- SSE：`http://127.0.0.1:7805/sse`；MCP 客户端根据握手地址向 `/messages/` POST。
- 健康检查：`/healthz`，不返回邮箱/凭据。只支持该独立 SSE 入口；无 OA 的上游 main 已禁用，不安装原 CLI。
- EWS HTTP 超时默认 **300 秒**，单工具预算 **420 秒**；可信网关和 MCP 客户端读取/空闲预算至少 **600 秒**，关闭 SSE 缓冲。**写超时不等于未执行。**
- 每个数据目录只允许一个进程、一个 worker。保留 `operations.db`、确认密钥和审计；禁止为消除 unknown 删除数据库或重置环境。
- `EWS_OA_SEND_ENABLED=false` 默认禁止发送邮件/会议通知/设置自动回复的执行，仍允许预览。**它不是全局只读开关**：其他写操作也必须经过两阶段确认，首次测试只调用只读工具。
- `EWS_OA_CACHE_ENABLED=false` 默认不镜像正文。启用后只同步明确列出的文件夹。
- TLS 校验默认开启；优先安装内网 CA。`INSECURE_SKIP_VERIFY=true` 是显式风险配置，不代表安全生产设置。
- 可选 `Dockerfile` 是未验证的部署模板；需内网单独构建验收、持久化 `/data`、限制宿主端口且不能与旧服务共用卷。

## 调用约定

所有业务字段放在 `arguments.params`；`lanid/name` 每次必填。目标邮箱不接受 email 参数、请求头或模型指定。

```json
{"name":"search_messages","arguments":{"params":{"lanid":"TEST_LANID","name":"测试姓名","folder":"f:inbox","subject":"验收","limit":5}}}
```

**所有写工具**（包括建草稿、静默改日历）均先预览，再用完全相同参数加上 `operation_id` 和 `confirm_token` 确认。确认前应展示实际对象、收件人、内容摘要和影响范围，由调用侧取得用户同意；不能自动确认。

```json
{"name":"send_draft","arguments":{"params":{"lanid":"TEST_LANID","name":"测试姓名","draft_id":"服务返回的草稿ID","idempotency_key":"本次业务唯一编号"}}}
```

预览返回操作号及令牌；确认请求保留上述参数并追加两字段。发生超时、断线或 `unknown/partial/inflight` 时，**只查询原操作号**：

```json
{"name":"send_draft","arguments":{"params":{"lanid":"TEST_LANID","name":"测试姓名","operation_id":"预览返回的原操作号"}}}
```

不自动重发、不换 idempotency_key。重启把未完操作保守标记 unknown；服务不会因旧确认令牌或同一 key 重发。确需人工消除未知状态，先只读核对 Sent/Inbox/草稿与审计，保留证据并另行设计受控对账，本版本没有自动解锁或重发功能。

## 28 项能力与适配差异

| 类别 | 工具 | 数量 |
| --- | --- | ---: |
| 邮件只读 | list_folders, search_messages, get_message, get_thread, get_attachment, get_mailbox_overview | 6 |
| 草稿/邮件写入 | create_draft, update_draft, delete_draft, send_draft, update_messages, move_messages, delete_messages | 7 |
| 日历 | list_events, get_event, create_event, update_event, respond_to_event, cancel_event | 6 |
| 忙闲 | check_availability | 1 |
| 目录/联系人 | find_people, get_contact | 2 |
| 任务 | list_tasks, update_task | 2 |
| 跟进 | waiting_on | 1 |
| 自动回复 | get_oof_settings, set_oof | 2 |
| 状态 | get_server_status | 1 |

保留原工具名，但安全边界更严格：

- 回复/回复全部/转发用 `create_draft(mode=reply/reply_all/forward, reply_to=原邮件ID)`，走原生 EWS 对象，随后再 `send_draft`。不靠改 `Re:` 伪造关联；优先 Reply-To，再 From；明确指定的收件人有效。
- 发件副本在员工 Sent。发送后旧草稿 ID 被消费，**不是**投递邮件或 Sent 副本 ID；移动后使用返回的新 ID，旧别名不暗中改绑。
- 普通删除只有 `MoveToDeletedItems`，不支持 SoftDelete/HardDelete，也不在权限失败时降级。会议邀请/取消通知不是普通邮件，普通修改/删除拒绝它们。
- 原始 ID 先仅取父文件夹/版本，证明属于当前员工再取内容；别名、Account、上下文、账本、确认分别隔离。收到外来别名直接拒绝。
- 日历写入拒绝重复系列主项；只能操作明确的单项/实例。修改/取消需要本人是组织者；响应本人组织的会议返回业务拒绝。
- `set_oof` 未给外部正文时受众 None；显式外部正文会把受众设为 All，必须在预览中确认，不复制内部正文到外部。
- 多源读取按文件夹报告 partial；忙闲未知不推断为空闲。Contacts 是员工邮箱联系人；GAL 是组织目录，不是同一数据源。
- 镜像采用**有限窗口全量刷新**，不是上游无界增量/全树扫描。默认最多365天、每文件夹2000项，每120秒刷新；超量标记 truncated。仅 `waiting_on` 使用镜像，其他读取走在线 EWS；不支持语义搜索，`fresh` 字段为兼容而保留。
- 镜像可选 inbox/sent/drafts/trash/calendar/tasks；不镜像 Contacts。跟进需 Inbox+Sent 完整水位、当前在线权限及候选项版本检查，仅表示“窗口内未见后续来信”，不是没人回复的证明。
- 附件读取最多5 MiB，文本最多20000字符，保存到本邮箱目录唯一文件名。附件清理在后续导出时删除超过24小时的旧导出，并非定时清扫；镜像关闭不自动删除旧库。SQLite普通删除不等于安全擦盘。
- 确认检查及 SDK ChangeKey 可减少竞态，但外部 Outlook 并发写入、部分 Exchange 操作不提供原子 Compare-and-Swap（如 OOF）；不能承诺跨客户端事务或 exactly-once 投递。遇到不能确定的结果保留 unknown。

## 交付入口

- [内网 AI 测试步骤及停止条件](docs/INTRANET_TEST.md)
- [28 工具权限表](docs/PERMISSIONS.md)
- [与现有20工具服务的迁移区别](docs/MIGRATION.md)
- [验证记录、已知限制](docs/VALIDATION.md)
- [上游版本/补丁溯源](UPSTREAM.md)

本目录的 README 是新服务运行说明。保留的 `DESIGN.md`、`docs/API.md` 是原版文档，不能覆盖本适配的 OA、确认、删除或缓存约定。
