import os
from dataclasses import dataclass
from typing import Optional

@dataclass
class OutlookConfig:
    """Outlook 配置类"""
    landid: Optional[str] = None
    email: Optional[str] = None
    password: Optional[str] = None
    server: Optional[str] = os.getenv('outlook_host')
    autodiscover: bool = True
    access_type: str = 'delegate'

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
