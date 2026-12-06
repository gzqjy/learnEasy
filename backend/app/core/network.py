"""局域网 IP 探测与手机扫码公网/局域网访问基址解析工具。"""

from __future__ import annotations

import socket
from app.core.config import AppConfig


def detect_lan_ip() -> str:
    """探测本机在局域网中的优先 IPv4 地址（不发送实际网络报文）。"""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.settimeout(0.5)
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            if ip and not ip.startswith("127."):
                return str(ip)
    except OSError:
        pass

    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            ip = str(info[4][0])
            if ip and not ip.startswith("127."):
                return ip
    except OSError:
        pass

    return "127.0.0.1"


def resolve_mobile_base_url(settings: AppConfig) -> tuple[str, str]:
    """返回 `(手机可访问的基址 URL, 自动探测到的局域网 IP)`。"""
    lan_ip = detect_lan_ip()
    custom = (settings.server.public_base_url or "").strip().rstrip("/")
    if custom:
        return custom, lan_ip
    return f"http://{lan_ip}:{settings.server.port}", lan_ip
