"""Electron 集成与 PyInstaller 子进程环境清洗、离线 PDF 打印桥及一键登录诊断单元测试。"""

from __future__ import annotations

import asyncio
import json
import os
import stat
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
import yaml

from app.core.config import ConfigLoader, build_clean_subprocess_env
from app.infra.chrome_pdf import (
    PdfRenderError,
    is_electron_print_bridge_available,
    render_html_to_a4_pdf,
)
from app.infra.zxx_browser_login import ZxxBrowserLoginManager


def test_build_clean_subprocess_env_strips_pyinstaller_meipass_libs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证 PyInstaller 冻结态下精确恢复 *_ORIG 或剥离 _MEIPASS 库路径，且非冻结态不误删用户配置。"""
    meipass = "/opt/learneasy/_internal"

    # 1. 冻结态 + 无 *_ORIG + 仅含 _MEIPASS -> 彻底删除 LD_LIBRARY_PATH
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", meipass, raising=False)
    base_env = {
        "PATH": "/usr/bin:/bin",
        "LD_LIBRARY_PATH": meipass,
        "PYTHONHOME": meipass,
        "PYTHONPATH": f"{meipass}{os.pathsep}/custom/py",
        "QT_PLUGIN_PATH": f"{meipass}/PyQt5/Qt/plugins",
        "LEARNEASY_ELECTRON_PRINT_TOKEN": "internal-bridge-secret-should-not-leak",
    }
    cleaned = build_clean_subprocess_env(base_env=base_env)
    assert "LD_LIBRARY_PATH" not in cleaned
    assert "PYTHONHOME" not in cleaned
    assert cleaned["PYTHONPATH"] == "/custom/py"
    assert "QT_PLUGIN_PATH" not in cleaned
    assert "LEARNEASY_ELECTRON_PRINT_TOKEN" not in cleaned

    # 2. 冻结态 + 混合路径 -> 仅剔除 _MEIPASS 及其子目录，保留用户其他路径
    mixed_env = {
        "LD_LIBRARY_PATH": f"{meipass}{os.pathsep}{meipass}/libs{os.pathsep}/usr/local/lib",
        "DYLD_LIBRARY_PATH": f"{meipass}{os.pathsep}/opt/homebrew/lib",
    }
    cleaned_mixed = build_clean_subprocess_env(base_env=mixed_env)
    assert cleaned_mixed["LD_LIBRARY_PATH"] == "/usr/local/lib"
    assert cleaned_mixed["DYLD_LIBRARY_PATH"] == "/opt/homebrew/lib"

    # 3. 冻结态 + 存在 LD_LIBRARY_PATH_ORIG -> 优先恢复为原始值并删除 *_ORIG
    orig_env = {
        "LD_LIBRARY_PATH": f"{meipass}{os.pathsep}/custom/lib",
        "LD_LIBRARY_PATH_ORIG": "/custom/lib",
        "DYLD_LIBRARY_PATH": meipass,
        "DYLD_LIBRARY_PATH_ORIG": "",
    }
    cleaned_orig = build_clean_subprocess_env(base_env=orig_env)
    assert cleaned_orig["LD_LIBRARY_PATH"] == "/custom/lib"
    assert "LD_LIBRARY_PATH_ORIG" not in cleaned_orig
    assert "DYLD_LIBRARY_PATH" not in cleaned_orig
    assert "DYLD_LIBRARY_PATH_ORIG" not in cleaned_orig

    # 4. 非冻结普通 Python 环境 -> 保留用户自己的 LD_LIBRARY_PATH 不误删
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    monkeypatch.delattr(sys, "_MEIPASS", raising=False)
    dev_env = {"LD_LIBRARY_PATH": "/opt/custom/cuda/lib64"}
    cleaned_dev = build_clean_subprocess_env(base_env=dev_env, extra_env={"OLLAMA_HOST": "127.0.0.1:11434"})
    assert cleaned_dev["LD_LIBRARY_PATH"] == "/opt/custom/cuda/lib64"
    assert cleaned_dev["OLLAMA_HOST"] == "127.0.0.1:11434"


def test_real_chrome_succeeds_under_simulated_deb_ld_library_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """功能验证：模拟本机 /opt/learneasy/_internal 污染 LD_LIBRARY_PATH，经清洗后真实 Chrome 正常返回版本。"""
    chrome_path = "/usr/bin/google-chrome"
    if not (Path(chrome_path).is_file() and os.access(chrome_path, os.X_OK)):
        pytest.skip("当前环境未安装 /usr/bin/google-chrome")

    fake_meipass = "/opt/learneasy/_internal"
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", fake_meipass, raising=False)
    polluted_env = dict(os.environ)
    polluted_env["LD_LIBRARY_PATH"] = fake_meipass
    polluted_env.pop("LD_LIBRARY_PATH_ORIG", None)

    clean_env = build_clean_subprocess_env(base_env=polluted_env)
    proc = subprocess.run(
        [chrome_path, "--version"],
        env=clean_env,
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert proc.returncode == 0, proc.stderr
    assert "Chrome" in proc.stdout


def test_electron_print_bridge_pdf_rendering_and_security(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证 Electron 内部回环 printToPDF 打印桥鉴权、PDF 落盘与非回环拒绝。"""
    expected_token = "ELECTRON_PRINT_SECRET_TOKEN_987654"
    received_headers: list[str] = []
    received_htmls: list[str] = []

    class _MockPrintHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def do_POST(self) -> None:
            auth = str(self.headers.get("Authorization") or "")
            received_headers.append(auth)
            if auth != f"Bearer {expected_token}":
                self.send_response(401)
                self.end_headers()
                self.wfile.write(b"unauthorized")
                return
            length = int(self.headers.get("Content-Length") or "0")
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            received_htmls.append(str(body.get("html") or ""))
            fake_pdf = b"%PDF-1.4\n%Mock Electron printToPDF\n%%EOF\n"
            self.send_response(200)
            self.send_header("Content-Type", "application/pdf")
            self.send_header("Content-Length", str(len(fake_pdf)))
            self.end_headers()
            self.wfile.write(fake_pdf)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), _MockPrintHandler)
    port = int(srv.server_address[1])
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        # 1. 非回环地址必须拒绝识别为可用打印桥
        monkeypatch.setenv("LEARNEASY_ELECTRON_PRINT_URL", "http://evil.example.com:9999/print")
        monkeypatch.setenv("LEARNEASY_ELECTRON_PRINT_TOKEN", expected_token)
        assert not is_electron_print_bridge_available()

        # 2. 合法本地回环打印桥 -> 优先走 Electron 渲染，无需外部 chrome_bin
        monkeypatch.setenv("LEARNEASY_ELECTRON_PRINT_URL", f"http://127.0.0.1:{port}/print-pdf")
        assert is_electron_print_bridge_available()

        out_pdf = tmp_path / "electron_out.pdf"
        result = render_html_to_a4_pdf(
            chrome_bin="",
            html_content="<html><body><h1>Electron 离线 PDF</h1></body></html>",
            output_pdf_path=out_pdf,
            timeout_seconds=10,
        )
        assert result == out_pdf.resolve()
        assert out_pdf.read_bytes().startswith(b"%PDF-")
        assert received_headers[-1] == f"Bearer {expected_token}"
        assert "Electron 离线 PDF" in received_htmls[-1]

        # 3. 错误 Token 时不回退静默伪造，明确抛出 PdfRenderError 且不泄露 token
        monkeypatch.setenv("LEARNEASY_ELECTRON_PRINT_TOKEN", "WRONG_TOKEN_ABC")
        with pytest.raises(PdfRenderError) as exc_info:
            render_html_to_a4_pdf(
                chrome_bin="",
                html_content="<html><body>fail</body></html>",
                output_pdf_path=tmp_path / "fail.pdf",
                timeout_seconds=10,
            )
        assert "WRONG_TOKEN_ABC" not in str(exc_info.value)
    finally:
        srv.shutdown()
        srv.server_close()


@pytest.mark.asyncio
async def test_zxx_browser_login_passes_clean_env_and_surfaces_stderr_on_crash(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证一键登录子进程获得清洗后的干净环境，且 Chrome 非零码瞬退时置 failed 并透传 stderr 诊断。"""
    monkeypatch.setenv("DISPLAY", ":99")
    fake_meipass = "/opt/learneasy/_internal"
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", fake_meipass, raising=False)
    monkeypatch.setenv("LD_LIBRARY_PATH", fake_meipass)
    monkeypatch.delenv("LD_LIBRARY_PATH_ORIG", raising=False)

    env_dump = tmp_path / "captured_env.json"
    crash_chrome = tmp_path / "crashing_chrome.py"
    crash_chrome.write_text(
        f"""#!{sys.executable}
import json, os, sys
from pathlib import Path
Path({str(env_dump)!r}).write_text(json.dumps({{"LD_LIBRARY_PATH": os.environ.get("LD_LIBRARY_PATH")}}), encoding="utf-8")
sys.stderr.write("FATAL_MOCK_CHROME_ERROR: simulated gpu/library failure\\n")
sys.exit(127)
""",
        encoding="utf-8",
    )
    crash_chrome.chmod(crash_chrome.stat().st_mode | stat.S_IXUSR)

    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    cfg_path = tmp_path / "settings.yaml"
    cfg_path.write_text(
        yaml.safe_dump(
            {
                "paths": {
                    "data_dir": str(data_dir),
                    "db_path": str(data_dir / "test.db"),
                    "secrets_path": str(data_dir / "secrets.json"),
                },
                "tools": {"chrome_bin": str(crash_chrome)},
                "zxx_platform": {
                    "login_url": "https://basic.smartedu.cn/tchMaterial",
                    "browser_profile_dir": str(data_dir / "zxx_profile"),
                    "browser_login_timeout_seconds": 15.0,
                    "browser_login_poll_interval_seconds": 0.2,
                },
            },
            allow_unicode=True,
        ),
        encoding="utf-8",
    )

    loader = ConfigLoader(cfg_path)
    mgr = ZxxBrowserLoginManager(loader)
    try:
        await mgr.start_login()
        deadline = time.monotonic() + 5.0
        st: dict[str, Any] = {}
        while time.monotonic() < deadline:
            st = mgr.get_status()
            if st["status"] != "waiting_for_login":
                break
            await asyncio.sleep(0.1)

        assert env_dump.is_file()
        captured = json.loads(env_dump.read_text(encoding="utf-8"))
        assert captured["LD_LIBRARY_PATH"] is None
        assert st["status"] == "failed"
        assert "127" in st["message"]
        assert "FATAL_MOCK_CHROME_ERROR" in st["message"]
    finally:
        await mgr.shutdown()
