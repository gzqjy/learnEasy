"""LearnEasy v2 跨平台桌面端启动器（macOS / Windows 独立一体包入口）。

特性：
1. 自动将数据目录定位到系统用户应用目录（macOS ~/Library/Application Support/LearnEasy，Windows %APPDATA%/LearnEasy），升级安装包不丢数据；
2. 后台线程启动 FastAPI/Uvicorn（默认绑定 0.0.0.0:8765，支持同局域网手机/平板扫码直连）；若本机已有实例运行则直接复用；
3. 优先拉起轻量原生桌面窗口（pywebview），若系统缺少 WebView 运行时则平滑回退至默认浏览器打开；
4. 关闭窗口后优雅停止后台服务与定时任务。
"""

from __future__ import annotations

import os
import socket
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

# 确保开发环境直接运行本脚本时也能导入 backend/app
_THIS_DIR = Path(__file__).resolve().parent
_BACKEND_DIR = _THIS_DIR.parent / "backend"
if not getattr(sys, "frozen", False) and _BACKEND_DIR.is_dir():
    sys.path.insert(0, str(_BACKEND_DIR))

from app.core.config import get_bundle_root, get_user_data_dir  # noqa: E402
from app.main import create_app  # noqa: E402
import uvicorn  # noqa: E402


def _check_existing_health(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=1.2) as resp:
            return resp.status == 200
    except Exception:
        return False


def _pick_port(preferred: int = 8765) -> tuple[int, bool]:
    """返回 (port, already_running)。若 preferred 上已有 LearnEasy 运行则直接复用；否则优先 preferred 或空闲端口。"""
    if _check_existing_health(preferred):
        return preferred, True
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("0.0.0.0", preferred))
            return preferred, False
        except OSError:
            pass
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1]), False


def _wait_ready(port: int, timeout_s: float = 25.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if _check_existing_health(port):
            return True
        time.sleep(0.25)
    return False


def main() -> None:
    data_dir = get_user_data_dir()
    data_dir.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("LEARNEASY_DATA_DIR", str(data_dir))

    bundle_root = get_bundle_root()
    cfg_file = bundle_root / "configs" / "settings.yaml"
    if cfg_file.is_file():
        os.environ.setdefault("LEARNEASY_CONFIG_PATH", str(cfg_file))

    dist_dir = bundle_root / "frontend" / "dist"
    if dist_dir.is_dir():
        os.environ.setdefault("LEARNEASY_FRONTEND_DIST", str(dist_dir))

    preferred_port = int(os.environ.get("LEARNEASY_PORT", "8765") or "8765")
    port, already_running = _pick_port(preferred_port)
    url = f"http://127.0.0.1:{port}"

    server: uvicorn.Server | None = None
    server_thread: threading.Thread | None = None

    if not already_running:
        app = create_app(frontend_dist_dir=dist_dir if dist_dir.is_dir() else None)
        uv_cfg = uvicorn.Config(
            app,
            host="0.0.0.0",
            port=port,
            log_level="warning",
            access_log=False,
        )
        server = uvicorn.Server(uv_cfg)
        server_thread = threading.Thread(target=server.run, name="learneasy-uvicorn", daemon=True)
        server_thread.start()
        _wait_ready(port, timeout_s=25.0)

    opened_native = False
    try:
        import webview  # type: ignore

        webview.create_window(
            "LearnEasy v2 · AI 智能学习系统",
            url=url,
            width=1360,
            height=880,
            min_size=(900, 640),
            text_select=True,
        )
        opened_native = True
        webview.start(private_mode=False)
    except Exception:
        opened_native = False

    if not opened_native:
        webbrowser.open(url)
        if server_thread is not None:
            try:
                while server_thread.is_alive():
                    server_thread.join(timeout=1.0)
            except KeyboardInterrupt:
                pass

    if server is not None:
        server.should_exit = True
    if server_thread is not None and server_thread.is_alive():
        server_thread.join(timeout=5.0)


if __name__ == "__main__":
    main()
