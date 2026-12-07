"""国家中小学智慧教育平台本机可见 Chrome 一键官方登录与凭据自动回填模块。

合规边界：
1. 仅拉起可见 Chrome 窗口打开配置化的官方页面，由用户本人完成登录与任何验证码/人机风控校验；
2. 绝不保存账号密码，绝不自动填表、点击或绕过人机验证；
3. 仅对本机随机回环端口（127.0.0.1）及目标官方同根域页面执行只读 localStorage 检查，
   提取有效 ND_UC_AUTH（access_token + mac_key）后立即写入 0600 权限 secrets.json 并关闭引导窗口；
4. 所有状态响应与日志严格脱敏，绝不回显任何明文凭据。
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import ipaddress
import json
import logging
import os
import re
import signal
import socket
import struct
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

import httpx

from app.core.config import ConfigLoader, build_clean_subprocess_env, resolve_config_relative_path
from app.core.secrets import SecretsStore

logger = logging.getLogger(__name__)

BrowserLoginStatus = Literal[
    "idle",
    "waiting_for_login",
    "succeeded",
    "cancelled",
    "timeout",
    "failed",
]

_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
_MAX_WS_PAYLOAD_BYTES = 4 * 1024 * 1024
_LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1"})
_MULTI_PART_PUBLIC_SUFFIXES: frozenset[str] = frozenset(
    {
        "edu.cn",
        "com.cn",
        "gov.cn",
        "org.cn",
        "net.cn",
        "ac.cn",
        "co.uk",
        "org.uk",
        "com.hk",
        "edu.hk",
        "com.tw",
        "edu.tw",
    }
)
_X_ND_AUTH_ID_RE = re.compile(r'(?i)\bid="([^"]+)"')
_CHROME_CANDIDATES: tuple[str, ...] = (
    "google-chrome",
    "google-chrome-stable",
    "chromium",
    "chromium-browser",
    "chrome",
)

# 仅读取页面 localStorage 中 ND_UC_AUTH* 键值的只读表达式（不做任何 DOM 修改或表单操作）
_READONLY_ND_UC_AUTH_EXPR = """(() => {
  try {
    const out = [];
    for (let i = 0; i < window.localStorage.length; i++) {
      const k = window.localStorage.key(i);
      if (k && k.startsWith("ND_UC_AUTH")) {
        out.push({ key: k, value: window.localStorage.getItem(k) || "" });
      }
    }
    return JSON.stringify(out);
  } catch (_err) {
    return "[]";
  }
})()"""


class BrowserLoginError(RuntimeError):
    """浏览器登录向导环境不满足、配置错误或本地 CDP 通信异常时抛出。"""


def _utc_now_iso() -> str:
    """生成当前 UTC ISO-8601 时间戳。"""
    return datetime.now(timezone.utc).isoformat()


def _parse_json_object(raw: Any) -> dict[str, Any] | None:
    """尝试将字符串或字典解析为字典对象，失败返回 None。"""
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    try:
        parsed = json.loads(text)
    except (ValueError, TypeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def parse_nd_uc_auth_payload(raw_value: Any) -> tuple[str, str] | None:
    """解析官方 localStorage 中的 ND_UC_AUTH 载荷，提取非空 (access_token, mac_key)。"""
    obj = _parse_json_object(raw_value)
    if obj is None:
        return None

    # 兼容外层带 { "value": "{\"access_token\":..., \"mac_key\":...}" } 的官方结构
    if "value" in obj and ("access_token" not in obj or "mac_key" not in obj):
        inner = _parse_json_object(obj.get("value"))
        if inner is not None:
            obj = inner

    raw_token = obj.get("access_token")
    raw_mac = obj.get("mac_key")
    if not isinstance(raw_token, str) or not isinstance(raw_mac, str):
        return None

    access_token = raw_token.strip()
    mac_key = raw_mac.strip()
    if not access_token or not mac_key:
        return None
    return access_token, mac_key


def extract_nd_uc_auth_from_storage_entries(
    entries: list[dict[str, Any]] | dict[str, Any] | None,
) -> tuple[str, str] | None:
    """从 localStorage 键值对列表中优先提取带 token 标记的 ND_UC_AUTH 凭据。"""
    if not entries:
        return None

    normalized: list[tuple[str, Any]] = []
    if isinstance(entries, dict):
        for k, v in entries.items():
            normalized.append((str(k), v))
    elif isinstance(entries, list):
        for item in entries:
            if isinstance(item, dict):
                normalized.append((str(item.get("key") or ""), item.get("value")))

    candidates = [
        (k, v)
        for k, v in normalized
        if k.startswith("ND_UC_AUTH")
    ]
    # 优先检查包含 "token" 字样的键名
    candidates.sort(key=lambda pair: (0 if "token" in pair[0].lower() else 1, pair[0]))

    for _key, val in candidates:
        parsed = parse_nd_uc_auth_payload(val)
        if parsed is not None:
            return parsed
    return None


def _is_ip_literal(host: str) -> bool:
    """判断主机名是否为纯 IPv4 / IPv6 字面量。"""
    clean = host.strip().strip("[]")
    try:
        ipaddress.ip_address(clean)
        return True
    except ValueError:
        return False


def _extract_root_domain(host: str) -> str:
    """从标准域名提取有效根域（正确识别 .edu.cn / .com.cn 等双段公共后缀）。"""
    clean = host.strip().lower().rstrip(".")
    parts = [p for p in clean.split(".") if p]
    if len(parts) >= 3 and ".".join(parts[-2:]) in _MULTI_PART_PUBLIC_SUFFIXES:
        return ".".join(parts[-3:])
    if len(parts) >= 2:
        return ".".join(parts[-2:])
    return clean


def _is_allowed_target_url(page_url: str, login_url: str) -> bool:
    """判断 CDP 标签页是否属于配置登录页的安全同源/同根域（禁止第三方页与 HTTPS 降级）。"""
    try:
        target = urlsplit((page_url or "").strip())
        origin = urlsplit((login_url or "").strip())
    except ValueError:
        return False

    target_scheme = target.scheme.lower()
    origin_scheme = origin.scheme.lower()
    if target_scheme not in ("http", "https") or origin_scheme not in ("http", "https"):
        return False

    target_host = (target.hostname or "").strip().lower()
    origin_host = (origin.hostname or "").strip().lower()
    if not target_host or not origin_host:
        return False

    if origin_host in _LOOPBACK_HOSTS:
        return target_host in _LOOPBACK_HOSTS

    # 非回环场景下禁止从 https 降级读取 http 页面
    if origin_scheme == "https" and target_scheme != "https":
        return False

    # 纯 IP 地址（如内网 IP）必须精确一致，绝不截断后两段
    if _is_ip_literal(origin_host):
        return target_host == origin_host

    if target_host == origin_host:
        return True

    root = _extract_root_domain(origin_host)
    if not root or root in _MULTI_PART_PUBLIC_SUFFIXES:
        return False
    return target_host == root or target_host.endswith(f".{root}")


def _allocate_loopback_port() -> int:
    """向操作系统申请一个当前空闲的 127.0.0.1 本地回环端口。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _build_ws_client_frame(payload: bytes, opcode: int = 0x1) -> bytes:
    """按 RFC 6455 构造带 4 字节随机掩码的客户端 WebSocket 帧。"""
    first_byte = 0x80 | (opcode & 0x0F)
    length = len(payload)
    mask_key = os.urandom(4)
    if length < 126:
        header = bytes([first_byte, 0x80 | length])
    elif length < 65536:
        header = bytes([first_byte, 0x80 | 126]) + struct.pack("!H", length)
    else:
        header = bytes([first_byte, 0x80 | 127]) + struct.pack("!Q", length)
    masked = bytes(byte ^ mask_key[idx % 4] for idx, byte in enumerate(payload))
    return header + mask_key + masked


async def _read_ws_server_frame(
    reader: asyncio.StreamReader,
    timeout_seconds: float,
) -> tuple[bool, int, bytes]:
    """读取单帧 RFC 6455 服务端响应帧，返回 (fin, opcode, payload)。"""
    header = await asyncio.wait_for(reader.readexactly(2), timeout=timeout_seconds)
    b1, b2 = header[0], header[1]
    fin = bool(b1 & 0x80)
    opcode = b1 & 0x0F
    masked = bool(b2 & 0x80)
    length = b2 & 0x7F
    if length == 126:
        ext = await asyncio.wait_for(reader.readexactly(2), timeout=timeout_seconds)
        length = struct.unpack("!H", ext)[0]
    elif length == 127:
        ext = await asyncio.wait_for(reader.readexactly(8), timeout=timeout_seconds)
        length = struct.unpack("!Q", ext)[0]

    if opcode >= 0x8 and (not fin or length > 125):
        raise BrowserLoginError("本地 CDP WebSocket 控制帧不符合 RFC 6455 规范")

    if length > _MAX_WS_PAYLOAD_BYTES:
        raise BrowserLoginError("本地 CDP WebSocket 响应体超过安全体积上限")

    mask_key = (
        await asyncio.wait_for(reader.readexactly(4), timeout=timeout_seconds)
        if masked
        else b""
    )
    payload = (
        await asyncio.wait_for(reader.readexactly(length), timeout=timeout_seconds)
        if length > 0
        else b""
    )
    if masked:
        payload = bytes(byte ^ mask_key[idx % 4] for idx, byte in enumerate(payload))
    return fin, opcode, payload


async def _cdp_evaluate_readonly(
    ws_url: str,
    expression: str,
    timeout_seconds: float = 3.0,
) -> Any:
    """使用纯标准库 RFC 6455 客户端向本机回环 CDP 页面发送单次只读 Runtime.evaluate。"""
    try:
        parsed = urlsplit((ws_url or "").strip())
    except ValueError as exc:
        raise BrowserLoginError("本地 CDP WebSocket 地址格式无效") from exc

    if parsed.scheme.lower() != "ws":
        raise BrowserLoginError("本地 CDP 仅允许 ws:// 协议通信")
    host = (parsed.hostname or "").strip().lower()
    if host not in _LOOPBACK_HOSTS:
        raise BrowserLoginError("安全限制：CDP WebSocket 仅允许连接本机回环地址")

    try:
        port = parsed.port or 80
    except ValueError as exc:
        raise BrowserLoginError("本地 CDP WebSocket 端口格式无效") from exc
    path = parsed.path or "/"
    if parsed.query:
        path = f"{path}?{parsed.query}"

    deadline = time.monotonic() + timeout_seconds

    def _remaining() -> float:
        rem = deadline - time.monotonic()
        if rem <= 0:
            raise asyncio.TimeoutError("等待本地 CDP 通信超时")
        return rem

    reader, writer = await asyncio.wait_for(
        asyncio.open_connection(host, port),
        timeout=_remaining(),
    )
    try:
        ws_key = base64.b64encode(os.urandom(16)).decode("ascii")
        expected_accept = base64.b64encode(
            hashlib.sha1((ws_key + _WS_GUID).encode("ascii")).digest()
        ).decode("ascii")
        handshake = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {ws_key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        ).encode("ascii")
        writer.write(handshake)
        await asyncio.wait_for(writer.drain(), timeout=_remaining())

        try:
            raw_headers = await asyncio.wait_for(
                reader.readuntil(b"\r\n\r\n"),
                timeout=_remaining(),
            )
        except asyncio.LimitOverrunError as exc:
            raise BrowserLoginError("本地 CDP 握手响应头超过安全长度限制") from exc

        header_lines = raw_headers.decode("utf-8", errors="ignore").split("\r\n")
        if not header_lines or " 101 " not in header_lines[0]:
            raise BrowserLoginError("本地 CDP WebSocket 握手被拒绝")
        accept_val = ""
        for line in header_lines[1:]:
            if line.lower().startswith("sec-websocket-accept:"):
                accept_val = line.split(":", 1)[1].strip()
                break
        if accept_val != expected_accept:
            raise BrowserLoginError("本地 CDP WebSocket 握手签名校验失败")

        req_id = 1
        cmd_bytes = json.dumps(
            {
                "id": req_id,
                "method": "Runtime.evaluate",
                "params": {
                    "expression": expression,
                    "returnByValue": True,
                    "awaitPromise": False,
                },
            },
            ensure_ascii=False,
        ).encode("utf-8")
        writer.write(_build_ws_client_frame(cmd_bytes, opcode=0x1))
        await asyncio.wait_for(writer.drain(), timeout=_remaining())

        fragments = bytearray()
        collecting_text = False
        while True:
            fin, opcode, payload = await _read_ws_server_frame(reader, _remaining())
            if opcode == 0x9:  # Ping -> 回复 Pong
                writer.write(_build_ws_client_frame(payload, opcode=0xA))
                await asyncio.wait_for(writer.drain(), timeout=_remaining())
                continue
            if opcode == 0xA:  # Pong
                continue
            if opcode == 0x8:  # Close
                return None
            if opcode == 0x1:
                fragments = bytearray(payload)
                collecting_text = True
            elif opcode == 0x0 and collecting_text:
                if len(fragments) + len(payload) > _MAX_WS_PAYLOAD_BYTES:
                    raise BrowserLoginError("本地 CDP 分片消息超过安全体积上限")
                fragments.extend(payload)
            else:
                continue

            if not fin:
                continue

            collecting_text = False
            try:
                msg = json.loads(fragments.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                continue
            if isinstance(msg, dict) and msg.get("id") == req_id:
                result_block = msg.get("result")
                if isinstance(result_block, dict):
                    inner = result_block.get("result")
                    if isinstance(inner, dict):
                        return inner.get("value")
                return None
    finally:
        try:
            writer.close()
            await asyncio.wait_for(writer.wait_closed(), timeout=1.0)
        except Exception:
            pass


def _terminate_browser_process(proc: subprocess.Popen[Any] | None) -> None:
    """安全终止引导 Chrome 进程及其进程组，避免僵尸进程残留。"""
    if proc is None:
        return
    if proc.poll() is not None:
        return
    try:
        if os.name == "posix":
            pgid = os.getpgid(proc.pid)
            os.killpg(pgid, signal.SIGTERM)
        else:
            proc.terminate()
    except (ProcessLookupError, PermissionError, OSError):
        pass

    try:
        proc.wait(timeout=2.0)
        return
    except subprocess.TimeoutExpired:
        pass

    try:
        if os.name == "posix":
            pgid = os.getpgid(proc.pid)
            os.killpg(pgid, signal.SIGKILL)
        else:
            proc.kill()
        proc.wait(timeout=1.0)
    except (ProcessLookupError, PermissionError, subprocess.TimeoutExpired, OSError):
        pass


@dataclass
class _LoginSessionState:
    """内部登录引导会话状态（绝不对外暴露明文凭据）。"""

    session_id: str = ""
    status: BrowserLoginStatus = "idle"
    login_url: str = ""
    started_at: str | None = None
    updated_at: str | None = None
    expires_at: str | None = None
    expires_monotonic: float = 0.0
    message: str = "尚未启动官方登录引导"
    has_credentials: bool = False
    access_token_masked: str = ""
    mac_key_masked: str = ""
    ignored_access_tokens: set[str] = field(default_factory=set)
    cdp_port: int = 0
    stderr_log_path: Path | None = None
    process: subprocess.Popen[Any] | None = None
    poll_task: asyncio.Task[None] | None = None


class ZxxBrowserLoginManager:
    """本机可见 Chrome 一键官方登录向导与凭据自动回填管理器。"""

    def __init__(
        self,
        config_loader: ConfigLoader,
        *,
        timeout_override_seconds: float | None = None,
    ) -> None:
        self._config_loader = config_loader
        self._timeout_override_seconds = timeout_override_seconds
        self._lock = asyncio.Lock()
        self._state = _LoginSessionState()
        self._pending_terminations: set[asyncio.Task[None]] = set()
        # 记住本进程内最近一次已落盘的 token，即使随后在设置页被清除，重登时也不会秒回填旧缓存
        self._last_persisted_access_token: str = ""

    def _has_graphical_display(self) -> bool:
        """检查当前运行环境是否具备可展示可见浏览器窗口的图形桌面。"""
        if sys.platform.startswith("linux"):
            return bool(
                os.environ.get("DISPLAY", "").strip()
                or os.environ.get("WAYLAND_DISPLAY", "").strip()
            )
        return True

    def _build_status_payload(self) -> dict[str, Any]:
        """构造脱敏的会话状态响应，绝不包含任何明文凭据。"""
        s = self._state
        remaining = 0
        if s.status == "waiting_for_login" and s.expires_monotonic > 0:
            remaining = max(0, int(round(s.expires_monotonic - time.monotonic())))
        return {
            "session_id": s.session_id,
            "status": s.status,
            "login_url": s.login_url,
            "started_at": s.started_at,
            "updated_at": s.updated_at,
            "expires_at": s.expires_at,
            "remaining_seconds": remaining,
            "message": s.message,
            "has_credentials": s.has_credentials,
            "access_token_masked": s.access_token_masked,
            "mac_key_masked": s.mac_key_masked,
        }

    def get_status(self) -> dict[str, Any]:
        """同步获取当前登录引导会话的实时脱敏状态。"""
        return self._build_status_payload()

    async def start_login(self) -> dict[str, Any]:
        """启动本机可见 Chrome 打开官方登录页并在后台只读监听 ND_UC_AUTH 落盘。"""
        async with self._lock:
            if (
                self._state.status == "waiting_for_login"
                and self._state.process is not None
                and self._state.process.poll() is None
            ):
                return self._build_status_payload()

            # 清理历史可能残留的旧任务/进程
            await self._cleanup_active_runtime_locked()

            settings = self._config_loader.load()
            login_url = settings.zxx_platform.login_url.strip()
            if not login_url:
                raise BrowserLoginError(
                    "未配置智慧教育平台官方登录地址 zxx_platform.login_url，请在 configs/settings.yaml 中配置"
                )
            parsed_login = urlsplit(login_url)
            if parsed_login.scheme.lower() not in ("http", "https") or not parsed_login.hostname:
                raise BrowserLoginError(
                    "非法的官方登录地址 zxx_platform.login_url: 仅支持 http/https 有效域名"
                )

            locked = settings.locked_fields
            if (
                "zxx_platform.access_token" in locked
                or "zxx_platform.mac_key" in locked
                or "zxx_platform.x_nd_auth" in locked
            ):
                raise BrowserLoginError(
                    "当前智慧教育平台凭据已被 LEARNEASY_* 环境变量锁定，无法通过一键登录覆写或生效；"
                    "请先取消对应环境变量后再试"
                )

            if not self._has_graphical_display():
                raise BrowserLoginError(
                    "当前服务运行在无图形桌面环境（未检测到 DISPLAY/WAYLAND_DISPLAY），"
                    "无法拉起可见 Chrome 窗口；请改用下方的手动粘贴 ND_UC_AUTH 方式配置凭据"
                )

            chrome_bin = ConfigLoader.resolve_tool_binary(
                settings.tools.chrome_bin,
                list(_CHROME_CANDIDATES),
            )
            if not chrome_bin:
                raise BrowserLoginError(
                    "未检测到可用的 google-chrome / chromium 浏览器，请安装或在设置中配置 tools.chrome_bin"
                )

            raw_profile = (settings.zxx_platform.browser_profile_dir or "").strip()
            if not raw_profile:
                raise BrowserLoginError(
                    "未配置独立浏览器会话目录 zxx_platform.browser_profile_dir"
                )
            profile_dir = resolve_config_relative_path(
                raw_profile,
                self._config_loader.config_path,
                must_exist=False,
            )
            profile_dir.mkdir(parents=True, exist_ok=True)
            if os.name == "posix":
                try:
                    os.chmod(profile_dir, 0o700)
                except OSError:
                    pass

            timeout_seconds = (
                float(self._timeout_override_seconds)
                if self._timeout_override_seconds is not None
                else float(settings.zxx_platform.browser_login_timeout_seconds or 180.0)
            )
            poll_interval = float(
                settings.zxx_platform.browser_login_poll_interval_seconds or 1.5
            )
            cdp_port = _allocate_loopback_port()

            stderr_log_path = profile_dir / "chrome_launch.stderr.log"
            cmd = [
                chrome_bin,
                f"--remote-debugging-port={cdp_port}",
                "--remote-debugging-address=127.0.0.1",
                f"--user-data-dir={profile_dir}",
                "--no-first-run",
                "--no-default-browser-check",
                login_url,
            ]
            stderr_fh = None
            try:
                stderr_fh = stderr_log_path.open("wb")
                if os.name == "posix":
                    try:
                        os.chmod(stderr_log_path, 0o600)
                    except OSError:
                        pass
                proc = subprocess.Popen(
                    cmd,
                    env=build_clean_subprocess_env(),
                    stdout=subprocess.DEVNULL,
                    stderr=stderr_fh,
                    start_new_session=(os.name == "posix"),
                )
            except OSError as exc:
                raise BrowserLoginError(f"启动可见 Chrome 窗口失败: {exc}") from exc
            finally:
                if stderr_fh is not None:
                    try:
                        stderr_fh.close()
                    except OSError:
                        pass

            now_iso = _utc_now_iso()
            expires_epoch = time.time() + timeout_seconds
            expires_iso = datetime.fromtimestamp(expires_epoch, tz=timezone.utc).isoformat()
            session_id = uuid.uuid4().hex

            ignored_tokens: set[str] = set()
            if settings.zxx_platform.access_token.strip():
                ignored_tokens.add(settings.zxx_platform.access_token.strip())
            if self._last_persisted_access_token:
                ignored_tokens.add(self._last_persisted_access_token)
            if settings.zxx_platform.x_nd_auth.strip():
                m_id = _X_ND_AUTH_ID_RE.search(settings.zxx_platform.x_nd_auth)
                if m_id and m_id.group(1).strip():
                    ignored_tokens.add(m_id.group(1).strip())

            self._state = _LoginSessionState(
                session_id=session_id,
                status="waiting_for_login",
                login_url=login_url,
                started_at=now_iso,
                updated_at=now_iso,
                expires_at=expires_iso,
                expires_monotonic=time.monotonic() + timeout_seconds,
                message=(
                    "已在本机打开官方 Chrome 窗口，请您本人在窗口中完成登录（含可能出现的滑块或短信验证），"
                    "登录成功后系统将自动保存凭据并关闭窗口。"
                ),
                has_credentials=False,
                access_token_masked="",
                mac_key_masked="",
                ignored_access_tokens=ignored_tokens,
                cdp_port=cdp_port,
                stderr_log_path=stderr_log_path,
                process=proc,
                poll_task=None,
            )
            self._state.poll_task = asyncio.create_task(
                self._poll_loop(
                    session_id=session_id,
                    cdp_port=cdp_port,
                    login_url=login_url,
                    poll_interval=poll_interval,
                ),
                name=f"zxx-browser-login-{session_id[:8]}",
            )
            return self._build_status_payload()

    async def cancel_login(self) -> dict[str, Any]:
        """主动取消进行中的官方登录引导并立即关闭 Chrome 窗口。"""
        async with self._lock:
            was_waiting = self._state.status == "waiting_for_login"
            await self._cleanup_active_runtime_locked()
            if was_waiting:
                self._state.status = "cancelled"
                self._state.updated_at = _utc_now_iso()
                self._state.message = "已取消官方登录引导并关闭浏览器窗口"
            return self._build_status_payload()

    async def shutdown(self) -> None:
        """应用停机清理钩子：取消后台轮询并终止引导浏览器进程。"""
        async with self._lock:
            await self._cleanup_active_runtime_locked()

    def _schedule_terminate_locked(self, proc: subprocess.Popen[Any] | None) -> asyncio.Task[None] | None:
        """在后台登记并跟踪 Chrome 进程终止任务，确保重启或停机前可精确 await 等待回收。"""
        if proc is None:
            return None
        term_task = asyncio.create_task(asyncio.to_thread(_terminate_browser_process, proc))
        self._pending_terminations.add(term_task)
        term_task.add_done_callback(self._pending_terminations.discard)
        return term_task

    async def _await_pending_terminations_locked(self) -> None:
        """等待所有在途的引导 Chrome 进程终止回收完毕，防止 Profile SingletonLock 争抢。"""
        if not self._pending_terminations:
            return
        pending = list(self._pending_terminations)
        await asyncio.gather(*pending, return_exceptions=True)

    async def _cleanup_active_runtime_locked(self) -> None:
        """在持有互斥锁的前提下取消轮询协程并等待全部引导浏览器进程彻底回收。"""
        task = self._state.poll_task
        self._state.poll_task = None
        if task is not None and not task.done():
            current = asyncio.current_task()
            if task is not current:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
                except Exception:
                    pass

        proc = self._state.process
        self._state.process = None
        if proc is not None:
            self._schedule_terminate_locked(proc)

        await self._await_pending_terminations_locked()

    async def _poll_once_for_credentials(
        self,
        *,
        cdp_port: int,
        login_url: str,
        client: httpx.AsyncClient,
    ) -> tuple[str, str] | None:
        """查询本地回环 CDP 页面列表，只读提取官方域名页面的 ND_UC_AUTH 凭据。"""
        try:
            resp = await client.get(f"http://127.0.0.1:{cdp_port}/json/list")
        except (httpx.HTTPError, OSError):
            return None

        if resp.status_code != 200:
            return None
        try:
            targets = resp.json()
        except ValueError:
            return None
        if not isinstance(targets, list):
            return None

        for target in targets:
            if not isinstance(target, dict):
                continue
            if str(target.get("type") or "").lower() != "page":
                continue
            page_url = str(target.get("url") or "")
            if not _is_allowed_target_url(page_url, login_url):
                continue
            ws_url = str(target.get("webSocketDebuggerUrl") or "").strip()
            if not ws_url:
                continue
            try:
                raw_json = await _cdp_evaluate_readonly(
                    ws_url,
                    _READONLY_ND_UC_AUTH_EXPR,
                    timeout_seconds=2.5,
                )
            except (
                BrowserLoginError,
                asyncio.TimeoutError,
                asyncio.LimitOverrunError,
                OSError,
                EOFError,
                ValueError,
            ):
                continue
            if not isinstance(raw_json, str) or not raw_json.strip():
                continue
            try:
                entries = json.loads(raw_json)
            except ValueError:
                continue
            creds = extract_nd_uc_auth_from_storage_entries(entries)
            if creds is not None:
                return creds
        return None

    async def _poll_loop(
        self,
        *,
        session_id: str,
        cdp_port: int,
        login_url: str,
        poll_interval: float,
    ) -> None:
        """后台轮询等待用户完成官方登录，提取凭据后安全落盘并自动关闭窗口。"""
        async with httpx.AsyncClient(trust_env=False, timeout=2.5) as client:
            try:
                while True:
                    async with self._lock:
                        if self._state.session_id != session_id or self._state.status != "waiting_for_login":
                            return
                        proc = self._state.process
                        expires_mono = self._state.expires_monotonic
                        ignored_tokens = set(self._state.ignored_access_tokens)

                    if proc is None or proc.poll() is not None:
                        exit_code = proc.returncode if proc is not None else None
                        stderr_tail = ""
                        async with self._lock:
                            log_path = self._state.stderr_log_path
                        if exit_code not in (None, 0) and log_path is not None and log_path.is_file():
                            try:
                                raw_err = log_path.read_text(encoding="utf-8", errors="replace").strip()
                                lines = [ln.strip() for ln in raw_err.splitlines() if ln.strip()]
                                stderr_tail = " | ".join(lines[-3:])[:280]
                            except OSError:
                                stderr_tail = ""

                        async with self._lock:
                            if self._state.session_id == session_id and self._state.status == "waiting_for_login":
                                self._state.process = None
                                self._state.poll_task = None
                                self._state.updated_at = _utc_now_iso()
                                if exit_code not in (None, 0):
                                    self._state.status = "failed"
                                    hint = f": {stderr_tail}" if stderr_tail else ""
                                    self._state.message = (
                                        f"Chrome 登录窗口异常退出（退出码 {exit_code}）{hint}；"
                                        "如无法打开请改用下方的手动粘贴 ND_UC_AUTH 方式"
                                    )
                                else:
                                    self._state.status = "cancelled"
                                    self._state.message = "官方登录窗口已关闭，未获取到新的有效凭据"
                        return

                    if time.monotonic() >= expires_mono:
                        term_task: asyncio.Task[None] | None = None
                        async with self._lock:
                            if self._state.session_id == session_id and self._state.status == "waiting_for_login":
                                active_proc = self._state.process
                                self._state.process = None
                                self._state.poll_task = None
                                self._state.status = "timeout"
                                self._state.updated_at = _utc_now_iso()
                                self._state.message = "等待官方登录超时，已自动关闭引导窗口，请重新点击尝试"
                                term_task = self._schedule_terminate_locked(active_proc)
                        if term_task is not None:
                            await term_task
                        return

                    creds = await self._poll_once_for_credentials(
                        cdp_port=cdp_port,
                        login_url=login_url,
                        client=client,
                    )
                    if creds is not None:
                        access_token, mac_key = creds
                        if access_token in ignored_tokens:
                            # 当前窗口仍停留于此前已存在或已清除的旧 token，继续等待用户重新登录获取新 token
                            async with self._lock:
                                if self._state.session_id == session_id and self._state.status == "waiting_for_login":
                                    self._state.updated_at = _utc_now_iso()
                                    self._state.message = (
                                        "检测到窗口仍为上次旧登录会话，请在官方页面退出后重新登录以刷新凭据..."
                                    )
                        else:
                            await self._persist_credentials_and_finish(
                                session_id=session_id,
                                access_token=access_token,
                                mac_key=mac_key,
                            )
                            return

                    sleep_seconds = min(
                        poll_interval,
                        max(0.05, expires_mono - time.monotonic()),
                    )
                    await asyncio.sleep(sleep_seconds)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("智慧教育平台浏览器登录轮询异常: %s", type(exc).__name__)
                term_task = None
                async with self._lock:
                    if self._state.session_id == session_id and self._state.status == "waiting_for_login":
                        active_proc = self._state.process
                        self._state.process = None
                        self._state.poll_task = None
                        self._state.status = "failed"
                        self._state.updated_at = _utc_now_iso()
                        self._state.message = f"登录状态监听异常（{type(exc).__name__}），请重试或改用手动粘贴"
                        term_task = self._schedule_terminate_locked(active_proc)
                if term_task is not None:
                    await term_task

    async def _persist_credentials_and_finish(
        self,
        *,
        session_id: str,
        access_token: str,
        mac_key: str,
    ) -> None:
        """将新提取的官方凭据一次原子写入 0600 secrets.json，并安全关闭引导窗口。"""
        term_task: asyncio.Task[None] | None = None
        async with self._lock:
            if self._state.session_id != session_id or self._state.status != "waiting_for_login":
                return

            current = self._config_loader.load()
            delete_keys = {"zxx.access_token", "zxx.mac_key"}
            if "zxx_platform.x_nd_auth" not in current.locked_fields:
                delete_keys.update({"zxx_platform.x_nd_auth", "zxx.x_nd_auth"})

            self._config_loader.secrets_store.save(
                {
                    "zxx_platform.access_token": access_token,
                    "zxx_platform.mac_key": mac_key,
                },
                delete_keys=delete_keys,
            )
            self._last_persisted_access_token = access_token

            active_proc = self._state.process
            self._state.process = None
            self._state.poll_task = None
            self._state.status = "succeeded"
            self._state.updated_at = _utc_now_iso()
            self._state.has_credentials = True
            self._state.access_token_masked = SecretsStore.mask_secret(access_token)
            self._state.mac_key_masked = SecretsStore.mask_secret(mac_key)
            self._state.message = "已成功获取官方登录凭据并安全写入 0600 secrets.json，现在可直接拉取教材！"
            term_task = self._schedule_terminate_locked(active_proc)

        if term_task is not None:
            await term_task
