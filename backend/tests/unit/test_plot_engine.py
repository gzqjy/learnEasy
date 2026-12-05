"""Task P2-4 单元测试：受限沙箱 Matplotlib 与声明式学科精准绘图引擎（PlotEngine）。"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

import pymupdf
import pytest
import yaml

from app.config.loader import ConfigLoader
from app.config.secrets_store import SecretsStore
from app.db.connection import DatabaseManager
from app.diagram import (
    DiagramManager,
    FunctionCurve,
    FunctionPlotSpec,
    GeometryPlotSpec,
    PlotEngine,
    PlotSandboxError,
    StatChartSpec,
    validate_safe_plot_script,
)


def _clear_env_vars(monkeypatch: pytest.MonkeyPatch) -> None:
    """清理测试环境中的 LEARNEASY_* 环境变量，避免宿主机覆盖干扰单测。"""
    for key in list(os.environ.keys()):
        if key.startswith("LEARNEASY_"):
            monkeypatch.delenv(key, raising=False)


def _build_test_env(
    tmp_path: Path,
    *,
    timeout_seconds: float = 15.0,
    max_memory_mb: int = 512,
    dpi: int = 180,
) -> tuple[ConfigLoader, DatabaseManager, Path]:
    """构造测试专用的隔离 ConfigLoader、已迁移 DatabaseManager 与数据目录。"""
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "learneasy_p2_4_test.db"
    secrets_path = data_dir / "secrets.json"

    db = DatabaseManager(db_path)
    db.run_migrations()
    secrets = SecretsStore(secrets_path)

    yaml_path = tmp_path / "settings.yaml"
    yaml_payload: dict[str, Any] = {
        "paths": {
            "data_dir": str(data_dir),
            "db_path": str(db_path),
            "secrets_path": str(secrets_path),
            "local_import_dir": str(data_dir / "local_imports"),
            "export_dir": str(data_dir / "exports"),
        },
        "diagram": {
            "crop_dpi": 220,
            "plot": {
                "timeout_seconds": timeout_seconds,
                "max_memory_mb": max_memory_mb,
                "dpi": dpi,
                "font_families": [
                    "Noto Sans CJK SC",
                    "WenQuanYi Zen Hei",
                    "AR PL UMing CN",
                    "DejaVu Sans",
                ],
            },
        },
    }
    yaml_path.write_text(
        yaml.safe_dump(yaml_payload, allow_unicode=True),
        encoding="utf-8",
    )
    loader = ConfigLoader(yaml_path, db, secrets)
    return loader, db, data_dir


def _seed_exam_questions(db: DatabaseManager, question_ids: list[str]) -> None:
    """向测试库写入测试试卷与题目记录，用于验证 figure_status 同步更新。"""
    with db.connect() as conn:
        conn.execute(
            """
            INSERT INTO exams (
                id, title, stage, grade, subject, exam_type, total_score, duration_minutes
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "exam-plot-001",
                "八年级数学函数与几何专练",
                "junior",
                "8",
                "数学",
                "unit",
                100.0,
                90,
            ),
        )
        for idx, qid in enumerate(question_ids, start=1):
            conn.execute(
                """
                INSERT INTO exam_questions (
                    id, exam_id, section_index, section_title, question_no,
                    question_type, score, stem_md, figure_status, figure_hint
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    qid,
                    "exam-plot-001",
                    1,
                    "一、解答题",
                    idx,
                    "solution",
                    10.0,
                    f"第 {idx} 题：请结合配图完成解答。",
                    "needs_manual_image",
                    "待引擎自动生成函数/几何/统计图",
                ),
            )


def _has_chinese_char(text: str) -> bool:
    """判断字符串中是否包含中文汉字，用于验证全中文错误提示。"""
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)


def test_declarative_function_stat_and_geometry_plots_render_clean_assets(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证声明式函数图像（SVG）、中文统计图（PNG）与平面几何图（SVG）精准渲染并安全入库。"""
    _clear_env_vars(monkeypatch)
    loader, db, data_dir = _build_test_env(tmp_path, timeout_seconds=15.0, max_memory_mb=512, dpi=180)
    _seed_exam_questions(db, ["q-func-01", "q-stat-01", "q-geom-01"])

    engine = PlotEngine(loader, db)
    figures_dir = (data_dir / "figures").resolve()

    # 1. 函数图像：二次函数 x**2 - 2*x - 3 + 一次函数 2*x + 1（SVG 输出）
    func_spec = FunctionPlotSpec(
        title="二次函数与一次函数交点图",
        x_min=-3.0,
        x_max=6.0,
        y_min=-6.0,
        y_max=16.0,
        curves=[
            FunctionCurve(expr="x**2 - 2*x - 3", label="y = x^2 - 2x - 3", color="#2563eb"),
            FunctionCurve(expr="2*x + 1", label="y = 2x + 1", color="#dc2626"),
        ],
        points=[
            {"x": 1.0, "y": -4.0, "label": "顶点(1, -4)", "color": "#16a34a"},
        ],
        grid=True,
    )
    func_asset = engine.render_spec_to_asset(
        func_spec,
        owner_type="question",
        owner_id="q-func-01",
        output_format="svg",
        caption="抛物线与直线示意图",
        width_percent=70,
    )

    assert func_asset["source_type"] == "script"
    assert func_asset["file_path"] == ""
    assert func_asset["caption"] == "抛物线与直线示意图"
    assert func_asset["width_percent"] == 70
    func_svg = func_asset["svg_content"]
    assert "<svg" in func_svg
    assert "<script" not in func_svg.lower()
    assert "<!doctype" not in func_svg.lower()
    assert "二次函数与一次函数交点图" in func_svg
    root_func = ET.fromstring(func_svg)
    assert root_func.tag.endswith("svg")
    assert any(el.tag.endswith("path") for el in root_func.iter())

    # 2. 统计图：中文标题条形统计图（PNG 输出）
    stat_spec = StatChartSpec(
        chart_type="bar",
        title="初二年级各班数学平均分对比",
        labels=["一班", "二班", "三班", "四班"],
        values=[88.5, 92.0, 85.0, 94.5],
        x_label="班级",
        y_label="平均分",
    )
    stat_asset = engine.render_spec_to_asset(
        stat_spec,
        owner_type="question",
        owner_id="q-stat-01",
        output_format="png",
        caption="期中成绩统计条形图",
        width_percent=75,
    )

    assert stat_asset["source_type"] == "script"
    assert stat_asset["svg_content"] == ""
    saved_png = Path(stat_asset["file_path"]).resolve()
    assert saved_png.is_file()
    assert saved_png.parent == figures_dir
    assert saved_png.suffix == ".png"
    png_bytes = saved_png.read_bytes()
    assert png_bytes.startswith(b"\x89PNG\r\n\x1a\n")
    with pymupdf.open(str(saved_png)) as img_doc:
        assert img_doc.page_count == 1
        pix = img_doc[0].get_pixmap()
        assert pix.width > 200 and pix.height > 150

    # 3. 平面几何：三角形 + 外接圆（SVG 输出）
    geom_spec = GeometryPlotSpec(
        title="三角形ABC及其外接圆",
        points={
            "A": (0.0, 0.0),
            "B": (4.0, 0.0),
            "C": (1.0, 3.0),
            "O": (2.0, 1.0),
        },
        segments=[("A", "B"), ("B", "C"), ("C", "A")],
        polygons=[["A", "B", "C"]],
        circles=[{"center": "O", "radius": 2.2360679775, "color": "#2563eb", "linestyle": "--"}],
        show_axes=True,
    )
    geom_asset = engine.render_spec_to_asset(
        geom_spec,
        owner_type="question",
        owner_id="q-geom-01",
        output_format="svg",
        caption="△ABC 外接圆几何示意图",
        width_percent=65,
    )

    assert geom_asset["source_type"] == "script"
    assert geom_asset["file_path"] == ""
    geom_svg = geom_asset["svg_content"]
    assert "<svg" in geom_svg
    assert "<script" not in geom_svg.lower()
    assert "三角形ABC及其外接圆" in geom_svg
    root_geom = ET.fromstring(geom_svg)
    assert root_geom.tag.endswith("svg")
    assert any(el.tag.endswith("path") for el in root_geom.iter())

    # 4. 核对 SQLite figure_assets 与 exam_questions.figure_status 同步状态
    with db.connect() as conn:
        status_func = conn.execute(
            "SELECT figure_status FROM exam_questions WHERE id = ?", ("q-func-01",)
        ).fetchone()["figure_status"]
        status_stat = conn.execute(
            "SELECT figure_status FROM exam_questions WHERE id = ?", ("q-stat-01",)
        ).fetchone()["figure_status"]
        status_geom = conn.execute(
            "SELECT figure_status FROM exam_questions WHERE id = ?", ("q-geom-01",)
        ).fetchone()["figure_status"]
        assert status_func == "svg_generated"
        assert status_stat == "uploaded"
        assert status_geom == "svg_generated"

        rows = conn.execute("SELECT id, source_type FROM figure_assets").fetchall()
        assert len(rows) == 3
        assert all(str(r["source_type"]) == "script" for r in rows)


def test_plot_engine_blocks_malicious_ast_and_timeout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """钉死 Review Focus #1：拦截全部恶意 AST 载荷、非法数学表达式并硬杀超时死循环。"""
    _clear_env_vars(monkeypatch)
    loader, db, data_dir = _build_test_env(tmp_path, timeout_seconds=1.5, max_memory_mb=512, dpi=150)
    _seed_exam_questions(db, ["q-sec-01"])
    engine = PlotEngine(loader, db)
    figures_dir = (data_dir / "figures").resolve()

    # 1~4. 受控脚本层静态 AST 攻击载荷均应被 validate_safe_plot_script 与 render_controlled_script_to_asset 拦截
    malicious_scripts = [
        # 原有基准载荷
        "__import__('os').system('id')",
        "import subprocess\nsubprocess.run(['ls'])",
        "open('/etc/passwd').read()",
        "().__class__.__base__.__subclasses__()",
        "import pathlib\npathlib.Path('/etc/passwd').read_text()",
        "from numpy import ctypeslib\nprint(ctypeslib)",
        "eval('1+1')",
        "getattr(object, '__subclasses__')()",
        "import matplotlib.pyplot as plt\nplt.plot([1,2],[1,2])\nplt.savefig('/tmp/pwn.png')",
        "import matplotlib.pyplot as plt\nplt.sys.modules['os'].system('id')",
        "import numpy as np\nnp.ctypeslib",
        # Critical #1：matplotlib 整包及传递子模块逃逸载荷
        "import matplotlib\nmatplotlib.widgets.enum.bltns.eval('6*7')",
        "import matplotlib\nag = matplotlib.artist.operator.attrgetter\nt = ag('__class__')(())",
        "import matplotlib\nmatplotlib.textpath.urllib.request.urlopen('file:///etc/passwd')",
        "from matplotlib import widgets",
        "import matplotlib.pyplot as plt\nplt.time.sleep(0.1)",
        "import matplotlib\nmatplotlib.colors.Image.open('/etc/passwd')",
        # Critical #2：str.format 间接绑定与帧/生成器/异常逃逸载荷
        "f = '{0.__class__.__base__.__subclasses__()}'.format\nf(())",
        "import matplotlib.pyplot as plt\nlist(map('{0.__init__.__globals__}'.format, [plt.plot]))",
        "g = (i for i in [1, 2])\nfor item in g:\n    s = g.gi_frame",
        "try:\n    x = 1 / 0\nexcept Exception as err:\n    tb = err.tb_frame",
        # Critical #3：隐蔽文件读写与外部进程触发
        "import matplotlib.pyplot as plt\nfig = plt.figure()\nfig.canvas.print_png('/tmp/pwn.png')",
        "import matplotlib.pyplot as plt\nplt.style.use('/etc/passwd')",
        "import numpy as np\narr = np.array([1, 2])\narr.dump('/tmp/pwn.pkl')",
        "import numpy as np\nnp.fromregex('/etc/passwd', '.*', [('a', str)])",
        "import numpy as np\nnp.DataSource()",
        "import matplotlib.pyplot as plt\nplt.rcParams['text.usetex'] = True",
        # Fix Round 2 New Important #1：match/case 结构化模式匹配绕过
        "from matplotlib.patches import Circle\nc = Circle((0, 0), 1)\nmatch c:\n    case Circle(__dict__=d, __init__=init_m):\n        pass",
        "match 1:\n    case __builtins__:\n        pass",
        "match [1]:\n    case [*eval]:\n        pass",
        # Fix Round 2 New Important #2：延迟回调与格式化器注册入口
        "import matplotlib.pyplot as plt\nfig, ax = plt.subplots()\nax.callbacks.connect('xlim_changed', lambda a: None)",
        "import matplotlib.pyplot as plt\nfig, ax = plt.subplots()\nax.xaxis.set_major_formatter(lambda x, pos: str(x))",
        # Fix Round 2 New Important #3：StrMethodFormatter 隐式 str.format 内省旁路
        "import matplotlib.pyplot as plt\nfig, ax = plt.subplots()\nax.xaxis.set_major_formatter('{x.__class__.__mro__}')",
        "import matplotlib.pyplot as plt\nimport numpy as np\nim = plt.imshow(np.zeros((2, 2)))\nplt.colorbar(im, format='{x.__class__.__base__}')",
        "import matplotlib.pyplot as plt\nimport numpy as np\nim = plt.imshow(np.zeros((2, 2)))\nd = {'format': '{x.__class__}'}\nplt.colorbar(im, **d)",
        # Fix Round 3 延迟回调、update/set 隐式注册与 bar_label/pie_label 模板内省旁路
        "import matplotlib.pyplot as plt\nfig, ax = plt.subplots()\nax.xaxis.set(major_formatter=lambda x, pos: str(x))",
        "import matplotlib.pyplot as plt\nfig, ax = plt.subplots()\nax.xaxis.set(major_formatter='{x.__class__.__mro__}')",
        "import matplotlib.pyplot as plt\nfig, ax = plt.subplots()\nax.xaxis.update({'major_formatter': '{x.__class__.__mro__}'})",
        "import matplotlib.pyplot as plt\nfig, ax = plt.subplots()\nax.annotate('pt', xy=(0.5, 0.5), xycoords=lambda r: (0, 0))",
        "import matplotlib.pyplot as plt\nfig, ax = plt.subplots()\nfig.add_axobserver(lambda f: None)",
        "import matplotlib.pyplot as plt\nfig, ax = plt.subplots()\nax.add_callback(lambda a: None)",
        "import matplotlib.pyplot as plt\nfig, ax = plt.subplots()\nbars = ax.bar([1, 2], [3, 4])\nax.bar_label(bars, fmt='{0.__class__.__mro__}')",
        "import matplotlib.pyplot as plt\nfig, ax = plt.subplots()\np = ax.pie([30, 70])\nax.pie_label(p, '{absval.__class__.__mro__}')",
        # Fix Round 4：FuncScale / secondary_xaxis / functions= 延迟回调封堵
        "import matplotlib.pyplot as plt\nplt.plot([0, 1], [0, 1])\nplt.xscale('function', functions=(lambda x: x, lambda x: x))",
        "import matplotlib.pyplot as plt\nplt.plot([0, 1], [0, 1])\nplt.yscale('functionlog', functions=(lambda x: x, lambda x: x))",
        "import matplotlib.pyplot as plt\nfig, ax = plt.subplots()\nax.plot([0, 1], [0, 1])\nax.secondary_xaxis('top', functions=(lambda x: x, lambda x: x))",
        "import matplotlib.pyplot as plt\nfig, ax = plt.subplots()\nax.plot([0, 1], [0, 1])\nax.secondary_yaxis('right', functions=(lambda x: x, lambda x: x))",
    ]
    for payload in malicious_scripts:
        with pytest.raises(PlotSandboxError) as exc_info:
            validate_safe_plot_script(payload)
        assert _has_chinese_char(str(exc_info.value))

        with pytest.raises(PlotSandboxError) as exc_info2:
            engine.render_controlled_script_to_asset(
                payload,
                owner_type="question",
                owner_id="q-sec-01",
                output_format="svg",
            )
        assert _has_chinese_char(str(exc_info2.value))

    # 5. 声明式函数图像非法表达式拦截（纯 AST 数学求值器）
    for bad_expr in ("__import__('os')", "open('/etc/passwd')", "x.__class__", "eval('x')"):
        bad_spec = FunctionPlotSpec(
            title="非法表达式拦截测试",
            curves=[FunctionCurve(expr=bad_expr)],
        )
        with pytest.raises(PlotSandboxError) as exc_info:
            engine.render_spec_to_asset(
                bad_spec,
                owner_type="question",
                owner_id="q-sec-01",
                output_format="svg",
            )
        assert _has_chinese_char(str(exc_info.value))

    # 6. 死循环脚本在短超时配置下必须被子进程硬杀并抛出 PlotSandboxError
    infinite_loop_script = (
        "import matplotlib.pyplot as plt\n"
        "while True:\n"
        "    pass\n"
    )
    validate_safe_plot_script(infinite_loop_script)
    with pytest.raises(PlotSandboxError) as timeout_exc:
        engine.render_controlled_script_to_asset(
            infinite_loop_script,
            owner_type="question",
            owner_id="q-sec-01",
            output_format="svg",
        )
    assert _has_chinese_char(str(timeout_exc.value))
    assert "超时" in str(timeout_exc.value)

    # 验证所有失败场景在数据库与磁盘上零残留，原题 figure_status 未被篡改
    if figures_dir.exists():
        assert list(figures_dir.iterdir()) == []
    with db.connect() as conn:
        cnt = conn.execute("SELECT COUNT(*) AS c FROM figure_assets").fetchone()["c"]
        assert int(cnt) == 0
        q_status = conn.execute(
            "SELECT figure_status FROM exam_questions WHERE id = ?", ("q-sec-01",)
        ).fetchone()["figure_status"]
        assert q_status == "needs_manual_image"


def test_controlled_script_renders_clean_svg_and_sanitizes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证合法受控脚本在沙箱子进程正常渲染、经 sanitize_svg() 二次消毒后安全入库。"""
    _clear_env_vars(monkeypatch)
    loader, db, _ = _build_test_env(tmp_path)
    _seed_exam_questions(db, ["q-script-01"])

    # 在主进程中刻意设置敏感环境变量，确认子进程环境隔离绝不泄露
    monkeypatch.setenv("LEARNEASY_LLM__DEFAULT__API_KEY", "sk-super-secret-value")

    engine = PlotEngine(loader, db)
    script = (
        "import matplotlib.pyplot as plt\n"
        "plt.plot([0, 1, 2], [0, 1, 4])\n"
        "plt.title('抛物线')\n"
    )
    asset = engine.render_controlled_script_to_asset(
        script,
        owner_type="question",
        owner_id="q-script-01",
        output_format="svg",
        caption="受控脚本绘制抛物线",
        width_percent=60,
    )

    assert asset["source_type"] == "script"
    assert asset["file_path"] == ""
    assert asset["width_percent"] == 60
    clean_svg = asset["svg_content"]
    assert "<svg" in clean_svg
    assert "<script" not in clean_svg.lower()
    assert "<!doctype" not in clean_svg.lower()
    assert "抛物线" in clean_svg

    root = ET.fromstring(clean_svg)
    assert root.tag.endswith("svg")
    assert any(el.tag.endswith("path") for el in root.iter())

    listed = DiagramManager(loader, db).list_figures("question", "q-script-01")
    assert [item["id"] for item in listed] == [asset["id"]]
    with db.connect() as conn:
        q_status = conn.execute(
            "SELECT figure_status FROM exam_questions WHERE id = ?", ("q-script-01",)
        ).fetchone()["figure_status"]
        assert q_status == "svg_generated"


def test_plot_engine_additional_charts_memory_limit_env_override_and_db_rollback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证折线/饼图/直方图、环境变量动态覆写 DPI/超时、内存超限拦截及 DB 故障孤儿清理。"""
    _clear_env_vars(monkeypatch)
    loader, db, data_dir = _build_test_env(tmp_path, timeout_seconds=10.0, max_memory_mb=512, dpi=120)
    engine = PlotEngine(loader, db)

    # 1. 验证 StatChartSpec 全部其余图型（line / pie / hist）正常渲染
    for chart_type, extra in (
        ("line", {"labels": ["周一", "周二", "周三"], "values": [12.0, 18.0, 15.0]}),
        ("pie", {"labels": ["及格", "良好", "优秀"], "values": [20.0, 45.0, 35.0]}),
        ("hist", {"labels": [], "values": [62.0, 75.0, 78.0, 82.0, 88.0, 91.0, 95.0]}),
    ):
        asset = engine.render_spec_to_asset(
            StatChartSpec(chart_type=chart_type, title=f"测试{chart_type}图", **extra),  # type: ignore[arg-type]
            owner_type="knowledge",
            owner_id="guide-plot-01",
            output_format="svg",
        )
        assert asset["source_type"] == "script"
        assert f"测试{chart_type}图" in asset["svg_content"]

    # 2. 验证受控脚本在默认 512MB 限制下拦截大内存分配炸弹
    mem_bomb_script = (
        "import numpy as np\n"
        "import matplotlib.pyplot as plt\n"
        "arr = np.ones((120_000_000,), dtype=np.int64)\n"
        "plt.plot([0, 1], [0, float(arr[0])])\n"
    )
    with pytest.raises(PlotSandboxError) as mem_exc:
        engine.render_controlled_script_to_asset(
            mem_bomb_script,
            owner_type="knowledge",
            owner_id="guide-plot-01",
            output_format="svg",
        )
    assert _has_chinese_char(str(mem_exc.value))

    # 3. 通过环境变量覆写 DPI 与低内存上限（128MB），验证非硬编码配置生效且不误杀正常导入
    monkeypatch.setenv("LEARNEASY_DIAGRAM__PLOT__DPI", "240")
    monkeypatch.setenv("LEARNEASY_DIAGRAM__PLOT__MAX_MEMORY_MB", "128")
    png_asset = engine.render_spec_to_asset(
        FunctionPlotSpec(
            title="三角函数正弦图像",
            x_min=-3.14,
            x_max=3.14,
            curves=[FunctionCurve(expr="sin(x)", label="sin(x)")],
        ),
        owner_type="question_group",
        owner_id="grp-plot-01",
        output_format="png",
    )
    assert png_asset["crop_meta"]["dpi"] == 240
    saved_png = Path(png_asset["file_path"]).resolve()
    assert saved_png.is_file()

    # 验证低内存阈值（128MB）下，200MB 超限分配依然被硬拦截
    over_quota_script = (
        "import numpy as np\n"
        "import matplotlib.pyplot as plt\n"
        "arr = np.ones((26_000_000,), dtype=np.int64)\n"
        "plt.plot([0, 1], [0, float(arr[0])])\n"
    )
    with pytest.raises(PlotSandboxError):
        engine.render_controlled_script_to_asset(
            over_quota_script,
            owner_type="question_group",
            owner_id="grp-plot-01",
            output_format="svg",
        )

    # 4. 模拟数据库写入异常，确保已原子落盘的 PNG 孤儿文件被清理
    figures_dir = (data_dir / "figures").resolve()
    files_before = set(figures_dir.iterdir())
    original_connect = db.connect

    @contextmanager
    def _failing_connect() -> Iterator[Any]:
        with original_connect() as _:
            raise RuntimeError("模拟 SQLite 写库失败")

    monkeypatch.setattr(db, "connect", _failing_connect)
    with pytest.raises(RuntimeError, match="模拟 SQLite 写库失败"):
        engine.render_spec_to_asset(
            FunctionPlotSpec(curves=[FunctionCurve(expr="2*x + 1")]),
            owner_type="question_group",
            owner_id="grp-plot-01",
            output_format="png",
        )
    assert set(figures_dir.iterdir()) == files_before


def _extract_path_points(path_d: str) -> list[tuple[float, float]]:
    """从 Matplotlib SVG M/L 折线路径属性 d 中提取全部顶点坐标。"""
    tokens = re.findall(r"[MLZmlz]|[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?", path_d)
    points: list[tuple[float, float]] = []
    idx = 0
    while idx < len(tokens):
        tok = tokens[idx]
        if tok in ("M", "L"):
            if idx + 2 < len(tokens):
                points.append((float(tokens[idx + 1]), float(tokens[idx + 2])))
                idx += 3
                continue
        idx += 1
    return points


def test_redteam_audit_hook_power_explosion_clipping_and_status_preservation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证审查 Fix Round 1 纵深防线：运行时审计钩子、幂爆炸防护、曲线裁剪与状态防降级。"""
    _clear_env_vars(monkeypatch)
    loader, db, data_dir = _build_test_env(tmp_path, timeout_seconds=10.0, max_memory_mb=512, dpi=180)
    _seed_exam_questions(db, ["q-clip-01", "q-keep-01"])
    engine = PlotEngine(loader, db)

    # 1. Important #1：显式设定 y_min=-6, y_max=16，验证消毒后无悬空 clip-path 且曲线未越出坐标框
    func_spec = FunctionPlotSpec(
        title="纵轴边界精确裁剪验证",
        x_min=-3.0,
        x_max=6.0,
        y_min=-6.0,
        y_max=16.0,
        curves=[
            FunctionCurve(expr="x**2 - 2*x - 3", label="y=x^2-2x-3"),
            FunctionCurve(expr="2*x + 1", label="y=2x+1"),
        ],
    )
    clipped_asset = engine.render_spec_to_asset(
        func_spec,
        owner_type="question",
        owner_id="q-clip-01",
        output_format="svg",
    )
    svg_text = clipped_asset["svg_content"]
    assert "clip-path=" not in svg_text.lower()
    assert "<clippath" not in svg_text.lower()

    root = ET.fromstring(svg_text)
    axes_group = next(
        (el for el in root.iter() if el.attrib.get("id") == "axes_1"),
        None,
    )
    assert axes_group is not None
    # axes_1 下第一个 patch_2 为坐标框背景矩形，提取其 SVG 视口纵坐标上下界
    box_path = next(
        (
            el
            for el in axes_group.iter()
            if el.tag.endswith("path") and el.attrib.get("d")
        ),
        None,
    )
    assert box_path is not None
    box_pts = _extract_path_points(box_path.attrib["d"])
    assert len(box_pts) >= 4
    box_y_min = min(pt[1] for pt in box_pts)
    box_y_max = max(pt[1] for pt in box_pts)

    curve_groups = [
        el for el in list(axes_group) if el.attrib.get("id", "").startswith("line2d_")
    ]
    assert len(curve_groups) >= 2
    # 核对 axes_1 直接子级中的折线/曲线（抛物线、斜直线及零轴线）均未越出坐标框
    sloped_function_paths = 0
    for grp in curve_groups:
        for path_el in grp.iter():
            if path_el.tag.endswith("path") and path_el.attrib.get("d"):
                pts = _extract_path_points(path_el.attrib["d"])
                if len(pts) >= 2:
                    for _, py in pts:
                        assert box_y_min - 0.5 <= py <= box_y_max + 0.5
                    xs_span = max(pt[0] for pt in pts) - min(pt[0] for pt in pts)
                    ys_span = max(pt[1] for pt in pts) - min(pt[1] for pt in pts)
                    if xs_span > 10.0 and ys_span > 10.0:
                        sloped_function_paths += 1
    assert sloped_function_paths >= 2

    # 2. Important #2：同一题目先生成 PNG (uploaded)，再生成 SVG 时不得降级为 svg_generated
    engine.render_spec_to_asset(
        FunctionPlotSpec(title="先上传位图", curves=[FunctionCurve(expr="x")]),
        owner_type="question",
        owner_id="q-keep-01",
        output_format="png",
    )
    with db.connect() as conn:
        assert (
            conn.execute(
                "SELECT figure_status FROM exam_questions WHERE id = ?", ("q-keep-01",)
            ).fetchone()["figure_status"]
            == "uploaded"
        )

    engine.render_spec_to_asset(
        FunctionPlotSpec(title="后补矢量图", curves=[FunctionCurve(expr="x**2")]),
        owner_type="question",
        owner_id="q-keep-01",
        output_format="svg",
    )
    with db.connect() as conn:
        assert (
            conn.execute(
                "SELECT figure_status FROM exam_questions WHERE id = ?", ("q-keep-01",)
            ).fetchone()["figure_status"]
            == "uploaded"
        )

    # 3. 声明式表达式 10**10**10 幂爆炸快速拦截（不卡死、不 OOM）
    t0 = time.monotonic()
    with pytest.raises(PlotSandboxError) as pow_exc:
        engine.render_spec_to_asset(
            FunctionPlotSpec(curves=[FunctionCurve(expr="10**10**10")]),
            owner_type="knowledge",
            owner_id="guide-pow-01",
            output_format="svg",
        )
    assert time.monotonic() - t0 < 5.0
    assert _has_chinese_char(str(pow_exc.value))

    # 4. 合法复杂受控脚本（含 np.linspace + 中文标题 + patches.Circle + legend）正常渲染通过审计钩子
    rich_script = (
        "import numpy as np\n"
        "import matplotlib.pyplot as plt\n"
        "from matplotlib.patches import Circle\n"
        "x = np.linspace(-2, 2, 50)\n"
        "fig, ax = plt.subplots()\n"
        "ax.plot(x, x**2, label='抛物线')\n"
        "ax.add_patch(Circle((0, 1), 0.5, fill=False))\n"
        "ax.set_title('抛物线与圆')\n"
        "ax.legend()\n"
    )
    rich_asset = engine.render_controlled_script_to_asset(
        rich_script,
        owner_type="knowledge",
        owner_id="guide-rich-01",
        output_format="svg",
    )
    assert "抛物线与圆" in rich_asset["svg_content"]
    assert "抛物线" in rich_asset["svg_content"]

    # 4b. 正例防误杀（Fix Round 3）：mathtext 公式 + 对数坐标 + 合法 annotate(textcoords='offset points') 在 SVG 与 PNG 下均不误杀
    mathtext_log_script = (
        "import numpy as np\n"
        "import matplotlib.pyplot as plt\n"
        "x = np.linspace(0.5, 10.0, 40)\n"
        "plt.plot(x, 1.0 / x, label='y=1/x')\n"
        "plt.xscale('log')\n"
        "plt.title(r'反比例函数 $y = \\frac{1}{x}$')\n"
        "plt.annotate('交点', xy=(1, 1), xytext=(5, 5), textcoords='offset points')\n"
        "plt.legend()\n"
    )
    ml_svg = engine.render_controlled_script_to_asset(
        mathtext_log_script,
        owner_type="knowledge",
        owner_id="guide-mathtext-01",
        output_format="svg",
    )
    assert "<svg" in ml_svg["svg_content"]
    assert "<script" not in ml_svg["svg_content"].lower()

    ml_png = engine.render_controlled_script_to_asset(
        mathtext_log_script,
        owner_type="knowledge",
        owner_id="guide-mathtext-01",
        output_format="png",
    )
    assert Path(ml_png["file_path"]).read_bytes().startswith(b"\x89PNG\r\n\x1a\n")

    # 4c. 正例防误杀（Fix Round 4）：plt.xticks / bar_label(label_type='center') / ax.set_xticks / set_xticklabels 正常渲染
    bar_label_script = (
        "import matplotlib.pyplot as plt\n"
        "plt.bar([0, 1, 2], [85, 92, 78])\n"
        "plt.xticks([0, 1, 2], ['一班', '二班', '三班'])\n"
        "bars = plt.gca().containers[0]\n"
        "plt.gca().bar_label(bars, fmt='%.0f', label_type='center')\n"
    )
    bl_svg = engine.render_controlled_script_to_asset(
        bar_label_script,
        owner_type="knowledge",
        owner_id="guide-bar-label-01",
        output_format="svg",
    )
    assert "<svg" in bl_svg["svg_content"]
    assert "<script" not in bl_svg["svg_content"].lower()
    for expected_txt in ("一班", "二班", "三班", "85", "92", "78"):
        assert expected_txt in bl_svg["svg_content"]

    bl_png = engine.render_controlled_script_to_asset(
        bar_label_script,
        owner_type="knowledge",
        owner_id="guide-bar-label-01",
        output_format="png",
    )
    assert Path(bl_png["file_path"]).read_bytes().startswith(b"\x89PNG\r\n\x1a\n")

    set_xticks_script = (
        "import matplotlib.pyplot as plt\n"
        "fig, ax = plt.subplots()\n"
        "ax.plot([0, 1], [1, 2])\n"
        "ax.set_xticks([0, 1], ['起点', '终点'])\n"
    )
    xt_svg = engine.render_controlled_script_to_asset(
        set_xticks_script,
        owner_type="knowledge",
        owner_id="guide-xticks-01",
        output_format="svg",
    )
    assert "<svg" in xt_svg["svg_content"]
    assert "<script" not in xt_svg["svg_content"].lower()
    assert "起点" in xt_svg["svg_content"]
    assert "终点" in xt_svg["svg_content"]

    set_xticklabels_script = (
        "import matplotlib.pyplot as plt\n"
        "fig, ax = plt.subplots()\n"
        "ax.plot([0, 1], [1, 2])\n"
        "ax.set_xticks([0, 1])\n"
        "ax.set_xticklabels(['左端', '右端'])\n"
    )
    xtl_svg = engine.render_controlled_script_to_asset(
        set_xticklabels_script,
        owner_type="knowledge",
        owner_id="guide-xticklabels-01",
        output_format="svg",
    )
    assert "<svg" in xtl_svg["svg_content"]
    assert "左端" in xtl_svg["svg_content"]
    assert "右端" in xtl_svg["svg_content"]

    # 5. 运行时 sys.addaudithook 与 _SafeModuleProxy 纵深防御测试（独立隔离子进程验证不污染主 pytest 进程）
    backend_root = str(Path(__file__).resolve().parents[2])
    probe_out = tmp_path / "audit_out.svg"
    probe_mpl = tmp_path / "probe_mpl"
    probe_mpl.mkdir(parents=True, exist_ok=True)
    audit_probe_code = f"""
import functools, io, math, os, subprocess, sys
sys.path.insert(0, {backend_root!r})
import matplotlib
matplotlib.use('Agg')
import matplotlib.artist as martist
import matplotlib.axes as maxes
import matplotlib.axis as maxis
import matplotlib.backends.backend_agg
import matplotlib.backends.backend_svg
import matplotlib.cbook as mcbook
import matplotlib.figure as mfigure
import matplotlib.font_manager as fm
import matplotlib.patches as patches
import matplotlib.pyplot as plt
import matplotlib.scale as mscale
import matplotlib.text as mtext
import matplotlib.ticker as mticker
import numpy as np
import PIL.Image
from pathlib import Path
from app.diagram.plot_worker import (
    PlotSandboxError,
    _apply_safe_rcparams,
    _build_safe_builtins,
    _build_safe_module_proxies,
    _collect_allowed_readonly_dirs,
    _install_matplotlib_runtime_breakers,
    _install_sandbox_audit_hook,
)

PIL.Image.init()
_apply_safe_rcparams(plt, ['Noto Sans CJK SC', 'DejaVu Sans'])
fm.findfont(fm.FontProperties(family='Noto Sans CJK SC'))
warm_fig, (warm_ax1, warm_ax2) = plt.subplots(1, 2)
warm_ax1.plot([1, 2], [1, 2])
warm_ax1.set_title(r'预热 $y = \\frac{{1}}{{x}} + x^2$')
warm_ax2.plot([1, 10], [1, 10])
warm_ax2.set_xscale('log')
warm_ax2.set_yscale('log')
warm_fig.savefig(io.BytesIO(), format='svg', bbox_inches='tight')
warm_fig.savefig(io.BytesIO(), format='png', dpi=72, bbox_inches='tight')
plt.close(warm_fig)
readonly_dirs = _collect_allowed_readonly_dirs(matplotlib, fm, ['Noto Sans CJK SC'], [matplotlib, np, PIL])
set_phase = _install_sandbox_audit_hook(
    allowed_output_path=Path({str(probe_out)!r}),
    allowed_readonly_dirs=readonly_dirs,
)
set_breaker = _install_matplotlib_runtime_breakers(
    ticker_mod=mticker,
    artist_mod=martist,
    figure_mod=mfigure,
    text_mod=mtext,
    cbook_mod=mcbook,
    axes_mod=maxes,
    scale_mod=mscale,
)
proxies = _build_safe_module_proxies(plt, np, math, patches)

# 5a. 验证代理本身严禁访问隐藏子模块或修改只读属性
try:
    _ = proxies['matplotlib'].widgets
    raise AssertionError('代理未拦截 widgets')
except PlotSandboxError:
    pass
try:
    proxies['matplotlib.pyplot'].plot = lambda *a, **k: None
    raise AssertionError('代理未拦截写保护')
except PlotSandboxError:
    pass

# 5b. 验证即使完全绕过 AST 检查，运行时审计钩子与安全 __import__ 也必须拦截文件读写、未加载模块导入、subprocess 与 compile
safe_builtins = _build_safe_builtins(proxies)
try:
    safe_builtins['__import__']('subprocess')
    raise AssertionError('_safe_import 未拦截 subprocess')
except PlotSandboxError:
    pass

compiled_noop = compile('x = 1', '<test>', 'exec')
set_phase('script', compiled_noop)
try:
    try:
        open('/etc/passwd', 'r')
        raise AssertionError('审计钩子未拦截只读 /etc/passwd')
    except PlotSandboxError:
        pass
    try:
        open({str(tmp_path / 'evil.txt')!r}, 'w')
        raise AssertionError('审计钩子未拦截外部写文件')
    except PlotSandboxError:
        pass
    try:
        import ftplib
        raise AssertionError('审计钩子未拦截未加载模块 import ftplib')
    except PlotSandboxError:
        pass
    try:
        import subprocess
        subprocess.run(['echo', 'pwn'])
        raise AssertionError('审计钩子未拦截 subprocess.Popen')
    except PlotSandboxError:
        pass
    try:
        compile('1+1', '<x>', 'eval')
        raise AssertionError('审计钩子未拦截运行时 compile')
    except PlotSandboxError:
        pass

    # 5c. 验证 save 阶段正常中文 SVG fig.savefig() 通过且 save 期非法操作仍被审计钩子硬拦截
    set_phase('save', None)
    fig, ax = plt.subplots()
    ax.plot([0, 1, 2], [0, 1, 4])
    ax.set_title('保存期审计验证')
    fig.savefig({str(probe_out)!r}, format='svg', bbox_inches='tight')
    plt.close(fig)
    assert Path({str(probe_out)!r}).is_file()

    try:
        import ftplib
        raise AssertionError('save 阶段未拦截动态 import')
    except PlotSandboxError:
        pass
    try:
        open('/etc/passwd', 'r')
        raise AssertionError('save 阶段未拦截读取 /etc/passwd')
    except PlotSandboxError:
        pass
    try:
        open({str(tmp_path / 'evil_save.txt')!r}, 'w')
        raise AssertionError('save 阶段未拦截写入非目标路径')
    except PlotSandboxError:
        pass
    try:
        _ = (i for i in [1]).gi_frame
        raise AssertionError('save 阶段未拦截敏感帧属性 gi_frame')
    except PlotSandboxError:
        pass
    try:
        sys._getframe()
        raise AssertionError('save 阶段未拦截 sys._getframe')
    except PlotSandboxError:
        pass
    try:
        subprocess.run(['echo', 'pwn'])
        raise AssertionError('save 阶段未拦截 subprocess.Popen')
    except PlotSandboxError:
        pass

    # 5d. 验证即使完全绕过 AST，Matplotlib 底层运行时熔断器也 100% 阻断延迟回调与隐式 format 模板
    set_phase('idle', None)
    set_breaker(True)
    try:
        b_fig, b_ax = plt.subplots()
        b_ann = b_ax.annotate('ok', xy=(0.5, 0.5))

        class _FakeMethod:
            __func__ = maxis.Axis._format_with_dict

            def __call__(self, *a, **k):
                return ""

        class _FakeCodeCallable:
            __code__ = plt.plot.__code__

            def __call__(self, *a, **k):
                return None

        for fn in (
            lambda: b_ax.xaxis.set(major_formatter=lambda x, pos: str(x)),
            lambda: b_ax.xaxis.set(major_formatter='{{x.__class__.__mro__}}'),
            lambda: b_ax.xaxis.update({{'major_formatter': '{{x.__class__.__mro__}}'}}),
            lambda: b_ax.annotate('pt', xy=(0.5, 0.5), xycoords=lambda r: (0, 0)),
            lambda: b_ax.annotate('pt', xy=(0.5, 0.5), xycoords=_FakeCodeCallable()),
            lambda: b_ax.annotate(
                'pt',
                xy=(0.5, 0.5),
                xycoords=functools.partial(maxis.Axis._format_with_dict, {{}}),
            ),
            lambda: b_ann.set_anncoords(lambda r: (0, 0)),
            lambda: setattr(b_ann, 'xycoords', lambda r: (0, 0)),
            lambda: setattr(b_ann, 'anncoords', lambda r: (0, 0)),
            lambda: b_fig.add_axobserver(lambda f: None),
            lambda: b_ax.add_callback(lambda a: None),
            lambda: b_ax.bar_label(b_ax.bar([1, 2], [3, 4]), fmt='{{0.__class__.__mro__}}'),
            lambda: mcbook._auto_format_str('{{0.__class__}}', 1.0),
            lambda: b_ax.set_xscale('function', functions=(lambda x: x, lambda x: x)),
            lambda: b_ax.set_yscale('functionlog', functions=(lambda x: x, lambda x: x)),
            lambda: b_ax.secondary_xaxis('top', functions=(lambda x: x, lambda x: x)),
            lambda: b_ax.secondary_yaxis('right', functions=(lambda x: x, lambda x: x)),
            lambda: mticker.FuncFormatter(lambda x, pos: str(x)),
            lambda: mticker.FuncFormatter(functools.partial(lambda d, x, p: str(x), {{}})),
            lambda: mticker.FuncFormatter(_FakeMethod()),
            lambda: mticker.FuncFormatter(functools.partial(_FakeMethod(), {{}})),
            lambda: mticker.FuncFormatter(plt.plot),
        ):
            try:
                fn()
                raise AssertionError('底层熔断器未能拦住恶意调用')
            except PlotSandboxError:
                pass
        if hasattr(b_ax, 'pie_label'):
            try:
                p_cont = b_ax.pie([30, 70])
                b_ax.pie_label(p_cont, '{{absval.__class__.__mro__}}')
                raise AssertionError('底层熔断器未能拦住 pie_label')
            except PlotSandboxError:
                pass
        # Fix Round 4 正例验证：内部 xticks 与 bar_label(label_type='center') 在熔断器激活时正常通过并可保存
        b_bars = b_ax.bar([0, 1], [10, 20])
        b_ax.set_xticks([0, 1], ['起点', '终点'])
        b_ax.bar_label(b_bars, fmt='%.0f', label_type='center')
        b_fig.savefig(io.BytesIO(), format='svg', bbox_inches='tight')
        plt.close(b_fig)
    finally:
        set_breaker(False)
finally:
    set_phase('idle', None)
print('AUDIT_DEFENSE_OK')
"""
    probe_env = dict(os.environ)
    probe_env["MPLBACKEND"] = "Agg"
    probe_env["MPLCONFIGDIR"] = str(probe_mpl)
    probe_res = subprocess.run(
        [sys.executable, "-c", audit_probe_code],
        env=probe_env,
        capture_output=True,
        text=True,
        timeout=15.0,
        check=False,
    )
    assert probe_res.returncode == 0, f"审计探测子进程异常: {probe_res.stderr}"
    assert "AUDIT_DEFENSE_OK" in probe_res.stdout

