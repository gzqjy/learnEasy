"""Task 9 单元测试：分大题命题（单题+共享材料/听力）、独立二次验算与试卷精编引擎。"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pymupdf
import pytest
import yaml
from pytest_httpx import HTTPXMock

from app.config.loader import ConfigLoader
from app.config.secrets_store import SecretsStore
from app.db.connection import DatabaseManager
from app.diagram import DiagramManager
from app.exam import (
    ExamAuditor,
    ExamEditor,
    QuestionGenerator,
    ScopePlanner,
    SpecGenerator,
    SpecTableItem,
)
from app.knowledge import KnowledgeEngine
from app.llm import LLMRouter
from app.parser import BasePageImageParser, HybridUnitParser, ParsedPageResult, TocExtractor, TocNode
from app.sources import LocalPdfSource
from app.tasks import TaskContext, TaskManager
from app.tianjin import BlueprintSection, ExamBlueprint


def _clear_env_vars(monkeypatch: pytest.MonkeyPatch) -> None:
    """清理测试环境中的 LEARNEASY_* 与系统代理变量，避免干扰 HTTP Mock。"""
    proxy_vars = {
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "NO_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
        "no_proxy",
    }
    for key in list(os.environ.keys()):
        if key.startswith("LEARNEASY_") or key in proxy_vars:
            monkeypatch.delenv(key, raising=False)


class _DummyImageParser(BasePageImageParser):
    """用于占位的空图像解析插件。"""

    parser_type = "vlm"

    async def parse_page_image(
        self,
        image_bytes: bytes,
        page_no: int,
        context: dict[str, Any],
    ) -> ParsedPageResult:
        return ParsedPageResult(markdown_content=f"Page {page_no}", has_figures=False)


def _build_text_pdf(page_texts: list[str]) -> bytes:
    """构造多页纯文本 PDF 字节流。"""
    doc = pymupdf.open()
    try:
        for text in page_texts:
            page = doc.new_page(width=595, height=842)
            page.insert_text((60, 80), text * 3, fontname="china-s", fontsize=11)
        return doc.tobytes()
    finally:
        doc.close()


def _openai_chat_json_response(
    payload: dict[str, Any],
    *,
    model: str = "mock-gen-model",
    total_tokens: int = 120,
) -> dict[str, Any]:
    """包装 OpenAI 兼容 chat/completions JSON 响应体。"""
    prompt_tokens = total_tokens // 2
    completion_tokens = total_tokens - prompt_tokens
    return {
        "id": "chatcmpl-task9-test",
        "model": model,
        "choices": [
            {
                "index": 0,
                "message": {
                    "role": "assistant",
                    "content": json.dumps(payload, ensure_ascii=False),
                },
                "finish_reason": "stop",
            }
        ],
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": total_tokens,
        },
    }


def _build_task9_env(
    tmp_path: Path,
) -> tuple[
    ConfigLoader,
    DatabaseManager,
    LLMRouter,
    TaskManager,
    HybridUnitParser,
    KnowledgeEngine,
    DiagramManager,
    ScopePlanner,
    SpecGenerator,
]:
    """构建 Task 9 所需全套组件环境（含独立 generation 与 verification 角色配置）。"""
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "learneasy_task9.db"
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
        "parser": {
            "toc_scan_pages": 4,
            "render_dpi": 96,
            "min_text_chars_per_page": 30,
            "max_image_coverage_ratio": 0.6,
        },
        "llm": {
            "default": {
                "base_url": "https://mock-gen.invalid/v1",
                "api_key": "test-gen-key",
                "model": "mock-gen-model",
                "timeout_seconds": 15.0,
                "max_retries": 0,
                "temperature": 0.2,
                "max_concurrency": 2,
            },
            "verification": {
                "base_url": "https://mock-verify.invalid/v1",
                "api_key": "test-verify-key",
                "model": "mock-verify-model",
                "timeout_seconds": 15.0,
                "max_retries": 0,
                "temperature": 0.0,
                "max_concurrency": 2,
            },
        },
    }
    yaml_path.write_text(yaml.safe_dump(yaml_payload, allow_unicode=True), encoding="utf-8")

    loader = ConfigLoader(yaml_path, db, secrets)
    router = LLMRouter(loader)
    task_manager = TaskManager(db)
    parser = HybridUnitParser(loader, db, _DummyImageParser())
    knowledge_engine = KnowledgeEngine(db, router)
    diagram_manager = DiagramManager(loader, db)
    spec_generator = SpecGenerator(db, router, knowledge_engine)
    scope_planner = ScopePlanner(db, parser, knowledge_engine, task_manager, spec_generator)
    return (
        loader,
        db,
        router,
        task_manager,
        parser,
        knowledge_engine,
        diagram_manager,
        scope_planner,
        spec_generator,
    )


async def _seed_english_or_mixed_exam(
    loader: ConfigLoader,
    db: DatabaseManager,
    router: LLMRouter,
    parser: HybridUnitParser,
    planner: ScopePlanner,
    spec_generator: SpecGenerator,
    *,
    subject: str = "英语",
    stage: str = "junior",
    grade: str = "七年级",
    blueprint: ExamBlueprint,
    spec_items: list[SpecTableItem],
    unit_titles: list[str] | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
    """辅助导入教材目录、补齐页面解析、创建草稿并保存双向细目表。"""
    titles = unit_titles or ["Unit 1 My School", "Unit 2 Future Tense"]
    pdf_bytes = _build_text_pdf([f"教材单元内容 {t} 核心词汇与语法练习。" for t in titles])
    source = LocalPdfSource(loader, db)
    tb = source.import_uploaded_pdf(
        filename=f"{subject}_seed.pdf",
        content=pdf_bytes,
        metadata={
            "title": f"{grade}{subject}教材",
            "stage": stage,
            "grade": grade,
            "term": "上册",
            "subject": subject,
            "publisher_version": "外研版" if subject == "英语" else "人教版",
            "edition_year": "2024",
        },
    )
    extractor = TocExtractor(loader, db, router)
    units = extractor.save_units(
        tb["id"],
        [
            TocNode(
                id=f"u_{tb['id'][:6]}_{idx}",
                level="unit",
                title=title,
                sort_order=idx,
                start_page=idx,
                end_page=idx,
            )
            for idx, title in enumerate(titles, start=1)
        ],
    )
    await parser.parse_unit(units[0]["id"])
    exam = planner.create_exam_draft(
        title=f"{grade}{subject}阶段测试卷",
        stage=stage,
        grade=grade,
        subject=subject,
        exam_type=blueprint.exam_type,
        unit_ids=[units[0]["id"]],
        blueprint=blueprint,
    )
    normalized_spec = [
        item.model_copy(update={"textbook_id": tb["id"], "unit_id": units[0]["id"]})
        for item in spec_items
    ]
    spec_generator.save_spec_table(exam["id"], normalized_spec)
    return tb, units, planner.get_exam(exam["id"])


async def test_generate_single_and_grouped_listening_questions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    httpx_mock: HTTPXMock,
) -> None:
    """测试 1：普通单题 + 英语听力材料题组（含 script）+ 需人工配图复杂题 + 基础 SVG 自动消毒入库。"""
    _clear_env_vars(monkeypatch)
    (
        loader,
        db,
        router,
        _tm,
        parser,
        knowledge_engine,
        diagram_manager,
        planner,
        spec_generator,
    ) = _build_task9_env(tmp_path)

    blueprint = ExamBlueprint(
        id="bp_task9_mixed",
        name="混合单题与听力及配图测试蓝图",
        stage="junior",
        subject="数学",
        exam_type="unit",
        total_score=25.0,
        duration_minutes=45,
        difficulty_ratio={"easy": 0.4, "medium": 0.4, "hard": 0.2},
        sections=[
            BlueprintSection(
                title="一、选择题",
                question_type="single_choice",
                count=2,
                score_per_question=3.0,
            ),
            BlueprintSection(
                title="二、听力理解",
                question_type="listening_choice",
                count=1,
                section_total_score=9.0,
                is_grouped=True,
                is_listening=True,
                sub_question_count_per_group=3,
            ),
            BlueprintSection(
                title="三、几何作图与统计解答",
                question_type="short_answer",
                count=1,
                score_per_question=10.0,
                instructions="考查基础函数/数轴配图表达",
            ),
        ],
    )
    spec_items = [
        SpecTableItem(
            item_no="1",
            section_index=0,
            section_title="一、选择题",
            question_type="single_choice",
            score=3.0,
            difficulty="easy",
            textbook_id="tb",
            unit_id="u1",
            knowledge_point="基础概念辨析",
        ),
        SpecTableItem(
            item_no="2",
            section_index=0,
            section_title="一、选择题",
            question_type="single_choice",
            score=3.0,
            difficulty="medium",
            textbook_id="tb",
            unit_id="u1",
            knowledge_point="复杂空间几何视角判断",
            allow_figure=True,
        ),
        SpecTableItem(
            item_no="3",
            section_index=1,
            section_title="二、听力理解",
            question_type="listening_choice",
            is_grouped=True,
            is_listening=True,
            sub_question_count=3,
            score=9.0,
            difficulty="easy",
            textbook_id="tb",
            unit_id="u1",
            knowledge_point="校园日常对话细节捕捉",
        ),
        SpecTableItem(
            item_no="4",
            section_index=2,
            section_title="三、几何作图与统计解答",
            question_type="short_answer",
            score=10.0,
            difficulty="hard",
            textbook_id="tb",
            unit_id="u1",
            knowledge_point="数轴区间表示与计算",
            allow_figure=True,
        ),
    ]

    _tb, _units, exam = await _seed_english_or_mixed_exam(
        loader,
        db,
        router,
        parser,
        planner,
        spec_generator,
        subject="数学",
        blueprint=blueprint,
        spec_items=spec_items,
        unit_titles=["第一章 核心基础", "第二章 后续禁区内容"],
    )

    # Mock 大题 0：第 1 题普通单选 + 第 2 题需人工复杂配图几何题
    sec0_payload = {
        "items": [
            {
                "item_no": "1",
                "question_type": "single_choice",
                "score": 3.0,
                "difficulty": "easy",
                "knowledge_tags": ["基础概念辨析"],
                "stem_md": "下列有理数中最小的是（  ）",
                "options": ["A. $-3$", "B. $-1$", "C. $0$", "D. $2$"],
                "answer_md": "A",
                "analysis_md": "负数小于零和正数，且绝对值越大反而越小，因此 $-3$ 最小。",
                "scoring_rubric_md": "选 A 得 3 分。",
                "figure_status": "none",
                "figure_hint": "",
            },
            {
                "item_no": "2",
                "question_type": "single_choice",
                "score": 3.0,
                "difficulty": "medium",
                "knowledge_tags": ["复杂空间几何视角判断"],
                "stem_md": "如图所示的组合立体几何展开图中，与阴影面相对的是（  ）",
                "options": ["A. 甲面", "B. 乙面", "C. 丙面", "D. 丁面"],
                "answer_md": "C",
                "analysis_md": "根据正方体表面展开图相间规律可知阴影面与丙面相对。",
                "scoring_rubric_md": "选 C 得 3 分。",
                "figure_status": "needs_manual_image",
                "figure_hint": "请绘制“1-4-1”型正方体平面展开图，第2行第1格涂阴影，其余标注甲乙丙丁。",
            },
        ]
    }

    # Mock 大题 1：英语听力材料题组（1 段听力材料 + 完整 listening_script_md + 3 小题）
    sec1_payload = {
        "items": [
            {
                "item_no": "3",
                "group_type": "listening",
                "title": "听下面一段对话，回答第 3 至 5 小题。",
                "material_md": "请仔细听对话并选择最佳选项。",
                "listening_script_md": (
                    "W: Excuse me, where is the school library?\n"
                    "M: It is next to the science building, on the second floor.\n"
                    "W: When does it open? M: At 8:00 a.m."
                ),
                "sub_questions": [
                    {
                        "question_type": "listening_choice",
                        "score": 3.0,
                        "difficulty": "easy",
                        "knowledge_tags": ["校园场所"],
                        "stem_md": "Where is the school library?",
                        "options": [
                            "A. Next to the science building",
                            "B. Behind the playground",
                            "C. On the first floor",
                            "D. Near the gate",
                        ],
                        "answer_md": "A",
                        "analysis_md": "听力原文提到 next to the science building。",
                        "scoring_rubric_md": "选 A 得 3 分。",
                    },
                    {
                        "question_type": "listening_choice",
                        "score": 3.0,
                        "difficulty": "easy",
                        "knowledge_tags": ["楼层位置"],
                        "stem_md": "Which floor is the library on?",
                        "options": ["A. First", "B. Second", "C. Third", "D. Fourth"],
                        "answer_md": "B",
                        "analysis_md": "听力原文提到 on the second floor。",
                        "scoring_rubric_md": "选 B 得 3 分。",
                    },
                    {
                        "question_type": "listening_choice",
                        "score": 3.0,
                        "difficulty": "easy",
                        "knowledge_tags": ["时间细节"],
                        "stem_md": "When does the library open?",
                        "options": ["A. 7:30 a.m.", "B. 8:00 a.m.", "C. 8:30 a.m.", "D. 9:00 a.m."],
                        "answer_md": "B",
                        "analysis_md": "听力原文提到 At 8:00 a.m.。",
                        "scoring_rubric_md": "选 B 得 3 分。",
                    },
                ],
            }
        ]
    }

    # Mock 大题 2：带危险 <script> 的基础 SVG 矢量图题目（必须经 DiagramManager 消毒入库）
    dirty_svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 60">'
        '<script>alert("xss")</script>'
        '<line x1="10" y1="30" x2="190" y2="30" stroke="#111" onclick="steal()" />'
        '<circle cx="100" cy="30" r="4" fill="#2563eb" />'
        '<text x="96" y="50">0</text>'
        "</svg>"
    )
    sec2_payload = {
        "items": [
            {
                "item_no": "4",
                "question_type": "short_answer",
                "score": 10.0,
                "difficulty": "hard",
                "knowledge_tags": ["数轴区间表示与计算"],
                "stem_md": "结合下图数轴，写出点 $A$ 表示 $-2$、点 $B$ 表示 $3$ 时线段 $AB$ 的长度。",
                "options": [],
                "answer_md": "5",
                "analysis_md": "数轴上两点距离为 $|3 - (-2)| = 5$。",
                "scoring_rubric_md": "列式正确得 6 分，结果 $5$ 得 4 分。",
                "figure_status": "svg_generated",
                "figure_hint": "基础数轴示意图",
                "svg_content": dirty_svg,
                "figure_caption": "数轴示意图",
            }
        ]
    }

    for payload in (sec0_payload, sec1_payload, sec2_payload):
        httpx_mock.add_response(
            method="POST",
            url="https://mock-gen.invalid/v1/chat/completions",
            json=_openai_chat_json_response(payload, total_tokens=150),
            status_code=200,
        )

    generator = QuestionGenerator(db, router, knowledge_engine, diagram_manager, planner)
    result = await generator.generate_exam_questions(exam["id"])

    assert result["exam_id"] == exam["id"]
    assert result["question_count"] == 6
    assert result["group_count"] == 1
    assert result["status"] == "generated"
    assert abs(result["total_score"] - 25.0) < 1e-6

    # 校验传入 generation Prompt 注入了未学禁区
    gen_requests = httpx_mock.get_requests()
    assert len(gen_requests) == 3
    first_prompt = json.dumps(json.loads(gen_requests[0].content.decode("utf-8"))["messages"], ensure_ascii=False)
    assert "第二章 后续禁区内容" in first_prompt

    # 校验数据库两层结构与配图资产
    with db.connect() as conn:
        exam_row = conn.execute("SELECT status, total_score FROM exams WHERE id = ?", (exam["id"],)).fetchone()
        group_rows = conn.execute(
            "SELECT * FROM exam_question_groups WHERE exam_id = ? ORDER BY section_index, sort_order",
            (exam["id"],),
        ).fetchall()
        q_rows = conn.execute(
            "SELECT * FROM exam_questions WHERE exam_id = ? ORDER BY question_no ASC",
            (exam["id"],),
        ).fetchall()

    assert exam_row is not None
    assert exam_row["status"] == "generated"
    assert abs(float(exam_row["total_score"]) - 25.0) < 1e-6

    assert len(group_rows) == 1
    group = group_rows[0]
    assert group["group_type"] == "listening"
    assert "next to the science building" in group["listening_script_md"]

    assert len(q_rows) == 6
    assert [int(r["question_no"]) for r in q_rows] == [1, 2, 3, 4, 5, 6]

    # 第 1、2 题与第 6 题为普通单题 group_id is None
    assert q_rows[0]["group_id"] is None
    assert q_rows[1]["group_id"] is None
    assert q_rows[5]["group_id"] is None

    # 第 3、4、5 题共享听力组 group_id
    assert q_rows[2]["group_id"] == group["id"]
    assert q_rows[3]["group_id"] == group["id"]
    assert q_rows[4]["group_id"] == group["id"]

    # 第 2 题需人工复杂配图
    assert q_rows[1]["figure_status"] == "needs_manual_image"
    assert "1-4-1" in q_rows[1]["figure_hint"]

    # 第 6 题 SVG 必须经 DiagramManager 消毒后入库 figure_assets
    svg_q = q_rows[5]
    assert svg_q["figure_status"] == "svg_generated"
    assets = diagram_manager.list_figures("question", svg_q["id"])
    assert len(assets) == 1
    assert assets[0]["source_type"] == "svg"
    assert "<script" not in assets[0]["svg_content"].lower()
    assert "onclick" not in assets[0]["svg_content"].lower()
    assert "<line" in assets[0]["svg_content"]


async def test_independent_auditor_flags_wrong_answer_and_out_of_scope(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    httpx_mock: HTTPXMock,
) -> None:
    """测试 2：独立二次验算（Prompt 不含原标答/解析）判 passed/failed/warning 及规则查未闭合 LaTeX。"""
    _clear_env_vars(monkeypatch)
    (
        loader,
        db,
        router,
        _tm,
        parser,
        knowledge_engine,
        _diagram_manager,
        planner,
        spec_generator,
    ) = _build_task9_env(tmp_path)

    blueprint = ExamBlueprint(
        id="bp_audit_test",
        name="二次验算测试蓝图",
        stage="junior",
        subject="数学",
        exam_type="unit",
        total_score=15.0,
        duration_minutes=30,
        difficulty_ratio={"easy": 0.34, "medium": 0.33, "hard": 0.33},
        sections=[
            BlueprintSection(
                title="一、选择题",
                question_type="single_choice",
                count=3,
                score_per_question=5.0,
            ),
        ],
    )
    diffs = ["easy", "medium", "hard"]
    spec_items = [
        SpecTableItem(
            item_no=str(i),
            section_index=0,
            section_title="一、选择题",
            question_type="single_choice",
            score=5.0,
            difficulty=diffs[i - 1],  # type: ignore[arg-type]
            textbook_id="tb",
            unit_id="u1",
            knowledge_point="一次方程",
        )
        for i in range(1, 4)
    ]
    _tb, _units, exam = await _seed_english_or_mixed_exam(
        loader,
        db,
        router,
        parser,
        planner,
        spec_generator,
        subject="数学",
        blueprint=blueprint,
        spec_items=spec_items,
        unit_titles=["第一章 一元一次方程", "第二章 二次函数（未学禁区）"],
    )

    # 插入 3 道测试题（其中第 3 题先带有一个未闭合 LaTeX 定界符测试规则校验，再恢复合法 LaTeX 测 AI 审校）
    q1_id, q2_id, q3_id = "q_audit_1", "q_audit_2", "q_audit_3"
    with db.connect() as conn:
        conn.execute(
            """
            INSERT INTO exam_questions (
                id, exam_id, group_id, section_index, section_title, question_no,
                question_type, score, difficulty, knowledge_tags_json, stem_md,
                options_json, answer_md, analysis_md, scoring_rubric_md, sort_order
            ) VALUES
            (?, ?, NULL, 0, '一、选择题', 1, 'single_choice', 5.0, 'easy', '["一元一次方程"]',
             '方程 $2x - 4 = 0$ 的解是（ ）',
             '["A. $x=1$", "B. $x=2$", "C. $x=3$", "D. $x=4$"]',
             'B', 'SECRET_ANALYSIS_Q1_DO_NOT_LEAK', '5分', 0),
            (?, ?, NULL, 0, '一、选择题', 2, 'single_choice', 5.0, 'medium', '["一元一次方程"]',
             '方程 $3x + 6 = 0$ 的解是（ ）',
             '["A. $x=-2$", "B. $x=2$", "C. $x=0$", "D. $x=3$"]',
             'B', 'SECRET_ANALYSIS_Q2_DO_NOT_LEAK', '5分', 1),
            (?, ?, NULL, 0, '一、选择题', 3, 'single_choice', 5.0, 'hard', '["超纲检测"]',
             '求函数 $y = x^2 - 4x + 5$ 的顶点坐标（未闭合测试 $x+1 ）',
             '["A. $(2,1)$", "B. $(1,2)$", "C. $(-2,1)$", "D. $(2,-1)$"]',
             'A', 'SECRET_ANALYSIS_Q3_DO_NOT_LEAK', '5分', 2)
            """,
            (q1_id, exam["id"], q2_id, exam["id"], q3_id, exam["id"]),
        )
        conn.execute("UPDATE exams SET total_score = 15.0 WHERE id = ?", (exam["id"],))

    auditor = ExamAuditor(db, router, planner)

    # 1. 先验证纯 Python 规则校验检测出第 3 题未闭合 LaTeX 定界符，及重复选项/跳号检测
    rule_res = auditor.run_rule_checks(exam["id"])
    assert rule_res["ok"] is False
    assert q3_id in rule_res["question_issues"]
    assert any("LaTeX" in msg or "定界符" in msg for msg in rule_res["question_issues"][q3_id])

    # 额外验证重复选项与题号跳号检测
    with db.connect() as conn:
        conn.execute(
            "UPDATE exam_questions SET options_json = ?, question_no = 99 WHERE id = ?",
            ('["A. $x=1$", "B. $x=1$", "C. $x=3$", "D. $x=4$"]', q1_id),
        )
    rule_res2 = auditor.run_rule_checks(exam["id"])
    assert rule_res2["ok"] is False
    assert any("重复选项" in msg for msg in rule_res2["question_issues"][q1_id])
    assert any("不连续" in msg for msg in rule_res2["exam_errors"])

    # 恢复第 1 题合法选项/题号，并修复第 3 题 LaTeX 闭合，使其专注验证第 3 题因触及未学禁区被 AI 标 warning
    with db.connect() as conn:
        conn.execute(
            "UPDATE exam_questions SET options_json = ?, question_no = 1 WHERE id = ?",
            ('["A. $x=1$", "B. $x=2$", "C. $x=3$", "D. $x=4$"]', q1_id),
        )
        conn.execute(
            "UPDATE exam_questions SET stem_md = ? WHERE id = ?",
            ("求抛物线 $y = x^2 - 4x + 5$ 的顶点坐标（ ）", q3_id),
        )
    assert auditor.run_rule_checks(exam["id"])["ok"] is True

    # 2. Mock verification 角色独立重算（3 题依次返回：一致 B、不一致 A!=B、一致 A 但超纲 out_of_scope=True）
    verify_responses = [
        {
            "independent_answer": "B",
            "solving_steps": "移项得 2x = 4，解得 x = 2，选 B。",
            "has_contradiction": False,
            "contradiction_reason": "",
            "out_of_scope": False,
            "out_of_scope_reason": "",
        },
        {
            "independent_answer": "A",
            "solving_steps": "3x = -6，解得 x = -2，应选 A，而非标答。",
            "has_contradiction": False,
            "contradiction_reason": "",
            "out_of_scope": False,
            "out_of_scope_reason": "",
        },
        {
            "independent_answer": "A",
            "solving_steps": "配方 y = (x-2)^2 + 1，顶点为 (2, 1)，选 A。",
            "has_contradiction": False,
            "contradiction_reason": "",
            "out_of_scope": True,
            "out_of_scope_reason": "涉及未学禁区：第二章 二次函数（未学禁区）",
        },
    ]
    for resp in verify_responses:
        httpx_mock.add_response(
            method="POST",
            url="https://mock-verify.invalid/v1/chat/completions",
            json=_openai_chat_json_response(resp, model="mock-verify-model", total_tokens=100),
            status_code=200,
        )

    audit_summary = await auditor.audit_exam(exam["id"])
    assert audit_summary["exam_id"] == exam["id"]
    assert audit_summary["status"] == "audited"
    assert audit_summary["counts"] == {"passed": 1, "warning": 1, "failed": 1}

    # 断言路由到了 verification 端点，且每轮独立求解 Prompt 严禁包含原 answer_md 与 analysis_md
    verify_reqs = httpx_mock.get_requests()
    assert len(verify_reqs) == 3
    for idx, req in enumerate(verify_reqs, start=1):
        assert str(req.url).startswith("https://mock-verify.invalid")
        prompt_blob = json.dumps(json.loads(req.content.decode("utf-8"))["messages"], ensure_ascii=False)
        assert f"SECRET_ANALYSIS_Q{idx}_DO_NOT_LEAK" not in prompt_blob
        assert "参考答案" not in prompt_blob
        assert "answer_md" not in prompt_blob
        assert "analysis_md" not in prompt_blob

    # 验证数据库回写状态
    with db.connect() as conn:
        exam_row = conn.execute("SELECT status FROM exams WHERE id = ?", (exam["id"],)).fetchone()
        rows = {
            r["id"]: r
            for r in conn.execute(
                "SELECT id, audit_status, audit_notes FROM exam_questions WHERE exam_id = ?",
                (exam["id"],),
            ).fetchall()
        }

    assert exam_row is not None and exam_row["status"] == "audited"
    assert rows[q1_id]["audit_status"] == "passed"
    assert rows[q2_id]["audit_status"] == "failed"
    assert "A" in rows[q2_id]["audit_notes"] and "B" in rows[q2_id]["audit_notes"]
    assert rows[q3_id]["audit_status"] == "warning"
    assert "二次函数" in rows[q3_id]["audit_notes"] or "禁区" in rows[q3_id]["audit_notes"]


async def test_regenerate_question_with_audit_feedback_and_recalc_score(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    httpx_mock: HTTPXMock,
) -> None:
    """测试 3：按审校意见单题重出重置 audit_status、改分值实时重算 total_score、整组重出保题量分值。"""
    _clear_env_vars(monkeypatch)
    (
        loader,
        db,
        router,
        _tm,
        parser,
        knowledge_engine,
        diagram_manager,
        planner,
        spec_generator,
    ) = _build_task9_env(tmp_path)

    blueprint = ExamBlueprint(
        id="bp_edit_test",
        name="精编与重出测试蓝图",
        stage="junior",
        subject="英语",
        exam_type="unit",
        total_score=16.0,
        duration_minutes=40,
        difficulty_ratio={"easy": 0.5, "medium": 0.5, "hard": 0.0},
        sections=[
            BlueprintSection(
                title="一、单项选择",
                question_type="single_choice",
                count=2,
                score_per_question=3.0,
            ),
            BlueprintSection(
                title="二、听力材料",
                question_type="listening_choice",
                count=1,
                section_total_score=10.0,
                is_grouped=True,
                is_listening=True,
                sub_question_count_per_group=2,
            ),
        ],
    )
    spec_items = [
        SpecTableItem(
            item_no="1",
            section_index=0,
            section_title="一、单项选择",
            question_type="single_choice",
            score=3.0,
            difficulty="easy",
            textbook_id="tb",
            unit_id="u1",
            knowledge_point="一般现在时",
        ),
        SpecTableItem(
            item_no="2",
            section_index=0,
            section_title="一、单项选择",
            question_type="single_choice",
            score=3.0,
            difficulty="medium",
            textbook_id="tb",
            unit_id="u1",
            knowledge_point="介词搭配",
        ),
        SpecTableItem(
            item_no="3",
            section_index=1,
            section_title="二、听力材料",
            question_type="listening_choice",
            is_grouped=True,
            is_listening=True,
            sub_question_count=2,
            score=10.0,
            difficulty="easy",
            textbook_id="tb",
            unit_id="u1",
            knowledge_point="日常问路",
        ),
    ]
    _tb, _units, exam = await _seed_english_or_mixed_exam(
        loader,
        db,
        router,
        parser,
        planner,
        spec_generator,
        subject="英语",
        blueprint=blueprint,
        spec_items=spec_items,
    )

    q1_id, q2_id, g1_id, c1_id, c2_id = "q_e_1", "q_e_2", "grp_e_1", "q_e_3", "q_e_4"
    with db.connect() as conn:
        conn.execute(
            """
            INSERT INTO exam_question_groups (
                id, exam_id, section_index, section_title, group_type, title,
                material_md, listening_script_md, sort_order
            ) VALUES (?, ?, 1, '二、听力材料', 'listening', 'Old Listening', 'Old material', 'Old script', 0)
            """,
            (g1_id, exam["id"]),
        )
        conn.execute(
            """
            INSERT INTO exam_questions (
                id, exam_id, group_id, section_index, section_title, question_no,
                question_type, score, difficulty, knowledge_tags_json, stem_md,
                options_json, answer_md, analysis_md, scoring_rubric_md,
                audit_status, audit_notes, sort_order
            ) VALUES
            (?, ?, NULL, 0, '一、单项选择', 1, 'single_choice', 3.0, 'easy', '["一般现在时"]',
             'He ____ to school every day.', '["A. go", "B. goes", "C. going", "D. went"]',
             'B', '第三人称单数', '3分', 'passed', '', 0),
            (?, ?, NULL, 0, '一、单项选择', 2, 'single_choice', 3.0, 'medium', '["介词搭配"]',
             '旧的有误题干', '["A. in", "B. on", "C. at", "D. to"]',
             'A', '旧的错误解析', '3分', 'failed', '答案与题干介词规则冲突', 1),
            (?, ?, ?, 1, '二、听力材料', 3, 'listening_choice', 5.0, 'easy', '["日常问路"]',
             'Old sub 1', '["A. Park", "B. Bank", "C. Zoo", "D. Shop"]',
             'A', 'Old ana 1', '5分', 'passed', '', 0),
            (?, ?, ?, 1, '二、听力材料', 4, 'listening_choice', 5.0, 'easy', '["日常问路"]',
             'Old sub 2', '["A. Bus", "B. Bike", "C. Walk", "D. Train"]',
             'B', 'Old ana 2', '5分', 'passed', '', 1)
            """,
            (q1_id, exam["id"], q2_id, exam["id"], c1_id, exam["id"], g1_id, c2_id, exam["id"], g1_id),
        )
        conn.execute("UPDATE exams SET total_score = 16.0 WHERE id = ?", (exam["id"],))

    editor = ExamEditor(db, router, knowledge_engine, diagram_manager, planner)

    # 1. 对标红题 q2_id 调用 regenerate_question(instruction="修正计算步骤")
    regen_q_payload = {
        "stem_md": "My birthday is ____ May.",
        "options": ["A. in", "B. on", "C. at", "D. for"],
        "answer_md": "A",
        "analysis_md": "月份前面固定使用介词 in。",
        "scoring_rubric_md": "选 A 得 3 分。",
        "figure_status": "none",
        "figure_hint": "",
    }
    httpx_mock.add_response(
        method="POST",
        url="https://mock-gen.invalid/v1/chat/completions",
        json=_openai_chat_json_response(regen_q_payload),
        status_code=200,
    )
    updated_q2 = await editor.regenerate_question(q2_id, instruction="修正计算步骤")
    assert updated_q2["stem_md"] == "My birthday is ____ May."
    assert updated_q2["score"] == 3.0
    assert updated_q2["audit_status"] == "pending"
    assert updated_q2["audit_notes"] == ""

    regen_req_blob = json.dumps(
        json.loads(httpx_mock.get_requests()[0].content.decode("utf-8"))["messages"],
        ensure_ascii=False,
    )
    assert "修正计算步骤" in regen_req_blob
    assert "答案与题干介词规则冲突" in regen_req_blob

    # 确认受保护字段不允许经 update_question 直接篡改
    with pytest.raises(ValueError, match="不允许直接修改"):
        editor.update_question(q1_id, {"group_id": g1_id})
    with pytest.raises(ValueError, match="不允许直接修改"):
        editor.update_question(q1_id, {"question_no": 99})

    # 2. 修改单题分值，验证 exams.total_score 同步精确重算
    edited_q1 = editor.update_question(q1_id, {"score": 7.5, "audit_status": "passed"})
    assert edited_q1["score"] == 7.5
    detail_after_score = editor.get_exam_detail(exam["id"])
    assert abs(detail_after_score["total_score"] - 20.5) < 1e-6

    # 3. 验证 update_group 修改共享材料/听力脚本
    edited_g1 = editor.update_group(g1_id, {"title": "Updated Listening Title"})
    assert edited_g1["title"] == "Updated Listening Title"

    # 4. 验证 regenerate_group 整组重出（保持原 2 道子题数量与各自分值 5.0 不变，重置 audit_status）
    regen_grp_payload = {
        "title": "New Campus Dialogue",
        "material_md": "Listen to the dialogue and answer the questions.",
        "listening_script_md": "M: Shall we go to the bookstore?\nW: Good idea, let's take the subway.",
        "sub_questions": [
            {
                "stem_md": "Where will they go?",
                "options": ["A. Bookstore", "B. Cinema", "C. Hospital", "D. Museum"],
                "answer_md": "A",
                "analysis_md": "提到 go to the bookstore。",
                "scoring_rubric_md": "选 A 得 5 分。",
            },
            {
                "stem_md": "How will they go there?",
                "options": ["A. By bus", "B. By subway", "C. On foot", "D. By car"],
                "answer_md": "B",
                "analysis_md": "提到 take the subway。",
                "scoring_rubric_md": "选 B 得 5 分。",
            },
        ],
    }
    httpx_mock.add_response(
        method="POST",
        url="https://mock-gen.invalid/v1/chat/completions",
        json=_openai_chat_json_response(regen_grp_payload),
        status_code=200,
    )
    regenerated_grp = await editor.regenerate_group(g1_id, instruction="更换书店出行对话")
    assert regenerated_grp["title"] == "New Campus Dialogue"
    assert "bookstore" in regenerated_grp["listening_script_md"]
    assert len(regenerated_grp["questions"]) == 2
    assert [q["id"] for q in regenerated_grp["questions"]] == [c1_id, c2_id]
    assert [q["score"] for q in regenerated_grp["questions"]] == [5.0, 5.0]
    assert all(q["audit_status"] == "pending" for q in regenerated_grp["questions"])


async def test_reorder_prevents_detaching_child_from_group(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """测试 4（钉死 Review Focus #4 后半）：原子重排单题与材料组且连续编号，严禁拆散子题或遗漏顶层项。"""
    _clear_env_vars(monkeypatch)
    (
        loader,
        db,
        router,
        _tm,
        parser,
        knowledge_engine,
        diagram_manager,
        planner,
        spec_generator,
    ) = _build_task9_env(tmp_path)

    blueprint = ExamBlueprint(
        id="bp_reorder_test",
        name="调序安全锁测试蓝图",
        stage="junior",
        subject="语文",
        exam_type="unit",
        total_score=30.0,
        duration_minutes=60,
        difficulty_ratio={"easy": 0.4, "medium": 0.4, "hard": 0.2},
        sections=[
            BlueprintSection(
                title="一、积累与阅读",
                question_type="short_answer",
                count=2,
                score_per_question=10.0,
            ),
            BlueprintSection(
                title="二、写作",
                question_type="writing",
                count=1,
                score_per_question=10.0,
            ),
        ],
    )
    spec_items = [
        SpecTableItem(
            item_no="1",
            section_index=0,
            section_title="一、积累与阅读",
            question_type="short_answer",
            score=10.0,
            difficulty="easy",
            textbook_id="tb",
            unit_id="u1",
            knowledge_point="字词",
        ),
        SpecTableItem(
            item_no="2",
            section_index=0,
            section_title="一、积累与阅读",
            question_type="short_answer",
            score=10.0,
            difficulty="medium",
            textbook_id="tb",
            unit_id="u1",
            knowledge_point="默写",
        ),
        SpecTableItem(
            item_no="3",
            section_index=1,
            section_title="二、写作",
            question_type="writing",
            score=10.0,
            difficulty="hard",
            textbook_id="tb",
            unit_id="u1",
            knowledge_point="写作",
        ),
    ]
    _tb, _units, exam = await _seed_english_or_mixed_exam(
        loader,
        db,
        router,
        parser,
        planner,
        spec_generator,
        subject="语文",
        blueprint=blueprint,
        spec_items=spec_items,
    )

    # 大题 0 含 3 个顶层项：单题 q1(sort=0)、材料组 g1(sort=1，下辖子题 c1, c2)、单题 q2(sort=2)
    # 大题 1 含 1 个单题 q3(sort=0)
    q1_id, g1_id, c1_id, c2_id, q2_id, q3_id = "q_r1", "grp_r1", "q_c1", "q_c2", "q_r2", "q_r3"
    with db.connect() as conn:
        conn.execute(
            """
            INSERT INTO exam_question_groups (
                id, exam_id, section_index, section_title, group_type, title,
                material_md, listening_script_md, sort_order
            ) VALUES (?, ?, 0, '一、积累与阅读', 'reading', '现代文阅读', '共享阅读短文正文', '', 1)
            """,
            (g1_id, exam["id"]),
        )
        conn.execute(
            """
            INSERT INTO exam_questions (
                id, exam_id, group_id, section_index, section_title, question_no,
                question_type, score, difficulty, knowledge_tags_json, stem_md,
                options_json, answer_md, analysis_md, scoring_rubric_md, sort_order
            ) VALUES
            (?, ?, NULL, 0, '一、积累与阅读', 1, 'short_answer', 5.0, 'easy', '["字词"]', '单题1', '[]', '答1', '析1', '5分', 0),
            (?, ?, ?,    0, '一、积累与阅读', 2, 'short_answer', 5.0, 'medium', '["阅读"]', '子题1', '[]', '答2', '析2', '5分', 0),
            (?, ?, ?,    0, '一、积累与阅读', 3, 'short_answer', 5.0, 'medium', '["阅读"]', '子题2', '[]', '答3', '析3', '5分', 1),
            (?, ?, NULL, 0, '一、积累与阅读', 4, 'short_answer', 5.0, 'easy', '["默写"]', '单题2', '[]', '答4', '析4', '5分', 2),
            (?, ?, NULL, 1, '二、写作',       5, 'writing',      10.0, 'hard', '["写作"]', '写作题', '[]', '略',  '析5', '10分', 0)
            """,
            (
                q1_id, exam["id"],
                c1_id, exam["id"], g1_id,
                c2_id, exam["id"], g1_id,
                q2_id, exam["id"],
                q3_id, exam["id"],
            ),
        )
        conn.execute("UPDATE exams SET total_score = 30.0 WHERE id = ?", (exam["id"],))

    editor = ExamEditor(db, router, knowledge_engine, diagram_manager, planner)

    # 非法操作 1：把属于材料组 g1 的子题 c1 拆成独立 question 项传入
    with pytest.raises(ValueError, match="子题|材料组|group"):
        editor.reorder_section_items(
            exam["id"],
            0,
            [
                {"kind": "question", "id": c1_id},
                {"kind": "group", "id": g1_id},
                {"kind": "question", "id": q1_id},
                {"kind": "question", "id": q2_id},
            ],
        )

    # 非法操作 2：遗漏顶层项 q2_id
    with pytest.raises(ValueError, match="覆盖|遗漏|顶层"):
        editor.reorder_section_items(
            exam["id"],
            0,
            [
                {"kind": "group", "id": g1_id},
                {"kind": "question", "id": q1_id},
            ],
        )

    # 非法操作 3：混入其他大题的单题 q3_id
    with pytest.raises(ValueError):
        editor.reorder_section_items(
            exam["id"],
            0,
            [
                {"kind": "group", "id": g1_id},
                {"kind": "question", "id": q1_id},
                {"kind": "question", "id": q2_id},
                {"kind": "question", "id": q3_id},
            ],
        )

    # 确认数据库未被非法请求破坏
    with db.connect() as conn:
        unchanged = [
            (r["id"], int(r["question_no"]))
            for r in conn.execute(
                "SELECT id, question_no FROM exam_questions WHERE exam_id = ? ORDER BY question_no ASC",
                (exam["id"],),
            ).fetchall()
        ]
    assert unchanged == [(q1_id, 1), (c1_id, 2), (c2_id, 3), (q2_id, 4), (q3_id, 5)]

    # 合法重排：将材料组 g1 放到第 1 位，单题 q2 放第 2 位，单题 q1 放第 3 位
    reordered = editor.reorder_section_items(
        exam["id"],
        0,
        [
            {"kind": "group", "id": g1_id},
            {"kind": "question", "id": q2_id},
            {"kind": "question", "id": q1_id},
        ],
    )
    assert [(item["kind"], item["id"], item["sort_order"]) for item in reordered] == [
        ("group", g1_id, 0),
        ("question", q2_id, 1),
        ("question", q1_id, 2),
    ]

    # 验证全卷题号严格连续 1..5：c1=1, c2=2, q2=3, q1=4, q3=5
    with db.connect() as conn:
        after_rows = [
            (r["id"], int(r["question_no"]), r["group_id"])
            for r in conn.execute(
                "SELECT id, question_no, group_id FROM exam_questions WHERE exam_id = ? ORDER BY question_no ASC",
                (exam["id"],),
            ).fetchall()
        ]
    assert after_rows == [
        (c1_id, 1, g1_id),
        (c2_id, 2, g1_id),
        (q2_id, 3, None),
        (q1_id, 4, None),
        (q3_id, 5, None),
    ]


async def test_question_generator_checkpoint_resume_via_task_manager(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    httpx_mock: HTTPXMock,
) -> None:
    """补充测试：逐大题生成落库并持久化 TaskContext 检查点，第 2 大题失败后可断点续跑跳过第 1 大题。"""
    _clear_env_vars(monkeypatch)
    (
        loader,
        db,
        router,
        task_manager,
        parser,
        knowledge_engine,
        diagram_manager,
        planner,
        spec_generator,
    ) = _build_task9_env(tmp_path)

    blueprint = ExamBlueprint(
        id="bp_resume_gen",
        name="分大题断点续跑蓝图",
        stage="senior",
        subject="数学",
        exam_type="unit",
        total_score=15.0,
        duration_minutes=30,
        difficulty_ratio={"easy": 0.34, "medium": 0.66, "hard": 0.0},
        sections=[
            BlueprintSection(title="一、选择", question_type="single_choice", count=1, score_per_question=5.0),
            BlueprintSection(title="二、解答", question_type="short_answer", count=1, score_per_question=10.0),
        ],
    )
    spec_items = [
        SpecTableItem(
            item_no="1",
            section_index=0,
            section_title="一、选择",
            question_type="single_choice",
            score=5.0,
            difficulty="easy",
            textbook_id="tb",
            unit_id="u1",
            knowledge_point="集合",
        ),
        SpecTableItem(
            item_no="2",
            section_index=1,
            section_title="二、解答",
            question_type="short_answer",
            score=10.0,
            difficulty="medium",
            textbook_id="tb",
            unit_id="u1",
            knowledge_point="函数",
        ),
    ]
    _tb, _units, exam = await _seed_english_or_mixed_exam(
        loader,
        db,
        router,
        parser,
        planner,
        spec_generator,
        subject="数学",
        stage="senior",
        grade="高一",
        blueprint=blueprint,
        spec_items=spec_items,
    )

    generator = QuestionGenerator(db, router, knowledge_engine, diagram_manager, planner)

    async def _gen_handler(ctx: TaskContext, payload: dict[str, Any]) -> dict[str, Any]:
        return await generator.generate_exam_questions(str(payload["exam_id"]), task_ctx=ctx)

    task_manager.register_handler("exam_generate_questions", _gen_handler)

    # 第 1 大题成功，第 2 大题返回 500 模拟中途中断
    sec0_ok = {
        "items": [
            {
                "item_no": "1",
                "question_type": "single_choice",
                "score": 5.0,
                "difficulty": "easy",
                "stem_md": "集合 $\\{1,2\\}$ 的子集个数为（ ）",
                "options": ["A. 2", "B. 3", "C. 4", "D. 5"],
                "answer_md": "C",
                "analysis_md": "$2^2 = 4$",
                "scoring_rubric_md": "5分",
            }
        ]
    }
    sec1_ok = {
        "items": [
            {
                "item_no": "2",
                "question_type": "short_answer",
                "score": 10.0,
                "difficulty": "medium",
                "stem_md": "求函数 $f(x) = x^2 + 1$ 的最小值。",
                "options": [],
                "answer_md": "1",
                "analysis_md": "$x^2 \\ge 0$，故最小值为 $1$。",
                "scoring_rubric_md": "10分",
            }
        ]
    }

    httpx_mock.add_response(
        method="POST",
        url="https://mock-gen.invalid/v1/chat/completions",
        json=_openai_chat_json_response(sec0_ok, total_tokens=70),
        status_code=200,
    )
    httpx_mock.add_response(
        method="POST",
        url="https://mock-gen.invalid/v1/chat/completions",
        status_code=400,
        json={"error": {"message": "simulated bad request"}},
    )

    task_id = task_manager.submit_task("exam_generate_questions", exam["id"], {"exam_id": exam["id"]})
    failed_rec = await task_manager.wait_for_task(task_id, timeout=10.0)
    assert failed_rec.status == "failed"
    assert failed_rec.checkpoint.get("completed_sections") == [0]

    # 恢复第 2 大题响应并断点续跑，不得重复请求第 0 大题
    httpx_mock.add_response(
        method="POST",
        url="https://mock-gen.invalid/v1/chat/completions",
        json=_openai_chat_json_response(sec1_ok, total_tokens=80),
        status_code=200,
    )
    task_manager.resume_task(task_id)
    done_rec = await task_manager.wait_for_task(task_id, timeout=10.0)
    assert done_rec.status == "completed"
    assert done_rec.token_usage["total_tokens"] == 150
    assert len(httpx_mock.get_requests()) == 3

    with db.connect() as conn:
        q_nos = [
            int(r["question_no"])
            for r in conn.execute(
                "SELECT question_no FROM exam_questions WHERE exam_id = ? ORDER BY question_no",
                (exam["id"],),
            ).fetchall()
        ]
    assert q_nos == [1, 2]


async def test_bad_xxe_svg_falls_back_to_manual_image_and_never_persists_dirty_svg(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    httpx_mock: HTTPXMock,
) -> None:
    """补充测试：若模型输出含 XXE DOCTYPE 的恶意/损坏 SVG，绝不入库 figure_assets 并自动标 needs_manual_image。"""
    _clear_env_vars(monkeypatch)
    (
        loader,
        db,
        router,
        _tm,
        parser,
        knowledge_engine,
        diagram_manager,
        planner,
        spec_generator,
    ) = _build_task9_env(tmp_path)

    blueprint = ExamBlueprint(
        id="bp_bad_svg",
        name="非法 SVG 降级测试蓝图",
        stage="junior",
        subject="数学",
        exam_type="unit",
        total_score=10.0,
        duration_minutes=20,
        difficulty_ratio={"easy": 1.0, "medium": 0.0, "hard": 0.0},
        sections=[
            BlueprintSection(title="一、解答题", question_type="short_answer", count=1, score_per_question=10.0),
        ],
    )
    spec_items = [
        SpecTableItem(
            item_no="1",
            section_index=0,
            section_title="一、解答题",
            question_type="short_answer",
            score=10.0,
            difficulty="easy",
            textbook_id="tb",
            unit_id="u1",
            knowledge_point="几何图形",
            allow_figure=True,
        ),
    ]
    _tb, _units, exam = await _seed_english_or_mixed_exam(
        loader,
        db,
        router,
        parser,
        planner,
        spec_generator,
        subject="数学",
        blueprint=blueprint,
        spec_items=spec_items,
    )

    xxe_svg = '<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><svg><text>&xxe;</text></svg>'
    httpx_mock.add_response(
        method="POST",
        url="https://mock-gen.invalid/v1/chat/completions",
        json=_openai_chat_json_response(
            {
                "items": [
                    {
                        "item_no": "1",
                        "question_type": "short_answer",
                        "score": 10.0,
                        "difficulty": "easy",
                        "stem_md": "求图中三角形面积。",
                        "options": [],
                        "answer_md": "6",
                        "analysis_md": "底乘高除以2。",
                        "scoring_rubric_md": "10分",
                        "figure_status": "svg_generated",
                        "figure_hint": "",
                        "svg_content": xxe_svg,
                    }
                ]
            }
        ),
        status_code=200,
    )

    generator = QuestionGenerator(db, router, knowledge_engine, diagram_manager, planner)
    await generator.generate_exam_questions(exam["id"])

    with db.connect() as conn:
        q_row = conn.execute(
            "SELECT id, figure_status, figure_hint FROM exam_questions WHERE exam_id = ?",
            (exam["id"],),
        ).fetchone()
    assert q_row is not None
    assert q_row["figure_status"] == "needs_manual_image"
    assert "安全校验" in q_row["figure_hint"]
    assert diagram_manager.list_figures("question", q_row["id"]) == []


async def test_zero_answer_options_string_booleans_and_writing_audit_handling(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    httpx_mock: HTTPXMock,
) -> None:
    """Fix Round 1 测试 ①②③④：数值 0 全链路不丢失、字符串 'false' 布尔解析、空卷拒审与整卷错误、作文题豁免。"""
    _clear_env_vars(monkeypatch)
    (
        loader,
        db,
        router,
        _tm,
        parser,
        knowledge_engine,
        diagram_manager,
        planner,
        spec_generator,
    ) = _build_task9_env(tmp_path)

    blueprint = ExamBlueprint(
        id="bp_fix1_audit",
        name="数值0与布尔与作文审校测试蓝图",
        stage="junior",
        subject="数学",
        exam_type="unit",
        total_score=30.0,
        duration_minutes=45,
        difficulty_ratio={"easy": 0.4, "medium": 0.3, "hard": 0.3},
        sections=[
            BlueprintSection(title="一、填空选择", question_type="fill_blank", count=2, score_per_question=5.0),
            BlueprintSection(title="二、写作表达", question_type="writing", count=1, score_per_question=20.0),
        ],
    )
    spec_items = [
        SpecTableItem(
            item_no="1",
            section_index=0,
            section_title="一、填空选择",
            question_type="fill_blank",
            score=5.0,
            difficulty="easy",
            textbook_id="tb",
            unit_id="u1",
            knowledge_point="有理数运算",
        ),
        SpecTableItem(
            item_no="2",
            section_index=0,
            section_title="一、填空选择",
            question_type="single_choice",
            score=5.0,
            difficulty="medium",
            textbook_id="tb",
            unit_id="u1",
            knowledge_point="绝对值",
        ),
        SpecTableItem(
            item_no="3",
            section_index=1,
            section_title="二、写作表达",
            question_type="writing",
            score=20.0,
            difficulty="hard",
            textbook_id="tb",
            unit_id="u1",
            knowledge_point="数学小论文",
        ),
    ]
    _tb, _units, exam = await _seed_english_or_mixed_exam(
        loader,
        db,
        router,
        parser,
        planner,
        spec_generator,
        subject="数学",
        blueprint=blueprint,
        spec_items=spec_items,
    )

    auditor = ExamAuditor(db, router, planner)
    # 1. 空试卷调用 audit_exam() 必须显式抛出 ValueError 拒绝标为 audited
    with pytest.raises(ValueError, match="尚无任何题目"):
        await auditor.audit_exam(exam["id"])
    with db.connect() as conn:
        status_before = conn.execute(
            "SELECT status FROM exams WHERE id = ?", (exam["id"],)
        ).fetchone()["status"]
    assert status_before != "audited"

    # 2. 生成题目：第 1 题 answer_md 为数值 0；第 2 题包含 {"label": "A", "text": 0} 选项与幻觉 figure_status="uploaded"
    gen_sec0 = {
        "items": [
            {
                "item_no": "1",
                "question_type": "fill_blank",
                "score": 5.0,
                "difficulty": "easy",
                "stem_md": "计算 $1 + (-1)$ 的值为 ____。",
                "options": [],
                "answer_md": 0,
                "analysis_md": "互为相反数的两数相加得 0。",
                "scoring_rubric_md": "填 0 得 5 分。",
                "figure_status": "uploaded",
            },
            {
                "item_no": "2",
                "question_type": "single_choice",
                "score": 5.0,
                "difficulty": "medium",
                "stem_md": "绝对值等于本身的最小非负数是（ ）",
                "options": [
                    {"label": "A", "text": 0},
                    {"label": "B", "text": 1},
                    {"label": "C", "text": -1},
                    {"label": "D", "text": 2},
                ],
                "answer_md": "A",
                "analysis_md": "0 的绝对值是 0。",
                "scoring_rubric_md": "选 A 得 5 分。",
            },
        ]
    }
    gen_sec1 = {
        "items": [
            {
                "item_no": "3",
                "question_type": "writing",
                "score": 20.0,
                "difficulty": "hard",
                "stem_md": "请以“生活中的负数”为题写一篇不少于 300 字的数学小短文。",
                "options": [],
                "answer_md": "参考范文：温度计上的零下度数……",
                "analysis_md": "言之有理即可。",
                "scoring_rubric_md": "切合题意得 20 分。",
            }
        ]
    }
    for p in (gen_sec0, gen_sec1):
        httpx_mock.add_response(
            method="POST",
            url="https://mock-gen.invalid/v1/chat/completions",
            json=_openai_chat_json_response(p),
            status_code=200,
        )

    generator = QuestionGenerator(db, router, knowledge_engine, diagram_manager, planner)
    await generator.generate_exam_questions(exam["id"])

    with db.connect() as conn:
        q_rows = conn.execute(
            "SELECT * FROM exam_questions WHERE exam_id = ? ORDER BY question_no ASC",
            (exam["id"],),
        ).fetchall()
    assert len(q_rows) == 3
    assert q_rows[0]["answer_md"] == "0"
    assert q_rows[0]["figure_status"] == "none"  # 全新命题幻觉 "uploaded" 归一化为 "none"
    assert json.loads(q_rows[1]["options_json"])[0] == "A. 0"

    # 3. 独立二次验算：
    # - 第 1 题：返回数值 independent_answer=0 及字符串 "false" 布尔标志
    # - 第 2 题：返回一致 "A" 及字符串 "false"
    # - 第 3 题（作文题）：返回 independent_answer="" 及字符串 "false"
    verify_resps = [
        {
            "independent_answer": 0,
            "solving_steps": "1 - 1 = 0",
            "has_contradiction": "false",
            "contradiction_reason": "",
            "out_of_scope": "false",
            "out_of_scope_reason": "",
        },
        {
            "independent_answer": "A",
            "solving_steps": "最小非负数为 0，选 A。",
            "has_contradiction": "FALSE",
            "contradiction_reason": "",
            "out_of_scope": "0",
            "out_of_scope_reason": "",
        },
        {
            "independent_answer": "",
            "solving_steps": "写作题意清晰无矛盾且未超纲。",
            "has_contradiction": "false",
            "contradiction_reason": "",
            "out_of_scope": "false",
            "out_of_scope_reason": "",
        },
    ]
    for resp in verify_resps:
        httpx_mock.add_response(
            method="POST",
            url="https://mock-verify.invalid/v1/chat/completions",
            json=_openai_chat_json_response(resp, model="mock-verify-model"),
            status_code=200,
        )

    audit_summary = await auditor.audit_exam(exam["id"])
    assert audit_summary["rule_ok"] is True
    assert audit_summary["overall_result"] == "passed"
    assert audit_summary["status"] == "audited"
    assert audit_summary["counts"] == {"passed": 3, "warning": 0, "failed": 0}

    # 4. 验证存在整卷级 exam_errors（总分与实际不符）时，audit_exam 拒绝标记为 audited 且暴露 rule_ok=False
    with db.connect() as conn:
        conn.execute("UPDATE exams SET total_score = 99.0 WHERE id = ?", (exam["id"],))
        conn.execute("UPDATE exam_questions SET audit_status = 'pending' WHERE exam_id = ?", (exam["id"],))
    for resp in verify_resps:
        httpx_mock.add_response(
            method="POST",
            url="https://mock-verify.invalid/v1/chat/completions",
            json=_openai_chat_json_response(resp, model="mock-verify-model"),
            status_code=200,
        )
    broken_audit = await auditor.audit_exam(exam["id"])
    assert broken_audit["rule_ok"] is False
    assert broken_audit["overall_result"] == "failed"
    assert broken_audit["status"] != "audited"
    assert len(broken_audit["exam_errors"]) >= 1


async def test_regenerate_preserves_uploaded_figure_and_zero_answer(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    httpx_mock: HTTPXMock,
) -> None:
    """Fix Round 1 测试 ⑤：已挂手工图的题目重出后保持 figure_status='uploaded'，且重出支持数值 0 答案。"""
    _clear_env_vars(monkeypatch)
    (
        loader,
        db,
        router,
        _tm,
        parser,
        knowledge_engine,
        diagram_manager,
        planner,
        spec_generator,
    ) = _build_task9_env(tmp_path)

    blueprint = ExamBlueprint(
        id="bp_fix1_upload",
        name="手工配图保留与0答案重出蓝图",
        stage="junior",
        subject="数学",
        exam_type="unit",
        total_score=10.0,
        duration_minutes=20,
        difficulty_ratio={"easy": 1.0, "medium": 0.0, "hard": 0.0},
        sections=[
            BlueprintSection(title="一、填空", question_type="fill_blank", count=1, score_per_question=10.0),
        ],
    )
    spec_items = [
        SpecTableItem(
            item_no="1",
            section_index=0,
            section_title="一、填空",
            question_type="fill_blank",
            score=10.0,
            difficulty="easy",
            textbook_id="tb",
            unit_id="u1",
            knowledge_point="函数图像",
            allow_figure=True,
        ),
    ]
    _tb, _units, exam = await _seed_english_or_mixed_exam(
        loader,
        db,
        router,
        parser,
        planner,
        spec_generator,
        subject="数学",
        blueprint=blueprint,
        spec_items=spec_items,
    )

    q_id = "q_uploaded_keep"
    with db.connect() as conn:
        conn.execute(
            """
            INSERT INTO exam_questions (
                id, exam_id, group_id, section_index, section_title, question_no,
                question_type, score, difficulty, knowledge_tags_json, stem_md,
                options_json, answer_md, analysis_md, scoring_rubric_md,
                figure_status, figure_hint, audit_status, sort_order
            ) VALUES (?, ?, NULL, 0, '一、填空', 1, 'fill_blank', 10.0, 'easy', '["函数图像"]',
                      '观察下图求截距。', '[]', '1', '旧解析', '10分',
                      'uploaded', '手工上传函数图', 'warning', 0)
            """,
            (q_id, exam["id"]),
        )
        conn.execute("UPDATE exams SET total_score = 10.0 WHERE id = ?", (exam["id"],))

    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 64, 64), 0)
    pix.set_rect(pix.irect, (200, 210, 220))
    png_bytes = pix.tobytes("png")
    diagram_manager.attach_uploaded_image("question", q_id, "hand_graph.png", png_bytes, caption="手工配图")

    editor = ExamEditor(db, router, knowledge_engine, diagram_manager, planner)
    httpx_mock.add_response(
        method="POST",
        url="https://mock-gen.invalid/v1/chat/completions",
        json=_openai_chat_json_response(
            {
                "stem_md": "根据配图求函数图像经过原点的纵坐标值为 ____。",
                "options": [],
                "answer_md": 0,
                "analysis_md": "图像过原点，纵坐标为 0。",
                "scoring_rubric_md": "10分",
                "figure_status": "none",
                "figure_hint": "手工上传函数图",
            }
        ),
        status_code=200,
    )

    updated = await editor.regenerate_question(q_id, instruction="保留原图微调问题")
    assert updated["answer_md"] == "0"
    assert updated["figure_status"] == "uploaded"
    assert updated["audit_status"] == "pending"
    assert len(updated["figure_assets"]) == 1
    assert updated["figure_assets"][0]["source_type"] == "upload"

