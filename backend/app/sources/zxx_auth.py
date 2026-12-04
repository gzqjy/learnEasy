"""国家中小学智慧教育平台双模式合规凭据头构造器（静态头透传 + HMAC-SHA256 MAC Auth）。"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets as stdlib_secrets
import time
from urllib.parse import urlsplit

_MAC_ATTR_VALUE_RE = re.compile(r'(?i)(?:id|mac)="([^"]+)"')


def extract_zxx_credentials(secrets: dict[str, str] | None) -> dict[str, str]:
    """从配置或 SecretsStore 字典中兼容提取 zxx.* / zxx_platform.* 凭据字段。"""
    source = secrets or {}

    def _pick(*keys: str) -> str:
        for key in keys:
            raw = source.get(key)
            if raw is not None and str(raw).strip():
                return str(raw).strip()
        return ""

    return {
        "cookie": _pick("zxx.cookie", "zxx_platform.cookie", "cookie"),
        "x_nd_auth": _pick("zxx.x_nd_auth", "zxx_platform.x_nd_auth", "x_nd_auth"),
        "access_token": _pick("zxx.access_token", "zxx_platform.access_token", "access_token"),
        "mac_key": _pick("zxx.mac_key", "zxx_platform.mac_key", "mac_key"),
    }


def generate_zxx_nonce() -> str:
    """生成形如 `<毫秒时间戳>:<8位随机十六进制>` 的标准 MAC Auth nonce。"""
    timestamp_ms = int(time.time() * 1000)
    random_part = stdlib_secrets.token_hex(4)
    return f"{timestamp_ms}:{random_part}"


def compute_zxx_mac(url: str, method: str, mac_key: str, nonce: str) -> str:
    """按标准 HMAC-SHA256 MAC Auth 规范对 `{nonce}\\n{METHOD}\\n{URI}\\n{HOST}\\n` 计算签名。"""
    parts = urlsplit(url)
    norm_method = (method or "GET").strip().upper()
    path = parts.path or "/"
    request_uri = f"{path}?{parts.query}" if parts.query else path
    host = parts.netloc
    signing_string = f"{nonce}\n{norm_method}\n{request_uri}\n{host}\n"
    digest = hmac.new(
        mac_key.encode("utf-8"),
        signing_string.encode("utf-8"),
        hashlib.sha256,
    ).digest()
    return base64.b64encode(digest).decode("ascii")


def build_zxx_auth_headers(
    url: str,
    method: str,
    secrets: dict[str, str],
    *,
    nonce: str | None = None,
) -> dict[str, str]:
    """构造平台合规认证请求头：支持静态 Cookie/X-ND-AUTH 透传，或由 access_token+mac_key 实时签名。"""
    creds = extract_zxx_credentials(secrets)
    headers: dict[str, str] = {}

    if creds["cookie"]:
        headers["Cookie"] = creds["cookie"]

    if creds["x_nd_auth"]:
        headers["X-ND-AUTH"] = creds["x_nd_auth"]
    elif creds["access_token"] and creds["mac_key"]:
        actual_nonce = (nonce or "").strip() or generate_zxx_nonce()
        mac_signature = compute_zxx_mac(url, method, creds["mac_key"], actual_nonce)
        headers["X-ND-AUTH"] = (
            f'MAC id="{creds["access_token"]}",nonce="{actual_nonce}",mac="{mac_signature}"'
        )

    return headers


def collect_zxx_secret_values(
    secrets: dict[str, str],
    headers: dict[str, str] | None = None,
) -> list[str]:
    """收集用于错误与日志脱敏的全部凭据明文、派生签名头及内部 mac 摘要值。"""
    creds = extract_zxx_credentials(secrets)
    values = [val for val in creds.values() if val]
    if headers:
        for key in ("Cookie", "X-ND-AUTH"):
            header_val = headers.get(key)
            if header_val:
                values.append(header_val)
                for match in _MAC_ATTR_VALUE_RE.finditer(header_val):
                    values.append(match.group(1))
    return values
