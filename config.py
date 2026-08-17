import os
from dataclasses import dataclass
from typing import Optional, Tuple

@dataclass
class OutlookConfig:
    """Outlook 配置类"""
    landid: Optional[str] = None
    email: Optional[str] = None
    password: Optional[str] = None
    server: Optional[str] = os.getenv('outlook_host')
    autodiscover: bool = True
    access_type: str = 'delegate'
    delegated_mailboxes: Tuple[str, ...] = ()

    @classmethod
    def from_env(cls):
        """从环境变量创建配置"""
        landid = os.getenv('BEAC_LANDID','BEACN\\lch04604059')
        email = os.getenv('OUTLOOK_EMAIL','shjwx@hkbea.com')
        password = os.getenv('OUTLOOK_PASSWORD','*****')
        server = os.getenv('OUTLOOK_SERVER', '10.192.56.112')
        if not email or not password:
            raise ValueError("OUTLOOK_EMAIL and OUTLOOK_PASSWORD environment variables must be set")

        return cls(landid = landid, email=email, password=password, server=server)

    @classmethod
    def from_admin_env(cls):
        landid = os.getenv("OUTLOOK_ADMIN_LANDID")
        email = os.getenv("OUTLOOK_ADMIN_EMAIL")
        password = os.getenv("OUTLOOK_ADMIN_PASSWORD")
        server = os.getenv("outlook_host")
        if not server or not server.strip():
            server = os.getenv("OUTLOOK_SERVER")
        required = {
            "OUTLOOK_ADMIN_LANDID": landid,
            "OUTLOOK_ADMIN_EMAIL": email,
            "OUTLOOK_ADMIN_PASSWORD": password,
            "outlook_host/OUTLOOK_SERVER": server,
        }
        missing = [
            name for name, value in required.items() if not value or not value.strip()
        ]
        if missing:
            raise ValueError("缺少管理员邮箱配置: " + ", ".join(missing))

        normalized_email = email.strip().lower()
        delegated_mailboxes = tuple(
            dict.fromkeys(
                value.strip().lower()
                for value in os.getenv("OUTLOOK_DELEGATED_MAILBOXES", "").split(",")
                if value.strip()
            )
        )
        if normalized_email in delegated_mailboxes:
            raise ValueError("管理员邮箱不应出现在代理邮箱白名单中")

        return cls(
            landid=landid.strip(),
            email=normalized_email,
            password=password,
            server=server.strip(),
            autodiscover=False,
            access_type="delegate",
            delegated_mailboxes=delegated_mailboxes,
        )
