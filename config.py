import os
from dataclasses import dataclass
from typing import Optional


@dataclass
class OutlookConfig:
    """Exchange 连接配置。凭据来自服务器，邮箱来自可信请求身份。"""

    landid: Optional[str] = None
    email: Optional[str] = None
    password: Optional[str] = None
    server: Optional[str] = None
    autodiscover: bool = False
    access_type: str = "delegate"

    @classmethod
    def from_service_env(cls, target_email: str) -> "OutlookConfig":
        """使用固定服务凭据连接当前请求者的邮箱。"""

        landid = os.getenv("OUTLOOK_ADMIN_LANDID")
        password = os.getenv("OUTLOOK_ADMIN_PASSWORD")
        server = os.getenv("OUTLOOK_SERVER") or os.getenv("outlook_host")
        email = (target_email or "").strip().lower()

        required = {
            "OUTLOOK_ADMIN_LANDID": landid,
            "OUTLOOK_ADMIN_PASSWORD": password,
            "OUTLOOK_SERVER": server,
        }
        missing = [
            name for name, value in required.items() if not value or not value.strip()
        ]
        if missing:
            raise ValueError("缺少 Exchange 服务账号配置: " + ", ".join(missing))
        if not email or "@" not in email:
            raise ValueError("缺少或无效的可信 x-email")

        return cls(
            landid=landid.strip(),
            email=email,
            password=password,
            server=server.strip(),
            autodiscover=False,
            access_type="delegate",
        )
