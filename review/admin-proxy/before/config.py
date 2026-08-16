"""照片推断的现有 Outlook 配置。

这不是生产源码的逐行副本，只复原手机照片中与本次改造相关的配置结构。
原实现通过 dataclass 保存员工登录名、邮箱、密码和 Exchange Server；个人请求也可以
由 ``mcpserver.py`` 直接传入这些字段，而不是必须调用 ``from_env()``。
"""

import os
from dataclasses import dataclass
from typing import Optional


@dataclass
class OutlookConfig:
    """保存一个个人 Outlook/EWS 客户端需要的连接参数。"""

    # landid 是登录 Exchange 的域账号或员工编号，不等同于目标邮箱地址。
    landid: Optional[str] = None
    # email 是当前 Account 要打开的主邮箱地址。
    email: Optional[str] = None
    # password 来自环境变量或请求 Header 解密结果。
    password: Optional[str] = None
    # 内网 Exchange Server 地址；照片显示服务器地址来自环境变量。
    server: Optional[str] = os.getenv("OUTLOOK_SERVER")
    autodiscover: bool = True
    access_type: str = "delegate"

    @classmethod
    def from_env(cls):
        """从环境变量创建个人邮箱配置。

        环境变量的精确命名根据照片推断。现有 MCP 请求路径通常直接从 Header 构造配置，
        这个方法主要用于脚本或本地运行。
        """

        landid = os.getenv("BEAC_LANDID")
        email = os.getenv("OUTLOOK_EMAIL")
        password = os.getenv("OUTLOOK_PASSWORD")
        server = os.getenv("OUTLOOK_SERVER")

        if not email or not password:
            raise ValueError("缺少 OUTLOOK_EMAIL 或 OUTLOOK_PASSWORD")

        return cls(
            landid=landid,
            email=email,
            password=password,
            server=server,
            autodiscover=False,
            access_type="delegate",
        )

