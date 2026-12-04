"""双通道教材获取模块：国家中小学智慧教育平台适配与本地 PDF 导入。"""

from app.sources.base import SourceAccessError, SourceErrorCode
from app.sources.local_pdf import LocalPdfSource
from app.sources.zxx_auth import build_zxx_auth_headers
from app.sources.zxx_platform import ZxxPlatformSource

__all__ = [
    "LocalPdfSource",
    "SourceAccessError",
    "SourceErrorCode",
    "ZxxPlatformSource",
    "build_zxx_auth_headers",
]
