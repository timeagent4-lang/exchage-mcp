"""个人邮箱与管理员代理邮箱共用的 Outlook 配置。

设计原则：

1. 现有个人请求仍可直接构造 ``OutlookConfig``，因此新增字段都提供兼容默认值。
2. 管理员配置只由服务器环境变量产生，不信任 Agent 或 HTTP 请求传入的管理员身份。
3. ``OUTLOOK_DELEGATED_MAILBOXES`` 是应用白名单，不是 Exchange 授权来源；Exchange
   仍会在真正打开邮箱时验证登录账号是否拥有 FullAccess。
"""

import os
from dataclasses import dataclass
from typing import Optional, Tuple


@dataclass
class OutlookConfig:
    """保存一个 OutlookClient 所需的登录身份、主邮箱和代理邮箱范围。"""

    # landid 决定 Credentials 使用哪个账号登录 Exchange。
    landid: Optional[str] = None
    # email 决定客户端主 Account 打开哪个邮箱；管理员客户端中它就是固定发件邮箱。
    email: Optional[str] = None
    password: Optional[str] = None
    server: Optional[str] = os.getenv("OUTLOOK_SERVER")
    autodiscover: bool = True
    access_type: str = "delegate"
    # 空元组保证现有个人配置无需修改；只有管理员客户端会填充这份白名单。
    delegated_mailboxes: Tuple[str, ...] = ()

    @classmethod
    def from_env(cls):
        """保留原有环境变量构造入口，避免破坏个人模式或现有脚本。"""

        landid = os.getenv("BEAC_LANDID")
        email = os.getenv("OUTLOOK_EMAIL")
        password = os.getenv("OUTLOOK_PASSWORD")
        server = os.getenv("OUTLOOK_SERVER")

        if not email or not password:
            raise ValueError("缺少 OUTLOOK_EMAIL 或 OUTLOOK_PASSWORD")

        return cls(
            landid=landid,
            email=email.strip().lower(),
            password=password,
            server=server,
            autodiscover=False,
            access_type="delegate",
        )

    @classmethod
    def from_admin_env(cls):
        """从服务器环境变量创建固定管理员客户端配置。

        这些值由部署人员或 Secret 注入产生。MCP Tool 不接收 landid、password 或
        from_mailbox 参数，从接口层避免模型把自己提升为任意 Exchange 身份。
        """

        landid = os.getenv("OUTLOOK_ADMIN_LANDID")
        email = os.getenv("OUTLOOK_ADMIN_EMAIL")
        password = os.getenv("OUTLOOK_ADMIN_PASSWORD")
        server = os.getenv("OUTLOOK_SERVER")

        # 管理员登录所需的四个值必须完整，否则错误应在首次管理员工具调用时明确暴露。
        required = {
            "OUTLOOK_ADMIN_LANDID": landid,
            "OUTLOOK_ADMIN_EMAIL": email,
            "OUTLOOK_ADMIN_PASSWORD": password,
            "OUTLOOK_SERVER": server,
        }
        missing = [name for name, value in required.items() if not value]
        if missing:
            raise ValueError("缺少管理员邮箱配置: " + ", ".join(missing))

        normalized_admin_email = email.strip().lower()
        raw_mailboxes = os.getenv("OUTLOOK_DELEGATED_MAILBOXES", "")

        # dict 保留配置顺序并去重；统一小写，避免同一邮箱因大小写产生多个 Account。
        delegated_mailboxes = tuple(
            dict.fromkeys(
                mailbox.strip().lower()
                for mailbox in raw_mailboxes.split(",")
                if mailbox.strip()
            )
        )

        # 管理员主邮箱已经由 self.account 表示，不应再次进入代理聚合范围。
        if normalized_admin_email in delegated_mailboxes:
            raise ValueError("管理员邮箱不应出现在代理邮箱白名单中")

        return cls(
            landid=landid,
            email=normalized_admin_email,
            password=password,
            server=server,
            autodiscover=False,
            access_type="delegate",
            delegated_mailboxes=delegated_mailboxes,
        )

