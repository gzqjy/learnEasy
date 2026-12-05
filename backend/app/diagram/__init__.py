"""配图管理、PDF 框选裁剪、受限学科绘图引擎与 SVG 白名单 XSS 消毒模块导出。"""

from app.diagram.manager import DiagramManager, FigureOwnerType
from app.diagram.pdf_cropper import CropBox, PdfCropManager
from app.diagram.plot_engine import (
    FunctionCurve,
    FunctionPlotSpec,
    GeometryPlotSpec,
    PlotEngine,
    PlotSandboxError,
    PlotSpec,
    StatChartSpec,
    validate_safe_plot_script,
)
from app.diagram.sanitizer import ALLOWED_SVG_TAGS, SVGSanitizationError, sanitize_svg

__all__ = [
    "ALLOWED_SVG_TAGS",
    "CropBox",
    "DiagramManager",
    "FigureOwnerType",
    "FunctionCurve",
    "FunctionPlotSpec",
    "GeometryPlotSpec",
    "PdfCropManager",
    "PlotEngine",
    "PlotSandboxError",
    "PlotSpec",
    "SVGSanitizationError",
    "StatChartSpec",
    "sanitize_svg",
    "validate_safe_plot_script",
]
