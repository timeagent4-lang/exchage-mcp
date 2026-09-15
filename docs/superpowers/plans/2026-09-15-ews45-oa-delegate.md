# EWS 4.5 OA Delegate Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.
>
> 本侧对话明确禁止子代理，优先级高于上述通用建议；本计划在当前会话使用 `executing-plans` 顺序执行。不得新建其他任务来绕过限制。

**Goal:** 交付可独立启动、保留 OA 与 DELEGATE、覆盖上游默认 28 工具且可由内网拉取测试的新服务。

**Architecture:** 保留上游 `ewsmcp` 业务包及测试，新增 `ews_oa` 身份、隔离、范围、持久化写状态和 MCP 入口。按已验证目标邮箱持有独立 Context，不复用上游单邮箱启动入口。真实 Exchange 验收留在内网，旧服务不变。

**Tech Stack:** Python 3.12（目标内网）、MCP Python SDK 1.x、exchangelib 5.0.3、Pydantic 2、requests、SQLite、pytest/pytest-asyncio、Starlette/Uvicorn SSE；依赖解析后锁定，不使用旧服务虚拟环境。

**Spec:** `docs/superpowers/specs/2026-09-15-ews45-oa-delegate-design.md`，用户已在本侧对话批准。

## Global Constraints

- 不取消 OA，不引入现有 0.4 的应用 API Key 鉴权。
- 不覆盖生产 0.2，不改已有 20 工具服务的入口、依赖、参数或部署。
- 不修改 Exchange 授权，不创建管理员/模拟身份入口，不向用户索取员工密码。
- 本侧只运行离线验证。
- 上游固定提交 `d34f69f148c9e67f8324f84add0f803c516fecf6`，导入 `v5/`，包版本 `4.5.0a1`；保留 MIT 许可证。
- 我方 OA 来源固定提交 `36dddc42bc931c24edb6fe61d059f0b2ed90e893`。
- 新代码仅在 `services/ews45_oa_delegate/`；设计/计划在 `docs/superpowers/`。不修复根目录历史代码。
- 所有 28 工具通过 OA；目标邮箱只能来自 OA 唯一记录 `EmailAdr`。
- 固定服务账号，`DELEGATE`，`autodiscover=False`；不因权限不足降级/提权/换邮箱。
- 普通邮件/草稿删除仅使用 `MoveToDeletedItems`。
- EWS 默认 300 秒，工具预算 420 秒，代理/客户端读取预算建议至少 600 秒。
- 默认回环地址、一个服务进程、无语义检索、无自动生产部署。
- 邮箱内容持久化默认关闭；操作状态持久化必须可用，不能静默退化为内存幂等。
- 旧根目录与新目录分别运行测试，不混装 exchangelib 5.6.0 / 5.0.3。
- 本计划复用真实上游源码，不把示例测试通过误写为所有功能完成。

## 目录与职责

下列 `S/` 在本计划中唯一指 `services/ews45_oa_delegate/`；命令均从 `S/` 执行，Git 提交从仓库根执行。实现步骤中的代码块是必须落地的接口/关键逻辑，不代替完整模块及相关验收测试。

| 路径 | 职责 |
| --- | --- |
| `S/ewsmcp/` | 导入固定上游全部 Python 业务包，针对范围/代理语义做可追踪补丁 |
| `S/tests/` | 导入上游离线测试；保留历史验证证据，安全语义变化逐项说明 |
| `S/pyproject.toml`, `S/requirements.lock`, `S/requirements-dev.lock` | 独立打包与完整依赖锁定 |
| `S/UPSTREAM.md`, `S/upstream-manifest.json`, `S/LICENSE.upstream` | 来源、Git blob 清单、上游原始内容与本地修改记录 |
| `S/ews_oa/identity.py`, `S/ews_oa/oa_protocol.py` | 身份数据类、OA 查号/姓名匹配协议 |
| `S/ews_oa/settings.py` | 服务配置、上游每邮箱 Settings 构造、默认安全值 |
| `S/ews_oa/errors.py`, `S/ews_oa/audit.py` | 安全错误分类和最小审计 |
| `S/ews_oa/scope.py`, `S/ews_oa/gateway.py` | 先归属后正文的 ID 校验、有界 SDK 调用、显式文件夹 |
| `S/ews_oa/runtime.py`, `S/ews_oa/registry.py` | 邮箱上下文租约与回收、28 工具 Schema 包装 |
| `S/ews_oa/ledger.py`, `S/ews_oa/confirmation.py`, `S/ews_oa/dispatch.py` | 持久化操作状态、确认快照、执行与未知状态处理 |
| `S/ews_oa/mirror.py` | 按邮箱和文件夹授权控制同步/缓存读取 |
| `S/ews_oa/server.py`, `S/ews_oa/main.py`, `S/ews_oa/__main__.py` | 唯一受控 MCP/SSE 启动入口 |
| `S/tests/adapter/` | 身份、多邮箱、安全、传输和集成测试 |
| `S/tests/conftest.py`, `S/offline_guard.py` | 原版 fixtures 与默认禁止真实网络的测试插件 |
| `S/scripts/verify_contract.py` | 离线导出 28 工具合同并验证来源、默认配置 |
| `S/docs/`, `S/.env.example`, `S/Dockerfile` | 内网启动、权限、测试和回滚说明 |

目录复核：上游部分测试和脚本以 tests 的父目录查找 ewsmcp/scripts/docs，故保持其原始 `S/tests/` 层级；新增测试单独放 `S/tests/adapter/`。不通过错误根目录导致的空扫描制造通过。

## 已核实的上游接缝

- `ewsmcp.tools.base.ToolSpec`、`Context`，`ewsmcp.tools.build_registry(ctx)` 是工具注册边界。业务处理器签名为 `async handler(ctx, **kwargs) -> dict`。
- `EWSGateway.call(fn)` 将 `fn(account)` 放入线程池；现有 `_build_account()` 使用 `FaultTolerance`，需要替换为无自动写重试的策略。
- `tools/writes.py` 与 `tools/mail_read.py` 有 `_fetch_one/_fetch_many`；`calendar_people.py` 和 `tasks.py` 还有直接 `account.fetch`。所有这些路径都要接入范围检查。
- 上游 `tools/writes.py` 的 `_IDEMPOTENT_SENDS` 仅内存保存且在成功后写入；不能作为新服务的写入保障。
- 上游 `server.build_context` 在审计/别名存储失败时静默降级；新入口不得沿用此启动路径。
- 上游 `SyncEngine._sync_slow_lane` 会读取目录、Calendar、Tasks；新镜像层必须按配置和权限约束，不照搬无条件扫描。
- 上游 `waiting_on` 确实依赖 Sent 镜像；没有镜像时必须明确返回未就绪。

## Task 1：固定源码与可复现离线基线

**Files:** 创建 `S/ewsmcp/`、`S/tests/`、`S/offline_guard.py`、`S/LICENSE.upstream`、`S/UPSTREAM.md`、`S/upstream-manifest.json`、`S/pyproject.toml`、两个锁文件、`S/tests/conftest.py`、`S/tests/adapter/test_provenance.py`。

**Interfaces:** 输入为固定 Git tree/blob；产出可导入的原始 `ewsmcp` 包与原版测试。后续任务不得更新上游 SHA。

- [ ] 先写来源测试；`upstream-manifest.json` 每项包含 `source_path`、`destination_path`、`blob_sha`，文件暂不存在时验证失败。

```python
import hashlib
import json
from pathlib import Path

def test_imported_files_match_pinned_blobs():
    root = Path(__file__).resolve().parents[2]
    manifest = json.loads((root / 'upstream-manifest.json').read_text('utf-8'))
    assert manifest['commit'] == 'd34f69f148c9e67f8324f84add0f803c516fecf6'
    for entry in manifest['files']:
        data = (root / entry['destination_path']).read_bytes()
        header = f'blob {len(data)}\0'.encode()
        assert hashlib.sha1(header + data).hexdigest() == entry['blob_sha']
```

- [ ] 执行 `python -m pytest tests/adapter/test_provenance.py -q`，确认缺失来源文件导致失败；若测试依赖未安装，先建新虚拟环境安装 pytest，再执行，不能将 pytest 缺失当成功的红灯。
- [ ] 经 GitHub tree/blob API 或可用 Git 连接读取固定版本，将 `v5/ewsmcp`、`v5/tests`、必要离线脚本/文档和根 LICENSE 导入对应目录。使用 `apply_patch` 保存文本；Git blob 校验必须基于原始 LF 字节，新增子目录 `.gitattributes` 固定源码/清单为 LF。
- [ ] 导入上游 `pyproject.toml` 的依赖约束，在新项目增加显式 `requests`、Starlette 和开发依赖；不导入上游 `.env` 实际值、不执行 `live_smoke.py`。独立虚拟环境解析并锁定全依赖，记录 Python/平台；分别验证 Python 3.12 Linux 安装路径和本地测试路径，未实际运行的平台只标未测。
- [ ] 在公共 `offline_guard.py` pytest 插件（addopts 显式启用）阻断非回环 `socket.connect/connect_ex`，防止原版测试意外连接 OA/Exchange；不得读取根目录 `.env`。新服务测试仅使用 `example.com` 合成身份。
- [ ] 运行来源测试和 `python -m pytest tests -q`，记录原版基线输出。若失败，区分环境、上游和导入错误，先报告阻塞，不能删除测试继续。
- [ ] 原始导入提交后，将来源校验转为“Git 中导入基线 blob + 当前允许补丁清单”校验，记录每个修改文件，不要求修改后的业务文件仍等于原始 blob。提交 `chore: vendor pinned EWS 4.5 offline baseline`。

## Task 2：OA 与配置的独立实现

**Files:** 创建 `S/ews_oa/__init__.py`、`identity.py`、`oa_protocol.py`、`settings.py`、`errors.py`，以及 `S/tests/adapter/test_identity.py`、`test_settings.py`。

**Interfaces:** `resolve_identity(lanid: str, name: str) -> Identity`；`ServiceSettings.from_env() -> ServiceSettings`；`settings.for_mailbox(identity: Identity) -> ewsmcp.config.Settings`。身份不可变，不储存请求传入的目标邮箱。

- [ ] 身份类型固定如下；OA 包装调用已有协议，不能通过 `.env` 动态替换实现。

```python
from dataclasses import dataclass

@dataclass(frozen=True)
class Identity:
    lanid: str
    name: str
    email: str
```

- [ ] 写测试模拟 OA 唯一/多条/非法邮箱/姓名不符、非 200/非 JSON，验证每次重新调用 OA。复制我方固定提交的现有 OA 测试并改为新包导入；输入检查必须在发出 OA 请求前拒绝空工号/姓名。

```python
from unittest.mock import patch
from ews_oa.identity import resolve_identity

def test_oa_identity_is_resolved_on_each_call():
    from types import SimpleNamespace
    result = SimpleNamespace(lanid='U1', requested_name='测试甲', email='a@example.com')
    with patch('ews_oa.identity.resolve_identity_by_lanid', return_value=result) as lookup:
        assert resolve_identity('U1', '测试甲').email == 'a@example.com'
        assert resolve_identity('U1', '测试甲').email == 'a@example.com'
    assert lookup.call_count == 2
```

- [ ] 执行 `python -m pytest tests/adapter/test_identity.py tests/adapter/test_settings.py -q`，确认针对缺失模块/行为失败，然后导入 `utils/lanid_email.py` 为 `oa_protocol.py`，实现返回 `Identity` 的薄包装并加入安全错误分类。
- [ ] `ServiceSettings` 显式映射既有 OUTLOOK/OA 配置；构造每邮箱上游 Settings 时传 `_env_file=None`，不允许上游 EWS_EMAIL/EWS_USERNAME 覆盖 OA 与公邮来源。默认 `Asia/Shanghai`、300/420 秒、回环监听、`send_enabled=False`、cache false、semantic none。28 工具始终发现，写入开关只控制执行，不隐去工具。
- [ ] 验证服务配置缺失拒绝启动、OA 超时和 EWS 超时独立、密码不出现在 repr/审计、不同邮箱 Settings 互不改写；配置未知字段不得泄漏到工具 handler。
- [ ] 全部新测试通过后提交 `feat: preserve OA identity and service-account configuration`。

## Task 3：显式代理文件夹与读取前范围校验

**Files:** 创建 `S/ews_oa/scope.py`、`gateway.py`、`S/tests/adapter/test_scope.py`、`test_gateway.py`；随后修改四个 `S/ewsmcp/tools/*.py` 中实际 fetch 调用。

**Interfaces:** `MailboxScope.require_parent(account, raw_id: str, allowed_parent_ids: set[str]) -> tuple[str, str | None]`；`DelegateGateway.resolve_folder(account, ref, aliaser)`；`DelegateGateway.fetch_scoped(account, raw_ids, *, kind: str, only_fields=None) -> list`；`DelegateGateway.call(fn)` 保持上游接口。`kind` 取 mail/draft/calendar/contact/task。

- [ ] 先写跨邮箱测试，明确只能读取最小归属元数据，不读取正文。

```python
from types import SimpleNamespace
from unittest.mock import Mock
import pytest
from ews_oa.scope import MailboxScope
from ews_oa.errors import ScopeError

def test_foreign_parent_stops_before_body_fetch():
    account = Mock()
    account.fetch.return_value = [SimpleNamespace(
        id='foreign-item', changekey='ck',
        parent_folder_id=SimpleNamespace(id='foreign-folder'))]
    with pytest.raises(ScopeError):
        MailboxScope.require_parent(account, 'foreign-item', {'own-inbox'})
    assert account.fetch.call_count == 1
    assert set(account.fetch.call_args.kwargs['only_fields']) == {'parent_folder_id'}
```

- [ ] 运行 `python -m pytest tests/adapter/test_scope.py tests/adapter/test_gateway.py -q` 看见真实断言失败，再实现元数据读取、异常元素处理、唯一结果验证、父 ID 比对。通过后才进行字段投影获取，并复核返回的父 ID/changekey；移动或变更时拒绝继续写入。
- [ ] 标准文件夹通过带 OA 邮箱的 distinguished-folder GetFolder 解析；具体 Inbox/Drafts/Sent/Trash/Calendar/Contacts/Tasks 类和参数以已安装 SDK 5.0.3 的源代码/签名为准并写进测试。其他目录只从当前邮箱授权树解析；外来原始文件夹 ID 不直接用于读取。
- [ ] Inbox 解析不枚举其他文件夹。范围映射按工具 kind 选择，逐个文件夹的权限失败形成部分可用结果；未知父目录拒绝，不扩大范围兜底。
- [ ] 网关固定公邮凭据、`DELEGATE`，使用 FailFast；共享的线程池/信号量全局限流，但 Account 和目录缓存每邮箱独立。初始化 BaseProtocol 超时/TLS 仅一次，不能在请求中全局改写；连接关闭不能对其他邮箱执行全局清缓存。
- [ ] 把四个工具包的 raw fetch 路径改为 `ctx.gateway.fetch_scoped`，包括预览、附件、日历、任务和批量操作；业务函数保持真实 SDK Account，不用破坏 SDK 类型检查的伪 Account。
- [ ] 加静态扫描约束：工具包不允许直接 `account.fetch`；范围/网关中的例外逐条审查。单元测试覆盖两邮箱均有公邮权限、B ID 送入 A 仍拒绝，以及 Inbox-only 读成功。
- [ ] 回归通过后提交 `feat: enforce delegated mailbox scope before item reads`。

## Task 4：28 工具合同与多邮箱生命周期

**Files:** 创建 `S/ews_oa/runtime.py`、`registry.py`、`S/tests/adapter/test_registry.py`、`test_runtime.py`。

**Interfaces:** `public_tools() -> list[dict]`；`Runtime.lease(identity: Identity)` 为异步上下文管理器，产出独立 `Context`；`Runtime.close()` 回收当前服务拥有的资源。Context 后续包含 ledger、scope、mailbox_key 及当前调用关联 ID。

- [ ] 先写无网络工具发现测试，逐项断言设计中的 28 名称；业务 schema 深复制，不修改上游全局 ToolSpec。

```python
from ews_oa.registry import public_tools

def test_identity_is_required_for_all_tools():
    tools = public_tools()
    assert len(tools) == len({t['name'] for t in tools}) == 28
    for tool in tools:
        schema = tool['inputSchema']
        assert schema['required'] == ['params']
        assert schema['additionalProperties'] is False
        params = schema['properties']['params']
        assert {'lanid', 'name'} <= set(params['required'])
        assert 'mailbox' not in params['properties']
```

- [ ] 测试失败后，从四个上游 TOOLS 包构建全集；业务 schema 包在 params 内，增加 lanid/name/必要确认与幂等字段，不注册语义工具和旧 search_mail 别名。
- [ ] mailbox_key 使用规范化 OA 邮箱 SHA-256，目录仅使用摘要；短 ID 映射独立数据库，并使用邮箱作用域前缀避免不同数据库都生成 m1 时误认；原始 ID 仍走 Task 3。
- [ ] Runtime 默认最多 16 个邮箱上下文、全局最多 4 个 EWS worker、最多 32 个排队请求、上下文闲置 15 分钟回收；超额返回 busy，不无限建线程。租约引用计数与后台 SDK future 均结束后才能回收。
- [ ] 先写 A/B 并发测试，验证 Settings/Account/数据目录/aliaser/状态计数均隔离；一个上下文关闭不影响另一个；所有资源回收不删除持久化未知操作记录。
- [ ] 执行 `python -m pytest tests/adapter/test_registry.py tests/adapter/test_runtime.py -q`，通过后提交 `feat: isolate mailbox contexts and expose 28 OA-wrapped tools`。

## Task 5：持久化确认与写入结果账本

**Files:** 创建 `S/ews_oa/ledger.py`、`confirmation.py`、`dispatch.py`、`audit.py`，以及 `S/tests/adapter/test_ledger.py`、`test_confirmation.py`、`test_dispatch.py`、`test_audit.py`。

**Interfaces:** `OperationLedger(path: Path)`；`prepare(mailbox, action, target, fingerprint, ttl_s) -> str` 返回操作 ID；`begin(operation_id, mailbox, fingerprint) -> dict` 原子领取执行权；`finish(operation_id, status, result) -> None`；`get(operation_id, mailbox) -> dict`；`recover_inflight() -> int`；`close()`。`dispatch(runtime, tool_name, arguments) -> dict` 为唯一执行链。

- [ ] 写重启后未知状态和相同参数不能再次领取的测试，再实现 SQLite 事务状态机。

```python
import pytest
from ews_oa.ledger import OperationLedger
from ews_oa.errors import OperationBlocked

def test_inflight_survives_restart_without_resend(tmp_path):
    path = tmp_path / 'operations.db'
    store = OperationLedger(path)
    op = store.prepare('a@example.com', 'send_draft', 'draft-1', 'fp', 600)
    store.begin(op, 'a@example.com', 'fp')
    store.close()
    restarted = OperationLedger(path)
    assert restarted.recover_inflight() == 1
    assert restarted.get(op, 'a@example.com')['status'] == 'unknown'
    with pytest.raises(OperationBlocked):
        restarted.begin(op, 'a@example.com', 'fp')
```

- [ ] 状态枚举仅 preview/inflight/success/not_executed/unknown/partial；`BEGIN IMMEDIATE` 领取保证同一操作一次执行。同一邮箱/动作/目标存在 inflight 或 unknown 时，重新预览也不能绕过；重复成功请求可返回回执。批量操作按目标记录子状态，不因一项成功清除其他未知状态。
- [ ] 确认快照包含规范化业务参数、目标 ID/changekey、完整正文摘要、From/Reply-To/To/Cc/Bcc、附件 ID/名称/大小及会议范围/通知对象。使用服务启动生成并持久化的密钥签名，TTL 默认 600 秒，确认只消费一次，签名密钥失败时禁止写入。
- [ ] 顺序固定为 schema -> OA -> 上下文租约 -> capability/recipient policy -> 范围与预览 -> 确认/账本 -> SDK 写 -> 账本终态 -> 脱敏审计。预览与正式写再次读取状态，SDK 支持 changekey 的写入必须携带当前已确认值；不支持原子校验的操作明确记录竞态边界。
- [ ] 420 秒超时不能误当线程已停止：保留 SDK future 与租约，外部响应 unknown；不得为释放锁取消正在执行的同步请求并重新写。原确认/操作 ID 查询只读取已知结果，不触发再次发送。
- [ ] 每个写工具支持 operation_id；不带用户幂等键的写入也返回服务生成 ID。客户端主动换新操作代表新请求，但未知 send_draft 仍按 draft 原始 ID 阻断，不能换确认码重发。
- [ ] 统一错误只保留固定 code/stage/operation_id/request_id，不包含原始异常文本。审计写入失败时在 SDK 写之前拒绝新写；SDK 写之后审计失败不篡改已确定结果。日志仅包含脱敏邮箱标识、工具名、耗时和状态。
- [ ] 用模拟 handler 测试预览零写入、并发只写一次、篡改参数/跨邮箱确认拒绝、超时未知、连接中断、进程恢复、存储不可写和敏感日志不泄漏；运行 `python -m pytest tests/adapter/test_ledger.py tests/adapter/test_confirmation.py tests/adapter/test_dispatch.py tests/adapter/test_audit.py -q`。
- [ ] 全绿后提交 `feat: persist confirmation and uncertain write outcomes`。

## Task 6：邮件业务的代理语义与 SDK 边界

**Files:** 修改 `S/ewsmcp/tools/mail_read.py`、`writes.py`，更新 `S/UPSTREAM.md`；创建 `S/tests/adapter/test_mail_delegate.py`、`test_sdk_write_boundary.py`。

**Interfaces:** 保留上游 6 个读工具、7 个邮件/草稿修改工具的业务字段；经新 dispatch 执行。`disposition` 只允许 trash；返回源 ID/new_id/结果状态，不冒充旧草稿 ID 为已发送 ID。

- [ ] 先写 SDK DeleteItem 服务边界测试：真实 SDK Message + 合成 Account，拦截 `DeleteItem.get` 的 delete_type，不 mock `Message.move_to_trash`。断言实际值为 `MoveToDeletedItems`，权限/解析失败时零 HardDelete 调用。

```python
from unittest.mock import patch
from exchangelib.items import MOVE_TO_DELETED_ITEMS

def test_sdk_trash_argument_is_not_a_response_label(sdk_test_message):
    from exchangelib.services import DeleteItem
    captured = []
    def capture(self, **kwargs):
        captured.append(kwargs['delete_type'])
        return True
    with patch.object(DeleteItem, 'get', capture):
        sdk_test_message.move_to_trash()
    assert captured == [MOVE_TO_DELETED_ITEMS]
```

该文件中定义 `sdk_test_message` fixture：用已安装 SDK 的 `Configuration`、`Account(..., access_type=DELEGATE, autodiscover=False)` 和固定 Exchange Version 构造；设置合成 Inbox/Trash，所有网络服务边界用 monkeypatch 截断，禁止访问真实服务。

- [ ] 运行测试确认缺失/错误路径，再修改 delete_draft/delete_messages 为逐项 `move_to_trash()`，使用调用前 ID 索引返回结果。拒绝 soft/permanent，不使用 bulk_delete 的未经验证对象格式，不返回假成功。
- [ ] 新草稿 author 显式为 OA 邮箱，Sender 由服务器决定；send_draft 重新核对 From，使用 `msg.send(save_copy=True, copy_to_folder=employee_sent)`，以真实 SendItem 边界验证 folder 归属及只调用一次。移除上游内存幂等和绕过确认逻辑，由 Task 5 统一负责。
- [ ] 回复/全部回复/转发保留 SDK 原始关联对象；逐项覆盖 Reply-To、From、代理 Sender、无可回复地址、明确收件人参数行为、去重与不扩散 Bcc。缺少可信收件人时明确失败，不任意回退到服务账号。
- [ ] get_thread 按允许的 Inbox/Sent 分别查询并报告覆盖缺失，不因 Sent 无权而吞掉 Inbox；附件先校验父邮件，默认读取上限 5 MiB、输出最多 20,000 字符，导出只能写当前邮箱受控目录，不接受任意路径。
- [ ] 批量更新/移动跳过会议语义对象并给出固定错误；普通邮件部分成功保持逐项结果。新 ID 不存在时返回 unknown，不伪造回执。
- [ ] 运行 `python -m pytest tests/adapter/test_mail_delegate.py tests/adapter/test_sdk_write_boundary.py tests/test_mail_read.py tests/test_writes.py -q`；上游预期因安全语义变化而调整时必须保留原因和替代断言。提交 `feat: adapt delegated mail writes and native reply flow`。

## Task 7：日历、人员、任务及自动回复

**Files:** 修改 `S/ewsmcp/tools/calendar_people.py`、`tasks.py`、`writes.py`，创建 `S/tests/adapter/test_calendar_delegate.py`、`test_people_tasks_oof.py`。

**Interfaces:** 保留剩余 15 个工具及上游业务 schema；所有实例操作经 kind 范围与对象类型校验。通知型操作走 Task 5；status 返回当前邮箱脱敏信息。

- [ ] 先写独立 GAL 查询不触碰 Contacts 的断言，防止把两种通讯录混为一谈。

```python
from types import SimpleNamespace
from unittest.mock import Mock
import pytest
from ewsmcp.tools.calendar_people import _find_people

@pytest.mark.asyncio
async def test_gal_only_does_not_require_contacts():
    account = Mock()
    account.protocol.resolve_names.return_value = []
    account.contacts.all.side_effect = AssertionError('Contacts was touched')
    async def call(fn):
        return fn(account)
    ctx = SimpleNamespace(gateway=SimpleNamespace(call=call), cache=None)
    result = await _find_people(ctx, query='测试', source='gal')
    account.protocol.resolve_names.assert_called_once()
    assert result['items'] == []
```

- [ ] 执行 `python -m pytest tests/adapter/test_calendar_delegate.py tests/adapter/test_people_tasks_oof.py -q`，针对未实现保护得到红灯后实现。
- [ ] get/list_event 校验 Calendar 范围；create_event 返回实际 ID，含参会人时预览确认才发邀请；update_event 精确区分 None/空字符串，notify=false 使用 SEND_TO_NONE。组织者才可 cancel；组织者响应自己的会议返回固定业务错误，不报泛化上游故障。
- [ ] 重复会议预览展示实例/系列及影响日期；无法识别实例范围时拒绝写入。普通邮件删除与会议取消各走正确 SDK 服务。
- [ ] find_people source=auto 分开查询 GAL/Contacts，部分成功带来源和权限警告；get_contact 为邮箱联系人 ID 时检查 Contacts，目录地址查询只走目录，不用于切换目标邮箱。
- [ ] check_availability 对不可见参会人明确标记 unknown，不能把缺失忙闲当作空闲。OOF 读取/设置权限单独映射；预览展示内外回复受众，未提供外部回复不能静默把内部正文发给外部受众。
- [ ] list/update_task 仅作用当前 Tasks 对象，保存字段与 completion 参数按 SDK 5.0.3 验证；没有字段变化时返回未修改，不假装写入成功。
- [ ] status 不返回全局邮箱数、目录路径、服务账号或其他用户状态。运行新测试及对应上游 calendar/tasks 测试后提交 `feat: adapt calendar people tasks and mailbox settings`。

## Task 8：权限感知镜像与跟进查询

**Files:** 创建 `S/ews_oa/mirror.py`、`S/tests/adapter/test_mirror_scope.py`；修改 `S/ewsmcp/cache/sync.py`、`store.py` 和四个工具包的缓存入口。

**Interfaces:** `MirrorAccess.authorize(context, folder_keys: set[str]) -> None` 每次在线检查；`ScopedSyncEngine` 保持上游 start/stop/status 方法。Context.cache 仅在显式启用时创建。

- [ ] 先写 cache-off 时 waiting_on 返回未就绪测试，不允许空结果成功。

```python
from types import SimpleNamespace
import pytest
from ewsmcp.tools.tasks import _waiting_on
from ewsmcp.errors import ToolError

@pytest.mark.asyncio
async def test_waiting_on_without_mirror_is_not_empty_success():
    with pytest.raises(ToolError) as exc:
        await _waiting_on(SimpleNamespace(cache=None))
    assert exc.value.code == 'cache_not_ready'
```

- [ ] 红灯后实现镜像开关与必要的独立数据目录/同步范围验证；只在 OA 成功建立的上下文内启动。默认同步配置只列 inbox,sent，不隐式同步 Calendar/Tasks/Contacts；配置增加这些目录后才运行对应 slow lane。
- [ ] 每次缓存返回前重新检查涉及源文件夹在线权限；失败不退回旧缓存。同步逐文件夹捕获安全错误，不把一个目录失败视为全部不可用；覆盖范围与水位原样返回。
- [ ] 内容镜像默认保留窗口 365 天、附件临时文件最多 24 小时；清理仅在验证过的每邮箱数据目录，删除镜像旧内容不删除账本未知记录。SQLite 删除后需明确说明普通清理不是磁盘安全擦除。
- [ ] waiting_on 至少需要 Sent 和用于判定回复的 Inbox 覆盖；缺任一项时标 partial，不把未同步回复当作已知未回复。撤权、离线、空目录、已同步零结果分别测试。
- [ ] 执行 `python -m pytest tests/adapter/test_mirror_scope.py tests/test_cache_store.py tests/test_sync_engine.py -q`，通过后提交 `feat: scope mirror access and report incomplete follow-up coverage`。

## Task 9：真实 MCP/SSE 入口、交付与回归

**Files:** 创建 `S/ews_oa/server.py`、`main.py`、`__main__.py`、`S/tests/adapter/test_mcp.py`、`test_sse.py`、`test_delivery.py`、`S/scripts/verify_contract.py`、`S/.env.example`、`S/Dockerfile`、`S/README.md`、`S/docs/INTRANET_TEST.md`、`S/docs/PERMISSIONS.md`、`S/docs/MIGRATION.md`、`S/docs/VALIDATION.md`；修改新项目的入口及上游原入口保护。

**Interfaces:** `build_mcp_server(runtime) -> mcp.server.Server`；`create_sse_app(runtime) -> starlette.applications.Starlette`；`python -m ews_oa` 是唯一默认启动命令。工具输出保留 MCP structuredContent，失败状态不得被外层 HTTP 成功掩盖。

- [ ] 先以真实 MCP 内存流创建客户端，发现并调用工具；断言 OA 拒绝时 gateway 零调用及准确 structuredContent。SSE 用真实 SDK SSE client + 回环 Uvicorn 验证握手/发现/预览/错误，仍阻断所有非回环网络。

```python
from mcp.server import Server
from mcp.types import Tool
from ews_oa.registry import public_tools
from ews_oa.dispatch import dispatch

def build_mcp_server(runtime):
    server = Server('ews-oa-delegate')
    @server.list_tools()
    async def list_tools():
        return [Tool(**row) for row in public_tools()]
    @server.call_tool()
    async def call_tool(name, arguments):
        return await dispatch(runtime, name, arguments)
    return server
```

- [ ] 执行测试得到红灯后实现 SSE 路由 `/sse`、消息路由 `/messages/`、不含敏感状态的 `/healthz`。启动只有配置检查，不预先用假员工身份连接 Exchange。无 OA 的上游 HTTP/stdio 入口不安装为脚本，并对直接运行上游 main 明确拒绝。
- [ ] 锁定 MCP/Starlette 实际已验证版本，检查 SSE Host/Origin 限制与网关路径；默认不允许任意域名/跨域。main 使用 asyncio 运行低层 MCP，阻塞 OA/SDK 留在线程池，不在 event loop 直接执行。
- [ ] `.env.example` 仅示例值，说明权限方向和 Send on Behalf 独立授权、无 OA 登录认证、cache/send 默认关闭、启用真实写入步骤、420/600 秒外部预算和进程数限制。
- [ ] 交付脚本输出 TOOL_COUNT=28、源提交、版本、关键文件摘要、脱敏有效配置及真实/离线验收分栏。文档不含员工工号邮箱、内网地址、密码或真实邮件内容。
- [ ] 全量执行 `python -m pytest tests -q`、`python -m compileall -q ews_oa ewsmcp`、`python scripts/verify_contract.py`；从干净虚拟环境按 lock 再安装复验。旧根目录基线只在独立旧环境验证，不改动失败测试。新旧差异清单只允许本计划路径。
- [ ] 本地提交 `feat: deliver isolated OA delegate MCP service`；经 Git 或已连接 GitHub API 发布独立分支，不强推或覆盖原分支。再从远端读回提交/文件 SHA，确认不是仅有本地提交，才告诉内网拉取。
- [ ] 内网说明包含精确仓库/分支/提交、独立目录/端口、28 工具权限矩阵、只读先行和指定测试对象写入。公开结果只写“离线通过/真实未测”，不能写生产验收成功。

## 检查点和停止条件

- Task 1 原版基线失败、无法取得固定源码或许可证、依赖无法安装：停止并报告真实证据。
- Task 3/5/6 任何跨邮箱读取、写入重放或 HardDelete 路径：阻止对外发布可执行候选。
- SDK 不支持设计中的原子保护：标明具体操作与实际竞态，保守拒绝危险路径；不能擅自删去安全要求。
- 未获内网真实权限不阻塞离线代码实现，但必须阻止“已验证全部28项真实可用”的结论。
- 当前对话顺序执行，按测试通过的任务形成可审查提交；阶段完成不自动部署或继续真实邮箱写入。

## 设计覆盖自检

| 设计章节 | 负责步骤 |
| --- | --- |
| 基线、独立依赖、来源/许可证 | Task 1 / 9 |
| OA、固定公邮、DELEGATE、可信入口前提 | Task 2 / 3 / 9 |
| 权限、28 工具和名称兼容 | Task 3 / 4 / 7 / 9 |
| 多邮箱、ID、生命周期及撤权 | Task 3 / 4 / 8 |
| 预览、SDK 删除/发送、未知与重启 | Task 5 / 6 / 7 |
| 镜像、跟进、附件与敏感数据 | Task 6 / 8 |
| 错误、审计、SSE、运行配置 | Task 2 / 5 / 9 |
| 离线、内网、回滚与真实状态区分 | Task 1 / 9 |
