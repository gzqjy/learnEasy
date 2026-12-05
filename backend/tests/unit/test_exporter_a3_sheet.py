"""Task P2-5 单元测试：A3 横向双栏试卷排版与配套标准化答题卡 PDF 导出（TDD）。"""

from __future__ import annotations

import json
import os
import uuid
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
from app.exporter import DocumentExporter, ExportArtifact, ExporterError, PdfExporter
from app.exporter.markdown_exporter import build_exam_export_data, require_figures_dir
from app.tianjin import BlueprintSection, ExamBlueprint

_REPO_ROOT = Path(__file__).resolve().parents[3]
_REAL_KATEX_DIR = _REPO_ROOT / "backend" / "app" / "exporter" / "static" / "katex"


def _clear_env_vars(monkeypatch: pytest.MonkeyPatch) -> None:
    """清理测试环境中的 LEARNEASY_* 变量，避免外部环境覆写干扰。"""
    for key in list(os.environ.keys()):
        if key.startswith("LEARNEASY_"):
            monkeypatch.delenv(key, raising=False)


def _build_png_bytes() -> bytes:
    """使用 PyMuPDF 渲染一张合法清晰的 PNG 测试配图，用于模拟 pdf_crop / script 位图资产。"""
    svg = (
        b'<svg xmlns="http://www.w3.org/2000/svg" width="180" height="110" viewBox="0 0 180 110">'
        b'<rect x="6" y="6" width="168" height="98" fill="#f8fafc" stroke="#1e293b" stroke-width="2"/>'
        b'<path d="M 20 85 Q 90 15 160 85" fill="none" stroke="#2563eb" stroke-width="3"/>'
        b'<circle cx="90" cy="50" r="5" fill="#dc2626"/>'
        b"</svg>"
    )
    doc = pymupdf.open(stream=svg, filetype="svg")
    try:
        pix = doc[0].get_pixmap(dpi=150, alpha=False)
        return pix.tobytes("png")
    finally:
        doc.close()


def _build_exporter_env(
    tmp_path: Path,
    *,
    include_export_config: bool = True,
) -> tuple[ConfigLoader, DatabaseManager, DiagramManager, DocumentExporter]:
    """构建测试配置、数据库、配图管理器与文档导出器实例（全部路径通过配置文件注入）。"""
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "learneasy_p2_5.db"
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
            "blank_lines_essay": 12,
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


def _seed_comprehensive_exam(
    db: DatabaseManager,
    data_dir: Path,
    *,
    single_choice_count: int = 4,
) -> str:
    """构造覆盖单选、英语听力题组、填空、解答（含 script SVG 与 pdf_crop PNG）及写作题的完整试卷。"""
    exam_id = f"exam-p25-{uuid.uuid4().hex[:8]}"
    group_id = f"grp-listen-{uuid.uuid4().hex[:8]}"

    sections_bp = [
        BlueprintSection(
            title="一、数学基础选择题",
            question_type="single_choice",
            count=single_choice_count,
            score_per_question=3.0,
            instructions="在每小题给出的四个选项中，只有一项是符合题目要求的。",
        ),
        BlueprintSection(
            title="二、英语听力理解",
            question_type="listening_choice",
            count=1,
            section_total_score=6.0,
            is_grouped=True,
            is_listening=True,
            sub_question_count_per_group=2,
            instructions="听下面一段对话，回答后续小题。",
        ),
        BlueprintSection(
            title="三、填空题",
            question_type="fill_blank",
            count=2,
            score_per_question=4.0,
            instructions="请将答案直接填写在横线上。",
        ),
        BlueprintSection(
            title="四、综合解答题",
            question_type="short_answer",
            count=1,
            score_per_question=12.0,
            instructions="解答应写出文字说明、演算步骤或证明过程。",
        ),
        BlueprintSection(
            title="五、书面表达（写作题）",
            question_type="writing",
            count=1,
            score_per_question=15.0,
            instructions="根据所给提示完成一篇短文。",
        ),
    ]
    total_score = single_choice_count * 3.0 + 6.0 + 8.0 + 12.0 + 15.0
    blueprint = ExamBlueprint(
        id="bp_p25_test",
        name="A3 双栏与答题卡测试蓝图",
        stage="junior",
        subject="数学与英语综合",
        exam_type="final",
        total_score=total_score,
        duration_minutes=100,
        difficulty_ratio={"easy": 0.4, "medium": 0.4, "hard": 0.2},
        sections=sections_bp,
    )

    spec_table: list[dict[str, Any]] = []
    questions_rows: list[tuple[Any, ...]] = []
    q_no = 1

    for idx in range(single_choice_count):
        qid = f"q-sc-{q_no}-{uuid.uuid4().hex[:6]}"
        spec_table.append(
            {
                "item_no": str(q_no),
                "section_index": 0,
                "section_title": "一、数学基础选择题",
                "question_type": "single_choice",
                "is_grouped": False,
                "is_listening": False,
                "sub_question_count": 1,
                "score": 3.0,
                "difficulty": "easy",
                "textbook_id": "tb-1",
                "unit_id": "u-1",
                "knowledge_point": f"基础概念考查 {q_no}",
                "ability_level": "理解应用",
                "allow_figure": False,
            }
        )
        questions_rows.append(
            (
                qid,
                exam_id,
                None,
                0,
                "一、数学基础选择题",
                q_no,
                "single_choice",
                3.0,
                "easy",
                json.dumps([f"SECRET_TAG_SC_{q_no}"], ensure_ascii=False),
                rf"第 {q_no} 题：若方程 $x^2 - {q_no + 1}x + {q_no} = 0$ 的一个根为 $1$，则另一根的值为（ ）。",
                json.dumps(
                    [f"A. {q_no}", f"B. {q_no + 1}", f"C. {q_no + 2}", "D. 0"],
                    ensure_ascii=False,
                ),
                f"SECRET_ANSWER: A (第 {q_no} 题)",
                rf"SECRET_ANALYSIS: 由韦达定理 $x_1 x_2 = {q_no}$ 得另一根为 {q_no}。",
                f"SECRET_RUBRIC: 选对得 3 分，第 {q_no} 题不扣分。",
                "none",
                "",
                idx,
            )
        )
        q_no += 1

    # 英语听力题组（2道子选择题）
    l_start = q_no
    l_end = q_no + 1
    spec_table.append(
        {
            "item_no": f"{l_start}-{l_end}",
            "section_index": 1,
            "section_title": "二、英语听力理解",
            "question_type": "listening_choice",
            "is_grouped": True,
            "is_listening": True,
            "sub_question_count": 2,
            "score": 6.0,
            "difficulty": "medium",
            "textbook_id": "tb-1",
            "unit_id": "u-1",
            "knowledge_point": "校园场景听力信息提取",
            "ability_level": "听力理解",
            "allow_figure": False,
        }
    )
    for sub_idx, (stem, opts, ans_letter) in enumerate(
        [
            (
                "Where will the students meet this afternoon?",
                ["A. At the school gate.", "B. In the science lab.", "C. In the library.", "D. On the playground."],
                "C",
            ),
            (
                "What time does the reading club begin?",
                ["A. At 3:30 p.m.", "B. At 4:00 p.m.", "C. At 4:30 p.m.", "D. At 5:00 p.m."],
                "B",
            ),
        ]
    ):
        qid = f"q-listen-{q_no}-{uuid.uuid4().hex[:6]}"
        questions_rows.append(
            (
                qid,
                exam_id,
                group_id,
                1,
                "二、英语听力理解",
                q_no,
                "listening_choice",
                3.0,
                "medium",
                json.dumps(["SECRET_TAG_LISTEN"], ensure_ascii=False),
                stem,
                json.dumps(opts, ensure_ascii=False),
                f"SECRET_ANSWER: {ans_letter} (听力第 {q_no} 题)",
                "SECRET_ANALYSIS: 听对话关键词定位地点与时间。",
                "SECRET_RUBRIC: 每小题 3 分。",
                "needs_manual_image" if sub_idx == 1 else "none",
                "SECRET_FIGURE_HINT: 请绘制校园阅读俱乐部海报示意图" if sub_idx == 1 else "",
                sub_idx,
            )
        )
        q_no += 1

    # 填空题（2题）
    fill_ids: list[str] = []
    for f_idx in range(2):
        qid = f"q-fill-{q_no}-{uuid.uuid4().hex[:6]}"
        fill_ids.append(qid)
        spec_table.append(
            {
                "item_no": str(q_no),
                "section_index": 2,
                "section_title": "三、填空题",
                "question_type": "fill_blank",
                "is_grouped": False,
                "is_listening": False,
                "sub_question_count": 1,
                "score": 4.0,
                "difficulty": "medium",
                "textbook_id": "tb-1",
                "unit_id": "u-1",
                "knowledge_point": "函数与代数化简",
                "ability_level": "运算求解",
                "allow_figure": False,
            }
        )
        questions_rows.append(
            (
                qid,
                exam_id,
                None,
                2,
                "三、填空题",
                q_no,
                "fill_blank",
                4.0,
                "medium",
                json.dumps(["SECRET_TAG_FILL"], ensure_ascii=False),
                rf"计算定式根值：已知 $a = {f_idx + 2}$，则 $\sqrt{{a^2 + 5}}$ 的平方值为 ________ 。",
                json.dumps([], ensure_ascii=False),
                f"SECRET_ANSWER: {(f_idx + 2) ** 2 + 5}",
                "SECRET_ANALYSIS: 平方根的平方等于被开方数。",
                "SECRET_RUBRIC: 填对得 4 分，其余 0 分。",
                "none",
                "",
                f_idx,
            )
        )
        q_no += 1

    # 主观解答题（1题，附带 script SVG 与 pdf_crop PNG 两种配图）
    short_qid = f"q-short-{q_no}-{uuid.uuid4().hex[:6]}"
    spec_table.append(
        {
            "item_no": str(q_no),
            "section_index": 3,
            "section_title": "四、综合解答题",
            "question_type": "short_answer",
            "is_grouped": False,
            "is_listening": False,
            "sub_question_count": 1,
            "score": 12.0,
            "difficulty": "hard",
            "textbook_id": "tb-1",
            "unit_id": "u-1",
            "knowledge_point": "二次函数图像与求根",
            "ability_level": "综合探究",
            "allow_figure": True,
        }
    )
    questions_rows.append(
        (
            short_qid,
            exam_id,
            None,
            3,
            "四、综合解答题",
            q_no,
            "short_answer",
            12.0,
            "hard",
            json.dumps(["SECRET_TAG_SHORT"], ensure_ascii=False),
            r"如图，已知抛物线 \[y = x^2 - 2x - 3\] 与坐标轴交于 $A, B, C$ 三点，求该抛物线的顶点坐标及面积。",
            json.dumps([], ensure_ascii=False),
            r"SECRET_ANSWER: 顶点坐标为 $(1, -4)$，三角形面积为 $6$。",
            r"SECRET_ANALYSIS: 配方 $y = (x-1)^2 - 4$，令 $y=0$ 得 $x_1=-1, x_2=3$。",
            "SECRET_RUBRIC: 求顶点 6 分，求面积 6 分。",
            "svg_generated",
            "",
            0,
        )
    )
    q_no += 1

    # 写作题（1题）
    writing_qid = f"q-writing-{q_no}-{uuid.uuid4().hex[:6]}"
    spec_table.append(
        {
            "item_no": str(q_no),
            "section_index": 4,
            "section_title": "五、书面表达（写作题）",
            "question_type": "writing",
            "is_grouped": False,
            "is_listening": False,
            "sub_question_count": 1,
            "score": 15.0,
            "difficulty": "medium",
            "textbook_id": "tb-1",
            "unit_id": "u-1",
            "knowledge_point": "英文书信写作",
            "ability_level": "书面表达",
            "allow_figure": False,
        }
    )
    questions_rows.append(
        (
            writing_qid,
            exam_id,
            None,
            4,
            "五、书面表达（写作题）",
            q_no,
            "writing",
            15.0,
            "medium",
            json.dumps(["SECRET_TAG_WRITING"], ensure_ascii=False),
            "请以“My Study Plan”为题写一篇不少于 80 词的英语短文，介绍你的学习规划。",
            json.dumps([], ensure_ascii=False),
            "SECRET_ANSWER: 参考范文略（包含时间规划与具体方法）。",
            "SECRET_ANALYSIS: 要点齐全，语言流畅，时态正确。",
            "SECRET_RUBRIC: 内容 8 分，语言 5 分，结构 2 分。",
            "none",
            "",
            0,
        )
    )

    figures_dir = data_dir / "figures"
    figures_dir.mkdir(parents=True, exist_ok=True)
    crop_png_path = figures_dir / f"crop_{uuid.uuid4().hex[:8]}.png"
    crop_png_path.write_bytes(_build_png_bytes())

    script_svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="160" height="100" viewBox="0 0 160 100">'
        '<line x1="10" y1="80" x2="150" y2="80" stroke="#334155" stroke-width="2"/>'
        '<path d="M 25 20 Q 80 95 135 20" fill="none" stroke="#2563eb" stroke-width="2.5"/>'
        "</svg>"
    )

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
                "天津九年级期末全真模拟试卷",
                "junior",
                "九年级",
                "数学与英语",
                "final",
                blueprint.model_dump_json(),
                json.dumps(spec_table, ensure_ascii=False),
                total_score,
                100,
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
                "长对话材料",
                f"听下面一段较长对话，回答第 {l_start} 至第 {l_end} 小题。",
                "SECRET_LISTENING_TEXT: Boy: Let's meet in the library at 4:00 p.m. for the reading club.",
            ),
        )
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
        # 挂接 script SVG 与 pdf_crop PNG 两种高阶配图资产
        conn.execute(
            """
            INSERT INTO figure_assets (
                id, owner_type, owner_id, source_type, file_path,
                svg_content, caption, width_percent, crop_meta_json
            ) VALUES (?, 'question', ?, 'script', '', ?, ?, 55, '{}')
            """,
            (f"fig-script-{uuid.uuid4().hex[:8]}", short_qid, script_svg, "函数脚本矢量图"),
        )
        conn.execute(
            """
            INSERT INTO figure_assets (
                id, owner_type, owner_id, source_type, file_path,
                svg_content, caption, width_percent, crop_meta_json
            ) VALUES (?, 'question', ?, 'pdf_crop', ?, '', ?, 50, '{}')
            """,
            (f"fig-crop-{uuid.uuid4().hex[:8]}", short_qid, str(crop_png_path), "教材框选配图"),
        )

    return exam_id


def test_a3_double_column_and_answer_sheet_pdf_dimensions_and_isolation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review Focus #4：真实 Chrome 验证 A3 横向双栏尺寸/防泄题与配套 A4 答题卡结构/绝对防泄题。"""
    _clear_env_vars(monkeypatch)
    loader, db, _diagram_manager, exporter = _build_exporter_env(tmp_path)
    data_dir = Path(loader.load().paths.data_dir)
    exam_id = _seed_comprehensive_exam(db, data_dir, single_choice_count=4)

    forbidden_tokens = (
        "SECRET_LISTENING_TEXT",
        "SECRET_ANSWER",
        "SECRET_ANALYSIS",
        "SECRET_RUBRIC",
        "SECRET_FIGURE_HINT",
        "SECRET_TAG_SC_1",
        "SECRET_TAG_LISTEN",
    )

    # 1. A3 横向双栏学生卷
    stu_a3 = exporter.export_exam(exam_id, "pdf", "student", layout="a3_double")
    assert isinstance(stu_a3, ExportArtifact)
    assert stu_a3.file_path.is_file()
    assert stu_a3.file_path.suffix == ".pdf"
    assert stu_a3.warnings == []

    with pymupdf.open(stu_a3.file_path) as doc:
        assert doc.page_count >= 1
        for page in doc:
            rect = page.rect
            assert rect.width > rect.height, f"A3 横向应满足宽大于高，实测: {rect.width}x{rect.height}"
            assert 1170.0 <= rect.width <= 1210.0, f"A3 横向宽度越界: {rect.width}"
            assert 825.0 <= rect.height <= 860.0, f"A3 横向高度越界: {rect.height}"
        stu_text = "\n".join(page.get_text("text") for page in doc)
        stu_fonts = {f[3] for page in doc for f in page.get_fonts()}
        first_page_images = sum(len(p.get_images()) for p in doc)
        # 验证 A3 双栏确实在左右半区分别排布正文题块（绝非单栏退化）
        page0_width = doc[0].rect.width
        page0_blocks = [
            b for b in doc[0].get_text("blocks")
            if isinstance(b[4], str) and b[1] > 120 and b[4].strip()
        ]
        assert any(b[0] < page0_width * 0.40 for b in page0_blocks), "A3 首页左栏缺少正文文本块"
        assert any(b[0] > page0_width * 0.50 for b in page0_blocks), "A3 首页右栏缺少正文文本块"

    assert "天津九年级期末全真模拟试卷" in stu_text
    assert "密" in stu_text and "封" in stu_text
    assert "Where will the students meet this afternoon?" in stu_text
    assert "【此处预留配图位置】" in stu_text
    assert "函数脚本矢量图" in stu_text
    assert "教材框选配图" in stu_text
    assert "file:///" not in stu_text
    assert r"\frac" not in stu_text
    assert any("KaTeX" in name for name in stu_fonts)
    assert first_page_images >= 1
    for secret in forbidden_tokens:
        assert secret not in stu_text

    # 2. A3 横向双栏教师答案解析卷
    tea_a3 = exporter.export_exam(exam_id, "pdf", "teacher", layout="a3_double")
    assert tea_a3.file_path.is_file()
    with pymupdf.open(tea_a3.file_path) as doc:
        assert doc.page_count >= 1
        for page in doc:
            rect = page.rect
            assert 1170.0 <= rect.width <= 1210.0
            assert 825.0 <= rect.height <= 860.0
        tea_text = "\n".join(page.get_text("text") for page in doc)

    for expected_secret in (
        "SECRET_LISTENING_TEXT",
        "SECRET_ANSWER",
        "SECRET_ANALYSIS",
        "SECRET_RUBRIC",
        "SECRET_FIGURE_HINT",
    ):
        assert expected_secret in tea_text

    # 3. 配套 A4 纵向标准答题卡（默认 layout="a4" 与显式传参均可）
    sheet_art = exporter.export_exam(exam_id, "pdf", "answer_sheet", layout="a4")
    assert sheet_art.file_path.is_file()
    assert sheet_art.file_path.suffix == ".pdf"

    with pymupdf.open(sheet_art.file_path) as doc:
        assert doc.page_count >= 1
        for page in doc:
            rect = page.rect
            assert rect.height > rect.width, f"答题卡应为 A4 纵向，实测: {rect.width}x{rect.height}"
            assert 580.0 <= rect.width <= 610.0, f"A4 宽度越界: {rect.width}"
            assert 825.0 <= rect.height <= 860.0, f"A4 高度越界: {rect.height}"
        sheet_text = "\n".join(page.get_text("text") for page in doc)

    # 验证准考证号填涂格、注意事项、客观题 [A][B][C][D] 与各类题号存在
    assert "准考证号" in sheet_text
    assert "注意事项" in sheet_text
    assert "[A]" in sheet_text and "[B]" in sheet_text and "[C]" in sheet_text and "[D]" in sheet_text
    for digit in ("0", "1", "2", "3", "4", "5", "6", "7", "8", "9"):
        assert f"[{digit}]" in sheet_text or digit in sheet_text
    # 题号 1~10 均应在答题卡中出现（4单选 + 2听力 + 2填空 + 1解答 + 1写作 = 10 题）
    for qn in range(1, 11):
        assert str(qn) in sheet_text

    # 答题卡严禁泄题，且不应出现题干文本与答案解析
    for secret in forbidden_tokens:
        assert secret not in sheet_text
    assert "Where will the students meet this afternoon?" not in sheet_text
    assert "双向细目表" not in sheet_text


def test_invalid_layout_or_answer_sheet_non_pdf_rejected(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """校验不支持的格式/版式/答题卡组合必须抛出清晰中文 ExporterError。"""
    _clear_env_vars(monkeypatch)
    loader, db, _diagram_manager, exporter = _build_exporter_env(tmp_path)
    data_dir = Path(loader.load().paths.data_dir)
    exam_id = _seed_comprehensive_exam(db, data_dir, single_choice_count=2)

    with pytest.raises(ExporterError, match="PDF|pdf"):
        exporter.export_exam(exam_id, "docx", "student", layout="a3_double")

    with pytest.raises(ExporterError, match="PDF|pdf"):
        exporter.export_exam(exam_id, "md", "student", layout="a3_double")

    with pytest.raises(ExporterError, match="PDF|pdf"):
        exporter.export_exam(exam_id, "docx", "answer_sheet")

    with pytest.raises(ExporterError, match="PDF|pdf"):
        exporter.export_exam(exam_id, "md", "answer_sheet")

    with pytest.raises(ExporterError, match="A4|a4"):
        exporter.export_exam(exam_id, "pdf", "answer_sheet", layout="a3_double")

    with pytest.raises(ExporterError, match="版式|layout"):
        exporter.export_exam(exam_id, "pdf", "student", layout="b5")  # type: ignore[arg-type]


def test_answer_sheet_five_group_matrix_and_pdf_exporter_api(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证选择题 5 题一组填涂矩阵分组逻辑、PdfExporter 类接口与配图 source_type 兼容。"""
    _clear_env_vars(monkeypatch)
    loader, db, _diagram_manager, _exporter = _build_exporter_env(tmp_path)
    data_dir = Path(loader.load().paths.data_dir)
    # 5 道单选 + 2 道听力子单选 = 7 道客观选择题（应分为 5 题 + 2 题两组）
    exam_id = _seed_comprehensive_exam(db, data_dir, single_choice_count=5)

    allowed_figures_dir = require_figures_dir(loader.load(), loader.config_path)
    exam_data, warnings = build_exam_export_data(
        db, exam_id, "answer_sheet", allowed_figures_dir=allowed_figures_dir
    )
    assert warnings == []
    assert exam_data["is_teacher"] is False
    assert exam_data["variant"] == "answer_sheet"

    # 检验答题卡上下文构造：7 道客观选择题按 5 题一组划分为 [5 题, 2 题] 两个矩阵包，且客观/填空/主观区块齐全
    from app.exporter.pdf_exporter import _prepare_answer_sheet_html_context

    sheet_ctx = _prepare_answer_sheet_html_context(exam_data, short_answer_lines=6, essay_lines=12)
    obj_blocks = [b for b in sheet_ctx["blocks"] if b["kind"] == "objective"]
    fill_blocks = [b for b in sheet_ctx["blocks"] if b["kind"] == "fill_blank"]
    subj_blocks = [b for b in sheet_ctx["blocks"] if b["kind"] == "subjective"]
    assert len(obj_blocks) == 1
    assert [len(pack) for pack in obj_blocks[0]["groups_of_5"]] == [5, 2]
    assert len(fill_blocks) == 1
    assert len(fill_blocks[0]["questions"]) == 2
    assert len(subj_blocks) == 2
    assert subj_blocks[0]["questions"][0]["is_essay"] is False
    assert subj_blocks[1]["questions"][0]["is_essay"] is True
    assert subj_blocks[1]["questions"][0]["box_min_height_px"] > subj_blocks[0]["questions"][0]["box_min_height_px"]

    # 测试 PdfExporter 显式调用接口（直接接收 exam_data 与 output_dir）
    pdf_exporter = PdfExporter(loader)
    custom_out_dir = tmp_path / "custom_pdf_out"
    custom_out_dir.mkdir(parents=True, exist_ok=True)
    sheet_art = pdf_exporter.export_exam(
        exam_data,
        custom_out_dir,
        layout="a4",
        variant="answer_sheet",
    )
    assert sheet_art.file_path.parent == custom_out_dir.resolve()
    assert sheet_art.file_path.is_file()
    with pymupdf.open(sheet_art.file_path) as doc:
        assert doc.page_count >= 1
        text = "\n".join(p.get_text("text") for p in doc)
    assert "SECRET_ANSWER" not in text
    assert "SECRET_LISTENING_TEXT" not in text
    for qn in range(1, 12):
        assert str(qn) in text


def test_pdf_crop_and_script_figures_in_md_and_docx_export(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Important #3(1)：验证 pdf_crop PNG 与 script SVG / PNG 配图在 md(.zip)、docx 与 a3_double pdf 均正确嵌入。"""
    _clear_env_vars(monkeypatch)
    loader, db, _diagram_manager, exporter = _build_exporter_env(tmp_path)
    data_dir = Path(loader.load().paths.data_dir)
    exam_id = _seed_comprehensive_exam(db, data_dir, single_choice_count=2)

    # 再向第 7 题（解答题）额外挂接一张 source_type='script' 的 PNG 位图，完整覆盖 3 种高阶来源
    with db.connect() as conn:
        short_row = conn.execute(
            "SELECT id FROM exam_questions WHERE exam_id = ? AND question_type = 'short_answer'",
            (exam_id,),
        ).fetchone()
        assert short_row is not None
        short_qid = str(short_row["id"])
        figures_dir = data_dir / "figures"
        script_png_path = figures_dir / f"script_{uuid.uuid4().hex[:8]}.png"
        script_png_path.write_bytes(_build_png_bytes())
        conn.execute(
            """
            INSERT INTO figure_assets (
                id, owner_type, owner_id, source_type, file_path,
                svg_content, caption, width_percent, crop_meta_json
            ) VALUES (?, 'question', ?, 'script', ?, '', ?, 45, '{}')
            """,
            (f"fig-script-png-{uuid.uuid4().hex[:8]}", short_qid, str(script_png_path), "脚本渲染位图"),
        )

    # 1. Markdown ZIP 打包（含 1 个 .svg + 2 个 .png）
    md_art = exporter.export_exam(exam_id, "md", "student")
    assert md_art.warnings == []
    assert md_art.file_path.suffix == ".zip"
    with zipfile.ZipFile(md_art.file_path) as zf:
        names = zf.namelist()
        svg_assets = [n for n in names if n.startswith("assets/") and n.endswith(".svg")]
        png_assets = [n for n in names if n.startswith("assets/") and n.endswith(".png")]
        md_files = [n for n in names if n.endswith(".md")]
        assert len(svg_assets) == 1
        assert len(png_assets) == 2
        assert len(md_files) == 1
        md_body = zf.read(md_files[0]).decode("utf-8")
        assert "函数脚本矢量图" in md_body
        assert "教材框选配图" in md_body
        assert "脚本渲染位图" in md_body

    # 2. Pandoc Word (.docx)（script SVG 经消毒转高清 PNG，与 pdf_crop PNG、script PNG 一同嵌入）
    docx_art = exporter.export_exam(exam_id, "docx", "student")
    assert docx_art.warnings == []
    assert docx_art.file_path.suffix == ".docx"
    with zipfile.ZipFile(docx_art.file_path) as zf:
        media_pngs = [n for n in zf.namelist() if n.startswith("word/media/") and n.endswith(".png")]
        assert len(media_pngs) == 3

    # 3. A3 双栏 PDF（三张图注与位图均成功渲染）
    a3_art = exporter.export_exam(exam_id, "pdf", "student", layout="a3_double")
    assert a3_art.warnings == []
    with pymupdf.open(a3_art.file_path) as doc:
        a3_text = "\n".join(p.get_text("text") for p in doc)
    assert "函数脚本矢量图" in a3_text
    assert "教材框选配图" in a3_text
    assert "脚本渲染位图" in a3_text


def test_security_redteam_unsanitized_svg_and_path_traversal_blocked(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Important #3(2)：安全红队测试——直接传入恶意未消毒 SVG、目录越界路径与伪装后缀文件均须拦截。"""
    from app.exporter.docx_exporter import _materialize_docx_image

    _clear_env_vars(monkeypatch)
    loader, db, _diagram_manager, exporter = _build_exporter_env(tmp_path)
    data_dir = Path(loader.load().paths.data_dir)
    figures_dir = data_dir / "figures"
    figures_dir.mkdir(parents=True, exist_ok=True)
    exam_id = _seed_comprehensive_exam(db, data_dir, single_choice_count=1)

    # 构造 3 类本地敏感越界/伪装文件
    outside_secret = tmp_path / "outside_secret.txt"
    outside_secret.write_text("TOP_SECRET_OUTSIDE_TEXT", encoding="utf-8")

    outside_png = tmp_path / "outside_real.png"
    outside_png.write_bytes(_build_png_bytes())

    symlink_escape = figures_dir / "symlink_escape.png"
    symlink_escape.symlink_to(outside_png)

    disguised_png = figures_dir / "disguised_secret.png"
    disguised_png.write_text("TOP_SECRET_DISGUISED_JSON_PAYLOAD", encoding="utf-8")

    xss_svg = '<svg xmlns="http://www.w3.org/2000/svg" width="80" height="40"><script>alert(1)</script><rect width="10" height="10" onload="alert(2)"/></svg>'
    xxe_svg = '<!DOCTYPE svg [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><svg xmlns="http://www.w3.org/2000/svg"><text>&xxe;</text></svg>'

    # 先直接检验 _prepare_html_figures 对含 XSS 的 SVG 执行 DOM 白名单剥离，对 XXE SVG 直接丢弃并写告警
    from app.exporter.pdf_exporter import _prepare_html_figures

    unit_warnings: list[str] = []
    sanitized_figs = _prepare_html_figures(
        [
            {"id": "xss-svg", "source_type": "script", "file_path": "", "svg_content": xss_svg, "caption": "XSS_STRIPPED", "width_percent": 40},
            {"id": "xxe-svg", "source_type": "svg", "file_path": "", "svg_content": xxe_svg, "caption": "XXE_DROPPED", "width_percent": 40},
        ],
        allowed_figures_dir=require_figures_dir(loader.load(), loader.config_path),
        context_label="红队单元",
        warnings=unit_warnings,
    )
    assert len(sanitized_figs) == 1
    assert "<script" not in sanitized_figs[0]["svg_content"]
    assert "onload" not in sanitized_figs[0]["svg_content"]
    assert "alert(" not in sanitized_figs[0]["svg_content"]
    assert len(unit_warnings) == 1 and "XXE" in unit_warnings[0]

    # 1. 直接绕过 build_exam_export_data 调 PdfExporter.export_exam 注入未消毒 SVG、越界/软链路径与伪装文件
    allowed_dir = require_figures_dir(loader.load(), loader.config_path)
    clean_exam_data, _ = build_exam_export_data(
        db, exam_id, "student", allowed_figures_dir=allowed_dir
    )
    dirty_exam_data = json.loads(json.dumps(clean_exam_data))
    dirty_exam_data["sections"][0]["items"][0]["question"]["figure_assets"] = [
        {
            "id": "evil-xss-svg",
            "source_type": "svg",
            "file_path": "",
            "svg_content": xss_svg,
            "caption": "XSS_SVG_CAPTION",
            "width_percent": 50,
        },
        {
            "id": "evil-xxe-script-svg",
            "source_type": "script",
            "file_path": "",
            "svg_content": xxe_svg,
            "caption": "XXE_SCRIPT_CAPTION",
            "width_percent": 50,
        },
        {
            "id": "evil-outside-txt",
            "source_type": "upload",
            "file_path": str(outside_secret),
            "svg_content": "",
            "caption": "OUTSIDE_TXT_CAPTION",
            "width_percent": 50,
        },
        {
            "id": "evil-traversal-png",
            "source_type": "pdf_crop",
            "file_path": str(figures_dir / ".." / "outside_real.png"),
            "svg_content": "",
            "caption": "TRAVERSAL_PNG_CAPTION",
            "width_percent": 50,
        },
        {
            "id": "evil-symlink-png",
            "source_type": "upload",
            "file_path": str(symlink_escape),
            "svg_content": "",
            "caption": "SYMLINK_PNG_CAPTION",
            "width_percent": 50,
        },
        {
            "id": "evil-disguised-png",
            "source_type": "upload",
            "file_path": str(disguised_png),
            "svg_content": "",
            "caption": "DISGUISED_PNG_CAPTION",
            "width_percent": 50,
        },
    ]

    pdf_exporter = PdfExporter(loader)
    red_pdf = pdf_exporter.export_exam(
        dirty_exam_data,
        tmp_path / "redteam_pdf_out",
        layout="a3_double",
        variant="student",
    )
    # 1 条 XXE SVG + 4 条越界/符号链接/魔数拦截 = 至少 5 条拦截告警
    assert len(red_pdf.warnings) >= 5
    with pymupdf.open(red_pdf.file_path) as doc:
        red_pdf_text = "\n".join(p.get_text("text") for p in doc)
    for blocked_token in (
        "XXE_SCRIPT_CAPTION",
        "OUTSIDE_TXT_CAPTION",
        "TRAVERSAL_PNG_CAPTION",
        "SYMLINK_PNG_CAPTION",
        "DISGUISED_PNG_CAPTION",
        "alert(1)",
        "alert(2)",
        "TOP_SECRET",
    ):
        assert blocked_token not in red_pdf_text

    # 2. 直接测试 docx_exporter._materialize_docx_image 对 XSS 剥离、XXE 拦截及越界/软链/伪装拦截
    docx_work = tmp_path / "docx_redteam_work"
    docx_work.mkdir(parents=True, exist_ok=True)
    docx_warnings: list[str] = []
    # 含 XSS 的 SVG 经二次消毒后允许安全转 PNG；其余 XXE 与非法路径全部返回 None
    xss_res = _materialize_docx_image(
        dirty_exam_data["sections"][0]["items"][0]["question"]["figure_assets"][0],
        docx_work,
        1,
        docx_warnings,
        allowed_figures_dir=allowed_dir,
        context_label="红队测验",
    )
    assert xss_res is not None
    for bad_fig in dirty_exam_data["sections"][0]["items"][0]["question"]["figure_assets"][1:]:
        res = _materialize_docx_image(
            bad_fig,
            docx_work,
            2,
            docx_warnings,
            allowed_figures_dir=allowed_dir,
            context_label="红队测验",
        )
        assert res is None
    assert len(docx_warnings) >= 5
    assert [p.name for p in docx_work.iterdir()] == ["fig_01.png"]

    # 3. 往数据库注入越界与伪装文件路径，验证 md / docx / pdf 出口均拦截且不泄露敏感内容
    with db.connect() as conn:
        q1_row = conn.execute(
            "SELECT id FROM exam_questions WHERE exam_id = ? AND question_no = 1",
            (exam_id,),
        ).fetchone()
        assert q1_row is not None
        q1_id = str(q1_row["id"])
        conn.execute(
            """
            INSERT INTO figure_assets (
                id, owner_type, owner_id, source_type, file_path,
                svg_content, caption, width_percent, crop_meta_json
            ) VALUES (?, 'question', ?, 'upload', ?, '', ?, 50, '{}')
            """,
            (f"db-evil-1-{uuid.uuid4().hex[:6]}", q1_id, str(outside_png), "越界PNG"),
        )
        conn.execute(
            """
            INSERT INTO figure_assets (
                id, owner_type, owner_id, source_type, file_path,
                svg_content, caption, width_percent, crop_meta_json
            ) VALUES (?, 'question', ?, 'upload', ?, '', ?, 50, '{}')
            """,
            (f"db-evil-2-{uuid.uuid4().hex[:6]}", q1_id, str(disguised_png), "伪装PNG"),
        )

    md_art = exporter.export_exam(exam_id, "md", "student")
    assert any("越界" in w or "魔数" in w for w in md_art.warnings)
    with zipfile.ZipFile(md_art.file_path) as zf:
        for name in zf.namelist():
            payload = zf.read(name)
            assert b"TOP_SECRET_DISGUISED_JSON_PAYLOAD" not in payload
            assert b"outside_real" not in name.encode("utf-8")

    docx_art = exporter.export_exam(exam_id, "docx", "student")
    assert any("越界" in w or "魔数" in w for w in docx_art.warnings)
    assert docx_art.file_path.is_file()

    # 未传入 allowed_figures_dir 调 build_exam_export_data 同样不得放行本地文件图
    unscoped_data, unscoped_warnings = build_exam_export_data(db, exam_id, "student")
    assert any("安全" in w or "隔离" in w for w in unscoped_warnings)
    short_qs = [
        item["question"]
        for item in unscoped_data["sections"][3]["items"]
        if item["kind"] == "question"
    ]
    assert all(f["source_type"] == "svg" for f in short_qs[0]["figure_assets"])


def test_answer_sheet_edge_question_types_and_mixed_section_order(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Important #3(3)：验证判断题/多选题/无选项完形填空归类及混合大题内严格保序与子块分值统计。"""
    from app.exporter.pdf_exporter import _prepare_answer_sheet_html_context

    _clear_env_vars(monkeypatch)
    loader, db, _diagram_manager, exporter = _build_exporter_env(tmp_path)
    exam_id = f"exam-edge-{uuid.uuid4().hex[:8]}"

    blueprint = ExamBlueprint(
        id="bp_edge_sheet",
        name="答题卡边缘与混合题型测试蓝图",
        stage="junior",
        subject="英语",
        exam_type="unit",
        total_score=36.0,
        duration_minutes=45,
        difficulty_ratio={"easy": 0.5, "medium": 0.3, "hard": 0.2},
        sections=[
            BlueprintSection(
                title="一、综合能力混合测试",
                question_type="single_choice",
                count=7,
                section_total_score=16.0,
                instructions="包含填空、单选、多选、判断与无选项首字母完形。",
            ),
            BlueprintSection(
                title="二、主观计算与作文",
                question_type="short_answer",
                count=2,
                section_total_score=20.0,
                instructions="按要求作答。",
            ),
        ],
    )

    mixed_rows = [
        # 大题一（混合交替：fill_blank -> single_choice -> multi_choice -> true_false(无选项) -> true_false(2选项) -> cloze(无选项) -> fill_blank）
        (
            "q-mix-1", exam_id, None, 0, "一、综合能力混合测试", 1, "fill_blank", 4.0, "easy",
            "[]", "第1题填一空：____", "[]", "SECRET_ANS_1", "SECRET_ANA_1", "SECRET_RUB_1", "none", "", 0,
        ),
        (
            "q-mix-2", exam_id, None, 0, "一、综合能力混合测试", 2, "single_choice", 2.0, "easy",
            "[]", "第2题单选", '["A. 1", "B. 2", "C. 3", "D. 4"]', "SECRET_ANS_2", "SECRET_ANA_2", "SECRET_RUB_2", "none", "", 1,
        ),
        (
            "q-mix-3", exam_id, None, 0, "一、综合能力混合测试", 3, "multi_choice", 3.0, "medium",
            "[]", "第3题五选多选", '["A. 1", "B. 2", "C. 3", "D. 4", "E. 5"]', "SECRET_ANS_3", "SECRET_ANA_3", "SECRET_RUB_3", "none", "", 2,
        ),
        (
            "q-mix-4", exam_id, None, 0, "一、综合能力混合测试", 4, "true_false", 1.0, "easy",
            "[]", "第4题无选项判断", "[]", "SECRET_ANS_4", "SECRET_ANA_4", "SECRET_RUB_4", "none", "", 3,
        ),
        (
            "q-mix-5", exam_id, None, 0, "一、综合能力混合测试", 5, "true_false", 1.0, "easy",
            "[]", "第5题二选项判断", '["A. 正确", "B. 错误"]', "SECRET_ANS_5", "SECRET_ANA_5", "SECRET_RUB_5", "none", "", 4,
        ),
        (
            "q-mix-6", exam_id, None, 0, "一、综合能力混合测试", 6, "cloze", 2.0, "medium",
            "[]", "第6题无选项首字母填空：w____", "[]", "SECRET_ANS_6", "SECRET_ANA_6", "SECRET_RUB_6", "none", "", 5,
        ),
        (
            "q-mix-7", exam_id, None, 0, "一、综合能力混合测试", 7, "fill_blank", 3.0, "medium",
            "[]", "第7题常规填空：____", "[]", "SECRET_ANS_7", "SECRET_ANA_7", "SECRET_RUB_7", "none", "", 6,
        ),
        # 大题二（主观计算 + 作文）
        (
            "q-mix-8", exam_id, None, 1, "二、主观计算与作文", 8, "calculation", 8.0, "medium",
            "[]", "第8题计算过程", "[]", "SECRET_ANS_8", "SECRET_ANA_8", "SECRET_RUB_8", "none", "", 0,
        ),
        (
            "q-mix-9", exam_id, None, 1, "二、主观计算与作文", 9, "essay", 12.0, "hard",
            "[]", "第9题英语作文", "[]", "SECRET_ANS_9", "SECRET_ANA_9", "SECRET_RUB_9", "none", "", 1,
        ),
    ]

    with db.connect() as conn:
        conn.execute(
            """
            INSERT INTO exams (
                id, title, stage, grade, subject, exam_type,
                blueprint_json, spec_table_json, total_score, duration_minutes,
                audit_enabled, status
            ) VALUES (?, ?, 'junior', '九年级', '英语', 'unit', ?, '[]', 36.0, 45, 1, 'draft')
            """,
            (exam_id, "边缘与混合题型答题卡测试卷", blueprint.model_dump_json()),
        )
        conn.executemany(
            """
            INSERT INTO exam_questions (
                id, exam_id, group_id, section_index, section_title, question_no,
                question_type, score, difficulty, knowledge_tags_json,
                stem_md, options_json, answer_md, analysis_md, scoring_rubric_md,
                figure_status, figure_hint, sort_order
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            mixed_rows,
        )

    allowed_dir = require_figures_dir(loader.load(), loader.config_path)
    exam_data, warnings = build_exam_export_data(
        db, exam_id, "answer_sheet", allowed_figures_dir=allowed_dir
    )
    assert warnings == []

    sheet_ctx = _prepare_answer_sheet_html_context(exam_data, short_answer_lines=6, essay_lines=12)
    blocks = sheet_ctx["blocks"]
    assert [b["kind"] for b in blocks] == ["fill_blank", "objective", "fill_blank", "subjective"]

    # Block 0: 第 1 题填空，分值 4 分
    assert [q["question_no"] for q in blocks[0]["questions"]] == [1]
    assert blocks[0]["score_text"] == "4"
    assert "4 分" in blocks[0]["title"]

    # Block 1: 第 2, 3, 4, 5 题客观题，严格保序，分值合计 2+3+1+1 = 7 分
    obj_qs = blocks[1]["groups_of_5"][0]
    assert [q["question_no"] for q in obj_qs] == [2, 3, 4, 5]
    assert obj_qs[0]["option_labels"] == ["A", "B", "C", "D"]
    assert obj_qs[1]["option_labels"] == ["A", "B", "C", "D", "E"]
    assert obj_qs[2]["option_labels"] == ["T", "F"]
    assert obj_qs[3]["option_labels"] == ["A", "B"]
    assert blocks[1]["score_text"] == "7"
    assert "7 分" in blocks[1]["title"]

    # Block 2: 第 6 题（无选项 cloze 归类为 fill_blank）+ 第 7 题填空，严格保序，分值合计 2+3 = 5 分
    assert [q["question_no"] for q in blocks[2]["questions"]] == [6, 7]
    assert blocks[2]["score_text"] == "5"
    assert "5 分" in blocks[2]["title"]

    # Block 3: 第 8 题计算 + 第 9 题作文，总分 20 分
    assert [q["question_no"] for q in blocks[3]["questions"]] == [8, 9]
    assert blocks[3]["questions"][0]["is_essay"] is False
    assert blocks[3]["questions"][1]["is_essay"] is True
    assert blocks[3]["score_text"] == "20"
    assert "20 分" in blocks[3]["title"]

    # 真实 Chrome 导出答题卡 PDF，校验文本视觉阅读顺序及选项格呈现
    sheet_pdf = exporter.export_exam(exam_id, "pdf", "answer_sheet", layout="a4")
    with pymupdf.open(sheet_pdf.file_path) as doc:
        full_text = "\n".join(p.get_text("text") for p in doc)

    assert "[T]" in full_text and "[F]" in full_text
    assert "[E]" in full_text
    assert "本区共 4 分" in full_text
    assert "共 7 分" in full_text
    assert "本区共 5 分" in full_text
    assert "共 20 分" in full_text
    # 按阅读顺序确认 第 1 题 -> 选择题填涂区(2~5) -> 第 6 题 -> 第 7 题 -> 第 8 题 -> 第 9 题
    idx_q1 = full_text.index("第 1 题")
    idx_obj = full_text.index("选择题填涂区")
    idx_q6 = full_text.index("第 6 题")
    idx_q7 = full_text.index("第 7 题")
    idx_q8 = full_text.index("第 8 题")
    idx_q9 = full_text.index("第 9 题")
    assert idx_q1 < idx_obj < idx_q6 < idx_q7 < idx_q8 < idx_q9
    for num in range(1, 10):
        assert f"SECRET_ANS_{num}" not in full_text
