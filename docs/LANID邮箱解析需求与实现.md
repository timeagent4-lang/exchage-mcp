# LANID 解析邮箱需求与实现

更新日期：2026-08-25

## 需求

智能体平台调用邮件 MCP 时，在每个工具的 `params` 中显式提供请求者 `lanid` 和 `name`，不提供目标邮箱。邮件 MCP 必须只按 LANID 查询 OA，并用 OA 姓名校验显式姓名后解析邮箱。

本版本的 `lanid + name` 是显式声明和 OA 一致性校验，不是可靠调用者认证。可信 Gateway/JWT 身份来源将在下一版本实现。

## 身份链

1. FastMCP Schema 要求顶层只有必填 `params`，每个 Params 必填 `lanid` 和 `name`。
2. 请求者字段去除首尾空白后不能为空；搜索词、标题和正文等业务字符串不做全局清理。
3. `lanid` 为 `user01` 时保持不变；为 `DOMAIN\\user01` 时只在 OA 查询入口取 `user01`。
4. MCP 按 ESB 协议构造 Head 和 Body，只有 `Body.LANIDCd` 放无域前缀 LANID；`Body.ChinNm` 保持空字符串，不向 OA 发送 `params.name`。
5. OA/ESB 响应必须在 `Body.CtclnfoArry` 中返回且仅返回一条联系人记录。
6. OA `ChinNm1` 与显式 `params.name` 分别去除首尾空白后精确比较；缺失、无效或不一致均拒绝。
7. 姓名匹配后，MCP 才从同一记录取得并校验 `EmailAdr`。
8. MCP 使用服务器固定 Exchange 凭据连接该邮箱，继续执行原有 7 个工具。

工具参数不能指定目标邮箱。零条结果、多条结果、无效姓名、姓名不一致、空邮箱或无效邮箱都拒绝访问 Exchange。

## 配置

服务器 `.env` 需要增加：

    OA_BASE_URL=
    OA_PATH=
    OA_SVC_CD=
    OA_SVC_SCN=
    OA_CNSMR_SYS_ID=
    OA_TLR_NO=
    OA_TIMEOUT=30

这些值来自真实 OA/ESB 接口配置，不在代码中设置默认业务值，也不能提交真实地址或机构参数。

## 文件

- `utils/lanid_email.py`：生产解析实现。
- `tool_params.py`：请求者字段与七工具 Params 模型。
- `mcp_server.py`：从 `params.lanid/name` 初始化当前邮箱客户端。
- `utils/audit.py`：记录工具、请求者、身份校验状态和安全参数摘要。
- `tests/test_lanid_email.py`：请求报文、前缀处理、姓名比较和唯一结果测试。
- `archive/lanid-email-lookup-photo-reconstruction.py`：五张照片的可读还原版，不参与运行。

## 安全约束

- 不记录完整 OA 请求、响应、目标邮箱或联系人响应原文。
- 不接受 mailbox、目标 email 或密码工具参数。
- OA 查询或姓名校验失败时不回退到请求邮箱，也不回退到管理员邮箱。
- 工具数量保持 7，不新增公开联系人查询工具。
- 每次工具调用输出一条 JSON 审计；搜索记录完整搜索词，其他内容按长度、数量或布尔值摘要。
- Gateway/JWT 未完成前，不把 OA 字段一致性描述为本人认证。
