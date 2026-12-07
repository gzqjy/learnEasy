"""LearnEasy v2 跨平台桌面端启动器（macOS / Windows / Linux 独立一体包入口）。

特性：
1. 自动将数据目录定位到系统用户应用目录（macOS ~/Library/Application Support/LearnEasy，Windows %APPDATA%/LearnEasy，Linux ~/.local/share/LearnEasy），升级安装包不丢数据；
2. 后台线程启动 FastAPI/Uvicorn（默认绑定 0.0.0.0:8765，支持同局域网手机/平板扫码直连）；若本机已有实例运行则直接复用；
3. 按平台探测可用桌面界面：
   - macOS / Windows 优先使用原生 WebKit / Edge WebView2（pywebview）；
   - Linux 仅在真实存在 GTK(WebKit2) 或 QtWebEngine 绑定时启用 pywebview，否则静默跳过（零报错栈），优先以 Chrome/Chromium/Edge `--app` 独立应用窗口启动，或回退默认浏览器；
   - 无桌面环境的 Linux 服务器/SSH 会自动进入纯服务模式并打印访问地址；
4. 关闭窗口或收到 Ctrl+C / SIGTERM 后优雅停止后台服务与按需托管的 Ollama。
"""

from __future__ import annotations

import importlib.util
import logging
import os
import shutil
import signal
import socket
import subprocess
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

from app.core.config import build_clean_subprocess_env, get_bundle_root, get_user_data_dir  # noqa: E402
from app.infra.chrome_pdf import detect_chrome_binary  # noqa: E402
from app.main import create_app  # noqa: E402
import uvicorn  # noqa: E402


def _has_desktop_display() -> bool:
    if sys.platform.startswith("linux"):
        return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
    return True


def _can_use_pywebview() -> bool:
    """在导入/拉起 pywebview 前预检图形后端是否真实可用，避免 Linux 缺少 gi/qtpy 时向终端打印异常栈。"""
    if os.environ.get("LEARNEASY_NO_WEBVIEW", "").strip().lower() in ("1", "true", "yes", "on"):
        return False
    if not _has_desktop_display():
        return False
    if importlib.util.find_spec("webview") is None:
        return False
    if sys.platform == "darwin":
        return importlib.util.find_spec("WebKit") is not None or importlib.util.find_spec("objc") is not None
    if sys.platform == "win32":
        return importlib.util.find_spec("clr") is not None or importlib.util.find_spec("webview.platforms.edgechromium") is not None
    # Linux 需显式具备 PyGObject (gi + WebKit2) 或 qtpy + QtWebEngine 才能加载 pywebview
    if importlib.util.find_spec("gi") is not None:
        try:
            import gi  # type: ignore

            for wk_ver in ("4.1", "4.0"):
                try:
                    gi.require_version("WebKit2", wk_ver)
                    return True
                except ValueError:
                    continue
        except Exception:
            pass
    if importlib.util.find_spec("qtpy") is not None:
        return True
    return False


def _launch_app_mode_browser(url: str) -> bool:
    """尝试以 Chromium/Chrome/Edge 独立应用窗口（--app 模式，无地址栏）打开，体验接近原生桌面端。"""
    candidates: list[str] = []
    detected = detect_chrome_binary("")
    if detected:
        candidates.append(detected)
    for name in (
        "google-chrome",
        "google-chrome-stable",
        "chromium",
        "chromium-browser",
        "microsoft-edge",
        "microsoft-edge-stable",
        "brave-browser",
    ):
        found = shutil.which(name)
        if found and found not in candidates:
            candidates.append(found)

    for bin_path in candidates:
        try:
            subprocess.Popen(
                [bin_path, f"--app={url}", "--window-size=1360,880"],
                env=build_clean_subprocess_env(),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=(os.name != "nt"),
            )
            return True
        except Exception:
            continue
    return False


def _open_fallback_ui(url: str) -> bool:
    """在未使用 pywebview 时打开独立应用窗口或默认浏览器；无桌面环境返回 False。"""
    if not _has_desktop_display():
        return False
    if _launch_app_mode_browser(url):
        return True
    # 在 PyInstaller 冻结态下调用 xdg-open 等系统脚本前临时恢复干净库路径，防止 glibc 冲突
    clean_env = build_clean_subprocess_env()
    saved_env: dict[str, str | None] = {}
    keys_to_sync = set(os.environ.keys()) | set(clean_env.keys())
    for k in keys_to_sync:
        if os.environ.get(k) != clean_env.get(k):
            saved_env[k] = os.environ.get(k)
            if k in clean_env:
                os.environ[k] = clean_env[k]
            else:
                os.environ.pop(k, None)
    try:
        return bool(webbrowser.open(url))
    except Exception:
        return False
    finally:
        for k, orig in saved_env.items():
            if orig is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = orig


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
    stop_event = threading.Event()

    def _request_stop(_signum: int = 0, _frame: object = None) -> None:
        stop_event.set()
        if server is not None:
            server.should_exit = True

    try:
        signal.signal(signal.SIGTERM, _request_stop)
        signal.signal(signal.SIGINT, _request_stop)
    except Exception:
        pass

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

    print(f"[LearnEasy v2] 服务已就绪：{url}（数据目录：{data_dir}）", flush=True)

    opened_native = False
    if _can_use_pywebview():
        try:
            logging.getLogger("pywebview").setLevel(logging.CRITICAL)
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
        opened_browser = _open_fallback_ui(url)
        if not opened_browser and not _has_desktop_display():
            print(
                f"[LearnEasy v2] 检测到无桌面环境，已以服务模式运行：http://0.0.0.0:{port}（按 Ctrl+C 退出）",
                flush=True,
            )
        if server_thread is not None:
            try:
                while server_thread.is_alive() and not stop_event.is_set():
                    server_thread.join(timeout=0.5)
            except KeyboardInterrupt:
                _request_stop()

    if server is not None:
        server.should_exit = True
    if server_thread is not None and server_thread.is_alive():
        server_thread.join(timeout=5.0)


if __name__ == "__main__":
    main()
