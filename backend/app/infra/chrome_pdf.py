"""无头 Chrome A4 高清 PDF 打印驱动（纯基础设施，零业务耦合）。"""

from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path

from app.core.config import ConfigLoader

CHROME_CANDIDATES: tuple[str, ...] = (
    "google-chrome",
    "google-chrome-stable",
    "chromium",
    "chromium-browser",
)


class PdfRenderError(RuntimeError):
    """无头 Chrome 渲染 PDF 失败或环境缺失时抛出。"""


def detect_chrome_binary(configured: str = "auto") -> str | None:
    return ConfigLoader.resolve_tool_binary(configured, CHROME_CANDIDATES)


def render_html_to_a4_pdf(
    *,
    chrome_bin: str,
    html_content: str,
    output_pdf_path: Path,
    timeout_seconds: int = 45,
) -> Path:
    """将离线 HTML 写入临时文件并调用本机 Chrome 无头打印为 A4 PDF。"""
    output_pdf_path = Path(output_pdf_path).resolve()
    output_pdf_path.parent.mkdir(parents=True, exist_ok=True)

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
