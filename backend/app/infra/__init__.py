"""LearnEasy v2 基础设施工具集合。"""

from app.infra.chrome_pdf import (
    PdfRenderError,
    detect_chrome_binary,
    is_electron_print_bridge_available,
    render_html_to_a4_pdf,
)
from app.infra.latex_renderer import normalize_and_validate_latex, parse_mermaid_tree, render_markdown_for_html
from app.infra.qr_generator import build_offline_answer_text, generate_qr_data_uri, generate_qr_svg
from app.infra.svg_sanitizer import SVGSanitizationError, sanitize_svg
from app.infra.zxx_auth import build_zxx_auth_headers, extract_zxx_credentials
from app.infra.zxx_browser_login import BrowserLoginError, ZxxBrowserLoginManager
from app.infra.zxx_client import ZxxCatalogClient, ZxxClientError

__all__ = [
    "BrowserLoginError",
    "PdfRenderError",
    "SVGSanitizationError",
    "ZxxBrowserLoginManager",
    "ZxxCatalogClient",
    "ZxxClientError",
    "build_offline_answer_text",
    "build_zxx_auth_headers",
    "detect_chrome_binary",
    "is_electron_print_bridge_available",
    "extract_zxx_credentials",
    "generate_qr_data_uri",
    "generate_qr_svg",
    "normalize_and_validate_latex",
    "parse_mermaid_tree",
    "render_html_to_a4_pdf",
    "render_markdown_for_html",
    "sanitize_svg",
]
