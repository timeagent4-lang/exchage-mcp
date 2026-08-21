# LANID 解析邮箱需求与实现

更新日期：2026-08-21

## 需求

智能体平台调用邮件 MCP 时只可靠提供当前用户的 LANID，不提供邮箱。邮件 MCP 必须自行查询用户邮箱，同时继续满足“每个用户只能访问自己的邮件和日程”。

## 身份链

1. Gateway 完成登录认证，并覆盖请求头 x-lanid。
2. MCP 只从真实 FastMCP HTTP 请求读取 x-lanid。
3. 输入为 `user01` 时保持不变；输入为 `DOMAIN\\user01` 时仅取 `user01`。
4. MCP 按照片中的 ESB 协议构造 Head 和 Body，Body.LANIDCd 只放无域前缀 LANID。
5. OA/ESB 响应必须在 Body.CtclnfoArry 中返回且仅返回一条联系人记录。
6. MCP 从该记录的 EmailAdr 取得并校验邮箱。
7. MCP 使用服务器固定 Exchange 凭据连接该邮箱，继续执行原有 7 个工具。

请求中的 x-email 被忽略，不能覆盖查询结果。零条结果、多条结果、空邮箱或无效邮箱都拒绝访问 Exchange。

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
- `mcp_server.py`：从 x-lanid 初始化当前邮箱客户端。
- `tests/test_lanid_email.py`：请求报文、前缀处理和唯一结果测试。
- `archive/lanid-email-lookup-photo-reconstruction.py`：五张照片的可读还原版，不参与运行。

## 安全约束

- Gateway 必须覆盖 x-lanid，普通用户不能直连 7701。
- 不记录完整 OA 请求、响应、邮箱或联系人信息。
- 不接受 mailbox、email 或 LANID 工具参数。
- OA 查询失败时不回退到 x-email，也不回退到管理员邮箱。
- 工具数量保持 7，不新增公开联系人查询工具。
