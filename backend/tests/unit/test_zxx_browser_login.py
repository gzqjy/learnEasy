"""国家中小学智慧教育平台本机可见 Chrome 一键官方登录与凭据自动回填单元测试。"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import socket
import stat
import struct
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
import yaml

from app.config.loader import ConfigLoader
from app.config.secrets_store import SecretsStore
from app.db.connection import DatabaseManager
from app.sources.zxx_browser_login import (
    BrowserLoginError,
    ZxxBrowserLoginManager,
    _cdp_evaluate_readonly,
    _is_allowed_target_url,
    extract_nd_uc_auth_from_storage_entries,
    parse_nd_uc_auth_payload,
)

_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


def _clear_env_vars(monkeypatch: pytest.MonkeyPatch) -> None:
    """清理测试期间可能干扰配置与回环访问的环境变量。"""
    for key in list(os.environ.keys()):
        if key.startswith("LEARNEASY_"):
            monkeypatch.delenv(key, raising=False)


def _ws_build_server_frame(payload: bytes, opcode: int = 0x1, fin: bool = True) -> bytes:
    """构造标准 RFC 6455 服务端非掩码帧。"""
    first_byte = (0x80 if fin else 0x00) | (opcode & 0x0F)
    length = len(payload)
    if length < 126:
        header = bytes([first_byte, length])
    elif length < 65536:
        header = bytes([first_byte, 126]) + struct.pack("!H", length)
    else:
        header = bytes([first_byte, 127]) + struct.pack("!Q", length)
    return header + payload


def _ws_read_client_frame(conn: socket.socket) -> tuple[int, bytes]:
    """读取客户端发送的 RFC 6455 掩码帧。"""
    def _recv_exact(size: int) -> bytes:
        chunks = bytearray()
        while len(chunks) < size:
            part = conn.recv(size - len(chunks))
            if not part:
                raise EOFError("客户端连接提前关闭")
            chunks.extend(part)
        return bytes(chunks)

    b1, b2 = _recv_exact(2)
    opcode = b1 & 0x0F
    masked = bool(b2 & 0x80)
    length = b2 & 0x7F
    if length == 126:
        length = struct.unpack("!H", _recv_exact(2))[0]
    elif length == 127:
        length = struct.unpack("!Q", _recv_exact(8))[0]
    mask_key = _recv_exact(4) if masked else b""
    raw = _recv_exact(length)
    if masked:
        raw = bytes(byte ^ mask_key[idx % 4] for idx, byte in enumerate(raw))
    return opcode, raw


class _MockCdpWsServer:
    """纯标准库本地动态端口 Mock CDP WebSocket 服务器，用于 100% 离线验证。"""

    def __init__(self, storage_sequence: list[list[dict[str, str]]], *, send_ping: bool = False) -> None:
        self.storage_sequence = list(storage_sequence)
        self.send_ping = send_ping
        self.eval_expressions: list[str] = []
        self._call_index = 0
        self._stop_event = threading.Event()
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(16)
        self._sock.settimeout(0.2)
        self.port = int(self._sock.getsockname()[1])
        self._thread = threading.Thread(target=self._serve_loop, daemon=True)
        self._thread.start()

    @property
    def ws_url(self) -> str:
        return f"ws://127.0.0.1:{self.port}/devtools/page/mock-page-1"

    def _serve_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                conn, _ = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=self._handle_conn, args=(conn,), daemon=True).start()

    def _handle_conn(self, conn: socket.socket) -> None:
        with conn:
            conn.settimeout(3.0)
            req_buf = bytearray()
            while b"\r\n\r\n" not in req_buf:
                part = conn.recv(4096)
                if not part:
                    return
                req_buf.extend(part)
            headers_text = req_buf.decode("utf-8", errors="ignore")
            ws_key = ""
            for line in headers_text.splitlines():
                if line.lower().startswith("sec-websocket-key:"):
                    ws_key = line.split(":", 1)[1].strip()
                    break
            accept = base64.b64encode(
                hashlib.sha1((ws_key + _WS_GUID).encode("ascii")).digest()
            ).decode("ascii")
            handshake = (
                "HTTP/1.1 101 Switching Protocols\r\n"
                "Upgrade: websocket\r\n"
                "Connection: Upgrade\r\n"
                f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
            ).encode("ascii")
            conn.sendall(handshake)

            opcode, payload = _ws_read_client_frame(conn)
            if opcode != 0x1:
                return
            req = json.loads(payload.decode("utf-8"))
            self.eval_expressions.append(str(req.get("params", {}).get("expression", "")))

            if self.send_ping:
                conn.sendall(_ws_build_server_frame(b"hi", opcode=0x9))
                pong_op, _ = _ws_read_client_frame(conn)
                assert pong_op == 0xA

            idx = min(self._call_index, len(self.storage_sequence) - 1)
            self._call_index += 1
            entries = self.storage_sequence[idx] if self.storage_sequence else []
            resp_json = json.dumps(
                {
                    "id": req.get("id", 1),
                    "result": {
                        "result": {
                            "type": "string",
                            "value": json.dumps(entries, ensure_ascii=False),
                        }
                    },
                },
                ensure_ascii=False,
            ).encode("utf-8")

            # 故意拆分为两个分片验证分片重组逻辑
            mid = max(1, len(resp_json) // 2)
            conn.sendall(_ws_build_server_frame(resp_json[:mid], opcode=0x1, fin=False))
            conn.sendall(_ws_build_server_frame(resp_json[mid:], opcode=0x0, fin=True))

    def close(self) -> None:
        self._stop_event.set()
        try:
            self._sock.close()
        except OSError:
            pass
        self._thread.join(timeout=2.0)


def _create_fake_chrome_script(
    tmp_path: Path,
    *,
    storage_sequence: list[list[dict[str, str]]],
    page_url: str = "https://basic.smartedu.cn/tchMaterial",
    exit_after_seconds: float | None = None,
    other_domain_page_url: str | None = None,
) -> tuple[Path, Path]:
    """创建可执行伪 Chrome 脚本：按传入 --remote-debugging-port 启动本地 CDP HTTP+WS 服务。"""
    tmp_path.mkdir(parents=True, exist_ok=True)
    args_log = tmp_path / "chrome_args.json"
    script_path = tmp_path / "fake_chrome.py"
    cfg_path = tmp_path / "fake_chrome_cfg.json"
    cfg_path.write_text(
        json.dumps(
            {
                "storage_sequence": storage_sequence,
                "page_url": page_url,
                "other_domain_page_url": other_domain_page_url,
                "exit_after_seconds": exit_after_seconds,
                "args_log": str(args_log),
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    script_body = f"""#!{sys.executable}
import base64, hashlib, json, signal, socket, struct, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

WS_GUID = "{_WS_GUID}"
cfg = json.loads(Path({str(cfg_path)!r}).read_text(encoding="utf-8"))
Path(cfg["args_log"]).write_text(json.dumps(sys.argv[1:], ensure_ascii=False), encoding="utf-8")

cdp_port = 0
for arg in sys.argv[1:]:
    if arg.startswith("--remote-debugging-port="):
        cdp_port = int(arg.split("=", 1)[1])

if cfg.get("exit_after_seconds") is not None:
    time.sleep(float(cfg["exit_after_seconds"]))
    sys.exit(0)

stop_event = threading.Event()
def _on_term(_signum, _frame):
    stop_event.set()
signal.signal(signal.SIGTERM, _on_term)

ws_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
ws_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
ws_sock.bind(("127.0.0.1", 0))
ws_sock.listen(16)
ws_sock.settimeout(0.2)
ws_port = ws_sock.getsockname()[1]
call_counter = {{"n": 0}}

def send_text(conn, text_bytes):
    n = len(text_bytes)
    if n < 126:
        hdr = bytes([0x81, n])
    elif n < 65536:
        hdr = bytes([0x81, 126]) + struct.pack("!H", n)
    else:
        hdr = bytes([0x81, 127]) + struct.pack("!Q", n)
    conn.sendall(hdr + text_bytes)

def recv_exact(conn, size):
    buf = bytearray()
    while len(buf) < size:
        p = conn.recv(size - len(buf))
        if not p:
            raise EOFError()
        buf.extend(p)
    return bytes(buf)

def handle_ws(conn):
    with conn:
        conn.settimeout(3.0)
        raw = bytearray()
        while b"\\r\\n\\r\\n" not in raw:
            part = conn.recv(4096)
            if not part:
                return
            raw.extend(part)
        key = ""
        for line in raw.decode("utf-8", errors="ignore").splitlines():
            if line.lower().startswith("sec-websocket-key:"):
                key = line.split(":", 1)[1].strip()
                break
        accept = base64.b64encode(hashlib.sha1((key + WS_GUID).encode("ascii")).digest()).decode("ascii")
        conn.sendall((
            "HTTP/1.1 101 Switching Protocols\\r\\n"
            "Upgrade: websocket\\r\\n"
            "Connection: Upgrade\\r\\n"
            f"Sec-WebSocket-Accept: {{accept}}\\r\\n\\r\\n"
        ).encode("ascii"))
        b1, b2 = recv_exact(conn, 2)
        ln = b2 & 0x7F
        if ln == 126:
            ln = struct.unpack("!H", recv_exact(conn, 2))[0]
        elif ln == 127:
            ln = struct.unpack("!Q", recv_exact(conn, 8))[0]
        mk = recv_exact(conn, 4) if (b2 & 0x80) else b""
        data = recv_exact(conn, ln)
        if mk:
            data = bytes(b ^ mk[i % 4] for i, b in enumerate(data))
        req = json.loads(data.decode("utf-8"))
        seq = cfg["storage_sequence"]
        idx = min(call_counter["n"], len(seq) - 1) if seq else 0
        call_counter["n"] += 1
        entries = seq[idx] if seq else []
        resp = json.dumps({{
            "id": req.get("id", 1),
            "result": {{"result": {{"type": "string", "value": json.dumps(entries, ensure_ascii=False)}}}}
        }}, ensure_ascii=False).encode("utf-8")
        send_text(conn, resp)

def ws_loop():
    while not stop_event.is_set():
        try:
            c, _ = ws_sock.accept()
        except socket.timeout:
            continue
        except OSError:
            break
        threading.Thread(target=handle_ws, args=(c,), daemon=True).start()

threading.Thread(target=ws_loop, daemon=True).start()

class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        return
    def do_GET(self):
        if self.path.startswith("/json"):
            targets = []
            if cfg.get("other_domain_page_url"):
                targets.append({{
                    "id": "other-1",
                    "type": "page",
                    "url": cfg["other_domain_page_url"],
                    "webSocketDebuggerUrl": f"ws://127.0.0.1:{{ws_port}}/devtools/page/other-1",
                }})
            targets.append({{
                "id": "page-1",
                "type": "page",
                "url": cfg["page_url"],
                "webSocketDebuggerUrl": f"ws://127.0.0.1:{{ws_port}}/devtools/page/page-1",
            }})
            body = json.dumps(targets).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404)
            self.end_headers()

httpd = ThreadingHTTPServer(("127.0.0.1", cdp_port), Handler)
httpd.timeout = 0.2
while not stop_event.is_set():
    httpd.handle_request()
httpd.server_close()
ws_sock.close()
"""
    script_path.write_text(script_body, encoding="utf-8")
    script_path.chmod(script_path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return script_path, args_log


def _build_test_config(
    tmp_path: Path,
    *,
    chrome_bin: str,
    login_url: str = "https://basic.smartedu.cn/tchMaterial",
    timeout_seconds: float = 15.0,
    poll_interval_seconds: float = 0.2,
) -> tuple[ConfigLoader, SecretsStore]:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db = DatabaseManager(data_dir / "test_login.db")
    db.run_migrations()
    secrets_store = SecretsStore(data_dir / "secrets.json")
    cfg_path = tmp_path / "settings.yaml"
    cfg_path.write_text(
        yaml.safe_dump(
            {
                "paths": {
                    "data_dir": str(data_dir),
                    "db_path": str(data_dir / "test_login.db"),
                    "secrets_path": str(data_dir / "secrets.json"),
                },
                "tools": {
                    "chrome_bin": chrome_bin,
                },
                "zxx_platform": {
                    "login_url": login_url,
                    "browser_profile_dir": str(data_dir / "zxx_browser_profile"),
                    "browser_login_timeout_seconds": timeout_seconds,
                    "browser_login_poll_interval_seconds": poll_interval_seconds,
                },
            },
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    return ConfigLoader(cfg_path, db, secrets_store), secrets_store


def test_parse_nd_uc_auth_payload_and_storage_entries() -> None:
    """验证 ND_UC_AUTH 嵌套 JSON、扁平 JSON 与异常边界解析。"""
    nested = json.dumps(
        {
            "value": json.dumps(
                {"access_token": "ACC_TOKEN_123456789", "mac_key": "MAC_KEY_ABCDEF123"}
            )
        }
    )
    assert parse_nd_uc_auth_payload(nested) == ("ACC_TOKEN_123456789", "MAC_KEY_ABCDEF123")
    assert parse_nd_uc_auth_payload({"access_token": "A1", "mac_key": "M1"}) == ("A1", "M1")
    assert parse_nd_uc_auth_payload({"access_token": "ONLY_TOKEN"}) is None
    assert parse_nd_uc_auth_payload("not-json") is None
    assert parse_nd_uc_auth_payload("") is None

    # 优先选择包含 token 关键字的 ND_UC_AUTH 键
    entries = [
        {"key": "OTHER_KEY", "value": nested},
        {"key": "ND_UC_AUTH-meta", "value": json.dumps({"foo": "bar"})},
        {"key": "ND_UC_AUTH-app&ncet-xedu&token", "value": nested},
    ]
    assert extract_nd_uc_auth_from_storage_entries(entries) == (
        "ACC_TOKEN_123456789",
        "MAC_KEY_ABCDEF123",
    )


@pytest.mark.asyncio
async def test_cdp_readonly_websocket_client_handles_ping_and_fragmentation() -> None:
    """验证纯标准库本地 RFC 6455 WebSocket 客户端支持 Ping/Pong、分片帧并拒绝非回环地址。"""
    payload_str = "X" * 300  # 触发 >125 字节 16-bit 扩展长度帧与分片
    srv = _MockCdpWsServer(
        [[{"key": "ND_UC_AUTH-1&token", "value": json.dumps({"access_token": payload_str, "mac_key": "MK_99"})}]],
        send_ping=True,
    )
    try:
        raw = await _cdp_evaluate_readonly(srv.ws_url, "JSON.stringify([])", timeout_seconds=3.0)
        parsed = json.loads(str(raw))
        assert extract_nd_uc_auth_from_storage_entries(parsed) == (payload_str, "MK_99")

        # 拒绝外部非回环 ws URL
        with pytest.raises(BrowserLoginError, match="回环"):
            await _cdp_evaluate_readonly("ws://example.com:9222/devtools/page/1", "1+1")
    finally:
        srv.close()


@pytest.mark.asyncio
async def test_browser_login_manager_full_success_and_secret_masking(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证启动可见 Chrome、延迟登录后自动提取 ND_UC_AUTH 写入 0600 secrets.json、零明文回显及忽略旧凭据。"""
    _clear_env_vars(monkeypatch)
    monkeypatch.setenv("DISPLAY", ":99")

    old_tok = "OLD_EXPIRED_TOKEN_00001111"
    new_tok = "FRESH_SMARTEDU_TOKEN_987654321"
    new_mac = "FRESH_SMARTEDU_MACKEY_123456789"
    storage_seq = [
        [],  # 第 1 次轮询：尚未登录
        [{"key": "ND_UC_AUTH-a&token", "value": json.dumps({"value": json.dumps({"access_token": old_tok, "mac_key": "OLD_MAC"})})}],  # 第 2 次：仍为旧过期会话，应继续等待
        [{"key": "ND_UC_AUTH-a&token", "value": json.dumps({"value": json.dumps({"access_token": new_tok, "mac_key": new_mac})})}],  # 第 3 次：用户完成重新登录获得新凭据
    ]
    fake_chrome, args_log = _create_fake_chrome_script(
        tmp_path,
        storage_sequence=storage_seq,
        other_domain_page_url="https://unrelated.example.org/login",
    )
    config_loader, secrets_store = _build_test_config(tmp_path, chrome_bin=str(fake_chrome))
    # 预先写入一个旧过期凭据与旧静态 X-ND-AUTH，验证刷新后自动清理旧静态头并写入新凭据
    config_loader.update_web_settings(
        {
            "zxx_platform.access_token": old_tok,
            "zxx_platform.mac_key": "OLD_MAC",
            "zxx_platform.x_nd_auth": 'MAC id="STALE",nonce="1",mac="STALE"',
        }
    )

    mgr = ZxxBrowserLoginManager(config_loader)
    try:
        started = await mgr.start_login()
        assert started["status"] == "waiting_for_login"
        assert started["session_id"]
        # 重复启动应复用当前会话而不是再弹一个 Chrome 窗口
        reused = await mgr.start_login()
        assert reused["session_id"] == started["session_id"]

        deadline = time.monotonic() + 8.0
        final_status: dict[str, Any] = {}
        while time.monotonic() < deadline:
            final_status = mgr.get_status()
            if final_status["status"] != "waiting_for_login":
                break
            await asyncio.sleep(0.15)

        assert final_status["status"] == "succeeded"
        assert final_status["has_credentials"] is True
        # 状态响应中绝不能出现任何明文凭据
        serialized = json.dumps(final_status, ensure_ascii=False)
        assert new_tok not in serialized
        assert new_mac not in serialized
        assert final_status["access_token_masked"]
        assert final_status["mac_key_masked"]

        # 验证已原子落盘至 0600 secrets.json、自动清理旧静态 X-ND-AUTH 且 ConfigLoader 读到最新值
        loaded = config_loader.load()
        assert loaded.zxx_platform.access_token == new_tok
        assert loaded.zxx_platform.mac_key == new_mac
        assert loaded.zxx_platform.x_nd_auth == ""
        assert (secrets_store.secrets_path.stat().st_mode & 0o777) == 0o600

        # 验证启动参数未传 --headless 且限定 127.0.0.1 调试地址
        chrome_args = json.loads(args_log.read_text(encoding="utf-8"))
        assert "--headless" not in chrome_args
        assert "--headless=new" not in chrome_args
        assert "--remote-debugging-address=127.0.0.1" in chrome_args
    finally:
        await mgr.shutdown()


@pytest.mark.asyncio
async def test_browser_login_cancel_early_close_timeout_and_guards(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证手动关闭窗口、主动取消、超时清理以及无桌面/环境变量锁定前置防呆。"""
    _clear_env_vars(monkeypatch)

    # 1. 无图形桌面环境拦截（Linux）
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    fake_chrome, _ = _create_fake_chrome_script(tmp_path, storage_sequence=[[]])
    loader1, _ = _build_test_config(tmp_path / "c1", chrome_bin=str(fake_chrome))
    mgr1 = ZxxBrowserLoginManager(loader1)
    if sys.platform.startswith("linux"):
        with pytest.raises(BrowserLoginError, match="图形桌面"):
            await mgr1.start_login()

    monkeypatch.setenv("DISPLAY", ":99")

    # 2. 环境变量锁定凭据时提前拦截
    monkeypatch.setenv("LEARNEASY_ZXX_PLATFORM__ACCESS_TOKEN", "LOCKED_ENV_TOK")
    with pytest.raises(BrowserLoginError, match="环境变量"):
        await mgr1.start_login()
    monkeypatch.delenv("LEARNEASY_ZXX_PLATFORM__ACCESS_TOKEN", raising=False)

    # 3. 主动取消登录
    loader2, _ = _build_test_config(tmp_path / "c2", chrome_bin=str(fake_chrome))
    mgr2 = ZxxBrowserLoginManager(loader2)
    await mgr2.start_login()
    cancelled = await mgr2.cancel_login()
    assert cancelled["status"] == "cancelled"
    await mgr2.shutdown()

    # 4. 用户提前关闭浏览器窗口 -> 自动转 cancelled
    quick_exit_chrome, _ = _create_fake_chrome_script(
        tmp_path / "quick",
        storage_sequence=[],
        exit_after_seconds=0.2,
    )
    loader3, _ = _build_test_config(tmp_path / "c3", chrome_bin=str(quick_exit_chrome))
    mgr3 = ZxxBrowserLoginManager(loader3)
    try:
        await mgr3.start_login()
        deadline = time.monotonic() + 5.0
        st: dict[str, Any] = {}
        while time.monotonic() < deadline:
            st = mgr3.get_status()
            if st["status"] != "waiting_for_login":
                break
            await asyncio.sleep(0.1)
        assert st["status"] == "cancelled"
        assert "关闭" in st["message"]
    finally:
        await mgr3.shutdown()

    # 5. 超时自动关闭浏览器并转 timeout（测试覆盖短超时）
    loader4, _ = _build_test_config(tmp_path / "c4", chrome_bin=str(fake_chrome), timeout_seconds=10.0)
    mgr4 = ZxxBrowserLoginManager(loader4, timeout_override_seconds=0.8)
    try:
        await mgr4.start_login()
        deadline = time.monotonic() + 4.0
        st4: dict[str, Any] = {}
        while time.monotonic() < deadline:
            st4 = mgr4.get_status()
            if st4["status"] != "waiting_for_login":
                break
            await asyncio.sleep(0.1)
        assert st4["status"] == "timeout"
    finally:
        await mgr4.shutdown()


def test_zxx_browser_login_api_routes_end_to_end(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证 FastAPI 一键登录路由（start / status / cancel / 错误 400）与脱敏配置联动。"""
    import warnings
    from starlette.exceptions import StarletteDeprecationWarning

    with warnings.catch_warnings():
        warnings.simplefilter("ignore", StarletteDeprecationWarning)
        from fastapi.testclient import TestClient

    from app.main import create_app

    _clear_env_vars(monkeypatch)
    monkeypatch.setenv("DISPLAY", ":99")

    tok = "API_SMARTEDU_TOKEN_20261205"
    mac = "API_SMARTEDU_MACKEY_20261205"
    fake_chrome, _ = _create_fake_chrome_script(
        tmp_path / "api_chrome",
        storage_sequence=[
            [],
            [
                {
                    "key": "ND_UC_AUTH-api&token",
                    "value": json.dumps(
                        {"value": json.dumps({"access_token": tok, "mac_key": mac})}
                    ),
                }
            ],
        ],
    )
    repo_root = Path(__file__).resolve().parents[3]
    data_dir = tmp_path / "api_data"
    data_dir.mkdir(parents=True, exist_ok=True)
    cfg_path = tmp_path / "api_settings.yaml"
    cfg_path.write_text(
        yaml.safe_dump(
            {
                "paths": {
                    "data_dir": str(data_dir),
                    "db_path": str(data_dir / "api.db"),
                    "secrets_path": str(data_dir / "secrets.json"),
                    "tianjin_config_dir": str(repo_root / "configs" / "tianjin"),
                },
                "tools": {"chrome_bin": str(fake_chrome)},
                "zxx_platform": {
                    "login_url": "https://basic.smartedu.cn/tchMaterial",
                    "browser_profile_dir": str(data_dir / "profile"),
                    "browser_login_timeout_seconds": 15.0,
                    "browser_login_poll_interval_seconds": 0.2,
                },
            },
            allow_unicode=True,
        ),
        encoding="utf-8",
    )

    app = create_app(config_path=cfg_path)
    with TestClient(app) as client:
        # 1. 初始状态为 idle
        st0 = client.get("/api/settings/zxx/browser-login/status")
        assert st0.status_code == 200
        assert st0.json()["status"] == "idle"

        # 2. 启动一键登录并轮询直至 succeeded
        start_resp = client.post("/api/settings/zxx/browser-login/start")
        assert start_resp.status_code == 200
        assert start_resp.json()["status"] == "waiting_for_login"

        deadline = time.monotonic() + 8.0
        cur: dict[str, Any] = {}
        while time.monotonic() < deadline:
            r = client.get("/api/settings/zxx/browser-login/status")
            assert r.status_code == 200
            cur = r.json()
            if cur["status"] != "waiting_for_login":
                break
            time.sleep(0.15)

        assert cur["status"] == "succeeded"
        assert tok not in json.dumps(cur, ensure_ascii=False)
        assert mac not in json.dumps(cur, ensure_ascii=False)

        # 3. GET /api/settings 仅回显脱敏掩码而非明文
        cfg_resp = client.get("/api/settings")
        assert cfg_resp.status_code == 200
        cfg_json = cfg_resp.json()
        assert cfg_json["zxx_platform"]["access_token"]
        assert cfg_json["zxx_platform"]["mac_key"]
        assert tok not in json.dumps(cfg_json, ensure_ascii=False)
        assert mac not in json.dumps(cfg_json, ensure_ascii=False)

        # 4. 无桌面环境调用 start 应返回 HTTP 400 + BROWSER_LOGIN_ERROR
        if sys.platform.startswith("linux"):
            monkeypatch.delenv("DISPLAY", raising=False)
            monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
            err_resp = client.post("/api/settings/zxx/browser-login/start")
            assert err_resp.status_code == 400
            assert err_resp.json()["code"] == "BROWSER_LOGIN_ERROR"

        # 5. cancel 接口幂等可用
        cancel_resp = client.post("/api/settings/zxx/browser-login/cancel")
        assert cancel_resp.status_code == 200


def test_allowed_target_url_public_suffix_ip_and_https_downgrade() -> None:
    """验证多级公共后缀 (.edu.cn/.com.cn)、纯 IP 字面量与 HTTPS 降级防御。"""
    assert _is_allowed_target_url(
        "https://auth.smartedu.cn/uias/login",
        "https://basic.smartedu.cn/tchMaterial",
    )
    # 严禁 HTTPS 登录页降级读取 HTTP 页签
    assert not _is_allowed_target_url(
        "http://basic.smartedu.cn/tchMaterial",
        "https://basic.smartedu.cn/tchMaterial",
    )
    # 多级公共后缀 .edu.cn 不应放行无关 .edu.cn 站点
    assert _is_allowed_target_url(
        "https://sub.zxx.edu.cn/page",
        "https://www.zxx.edu.cn/login",
    )
    assert not _is_allowed_target_url(
        "https://evil.edu.cn/login",
        "https://www.zxx.edu.cn/login",
    )
    # 纯 IP 地址必须精确相等，不截断后两段
    assert _is_allowed_target_url("http://192.168.1.10:8080/a", "http://192.168.1.10/login")
    assert not _is_allowed_target_url("http://10.0.1.10/a", "http://192.168.1.10/login")


@pytest.mark.asyncio
async def test_browser_login_skips_cleared_token_and_blocks_locked_x_nd_auth(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证清除旧凭据后再登录不会秒回填旧缓存，且 x_nd_auth 环境锁提前拦截。"""
    _clear_env_vars(monkeypatch)
    monkeypatch.setenv("DISPLAY", ":99")

    tok1 = "FIRST_TOKEN_11112222"
    mac1 = "FIRST_MAC_11112222"
    tok2 = "SECOND_TOKEN_33334444"
    mac2 = "SECOND_MAC_33334444"

    fake_chrome1, _ = _create_fake_chrome_script(
        tmp_path / "run1",
        storage_sequence=[
            [{"key": "ND_UC_AUTH-1&token", "value": json.dumps({"access_token": tok1, "mac_key": mac1})}]
        ],
    )
    loader, secrets_store = _build_test_config(tmp_path / "env", chrome_bin=str(fake_chrome1))
    mgr = ZxxBrowserLoginManager(loader)
    try:
        # 第 1 次成功落盘 tok1
        await mgr.start_login()
        deadline = time.monotonic() + 6.0
        while time.monotonic() < deadline and mgr.get_status()["status"] == "waiting_for_login":
            await asyncio.sleep(0.1)
        assert mgr.get_status()["status"] == "succeeded"

        # 用户在设置页点「清除」删除 access_token 与 mac_key
        secrets_store.delete_key("zxx_platform.access_token")
        secrets_store.delete_key("zxx_platform.mac_key")

        # 第 2 次启动：浏览器首帧仍残留 tok1，后续才变为 tok2 -> 必须跳过 tok1 写入 tok2
        fake_chrome2, _ = _create_fake_chrome_script(
            tmp_path / "run2",
            storage_sequence=[
                [{"key": "ND_UC_AUTH-1&token", "value": json.dumps({"access_token": tok1, "mac_key": mac1})}],
                [{"key": "ND_UC_AUTH-1&token", "value": json.dumps({"access_token": tok2, "mac_key": mac2})}],
            ],
        )
        loader.update_web_settings({"tools.chrome_bin": str(fake_chrome2)})
        await mgr.start_login()
        deadline = time.monotonic() + 6.0
        while time.monotonic() < deadline and mgr.get_status()["status"] == "waiting_for_login":
            await asyncio.sleep(0.1)
        assert mgr.get_status()["status"] == "succeeded"
        assert loader.load().zxx_platform.access_token == tok2

        # 仅锁定 x_nd_auth 环境变量时应提前阻止启动
        monkeypatch.setenv("LEARNEASY_ZXX_PLATFORM__X_ND_AUTH", 'MAC id="ENV",nonce="1",mac="X"')
        with pytest.raises(BrowserLoginError, match="环境变量"):
            await mgr.start_login()
    finally:
        await mgr.shutdown()
