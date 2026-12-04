"""Task 10 单元测试：三格式高保真导出引擎（Markdown / Pandoc 原生 OMML Word / Chrome 离线 KaTeX A4 PDF）。"""

from __future__ import annotations

import json
import os
import zipfile
from pathlib import Path
from typing import Any

import pymupdf
import pytest
import yaml

from app.config.loader import ConfigLoader
from app.config.secrets_store import SecretsStore
from app.db.connection import DatabaseManager
from app.diagram import DiagramManager
from app.exporter import (
    DocumentExporter,
    ExportArtifact,
    ExporterError,
    ensure_reference_docx,
    normalize_and_validate_latex,
)
from app.exporter.latex_utils import render_markdown_for_html
from app.knowledge import KnowledgeSections
from app.tianjin import BlueprintSection, ExamBlueprint

_REPO_ROOT = Path(__file__).resolve().parents[3]
_REAL_KATEX_DIR = _REPO_ROOT / "backend" / "app" / "exporter" / "static" / "katex"


def _clear_env_vars(monkeypatch: pytest.MonkeyPatch) -> None:
    """清理测试环境中的 LEARNEASY_* 变量，避免外部环境覆写干扰。"""
    for key in list(os.environ.keys()):
        if key.startswith("LEARNEASY_"):
            monkeypatch.delenv(key, raising=False)


def _build_png_bytes() -> bytes:
    """使用 PyMuPDF 渲染一张合法清晰的 PNG 测试配图。"""
    svg = (
        b'<svg xmlns="http://www.w3.org/2000/svg" width="160" height="100" viewBox="0 0 160 100">'
        b'<rect x="5" y="5" width="150" height="90" fill="#f8fafc" stroke="#1e293b" stroke-width="2"/>'
        b'<line x1="20" y1="80" x2="140" y2="20" stroke="#2563eb" stroke-width="3"/>'
        b'<circle cx="80" cy="50" r="6" fill="#dc2626"/>'
        b"</svg>"
    )
    doc = pymupdf.open(stream=svg, filetype="svg")
    try:
        pix = doc[0].get_pixmap(dpi=150)
        return pix.tobytes("png")
    finally:
        doc.close()


def _build_exporter_env(
    tmp_path: Path,
    *,
    include_export_config: bool = True,
) -> tuple[ConfigLoader, DatabaseManager, DiagramManager, DocumentExporter]:
    """构建导出引擎测试环境，全部工具与资源路径均写入配置文件，严禁源码硬编码。"""
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "learneasy_task10.db"
    secrets_path = data_dir / "secrets.json"
    export_dir = data_dir / "exports"
    ref_docx_path = data_dir / "templates" / "reference.docx"

    db = DatabaseManager(db_path)
    db.run_migrations()
    secrets = SecretsStore(secrets_path)

    yaml_payload: dict[str, Any] = {
        "paths": {
            "data_dir": str(data_dir),
            "db_path": str(db_path),
            "secrets_path": str(secrets_path),
            "local_import_dir": str(data_dir / "local_imports"),
            "export_dir": str(export_dir),
        },
        "tools": {
            "pandoc_bin": "auto",
            "chrome_bin": "auto",
        },
    }
    if include_export_config:
        yaml_payload["export"] = {
            "blank_lines_short_answer": 6,
            "blank_lines_essay": 14,
            "chrome_timeout_seconds": 45,
            "katex_asset_dir": str(_REAL_KATEX_DIR),
            "reference_docx_path": str(ref_docx_path),
        }

    yaml_path = tmp_path / "settings.yaml"
    yaml_path.write_text(yaml.safe_dump(yaml_payload, allow_unicode=True), encoding="utf-8")

    loader = ConfigLoader(yaml_path, db, secrets)
    diagram_manager = DiagramManager(loader, db)
    exporter = DocumentExporter(loader, db)
    return loader, db, diagram_manager, exporter


def _seed_sample_exam(
    db: DatabaseManager,
    diagram_manager: DiagramManager,
    *,
    attach_svg: bool = True,
    attach_upload_png: bool = False,
) -> str:
    """在 SQLite 中构造含公式、英语听力题组、主观解答题及配图资产的完整试卷。"""
    blueprint = ExamBlueprint(
        id="bp_export_test",
        name="导出引擎测试综合蓝图",
        stage="junior",
        subject="数学与英语综合",
        exam_type="midterm",
        total_score=30.0,
        duration_minutes=60,
        difficulty_ratio={"easy": 0.4, "medium": 0.4, "hard": 0.2},
        sections=[
            BlueprintSection(
                title="一、数学基础选择题",
                question_type="single_choice",
                count=1,
                score_per_question=5.0,
                instructions="请选出最符合题意的一项。",
            ),
            BlueprintSection(
                title="二、英语听力理解",
                question_type="listening_choice",
                count=1,
                section_total_score=10.0,
                is_grouped=True,
                is_listening=True,
                sub_question_count_per_group=2,
                instructions="听下面一段对话，回答第 2 至第 3 小题。",
            ),
            BlueprintSection(
                title="三、解答题",
                question_type="short_answer",
                count=1,
                score_per_question=15.0,
                instructions="请写出必要的演算步骤。",
            ),
        ],
    )
    spec_table = [
        {
            "item_no": "1",
            "section_index": 0,
            "section_title": "一、数学基础选择题",
            "question_type": "single_choice",
            "is_grouped": False,
            "is_listening": False,
            "sub_question_count": 1,
            "score": 5.0,
            "difficulty": "easy",
            "textbook_id": "tb-1",
            "unit_id": "u-1",
            "knowledge_point": "一元二次方程求根公式",
            "ability_level": "理解应用",
            "allow_figure": False,
        },
        {
            "item_no": "2-3",
            "section_index": 1,
            "section_title": "二、英语听力理解",
            "question_type": "listening_choice",
            "is_grouped": True,
            "is_listening": True,
            "sub_question_count": 2,
            "score": 10.0,
            "difficulty": "medium",
            "textbook_id": "tb-1",
            "unit_id": "u-1",
            "knowledge_point": "校园生活对话理解",
            "ability_level": "听力获取信息",
            "allow_figure": False,
        },
        {
            "item_no": "4",
            "section_index": 2,
            "section_title": "三、解答题",
            "question_type": "short_answer",
            "is_grouped": False,
            "is_listening": False,
            "sub_question_count": 1,
            "score": 15.0,
            "difficulty": "hard",
            "textbook_id": "tb-1",
            "unit_id": "u-1",
            "knowledge_point": "二次函数图像与性质",
            "ability_level": "综合探究",
            "allow_figure": True,
        },
    ]

    exam_id = "exam-export-001"
    group_id = "grp-listening-001"
    q1_id = "q-math-001"
    q2_id = "q-listen-002"
    q3_id = "q-listen-003"
    q4_id = "q-essay-004"

    with db.connect() as conn:
        conn.execute(
            """
            INSERT INTO exams (
                id, title, stage, grade, subject, exam_type,
                blueprint_json, spec_table_json, total_score, duration_minutes,
                audit_enabled, status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, 'draft')
            """,
            (
                exam_id,
                "天津九年级期中综合测试卷",
                "junior",
                "九年级",
                "数学",
                "midterm",
                blueprint.model_dump_json(),
                json.dumps(spec_table, ensure_ascii=False),
                30.0,
                60,
            ),
        )
        conn.execute(
            """
            INSERT INTO exam_question_groups (
                id, exam_id, section_index, section_title, group_type,
                title, material_md, listening_script_md, sort_order
            ) VALUES (?, ?, 1, ?, 'listening', ?, ?, ?, 0)
            """,
            (
                group_id,
                exam_id,
                "二、英语听力理解",
                "对话材料一",
                "听下面一段较长对话，回答第 2 至第 3 小题。",
                "SECRET_LISTENING_TEXT: Boy: Where is the library? Girl: On the second floor.",
            ),
        )
        questions_rows = [
            (
                q1_id,
                exam_id,
                None,
                0,
                "一、数学基础选择题",
                1,
                "single_choice",
                5.0,
                "easy",
                json.dumps(["一元二次方程求根公式"], ensure_ascii=False),
                r"已知一元二次方程 $ax^2 + bx + c = 0$（\(a \neq 0\)），其求根公式为 $\frac{-b \pm \sqrt{b^2-4ac}}{2a}$，若 $b^2-4ac > 0$，则方程有（ ）。",
                json.dumps(
                    [
                        "A. 两个不相等的实数根",
                        "B. 两个相等的实数根",
                        "C. 没有实数根",
                        "D. 无法确定",
                    ],
                    ensure_ascii=False,
                ),
                "SECRET_ANSWER: A",
                "SECRET_ANALYSIS: 判别式 $\\Delta = b^2 - 4ac > 0$ 时有两个不等实根。",
                "SECRET_RUBRIC: 选对得 5 分，选错得 0 分。",
                "none",
                "",
                0,
            ),
            (
                q2_id,
                exam_id,
                group_id,
                1,
                "二、英语听力理解",
                2,
                "listening_choice",
                5.0,
                "medium",
                json.dumps(["校园位置信息"], ensure_ascii=False),
                "Where does the boy want to go?",
                json.dumps(
                    ["A. The library.", "B. The playground.", "C. The dining hall.", "D. The lab."],
                    ensure_ascii=False,
                ),
                "SECRET_ANSWER: A",
                "SECRET_ANALYSIS: 对话中男生询问图书馆位置。",
                "SECRET_RUBRIC: 每小题 5 分。",
                "none",
                "",
                0,
            ),
            (
                q3_id,
                exam_id,
                group_id,
                1,
                "二、英语听力理解",
                3,
                "listening_choice",
                5.0,
                "medium",
                json.dumps(["楼层数字识别"], ensure_ascii=False),
                "Which floor is it on?",
                json.dumps(
                    ["A. First floor.", "B. Second floor.", "C. Third floor.", "D. Fourth floor."],
                    ensure_ascii=False,
                ),
                "SECRET_ANSWER: B",
                "SECRET_ANALYSIS: 女生回答 On the second floor。",
                "SECRET_RUBRIC: 每小题 5 分。",
                "none",
                "",
                1,
            ),
            (
                q4_id,
                exam_id,
                None,
                2,
                "三、解答题",
                4,
                "short_answer",
                15.0,
                "hard",
                json.dumps(["二次函数图像与顶点"], ensure_ascii=False),
                r"结合配图，求抛物线 \[y = x^2 - 4x + 3\] 的顶点坐标及与坐标轴的交点坐标。",
                json.dumps([], ensure_ascii=False),
                r"SECRET_ANSWER: 顶点为 $(2, -1)$，交点为 $(1,0), (3,0), (0,3)$。",
                r"SECRET_ANALYSIS: 配方得 $y = (x-2)^2 - 1$，令 $y=0$ 得根 $1,3$。",
                "SECRET_RUBRIC: 顶点坐标 5 分，求交点 10 分。",
                "svg_generated" if attach_svg else ("uploaded" if attach_upload_png else "none"),
                "",
                0,
            ),
        ]
        conn.executemany(
            """
            INSERT INTO exam_questions (
                id, exam_id, group_id, section_index, section_title, question_no,
                question_type, score, difficulty, knowledge_tags_json,
                stem_md, options_json, answer_md, analysis_md, scoring_rubric_md,
                figure_status, figure_hint, sort_order
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            questions_rows,
        )

    if attach_svg:
        safe_svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" width="180" height="120" viewBox="0 0 180 120">'
            '<line x1="15" y1="90" x2="165" y2="90" stroke="#334155" stroke-width="2"/>'
            '<line x1="60" y1="10" x2="60" y2="110" stroke="#334155" stroke-width="2"/>'
            '<path d="M 30 20 Q 90 120 150 20" fill="none" stroke="#2563eb" stroke-width="2.5"/>'
            '<text x="90" y="108" text-anchor="middle" font-size="11" fill="#0f172a">y = x^2 - 4x + 3</text>'
            "</svg>"
        )
        diagram_manager.attach_svg_figure(
            "question", q4_id, safe_svg, caption="抛物线示意图", width_percent=55
        )

    if attach_upload_png:
        diagram_manager.attach_uploaded_image(
            "question",
            q4_id,
            "parabola.png",
            _build_png_bytes(),
            caption="手工上传抛物线图",
            width_percent=60,
        )

    return exam_id


def _seed_sample_knowledge_guide(
    db: DatabaseManager,
    diagram_manager: DiagramManager,
    *,
    with_image: bool = False,
) -> str:
    """在 SQLite 中构造教材、单元与完整六大板块知识点讲义。"""
    tb_id = "tb-exp-001"
    unit_id = "unit-exp-001"
    guide_id = "guide-exp-001"

    sections = KnowledgeSections(
        mindmap_mermaid=(
            "flowchart TD\n"
            '    root["一元二次方程"] --> A["定义与一般形式"]\n'
            '    root --> B["求解方法"]\n'
            '    B --> B1["配方法与求根公式"]\n'
            '    B --> B2["根的判别式"]'
        ),
        core_points=[
            {
                "title": "一元二次方程求根公式",
                "summary": r"利用配方法推导出求根通式 $x = \frac{-b \pm \sqrt{b^2-4ac}}{2a}$。",
                "detail_md": r"当 \(\Delta = b^2 - 4ac \ge 0\) 时，方程有两个实数根。",
                "page_refs": [12, 13],
            }
        ],
        key_difficulties=[
            {
                "title": "根的判别式分类讨论",
                "difficulty_analysis": r"容易忽略二次项系数 $a \neq 0$ 的隐含条件。",
                "breakthrough_method": "先验证二次项系数非零，再依据判别式符号分类。",
                "page_refs": [14],
            }
        ],
        common_pitfalls=[
            {
                "title": "忘判二次项系数是否为零",
                "misconception": "直接套用判别式求参数范围。",
                "correction": "题目未说明是一元二次方程时，需单独讨论 $a=0$ 的情形。",
            }
        ],
        worked_examples=[
            {
                "title": "典型例题：含参一元二次方程根的判断",
                "problem_md": r"已知方程 $(k-1)x^2 + 2x - 1 = 0$ 有实数根，求 $k$ 的取值范围。",
                "hint_md": "分 $k-1=0$ 与 $k-1 \\neq 0$ 两种情况讨论。",
                "solution_md": r"当 $k=1$ 时为一元一次方程有实根；当 $k \neq 1$ 时由 $\Delta = 4 + 4(k-1) \ge 0$ 得 $k \ge 0$。综上 $k \ge 0$。",
                "variation_md": "若改为“有两个不相等实数根”，则 $k > 0$ 且 $k \\neq 1$。",
            }
        ],
        tianjin_exam_tips=[
            "天津中考常在第 10 题或第 22 题结合根的判别式与韦达定理综合考查。",
        ],
    )

    with db.connect() as conn:
        conn.execute(
            """
            INSERT INTO textbooks (
                id, title, stage, grade, term, subject, publisher_version,
                edition_year, source_type, file_path, sha256, page_count, toc_status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'local', ?, ?, 120, 'confirmed')
            """,
            (
                tb_id,
                "人教版九年级上册数学",
                "junior",
                "九年级",
                "上册",
                "数学",
                "人教版",
                "2024",
                "/tmp/dummy_tb.pdf",
                "sha256-dummy-guide-001",
            ),
        )
        conn.execute(
            """
            INSERT INTO textbook_units (
                id, textbook_id, parent_id, level, title, sort_order, start_page, end_page, parse_status
            ) VALUES (?, ?, NULL, 'unit', ?, 1, 10, 22, 'done')
            """,
            (unit_id, tb_id, "第二十一章 一元二次方程"),
        )
        conn.execute(
            """
            INSERT INTO knowledge_guides (
                id, textbook_id, unit_id, granularity, sections_json, is_user_edited, version
            ) VALUES (?, ?, ?, 'unit', ?, 0, 1)
            """,
            (guide_id, tb_id, unit_id, sections.model_dump_json()),
        )

    if with_image:
        diagram_manager.attach_uploaded_image(
            "knowledge",
            guide_id,
            "discriminant.png",
            _build_png_bytes(),
            caption="判别式分类图解",
            width_percent=50,
        )

    return guide_id


def test_latex_delimiter_validation_and_normalization() -> None:
    """Review Focus #2：规范化 \\(...\\) / \\[...\\]，并检出未闭合定界符返回明确告警而不崩溃。"""
    raw_valid = (
        r"行内公式 \( x + y = \frac{1}{2} \) 与块级公式："
        "\n"
        r"\[ a^2 + b^2 = c^2 \]"
        "\n"
        r"代码中的 `$x` 不应误报，转义美元符号 \$100 也不应误报，矩阵换行 \(\begin{cases} x=1 \\ y=2 \end{cases}\) 应正常识别。"
    )
    normalized, warnings = normalize_and_validate_latex(raw_valid)
    assert warnings == []
    assert r"\(" not in normalized
    assert r"\[" not in normalized
    assert r"$x + y = \frac{1}{2}$" in normalized
    assert "$$a^2 + b^2 = c^2$$" in normalized
    assert r"$\begin{cases} x=1 \\ y=2 \end{cases}$" in normalized
    assert "`$x`" in normalized
    assert r"\$100" in normalized

    # 未闭合定界符检测：必须返回清晰告警列表且绝不崩溃
    unclosed_cases = [
        r"未闭合单美元 $x + 1",
        r"未闭合双美元 $$a + b",
        r"未闭合圆括号公式 \( x^2 + 1",
        r"未闭合方括号公式 \[ y = kx + b",
        r"多余闭合定界符 x + 1 \) 与 \]",
    ]
    for broken in unclosed_cases:
        out_text, out_warnings = normalize_and_validate_latex(broken)
        assert isinstance(out_text, str)
        assert len(out_warnings) >= 1, f"未检出未闭合定界符告警: {broken}"

    empty_text, empty_warnings = normalize_and_validate_latex("")
    assert empty_text == ""
    assert empty_warnings == []


def test_student_export_strips_answers_and_listening_script(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review Focus #3：学生卷三格式严禁泄题，教师卷完整保留，Word 含 OMML，PDF 可读有卷头。"""
    _clear_env_vars(monkeypatch)
    _loader, db, diagram_manager, exporter = _build_exporter_env(tmp_path)
    exam_id = _seed_sample_exam(db, diagram_manager, attach_svg=True)

    forbidden_tokens = (
        "SECRET_LISTENING_TEXT",
        "SECRET_ANSWER",
        "SECRET_ANALYSIS",
        "SECRET_RUBRIC",
    )

    # 1. Markdown（含 SVG 自动打 zip）
    stu_md_art = exporter.export_exam(exam_id, "md", "student")
    tea_md_art = exporter.export_exam(exam_id, "md", "teacher")
    assert isinstance(stu_md_art, ExportArtifact)
    assert stu_md_art.file_path.is_file()
    assert stu_md_art.file_path.suffix == ".zip"
    assert tea_md_art.file_path.suffix == ".zip"

    with zipfile.ZipFile(stu_md_art.file_path) as zf:
        md_names = [n for n in zf.namelist() if n.endswith(".md")]
        assert len(md_names) == 1
        stu_md_text = zf.read(md_names[0]).decode("utf-8")
        assert any(n.startswith("assets/") and n.endswith(".svg") for n in zf.namelist())
    for secret in forbidden_tokens:
        assert secret not in stu_md_text

    with zipfile.ZipFile(tea_md_art.file_path) as zf:
        md_names = [n for n in zf.namelist() if n.endswith(".md")]
        assert len(md_names) == 1
        tea_md_text = zf.read(md_names[0]).decode("utf-8")
    for secret in forbidden_tokens:
        assert secret in tea_md_text

    # 2. Word (.docx)：真实调用本机 Pandoc，校验原生 OMML 与 SVG->PNG 嵌入及防泄题
    stu_docx_art = exporter.export_exam(exam_id, "docx", "student")
    tea_docx_art = exporter.export_exam(exam_id, "docx", "teacher")
    assert stu_docx_art.file_path.suffix == ".docx"
    assert stu_docx_art.file_path.stat().st_size > 0
    assert tea_docx_art.file_path.suffix == ".docx"

    with zipfile.ZipFile(stu_docx_art.file_path) as zf:
        doc_xml = zf.read("word/document.xml").decode("utf-8")
        all_xml = "\n".join(
            zf.read(name).decode("utf-8", errors="ignore")
            for name in zf.namelist()
            if name.endswith(".xml")
        )
        assert "<m:oMath" in doc_xml
        assert any(n.startswith("word/media/") and n.endswith(".png") for n in zf.namelist())
        for secret in forbidden_tokens:
            assert secret not in all_xml

    with zipfile.ZipFile(tea_docx_art.file_path) as zf:
        tea_doc_xml = zf.read("word/document.xml").decode("utf-8")
        assert "<m:oMath" in tea_doc_xml
        for secret in forbidden_tokens:
            assert secret in tea_doc_xml

    # 3. PDF (.pdf)：真实调用本机 Google Chrome + 离线 KaTeX，校验可读页数/文本与防泄题
    stu_pdf_art = exporter.export_exam(exam_id, "pdf", "student")
    tea_pdf_art = exporter.export_exam(exam_id, "pdf", "teacher")
    assert stu_pdf_art.file_path.suffix == ".pdf"
    assert stu_pdf_art.file_path.stat().st_size > 0
    assert tea_pdf_art.file_path.suffix == ".pdf"

    with pymupdf.open(stu_pdf_art.file_path) as pdf_doc:
        assert pdf_doc.page_count >= 1
        stu_pdf_text = "\n".join(page.get_text("text") for page in pdf_doc)
        stu_fonts = {f[3] for page in pdf_doc for f in page.get_fonts()}
    assert "天津九年级期中综合测试卷" in stu_pdf_text
    assert "Where does the boy want to go?" in stu_pdf_text
    assert "密" in stu_pdf_text and "封" in stu_pdf_text
    assert "file:///" not in stu_pdf_text
    assert r"\frac{-b" not in stu_pdf_text
    assert any("KaTeX" in font_name for font_name in stu_fonts)
    for secret in forbidden_tokens:
        assert secret not in stu_pdf_text

    with pymupdf.open(tea_pdf_art.file_path) as pdf_doc:
        assert pdf_doc.page_count >= 1
        tea_pdf_text = "\n".join(page.get_text("text") for page in pdf_doc)
    for secret in forbidden_tokens:
        assert secret in tea_pdf_text


def test_markdown_export_with_images_packs_zip(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """无配图导出单 .md；含上传图片/SVG 时打包 .zip 并包含 assets/ 相对路径引用。"""
    _clear_env_vars(monkeypatch)
    _loader, db, diagram_manager, exporter = _build_exporter_env(tmp_path)

    # 1. 无图试卷 -> 单个 .md
    plain_exam_id = _seed_sample_exam(db, diagram_manager, attach_svg=False, attach_upload_png=False)
    plain_art = exporter.export_exam(plain_exam_id, "md", "student")
    assert plain_art.file_path.suffix == ".md"
    assert plain_art.download_name.endswith(".md")
    assert plain_art.media_type.startswith("text/markdown")
    plain_text = plain_art.file_path.read_text(encoding="utf-8")
    assert "天津九年级期中综合测试卷" in plain_text

    # 2. 含手工上传 PNG 配图 -> 打包 .zip 且含 assets/ 相对路径
    with db.connect() as conn:
        conn.execute("DELETE FROM exams WHERE id = ?", (plain_exam_id,))
    img_exam_id = _seed_sample_exam(db, diagram_manager, attach_svg=False, attach_upload_png=True)
    zip_art = exporter.export_exam(img_exam_id, "md", "student")
    assert zip_art.file_path.suffix == ".zip"
    assert zip_art.download_name.endswith(".zip")
    assert zip_art.media_type == "application/zip"

    with zipfile.ZipFile(zip_art.file_path) as zf:
        names = zf.namelist()
        md_files = [n for n in names if n.endswith(".md")]
        asset_files = [n for n in names if n.startswith("assets/") and n.endswith(".png")]
        assert len(md_files) == 1
        assert len(asset_files) == 1
        md_content = zf.read(md_files[0]).decode("utf-8")
        assert "assets/" in md_content
        assert asset_files[0] in md_content


def test_knowledge_guide_exports_all_three_formats(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证 check_toolchain() 真实工具链探测，以及六大板块讲义导出 .md/.docx/.pdf。"""
    _clear_env_vars(monkeypatch)
    _loader, db, diagram_manager, exporter = _build_exporter_env(tmp_path)

    status = exporter.check_toolchain()
    assert status["pandoc"]["available"] is True
    assert status["pandoc"]["path"]
    assert status["pandoc"]["version"]
    assert status["chrome"]["available"] is True
    assert status["chrome"]["path"]
    assert status["chrome"]["version"]
    assert status["katex"]["available"] is True
    assert status["katex"]["path"]

    guide_id = _seed_sample_knowledge_guide(db, diagram_manager, with_image=False)

    md_art = exporter.export_knowledge(guide_id, "md")
    assert md_art.file_path.suffix == ".md"
    md_text = md_art.file_path.read_text(encoding="utf-8")
    assert "```mermaid" in md_text
    assert "一元二次方程求根公式" in md_text
    assert "天津中考常在第 10 题" in md_text

    docx_art = exporter.export_knowledge(guide_id, "docx")
    assert docx_art.file_path.suffix == ".docx"
    with zipfile.ZipFile(docx_art.file_path) as zf:
        xml_text = zf.read("word/document.xml").decode("utf-8")
        assert "<m:oMath" in xml_text
        assert "一元二次方程求根公式" in xml_text
        for raw_key in (
            "difficulty_analysis",
            "breakthrough_method",
            "misconception",
            "correction",
            "page_refs",
        ):
            assert raw_key not in xml_text
        assert "难点剖析" in xml_text
        assert "突破方法" in xml_text
        assert "常见误区" in xml_text
        assert "纠偏指南" in xml_text
        assert "P14" in xml_text

    pdf_art = exporter.export_knowledge(guide_id, "pdf")
    assert pdf_art.file_path.suffix == ".pdf"
    with pymupdf.open(pdf_art.file_path) as pdf_doc:
        assert pdf_doc.page_count >= 1
        pdf_text = "\n".join(page.get_text("text") for page in pdf_doc)
        kg_fonts = {f[3] for page in pdf_doc for f in page.get_fonts()}
    assert "第二十一章 一元二次方程" in pdf_text
    assert "核心知识点" in pdf_text
    assert "天津考情" in pdf_text
    assert "file:///" not in pdf_text
    assert any("KaTeX" in font_name for font_name in kg_fonts)


def test_exporter_warnings_on_unclosed_latex_without_crash(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """当题干含未闭合 LaTeX 定界符时，三格式导出均应正常产出文件并在 warnings 中明确提示。"""
    _clear_env_vars(monkeypatch)
    _loader, db, diagram_manager, exporter = _build_exporter_env(tmp_path)
    exam_id = _seed_sample_exam(db, diagram_manager, attach_svg=False)

    with db.connect() as conn:
        conn.execute(
            "UPDATE exam_questions SET stem_md = ? WHERE id = ?",
            ("未闭合定界符题目 $x^2 + y^2", "q-math-001"),
        )

    for fmt in ("md", "docx", "pdf"):
        art = exporter.export_exam(exam_id, fmt, "student")  # type: ignore[arg-type]
        assert art.file_path.is_file()
        assert art.file_path.stat().st_size > 0
        assert any("未闭合" in w and "第 1 题" in w for w in art.warnings)


def test_exporter_config_guard_and_reference_docx_reuse(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证严格配置加载（拒绝缺配置兜底）、异常输入报错与 reference.docx 幂等复用。"""
    _clear_env_vars(monkeypatch)
    loader, db, diagram_manager, exporter = _build_exporter_env(tmp_path, include_export_config=False)
    exam_id = _seed_sample_exam(db, diagram_manager, attach_svg=False)

    # 未配置 export 节点时导出 PDF 应显式抛出 ExporterError（严禁源码硬编码兜底）
    with pytest.raises(ExporterError, match="katex_asset_dir|export"):
        exporter.export_exam(exam_id, "pdf", "student")

    # 非法格式 / 非法 variant / 不存在的 ID 均应明确报错
    with pytest.raises(ExporterError):
        exporter.export_exam(exam_id, "txt", "student")  # type: ignore[arg-type]
    with pytest.raises(ExporterError):
        exporter.export_exam(exam_id, "md", "parent")  # type: ignore[arg-type]
    with pytest.raises(ExporterError):
        exporter.export_exam("non-existent-exam", "md", "student")
    with pytest.raises(ExporterError):
        exporter.export_knowledge("non-existent-guide", "md")

    # 验证 ensure_reference_docx 初始化与不覆盖已有模板的幂等行为
    status = exporter.check_toolchain()
    pandoc_bin = status["pandoc"]["path"]
    assert pandoc_bin
    ref_path = tmp_path / "custom_ref.docx"
    created = ensure_reference_docx(ref_path, pandoc_bin)
    assert created == ref_path
    assert ref_path.is_file()
    with zipfile.ZipFile(ref_path) as zf:
        assert "word/styles.xml" in zf.namelist()
        assert "zh-CN" in zf.read("word/styles.xml").decode("utf-8")

    # 往模板写入自定义标记文件后再次调用 ensure_reference_docx，应保留用户模板不覆写
    custom_marker = b"USER_CUSTOM_MARKER"
    with zipfile.ZipFile(ref_path, "a") as zf:
        zf.writestr("custom_marker.txt", custom_marker)
    ensure_reference_docx(ref_path, pandoc_bin)
    with zipfile.ZipFile(ref_path) as zf:
        assert zf.read("custom_marker.txt") == custom_marker


def test_multiline_math_block_literal_dollar_and_xss_escaping_in_pdf(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fix Round 1 回归测试：多行块级公式防 <br/> 拆裂、转义 \\$ 防误配对以及 XSS 注入完全转义。"""
    _clear_env_vars(monkeypatch)
    _loader, db, diagram_manager, exporter = _build_exporter_env(tmp_path)
    exam_id = _seed_sample_exam(db, diagram_manager, attach_svg=False)

    multiline_stem = (
        "求解方程组：\n"
        "\\[\n"
        "\\begin{cases}\n"
        "x + y = 5 \\\\\n"
        "x - y = 1\n"
        "\\end{cases}\n"
        "\\]\n"
        "并检验结果。"
    )
    dollar_mix_stem = r"某商品原价 \$100，若降价后满足方程 $x + 1 = 2$，求降价幅度。"
    xss_stem = '计算结果：<script>alert(1)</script><img src=x onerror=alert(2)> 安全校验。'

    # 1. HTML 片段渲染直测
    math_html = render_markdown_for_html(multiline_stem)
    assert math_html.count('<div class="math-block">') == 1
    assert math_html.count("</div>") == 1
    math_block_inner = math_html.split('<div class="math-block">', 1)[1].split("</div>", 1)[0]
    assert "<br/>" not in math_block_inner
    assert "<em>" not in math_block_inner
    assert r"\begin{cases}" in math_block_inner

    dollar_html = render_markdown_for_html(dollar_mix_stem)
    assert '<span class="literal-dollar">$</span>100' in dollar_html
    assert "$x + 1 = 2$" in dollar_html

    xss_html = render_markdown_for_html(xss_stem)
    assert "<script>" not in xss_html
    assert "<img " not in xss_html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in xss_html
    assert "&lt;img src=x onerror=alert(2)&gt;" in xss_html

    # 2. 真实 Chrome 渲染 PDF 端到端校验
    with db.connect() as conn:
        conn.execute(
            "UPDATE exam_questions SET stem_md = ? WHERE id = ?",
            (multiline_stem, "q-math-001"),
        )
        conn.execute(
            "UPDATE exam_questions SET stem_md = ? WHERE id = ?",
            (dollar_mix_stem, "q-listen-002"),
        )
        conn.execute(
            "UPDATE exam_questions SET stem_md = ? WHERE id = ?",
            (xss_stem, "q-essay-004"),
        )

    pdf_art = exporter.export_exam(exam_id, "pdf", "student")
    assert pdf_art.file_path.is_file()
    with pymupdf.open(pdf_art.file_path) as pdf_doc:
        assert pdf_doc.page_count >= 1
        pdf_text = "\n".join(page.get_text("text") for page in pdf_doc)
        fonts = {f[3] for page in pdf_doc for f in page.get_fonts()}

    assert "$$" not in pdf_text
    assert r"\begin{cases}" not in pdf_text
    assert "$100" in pdf_text
    assert "$x + 1 = 2$" not in pdf_text
    assert "<script>alert(1)</script>" in pdf_text
    assert any("KaTeX" in font_name for font_name in fonts)


def test_grouped_subquestion_needs_manual_image_placeholder_in_html_and_pdf(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """回归测试：材料题组子题标记 needs_manual_image 时，HTML 与 PDF 学生卷/教师卷均正确渲染占位且不泄题。"""
    from app.exporter.markdown_exporter import build_exam_export_data, require_katex_asset_dir
    from app.exporter.pdf_exporter import _TEMPLATES_DIR, _create_jinja_env, _prepare_exam_html_context

    _clear_env_vars(monkeypatch)
    loader, db, diagram_manager, exporter = _build_exporter_env(tmp_path)
    exam_id = _seed_sample_exam(db, diagram_manager, attach_svg=False)

    subq_hint = "SECRET_SUBQ_FIGURE_HINT：请绘制校园图书馆二层平面方位示意图"
    with db.connect() as conn:
        conn.execute(
            """
            UPDATE exam_questions
            SET figure_status = 'needs_manual_image', figure_hint = ?
            WHERE id = ?
            """,
            (subq_hint, "q-listen-002"),
        )

    settings = loader.load()
    katex_uri = require_katex_asset_dir(settings, loader.config_path).resolve().as_uri().rstrip("/")
    env = _create_jinja_env()
    template = env.get_template("exam_a4.html")
    print_css = (_TEMPLATES_DIR / "print_base.css").read_text(encoding="utf-8")

    # 1. HTML 渲染层校验（学生卷留白占位，教师卷展示 figure_hint）
    stu_data, _ = build_exam_export_data(db, exam_id, "student")
    stu_html = template.render(
        exam=_prepare_exam_html_context(stu_data, short_answer_lines=6, essay_lines=14),
        katex_base_uri=katex_uri,
        print_css=print_css,
    )
    assert 'class="manual-figure-placeholder"' in stu_html
    assert "【此处预留配图位置】" in stu_html
    assert subq_hint not in stu_html
    assert "待补充配图说明" not in stu_html
    assert "SECRET_ANSWER" not in stu_html
    assert "SECRET_LISTENING_TEXT" not in stu_html

    tea_data, _ = build_exam_export_data(db, exam_id, "teacher")
    tea_html = template.render(
        exam=_prepare_exam_html_context(tea_data, short_answer_lines=0, essay_lines=0),
        katex_base_uri=katex_uri,
        print_css=print_css,
    )
    assert 'class="manual-figure-placeholder"' in tea_html
    assert f"【待补充配图说明】{subq_hint}" in tea_html

    # 2. 真实 Chrome 导出 PDF 校验
    stu_pdf = exporter.export_exam(exam_id, "pdf", "student")
    with pymupdf.open(stu_pdf.file_path) as pdf_doc:
        stu_pdf_text = "\n".join(page.get_text("text") for page in pdf_doc)
    assert "【此处预留配图位置】" in stu_pdf_text
    assert subq_hint not in stu_pdf_text
    assert "待补充配图说明" not in stu_pdf_text
    assert "SECRET_ANSWER" not in stu_pdf_text
    assert "SECRET_LISTENING_TEXT" not in stu_pdf_text

    tea_pdf = exporter.export_exam(exam_id, "pdf", "teacher")
    with pymupdf.open(tea_pdf.file_path) as pdf_doc:
        tea_pdf_text = "\n".join(page.get_text("text") for page in pdf_doc)
    assert "【待补充配图说明】" in tea_pdf_text
    assert subq_hint in tea_pdf_text
