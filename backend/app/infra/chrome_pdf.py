"""离线 A4 高清 PDF 打印驱动（优先调用 Electron 内置 Chromium printToPDF 桥，回退本机无头 Chrome）。"""

from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from app.core.config import ConfigLoader, build_clean_subprocess_env

CHROME_CANDIDATES: tuple[str, ...] = (
    "google-chrome",
    "google-chrome-stable",
    "chromium",
    "chromium-browser",
)
_LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1"})


class PdfRenderError(RuntimeError):
    """离线 PDF 渲染失败或可用渲染引擎缺失时抛出。"""


def get_electron_print_bridge_config() -> tuple[str, str] | None:
    """从环境变量读取 Electron 内部回环 printToPDF 打印桥地址与一次性令牌（仅允许本机回环）。"""
    raw_url = os.environ.get("LEARNEASY_ELECTRON_PRINT_URL", "").strip()
    token = os.environ.get("LEARNEASY_ELECTRON_PRINT_TOKEN", "").strip()
    if not raw_url or not token:
        return None
    try:
        parsed = urlsplit(raw_url)
    except ValueError:
        return None
    if parsed.scheme.lower() != "http":
        return None
    host = (parsed.hostname or "").strip().lower()
    if host not in _LOOPBACK_HOSTS:
        return None
    return raw_url, token


def is_electron_print_bridge_available() -> bool:
    """判断当前是否运行于 Electron 桌面宿主且内置打印桥已就绪。"""
    return get_electron_print_bridge_config() is not None


def detect_chrome_binary(configured: str = "auto") -> str | None:
    return ConfigLoader.resolve_tool_binary(configured, CHROME_CANDIDATES)


def _render_via_electron_bridge(
    *,
    bridge_url: str,
    bridge_token: str,
    html_content: str,
    output_pdf_path: Path,
    timeout_seconds: int,
) -> Path:
    """通过仅监听 127.0.0.1 的 Electron 内部打印桥调用内置 Chromium webContents.printToPDF。"""
    try:
        with httpx.Client(trust_env=False, timeout=float(timeout_seconds)) as client:
            resp = client.post(
                bridge_url,
                headers={"Authorization": f"Bearer {bridge_token}"},
                json={"html": html_content, "pageSize": "A4", "printBackground": True},
            )
    except httpx.TimeoutException as exc:
        raise PdfRenderError(f"Electron 内置 PDF 引擎打印超时（>{timeout_seconds}s）") from exc
    except httpx.HTTPError as exc:
        detail = str(exc).replace(bridge_token, "[REDACTED]")
        raise PdfRenderError(f"调用 Electron 内置 PDF 引擎失败: {detail}") from exc

    if resp.status_code != 200:
        err_text = resp.text[:240].replace(bridge_token, "[REDACTED]").strip()
        raise PdfRenderError(
            f"Electron 内置 PDF 引擎返回异常状态（HTTP {resp.status_code}）: {err_text or '未知错误'}"
        )

    pdf_bytes = resp.content
    if not pdf_bytes or not pdf_bytes.startswith(b"%PDF-"):
        raise PdfRenderError("Electron 内置 PDF 引擎未返回有效的 PDF 文件内容")

    output_pdf_path.write_bytes(pdf_bytes)
    return output_pdf_path


def render_html_to_a4_pdf(
    *,
    chrome_bin: str,
    html_content: str,
    output_pdf_path: Path,
    timeout_seconds: int = 45,
) -> Path:
    """将离线 HTML 渲染为高清 A4 PDF：桌面端优先走 Electron 内置 printToPDF，其余回退无头 Chrome。"""
    output_pdf_path = Path(output_pdf_path).resolve()
    output_pdf_path.parent.mkdir(parents=True, exist_ok=True)

    bridge = get_electron_print_bridge_config()
    if bridge is not None:
        bridge_url, bridge_token = bridge
        return _render_via_electron_bridge(
            bridge_url=bridge_url,
            bridge_token=bridge_token,
            html_content=html_content,
            output_pdf_path=output_pdf_path,
            timeout_seconds=timeout_seconds,
        )

    if not (chrome_bin or "").strip():
        raise PdfRenderError("未检测到本机 google-chrome / chromium，无法生成离线 PDF（可直接用浏览器打印）")

    with tempfile.TemporaryDirectory(prefix="le_v2_pdf_") as tmp_dir:
        work_dir = Path(tmp_dir)
        html_path = work_dir / "document.html"
        profile_dir = work_dir / "chrome_profile"
        profile_dir.mkdir(parents=True, exist_ok=True)
        html_path.write_text(html_content, encoding="utf-8")

        budget_ms = min(6000, max(2000, timeout_seconds * 200))
        cmd = [
            chrome_bin,
            "--headless=new",
            "--disable-gpu",
            "--no-sandbox",
            "--disable-dev-shm-usage",
            "--allow-file-access-from-files",
            "--no-pdf-header-footer",
            "--print-to-pdf-no-header",
            f"--user-data-dir={profile_dir}",
            f"--virtual-time-budget={budget_ms}",
            f"--print-to-pdf={output_pdf_path}",
            html_path.resolve().as_uri(),
        ]
        try:
            proc = subprocess.run(
                cmd,
                env=build_clean_subprocess_env(),
                capture_output=True,
                text=True,
                check=False,
                timeout=timeout_seconds,
            )
        except subprocess.TimeoutExpired as exc:
            raise PdfRenderError(f"无头 Chrome 打印 PDF 超时（>{timeout_seconds}s）") from exc
        except OSError as exc:
            raise PdfRenderError(f"启动无头 Chrome 失败: {exc}") from exc

        if proc.returncode != 0:
            raise PdfRenderError(
                f"无头 Chrome 打印 PDF 失败（退出码 {proc.returncode}）: {proc.stderr.strip()}"
            )

    if not output_pdf_path.is_file() or output_pdf_path.stat().st_size == 0:
        raise PdfRenderError("无头 Chrome 未产出有效的非空 PDF 文件")
    return output_pdf_path
