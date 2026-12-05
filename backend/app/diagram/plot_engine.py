"""受限沙箱 Matplotlib / 声明式学科精准绘图引擎（PlotEngine）。

负责：
1. 定义声明式函数图像、统计图表与平面几何绘图 Pydantic 规格模型；
2. 对声明式数学表达式与高阶受控脚本执行主进程静态 AST 白名单校验；
3. 拉起清理环境变量、配置资源限额的无头隔离 `plot_worker.py` 子进程渲染图形；
4. 对 SVG 执行 `sanitize_svg()` 二次白名单消毒、对 PNG 执行魔数校验与 UUID 原子落盘，并入库 `figure_assets`。
"""

from __future__ import annotations

import json
import math
import os
import re
import subprocess
import sys
import tempfile
import uuid
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError, field_validator

from app.config.loader import ConfigLoader, resolve_config_relative_path
from app.db.connection import DatabaseManager
from app.diagram.manager import (
    FigureOwnerType,
    _PNG_MAGIC,
    _row_to_figure_dict,
    _validate_owner,
    _validate_width_percent,
    _write_bytes_atomic,
)
from app.diagram.plot_worker import (
    PlotSandboxError,
    validate_math_expr,
    validate_safe_plot_script,
)
from app.diagram.sanitizer import SVGSanitizationError, sanitize_svg

_WORKER_SCRIPT_PATH: Path = Path(__file__).resolve().with_name("plot_worker.py")
_VALID_OUTPUT_FORMATS: frozenset[str] = frozenset({"svg", "png"})

# 仅剥离 Matplotlib FigureCanvasSVG 固定输出的无害 W3C SVG 1.1 Public DOCTYPE 头；
# 若包含任何内部 DTD 子集 [...] 或 <!ENTITY> 则绝不匹配，将由 sanitize_svg() 直接拦截。
_MATPLOTLIB_PUBLIC_DOCTYPE_RE = re.compile(
    r'^(<\?xml\b[^?]*\?>\s*)?'
    r'<!DOCTYPE\s+svg\s+PUBLIC\s+"-//W3C//DTD SVG 1\.1//EN"\s+'
    r'"http://www\.w3\.org/Graphics/SVG/1\.1/DTD/svg11\.dtd">\s*',
    re.IGNORECASE,
)
_CLIP_URL_REF_RE = re.compile(r"^url\(\s*#([A-Za-z_][A-Za-z0-9_.:-]*)\s*\)$", re.IGNORECASE)


def _strip_dangling_clip_paths(svg_text: str) -> str:
    """移除二次消毒后因 <clipPath> 被剥离而遗留的悬空 clip-path 属性，防部分渲染器隐藏曲线。"""
    root = ET.fromstring(svg_text)
    defined_clip_ids: set[str] = set()
    for elem in root.iter():
        local_tag = elem.tag.rsplit("}", 1)[-1].lower()
        if local_tag == "clippath":
            clip_id = elem.attrib.get("id")
            if clip_id:
                defined_clip_ids.add(clip_id)

    for elem in root.iter():
        clip_attr = elem.attrib.get("clip-path")
        if not clip_attr:
            continue
        matched = _CLIP_URL_REF_RE.match(clip_attr.strip())
        if matched is None or matched.group(1) not in defined_clip_ids:
            elem.attrib.pop("clip-path", None)

    return ET.tostring(root, encoding="unicode")


def _ensure_finite_number(value: Any, field_name: str) -> float:
    """校验有限浮点数，拒绝布尔值、空值、NaN 与无穷大。"""
    if isinstance(value, bool) or value is None:
        raise ValueError(f"{field_name} 必须为有限数值，不能为布尔值或空值")
    try:
        num = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field_name} 必须为有效数值: {value!r}") from exc
    if not math.isfinite(num):
        raise ValueError(f"{field_name} 不能为 NaN 或无穷大")
    return num


class FunctionCurve(BaseModel):
    """声明式函数图像单条曲线定义。"""

    model_config = ConfigDict(extra="ignore")

    expr: str
    label: str = ""
    color: str = "#2563eb"

    @field_validator("expr", mode="before")
    @classmethod
    def _normalize_expr(cls, value: Any) -> str:
        text = str(value or "").strip()
        if not text:
            raise ValueError("函数曲线表达式 expr 不能为空")
        return text

    @field_validator("color", mode="before")
    @classmethod
    def _normalize_color(cls, value: Any) -> str:
        text = str(value or "").strip()
        return text or "#2563eb"


class FunctionPlotSpec(BaseModel):
    """声明式数学函数图像绘制规格。"""

    model_config = ConfigDict(extra="ignore")

    kind: Literal["function"] = "function"
    title: str = ""
    x_min: float = -5.0
    x_max: float = 5.0
    y_min: float | None = None
    y_max: float | None = None
    curves: list[FunctionCurve]
    points: list[dict[str, Any]] = Field(default_factory=list)
    grid: bool = True

    @field_validator("x_min", "x_max", mode="before")
    @classmethod
    def _validate_x_bound(cls, value: Any) -> float:
        return _ensure_finite_number(value, "横轴边界")

    @field_validator("y_min", "y_max", mode="before")
    @classmethod
    def _validate_y_bound(cls, value: Any) -> float | None:
        if value is None:
            return None
        return _ensure_finite_number(value, "纵轴边界")


class StatChartSpec(BaseModel):
    """声明式统计图表绘制规格（柱状图 / 折线图 / 饼图 / 直方图）。"""

    model_config = ConfigDict(extra="ignore")

    kind: Literal["stat"] = "stat"
    chart_type: Literal["bar", "line", "pie", "hist"] = "bar"
    title: str = ""
    labels: list[str] = Field(default_factory=list)
    values: list[float] = Field(default_factory=list)
    x_label: str = ""
    y_label: str = ""

    @field_validator("values", mode="before")
    @classmethod
    def _validate_values(cls, value: Any) -> list[float]:
        if not isinstance(value, list):
            raise ValueError("统计图 values 必须为数值列表")
        return [_ensure_finite_number(item, "统计数值") for item in value]


class GeometryPlotSpec(BaseModel):
    """声明式平面几何图形绘制规格（点、线段、多边形与圆）。"""

    model_config = ConfigDict(extra="ignore")

    kind: Literal["geometry"] = "geometry"
    title: str = ""
    points: dict[str, tuple[float, float]] = Field(default_factory=dict)
    segments: list[tuple[str, str]] = Field(default_factory=list)
    polygons: list[list[str]] = Field(default_factory=list)
    circles: list[dict[str, Any]] = Field(default_factory=list)
    show_axes: bool = True

    @field_validator("points", mode="before")
    @classmethod
    def _validate_points(cls, value: Any) -> dict[str, tuple[float, float]]:
        if value is None:
            return {}
        if not isinstance(value, dict):
            raise ValueError("平面几何 points 必须为点名到坐标二元组的映射字典")
        cleaned: dict[str, tuple[float, float]] = {}
        for name, coords in value.items():
            if not isinstance(coords, (list, tuple)) or len(coords) != 2:
                raise ValueError(f"顶点 '{name}' 必须为二元坐标 (x, y)")
            px = _ensure_finite_number(coords[0], f"顶点 {name} x")
            py = _ensure_finite_number(coords[1], f"顶点 {name} y")
            cleaned[str(name)] = (px, py)
        return cleaned


PlotSpec = Annotated[
    Union[FunctionPlotSpec, StatChartSpec, GeometryPlotSpec],
    Field(discriminator="kind"),
]
_PLOT_SPEC_ADAPTER: TypeAdapter[Any] = TypeAdapter(PlotSpec)


@dataclass(frozen=True)
class _PlotRuntimeConfig:
    """从 settings.diagram.plot 解析的沙箱运行时策略参数（零硬编码）。"""

    timeout_seconds: float
    max_memory_mb: int
    dpi: int
    font_families: list[str]


def _validate_output_format(output_format: str) -> Literal["svg", "png"]:
    """校验导出图形格式，仅允许 svg 或 png。"""
    fmt = (output_format or "").strip().lower()
    if fmt not in _VALID_OUTPUT_FORMATS:
        raise ValueError(f"不支持的绘图输出格式 '{output_format}'，仅支持 svg 或 png")
    return fmt  # type: ignore[return-value]


def _validate_declarative_spec_semantics(spec: PlotSpec) -> None:
    """在启动子进程前对声明式绘图规格执行全面语义与 AST 安全校验。"""
    if isinstance(spec, FunctionPlotSpec):
        if spec.x_min >= spec.x_max:
            raise PlotSandboxError("函数绘图区间非法：x_min 必须严格小于 x_max")
        if spec.y_min is not None and spec.y_max is not None and spec.y_min >= spec.y_max:
            raise PlotSandboxError("函数绘图纵轴范围非法：y_min 必须严格小于 y_max")
        if not spec.curves:
            raise PlotSandboxError("函数绘图至少需要一条曲线定义")
        for curve in spec.curves:
            validate_math_expr(curve.expr)
        for pt in spec.points:
            if not isinstance(pt, dict):
                raise PlotSandboxError("函数图像标注点必须为字典对象")
            if "coords" in pt and isinstance(pt["coords"], (list, tuple)) and len(pt["coords"]) == 2:
                _ensure_finite_number(pt["coords"][0], "标注点 x")
                _ensure_finite_number(pt["coords"][1], "标注点 y")
            else:
                _ensure_finite_number(pt.get("x"), "标注点 x")
                _ensure_finite_number(pt.get("y"), "标注点 y")
        return

    if isinstance(spec, StatChartSpec):
        if not spec.values:
            raise PlotSandboxError("统计图 values 不能为空")
        if spec.chart_type in ("bar", "line", "pie") and spec.labels and len(spec.labels) != len(spec.values):
            raise PlotSandboxError("统计图 labels 与 values 数量必须保持一致")
        if spec.chart_type == "pie":
            if any(v < 0.0 for v in spec.values) or sum(spec.values) <= 0.0:
                raise PlotSandboxError("饼图数据必须全为非负数且总和大于 0")
        return

    if isinstance(spec, GeometryPlotSpec):
        if not (spec.points or spec.segments or spec.polygons or spec.circles):
            raise PlotSandboxError("平面几何绘图至少需要提供点、线段、多边形或圆")
        for p1, p2 in spec.segments:
            if p1 not in spec.points or p2 not in spec.points:
                raise PlotSandboxError(f"几何线段引用了未定义的顶点: ({p1}, {p2})")
        for poly in spec.polygons:
            if len(poly) < 3:
                raise PlotSandboxError("几何多边形至少需要 3 个顶点")
            for pname in poly:
                if pname not in spec.points:
                    raise PlotSandboxError(f"几何多边形引用了未定义的顶点 '{pname}'")
        for circle in spec.circles:
            if not isinstance(circle, dict):
                raise PlotSandboxError("几何圆定义必须为字典对象")
            if "center" in circle:
                center = circle["center"]
                if isinstance(center, str):
                    if center.strip() not in spec.points:
                        raise PlotSandboxError(f"几何圆圆心引用了未定义顶点 '{center}'")
                elif isinstance(center, (list, tuple)) and len(center) == 2:
                    _ensure_finite_number(center[0], "圆心 x")
                    _ensure_finite_number(center[1], "圆心 y")
                else:
                    raise PlotSandboxError("几何圆圆心格式无效")
            elif "cx" in circle and "cy" in circle:
                _ensure_finite_number(circle["cx"], "圆心 cx")
                _ensure_finite_number(circle["cy"], "圆心 cy")
            else:
                raise PlotSandboxError("几何圆必须提供 center 或 cx/cy 字段")
            radius = _ensure_finite_number(circle.get("radius", circle.get("r")), "几何圆半径")
            if radius <= 0.0:
                raise PlotSandboxError("几何圆半径必须大于 0")


def _build_isolated_worker_env(sandbox_dir: Path) -> dict[str, str]:
    """采用白名单方式构造子进程环境变量，彻底剥离 API Key、Cookie、代理等敏感变量。"""
    mpl_config_dir = sandbox_dir / "mplconfig"
    xdg_dir = sandbox_dir / "xdg"
    mpl_config_dir.mkdir(parents=True, exist_ok=True)
    xdg_dir.mkdir(parents=True, exist_ok=True)

    worker_env: dict[str, str] = {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "HOME": str(sandbox_dir),
        "TMPDIR": str(sandbox_dir),
        "TEMP": str(sandbox_dir),
        "TMP": str(sandbox_dir),
        "LANG": os.environ.get("LANG", "C.UTF-8"),
        "LC_ALL": os.environ.get("LC_ALL", os.environ.get("LANG", "C.UTF-8")),
        "MPLBACKEND": "Agg",
        "MPLCONFIGDIR": str(mpl_config_dir),
        "XDG_CACHE_HOME": str(xdg_dir),
        "XDG_CONFIG_HOME": str(xdg_dir),
        # 限制 OpenBLAS/OMP 线程数为 1，避免虚拟内存映射暴涨误触发 RLIMIT_AS
        "OPENBLAS_NUM_THREADS": "1",
        "OMP_NUM_THREADS": "1",
        "MKL_NUM_THREADS": "1",
        "NUMEXPR_NUM_THREADS": "1",
        "VECLIB_MAXIMUM_THREADS": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONNOUSERSITE": "1",
    }
    for font_key in ("FONTCONFIG_PATH", "FONTCONFIG_FILE"):
        font_val = os.environ.get(font_key)
        if font_val:
            worker_env[font_key] = font_val
    return worker_env


def _strip_matplotlib_public_doctype(raw_svg: str) -> str:
    """仅剥离 Matplotlib 默认附加的固定 W3C SVG 1.1 Public DOCTYPE 头，恶意 DTD 留待消毒器拦截。"""
    cleaned = raw_svg.lstrip("\ufeff")
    return _MATPLOTLIB_PUBLIC_DOCTYPE_RE.sub(r"\1", cleaned, count=1)


def _format_worker_failure(returncode: int, stderr_text: str) -> str:
    """将子进程异常退出码与 stderr 格式化为清晰中文错误提示。"""
    cleaned_err = (stderr_text or "").strip()
    if len(cleaned_err) > 800:
        cleaned_err = cleaned_err[-800:]

    for line in reversed(cleaned_err.splitlines()):
        stripped = line.strip()
        if stripped.startswith("PLOT_SANDBOX_ERROR:"):
            return stripped.split(":", 1)[1].strip() or "绘图沙箱执行拒绝"
        if stripped.startswith("PLOT_RUNTIME_ERROR:"):
            detail = stripped.split(":", 1)[1].strip()
            return f"绘图脚本执行出错: {detail}"

    if returncode < 0:
        sig_num = -returncode
        if sig_num == 9:
            return "绘图子进程消耗资源超限（SIGKILL），已被沙箱强制终止"
        if sig_num == 24:
            return "绘图子进程 CPU 计算时间超限（SIGXCPU），已被沙箱强制终止"
        return f"绘图子进程被系统信号 {sig_num} 异常终止"

    if "MemoryError" in cleaned_err:
        return "绘图内存分配超出沙箱配额限制"
    return f"绘图沙箱子进程执行失败（退出码 {returncode}）: {cleaned_err or '未知错误'}"


class PlotEngine:
    """受限沙箱 Matplotlib 与声明式学科精准绘图资产生成引擎。"""

    def __init__(self, config_loader: ConfigLoader, db: DatabaseManager) -> None:
        self._config_loader = config_loader
        self._db = db

    def _resolve_figures_dir(self) -> Path:
        """从运行时配置动态解析配图存储根目录（data_dir/figures），严禁硬编码。"""
        settings = self._config_loader.load()
        data_dir = resolve_config_relative_path(
            settings.paths.data_dir, self._config_loader.config_path, must_exist=False
        )
        return (data_dir / "figures").resolve()

    def _resolve_runtime_config(self) -> _PlotRuntimeConfig:
        """从 settings.diagram.plot 动态解析超时、内存上限、DPI 与字体链配置。"""
        settings = self._config_loader.load()
        plot_cfg = settings.diagram.plot

        if plot_cfg.timeout_seconds is None or not math.isfinite(plot_cfg.timeout_seconds) or plot_cfg.timeout_seconds <= 0.0:
            raise PlotSandboxError("缺少或无效的绘图沙箱超时配置 diagram.plot.timeout_seconds")
        if plot_cfg.max_memory_mb is None or plot_cfg.max_memory_mb < 64:
            raise PlotSandboxError("缺少或无效的绘图沙箱内存配置 diagram.plot.max_memory_mb（须大于等于 64）")
        if plot_cfg.dpi is None or plot_cfg.dpi <= 0:
            raise PlotSandboxError("缺少或无效的绘图输出分辨率配置 diagram.plot.dpi")
        fonts = [str(f).strip() for f in (plot_cfg.font_families or []) if str(f).strip()]
        if not fonts:
            raise PlotSandboxError("缺少有效的绘图字体回退链配置 diagram.plot.font_families")

        return _PlotRuntimeConfig(
            timeout_seconds=float(plot_cfg.timeout_seconds),
            max_memory_mb=int(plot_cfg.max_memory_mb),
            dpi=int(plot_cfg.dpi),
            font_families=fonts,
        )

    def _run_worker(
        self,
        *,
        mode: str,
        payload: dict[str, Any],
        output_format: Literal["svg", "png"],
        runtime_cfg: _PlotRuntimeConfig,
    ) -> bytes:
        """在隔离临时目录与无敏感环境变量的独立子进程中执行绘图渲染，返回原始图形字节。"""
        if not _WORKER_SCRIPT_PATH.is_file():
            raise PlotSandboxError(f"绘图工作子进程脚本不存在: {_WORKER_SCRIPT_PATH}")

        with tempfile.TemporaryDirectory(prefix="learneasy_plot_") as tmp_dir_str:
            sandbox_dir = Path(tmp_dir_str).resolve()
            request_path = sandbox_dir / "request.json"
            output_path = sandbox_dir / f"output.{output_format}"

            request_payload = {
                "mode": mode,
                "payload": payload,
                "output_format": output_format,
                "dpi": runtime_cfg.dpi,
                "timeout_seconds": runtime_cfg.timeout_seconds,
                "max_memory_mb": runtime_cfg.max_memory_mb,
                "font_families": runtime_cfg.font_families,
            }
            request_path.write_text(
                json.dumps(request_payload, ensure_ascii=False),
                encoding="utf-8",
            )
            worker_env = _build_isolated_worker_env(sandbox_dir)

            try:
                completed = subprocess.run(
                    [
                        sys.executable,
                        str(_WORKER_SCRIPT_PATH),
                        "--request",
                        str(request_path),
                        "--output",
                        str(output_path),
                    ],
                    cwd=str(sandbox_dir),
                    env=worker_env,
                    capture_output=True,
                    text=True,
                    timeout=runtime_cfg.timeout_seconds,
                    check=False,
                )
            except subprocess.TimeoutExpired as exc:
                raise PlotSandboxError(
                    f"绘图任务执行超时（超过 {runtime_cfg.timeout_seconds} 秒），已被沙箱强制终止"
                ) from exc
            except OSError as exc:
                raise PlotSandboxError(f"启动受限绘图子进程失败: {exc}") from exc

            if completed.returncode != 0:
                raise PlotSandboxError(_format_worker_failure(completed.returncode, completed.stderr))

            if not output_path.is_file():
                raise PlotSandboxError("绘图子进程未生成有效输出文件")
            raw_bytes = output_path.read_bytes()
            if not raw_bytes:
                raise PlotSandboxError("绘图子进程输出内容为空")
            return raw_bytes

    def _persist_rendered_output(
        self,
        raw_bytes: bytes,
        *,
        owner_type: FigureOwnerType,
        owner_id: str,
        output_format: Literal["svg", "png"],
        caption: str,
        width_percent: int,
        meta: dict[str, Any],
    ) -> dict[str, Any]:
        """对沙箱产物执行二次消毒或魔数校验，并持久化到 figure_assets 与题库状态。"""
        asset_id = uuid.uuid4().hex
        meta_json = json.dumps(meta, ensure_ascii=False)

        if output_format == "svg":
            try:
                raw_svg = raw_bytes.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise PlotSandboxError("沙箱输出 SVG 不是有效 UTF-8 编码") from exc
            stripped_svg = _strip_matplotlib_public_doctype(raw_svg)
            try:
                clean_svg = sanitize_svg(stripped_svg)
            except SVGSanitizationError as exc:
                raise PlotSandboxError(f"沙箱产出 SVG 未通过安全白名单消毒: {exc}") from exc
            clean_svg = _strip_dangling_clip_paths(clean_svg)

            with self._db.connect() as conn:
                conn.execute("BEGIN IMMEDIATE;")
                conn.execute(
                    """
                    INSERT INTO figure_assets (
                        id, owner_type, owner_id, source_type, file_path,
                        svg_content, caption, width_percent, crop_meta_json
                    ) VALUES (?, ?, ?, 'script', '', ?, ?, ?, ?)
                    """,
                    (
                        asset_id,
                        owner_type,
                        owner_id,
                        clean_svg,
                        caption,
                        width_percent,
                        meta_json,
                    ),
                )
                if owner_type == "question":
                    conn.execute(
                        """
                        UPDATE exam_questions
                        SET figure_status = 'svg_generated'
                        WHERE id = ? AND COALESCE(figure_status, '') != 'uploaded'
                        """,
                        (owner_id,),
                    )
                row = conn.execute(
                    "SELECT * FROM figure_assets WHERE id = ?",
                    (asset_id,),
                ).fetchone()

            assert row is not None
            return _row_to_figure_dict(row)

        # PNG 输出路径：校验魔数、UUID 防穿越原子落盘并在写库失败时回收孤儿文件
        if not raw_bytes.startswith(_PNG_MAGIC):
            raise PlotSandboxError("沙箱产出位图未通过 PNG 魔数安全校验")

        figures_dir = self._resolve_figures_dir()
        figures_dir.mkdir(parents=True, exist_ok=True)
        target_path = (figures_dir / f"{asset_id}.png").resolve()
        if target_path.parent != figures_dir or not target_path.is_relative_to(figures_dir):
            raise PlotSandboxError("非法的配图目标存储路径，已阻止潜在路径穿越")

        _write_bytes_atomic(target_path, raw_bytes)
        try:
            with self._db.connect() as conn:
                conn.execute("BEGIN IMMEDIATE;")
                conn.execute(
                    """
                    INSERT INTO figure_assets (
                        id, owner_type, owner_id, source_type, file_path,
                        svg_content, caption, width_percent, crop_meta_json
                    ) VALUES (?, ?, ?, 'script', ?, '', ?, ?, ?)
                    """,
                    (
                        asset_id,
                        owner_type,
                        owner_id,
                        str(target_path),
                        caption,
                        width_percent,
                        meta_json,
                    ),
                )
                if owner_type == "question":
                    conn.execute(
                        "UPDATE exam_questions SET figure_status = 'uploaded' WHERE id = ?",
                        (owner_id,),
                    )
                row = conn.execute(
                    "SELECT * FROM figure_assets WHERE id = ?",
                    (asset_id,),
                ).fetchone()
        except Exception:
            if target_path.exists():
                target_path.unlink(missing_ok=True)
            raise

        assert row is not None
        return _row_to_figure_dict(row)

    def render_spec_to_asset(
        self,
        spec: PlotSpec,
        *,
        owner_type: Literal["question", "question_group", "knowledge"],
        owner_id: str,
        output_format: Literal["svg", "png"] = "svg",
        caption: str = "",
        width_percent: int = 65,
    ) -> dict[str, Any]:
        """根据声明式学科绘图规格在受限沙箱渲染图形并安全落库至 figure_assets。"""
        valid_owner_type, valid_owner_id = _validate_owner(owner_type, owner_id)
        valid_width = _validate_width_percent(width_percent)
        valid_format = _validate_output_format(output_format)
        clean_caption = (caption or "").strip()

        try:
            validated_spec = _PLOT_SPEC_ADAPTER.validate_python(spec)
        except ValidationError as exc:
            raise PlotSandboxError(f"声明式绘图规格参数校验失败: {exc}") from exc

        _validate_declarative_spec_semantics(validated_spec)
        runtime_cfg = self._resolve_runtime_config()

        raw_bytes = self._run_worker(
            mode=validated_spec.kind,
            payload=validated_spec.model_dump(mode="json"),
            output_format=valid_format,
            runtime_cfg=runtime_cfg,
        )
        return self._persist_rendered_output(
            raw_bytes,
            owner_type=valid_owner_type,
            owner_id=valid_owner_id,
            output_format=valid_format,
            caption=clean_caption,
            width_percent=valid_width,
            meta={
                "engine": "plot_engine",
                "mode": validated_spec.kind,
                "output_format": valid_format,
                "dpi": runtime_cfg.dpi,
            },
        )

    def render_controlled_script_to_asset(
        self,
        script: str,
        *,
        owner_type: Literal["question", "question_group", "knowledge"],
        owner_id: str,
        output_format: Literal["svg", "png"] = "svg",
        caption: str = "",
        width_percent: int = 65,
    ) -> dict[str, Any]:
        """先经 AST 白名单静态审查，再在独立受限子进程渲染脚本图形并安全入库。"""
        valid_owner_type, valid_owner_id = _validate_owner(owner_type, owner_id)
        valid_width = _validate_width_percent(width_percent)
        valid_format = _validate_output_format(output_format)
        clean_caption = (caption or "").strip()

        validate_safe_plot_script(script)
        runtime_cfg = self._resolve_runtime_config()

        raw_bytes = self._run_worker(
            mode="script",
            payload={"script": script},
            output_format=valid_format,
            runtime_cfg=runtime_cfg,
        )
        return self._persist_rendered_output(
            raw_bytes,
            owner_type=valid_owner_type,
            owner_id=valid_owner_id,
            output_format=valid_format,
            caption=clean_caption,
            width_percent=valid_width,
            meta={
                "engine": "plot_engine",
                "mode": "script",
                "output_format": valid_format,
                "dpi": runtime_cfg.dpi,
            },
        )
