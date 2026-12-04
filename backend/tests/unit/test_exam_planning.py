"""Task 8 单元测试：四类试卷范围规划、跨册防超纲、前置缺页补齐编排与双向细目表引擎。"""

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
from app.exam import (
    ScopePlanner,
    ScopePreflightReport,
    SpecGenerator,
    SpecTableItem,
    SpecValidationError,
)
from app.knowledge import KnowledgeEngine
from app.llm import LLMRouter, TokenUsage
from app.parser import BasePageImageParser, HybridUnitParser, ParsedPageResult, TocExtractor, TocNode
from app.sources import LocalPdfSource
from app.tasks import TaskManager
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


def _create_raster_png_bytes(width: int = 320, height: int = 440) -> bytes:
    """生成纯内存光栅 PNG 图像，用于构造扫描版 PDF 页面。"""
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, width, height), 0)
    pix.set_rect(pix.irect, (225, 232, 240))
    return pix.tobytes("png")


def _build_mixed_pdf(page_modes: list[str]) -> bytes:
    """按指定每页类型（'text' / 'scan'）构造真实 PDF 字节流。"""
    doc = pymupdf.open()
    raster_bytes = _create_raster_png_bytes()
    try:
        for idx, mode in enumerate(page_modes, start=1):
            page = doc.new_page(width=595, height=842)
            if mode == "text":
                page.insert_text(
                    (60, 80),
                    f"第 {idx} 页 高中数学核心概念与定理推导：设集合 A 与集合 B 满足包含关系，"
                    f"函数 y = f(x) 在区间上单调递增，请结合图像分析性质并完成典型例题。",
                    fontname="china-s",
                    fontsize=12,
                )
                page.insert_text(
                    (60, 140),
                    f"Page {idx} textbook content for unit testing with sufficient effective text characters. "
                    * 2,
                    fontsize=11,
                )
            elif mode == "scan":
                page.insert_image(page.rect, stream=raster_bytes, keep_proportion=False)
            else:
                raise ValueError(f"未知测试页面模式: {mode}")
        return doc.tobytes()
    finally:
        doc.close()


class _CountingImageParser(BasePageImageParser):
    """记录 VLM 调用页码并贡献可观测 Token 用量的测试图像解析插件。"""

    parser_type = "vlm"

    def __init__(self) -> None:
        self.called_pages: list[int] = []

    async def parse_page_image(
        self,
        image_bytes: bytes,
        page_no: int,
        context: dict[str, Any],
    ) -> ParsedPageResult:
        self.called_pages.append(page_no)
        return ParsedPageResult(
            markdown_content=f"### 第 {page_no} 页视觉转录\n\n已知函数 $f(x) = x^2 - 2x + 3$。",
            has_figures=False,
            quality_flag="ok",
            usage=TokenUsage(prompt_tokens=100, completion_tokens=50, total_tokens=150),
        )


def _build_test_env(
    tmp_path: Path,
) -> tuple[ConfigLoader, DatabaseManager, LLMRouter, TaskManager, HybridUnitParser, KnowledgeEngine, _CountingImageParser]:
    """构建 Task 8 测试所需完整组件栈。"""
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "learneasy_task8.db"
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
            "toc_scan_pages": 6,
            "render_dpi": 96,
            "min_text_chars_per_page": 80,
            "max_image_coverage_ratio": 0.55,
        },
        "llm": {
            "default": {
                "base_url": "https://mock-exam.invalid/v1",
                "api_key": "test-exam-key",
                "model": "mock-gen-model",
                "timeout_seconds": 15.0,
                "max_retries": 0,
                "temperature": 0.1,
                "max_concurrency": 2,
            }
        },
    }
    yaml_path.write_text(
        yaml.safe_dump(yaml_payload, allow_unicode=True),
        encoding="utf-8",
    )
    loader = ConfigLoader(yaml_path, db, secrets)
    router = LLMRouter(loader)
    task_manager = TaskManager(db)
    image_parser = _CountingImageParser()
    parser = HybridUnitParser(loader, db, image_parser)
    knowledge_engine = KnowledgeEngine(db, router)
    return loader, db, router, task_manager, parser, knowledge_engine, image_parser


def _seed_textbook_with_units(
    loader: ConfigLoader,
    db: DatabaseManager,
    router: LLMRouter,
    *,
    filename: str,
    title: str,
    stage: str,
    grade: str,
    term: str,
    subject: str,
    page_modes: list[str],
    unit_specs: list[tuple[str, str, int, int]],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """导入测试 PDF 并保存指定目录节点，unit_specs 元素为 (level, title, start_page, end_page)。"""
    source = LocalPdfSource(loader, db)
    pdf_bytes = _build_mixed_pdf(page_modes)
    textbook = source.import_uploaded_pdf(
        filename=filename,
        content=pdf_bytes,
        metadata={
            "title": title,
            "stage": stage,
            "grade": grade,
            "term": term,
            "subject": subject,
            "publisher_version": "人教A版",
            "edition_year": "2024",
        },
    )
    nodes = [
        TocNode(
            level=lvl,  # type: ignore[arg-type]
            title=u_title,
            sort_order=idx,
            start_page=start_p,
            end_page=end_p,
        )
        for idx, (lvl, u_title, start_p, end_p) in enumerate(unit_specs, start=1)
    ]
    extractor = TocExtractor(loader, db, router)
    units = extractor.save_units(textbook["id"], nodes)
    return textbook, units


def _make_sample_blueprint(
    *,
    stage: str = "senior",
    subject: str = "数学",
    exam_type: str = "final",
) -> ExamBlueprint:
    """构造用于测试的轻量标准试卷蓝图（总分 30 分：选择 2×5=10 + 解答 2 题合计 20）。"""
    return ExamBlueprint(
        id=f"test_{stage}_{subject}_{exam_type}",
        name="测试用天津高一数学期末简化蓝图",
        stage=stage,  # type: ignore[arg-type]
        subject=subject,
        exam_type=exam_type,  # type: ignore[arg-type]
        total_score=30.0,
        duration_minutes=60,
        difficulty_ratio={"easy": 0.4, "medium": 0.4, "hard": 0.2},
        sections=[
            BlueprintSection(
                title="一、选择题",
                question_type="single_choice",
                count=2,
                score_per_question=5.0,
            ),
            BlueprintSection(
                title="二、解答题",
                question_type="short_answer",
                count=2,
                section_total_score=20.0,
            ),
        ],
    )


def _valid_knowledge_payload(unit_title: str) -> dict[str, Any]:
    """返回符合 KnowledgeSections 的模拟大模型 JSON 响应。"""
    return {
        "mindmap_mermaid": f'flowchart TD\n    root["{unit_title}"] --> p1["核心概念"]',
        "core_points": [
            {
                "title": f"{unit_title}核心概念",
                "summary": "掌握定义、性质与基本运算",
                "detail_md": "严格依据教材推导过程掌握应用条件。",
                "page_refs": [1],
            }
        ],
        "key_difficulties": [
            {
                "title": "性质综合运用",
                "difficulty_analysis": "分类讨论易遗漏边界条件",
                "breakthrough_method": "先画图定位临界点再分情况求解",
                "page_refs": [2],
            }
        ],
        "common_pitfalls": [
            {
                "title": "忽略定义域约束",
                "misconception": "直接代换求解未验证端点",
                "correction": "解题第一步先写明定义域",
            }
        ],
        "worked_examples": [
            {
                "title": "例题 1",
                "problem_md": "求函数 $f(x)=x^2-2x+3$ 在 $[0,3]$ 上的最值。",
                "hint_md": "配方并比较对称轴与区间位置。",
                "solution_md": "最小值为 $2$，最大值为 $6$。",
                "variation_md": "若区间改为 $[2,4]$ 求值域。",
            }
        ],
        "tianjin_exam_tips": ["天津期末常在选填压轴考查二次函数区间最值与分类讨论"],
    }


def _openai_chat_json_response(payload: dict[str, Any], *, total_tokens: int = 120) -> dict[str, Any]:
    """包装为标准 OpenAI chat/completions JSON 响应体。"""
    prompt_tokens = total_tokens // 2
    completion_tokens = total_tokens - prompt_tokens
    return {
        "id": "chatcmpl-test",
        "model": "mock-gen-model",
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


def test_default_unit_suggestions_for_four_exam_types(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """测试 1：四类试卷在 6 单元/5 单元教材上的默认推荐单元数量（含 ceil(N/2) 与无 unit 兜底）。"""
    _clear_env_vars(monkeypatch)
    loader, db, router, task_manager, parser, knowledge_engine, _ = _build_test_env(tmp_path)
    spec_generator = SpecGenerator(db, router, knowledge_engine)
    planner = ScopePlanner(db, parser, knowledge_engine, task_manager, spec_generator)

    tb6, units6 = _seed_textbook_with_units(
        loader,
        db,
        router,
        filename="math_6u.pdf",
        title="高中数学 6 单元",
        stage="senior",
        grade="高一",
        term="上册",
        subject="数学",
        page_modes=["text"] * 6,
        unit_specs=[("unit", f"第{i}章", i, i) for i in range(1, 7)],
    )
    ids6 = [u["id"] for u in units6]

    assert planner.suggest_default_units(tb6["id"], "unit") == ids6[:1]
    assert planner.suggest_default_units(tb6["id"], "monthly") == ids6[:2]
    assert planner.suggest_default_units(tb6["id"], "midterm") == ids6[:3]
    assert planner.suggest_default_units(tb6["id"], "final") == ids6

    # 奇数 5 单元教材：midterm 推荐 ceil(5/2) = 3 个
    tb5, units5 = _seed_textbook_with_units(
        loader,
        db,
        router,
        filename="math_5u.pdf",
        title="高中数学 5 单元",
        stage="senior",
        grade="高一",
        term="下册",
        subject="数学",
        page_modes=["text"] * 5,
        unit_specs=[("unit", f"第{i}章", i, i) for i in range(1, 6)],
    )
    ids5 = [u["id"] for u in units5]
    assert planner.suggest_default_units(tb5["id"], "midterm") == ids5[:3]

    # 无 level='unit' 时回退取顶层节点
    tb_lessons, lessons_only = _seed_textbook_with_units(
        loader,
        db,
        router,
        filename="lessons_only.pdf",
        title="无单元层级仅课节教材",
        stage="primary",
        grade="三年级",
        term="上册",
        subject="语文",
        page_modes=["text"] * 4,
        unit_specs=[("lesson", f"第{i}课", i, i) for i in range(1, 5)],
    )
    assert planner.suggest_default_units(tb_lessons["id"], "midterm") == [
        lessons_only[0]["id"],
        lessons_only[1]["id"],
    ]

    with pytest.raises(ValueError, match="试卷类型"):
        planner.suggest_default_units(tb6["id"], "invalid_type")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="教材不存在"):
        planner.suggest_default_units("missing-book-id", "unit")


def test_cross_book_rejects_mismatched_subject_or_stage(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """测试 2（钉死 Review Focus #4 前半）：支持同科跨册并精确汇总禁区，严格拒绝混选学科/学段。"""
    _clear_env_vars(monkeypatch)
    loader, db, router, task_manager, parser, knowledge_engine, _ = _build_test_env(tmp_path)
    planner = ScopePlanner(db, parser, knowledge_engine, task_manager)

    # 高中数学必修一（4 单元）与必修二（3 单元）
    b1, b1_units = _seed_textbook_with_units(
        loader,
        db,
        router,
        filename="senior_math_b1.pdf",
        title="高中数学 必修第一册",
        stage="senior",
        grade="高一",
        term="上册",
        subject="数学",
        page_modes=["text"] * 4,
        unit_specs=[
            ("unit", "必修一第一章 集合与逻辑", 1, 1),
            ("unit", "必修一第二章 一元二次不等式", 2, 2),
            ("unit", "必修一第三章 函数的概念与性质", 3, 3),
            ("unit", "必修一第四章 指数函数与对数函数", 4, 4),
        ],
    )
    b2, b2_units = _seed_textbook_with_units(
        loader,
        db,
        router,
        filename="senior_math_b2.pdf",
        title="高中数学 必修第二册",
        stage="senior",
        grade="高一",
        term="下册",
        subject="数学",
        page_modes=["text"] * 3,
        unit_specs=[
            ("unit", "必修二第六章 平面向量", 1, 1),
            ("unit", "必修二第七章 复数", 2, 2),
            ("unit", "必修二第八章 立体几何初步", 3, 3),
        ],
    )
    # 干扰教材：高中物理、初中数学
    _, phys_units = _seed_textbook_with_units(
        loader,
        db,
        router,
        filename="senior_physics.pdf",
        title="高中物理 必修一",
        stage="senior",
        grade="高一",
        term="上册",
        subject="物理",
        page_modes=["text"] * 2,
        unit_specs=[("unit", "第一章 运动的描述", 1, 2)],
    )
    _, junior_math_units = _seed_textbook_with_units(
        loader,
        db,
        router,
        filename="junior_math.pdf",
        title="初中数学 七年级上",
        stage="junior",
        grade="七年级",
        term="上册",
        subject="数学",
        page_modes=["text"] * 2,
        unit_specs=[("unit", "第一章 有理数", 1, 2)],
    )

    # 1. 合法同段同科跨册：必修一选前 2 章 + 必修二选第 1 章
    selected_cross = [b1_units[0]["id"], b1_units[1]["id"], b2_units[0]["id"]]
    report = planner.preflight_scope("senior", "数学", selected_cross)
    assert isinstance(report, ScopePreflightReport)
    assert report.valid is True
    assert report.stage == "senior"
    assert report.subject == "数学"
    assert report.source_textbook_ids == [b1["id"], b2["id"]]
    assert report.forbidden_future_topics == [
        "必修一第三章 函数的概念与性质",
        "必修一第四章 指数函数与对数函数",
        "必修二第七章 复数",
        "必修二第八章 立体几何初步",
    ]

    # 2. 跳选单元：必修一仅选第 1 章与第 3 章 -> 仅第 4 章属于未学禁区，第 2 章不算未来禁区
    skip_report = planner.preflight_scope(
        "senior",
        "数学",
        [b1_units[0]["id"], b1_units[2]["id"]],
    )
    assert skip_report.forbidden_future_topics == ["必修一第四章 指数函数与对数函数"]

    # 3. 混选不同学科（高中数学 + 高中物理）必须抛出 ValueError
    with pytest.raises(ValueError, match="学科"):
        planner.preflight_scope(
            "senior",
            "数学",
            [b1_units[0]["id"], phys_units[0]["id"]],
        )

    # 4. 混选不同学段（高中数学 + 初中数学）必须抛出 ValueError
    with pytest.raises(ValueError, match="学段"):
        planner.preflight_scope(
            "senior",
            "数学",
            [b1_units[0]["id"], junior_math_units[0]["id"]],
        )

    # 5. 创建试卷：混选被拒绝；合法跨册正确落库 exams 与 exam_source_units
    blueprint = _make_sample_blueprint(stage="senior", subject="数学", exam_type="final")
    with pytest.raises(ValueError, match="学科"):
        planner.create_exam_draft(
            title="非法混选试卷",
            stage="senior",
            grade="高一",
            subject="数学",
            exam_type="final",
            unit_ids=[b1_units[0]["id"], phys_units[0]["id"]],
            blueprint=blueprint,
        )

    exam = planner.create_exam_draft(
        title="高一数学必修一+二跨册期末卷",
        stage="senior",
        grade="高一",
        subject="数学",
        exam_type="final",
        unit_ids=selected_cross,
        blueprint=blueprint,
        audit_enabled=True,
    )
    assert exam["primary_textbook_id"] == b1["id"]
    assert exam["source_textbook_ids"] == [b1["id"], b2["id"]]
    assert exam["status"] == "draft"
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT textbook_id, unit_id FROM exam_source_units WHERE exam_id = ? ORDER BY sort_order ASC",
            (exam["id"],),
        ).fetchall()
    assert [(r["textbook_id"], r["unit_id"]) for r in rows] == [
        (b1["id"], b1_units[0]["id"]),
        (b1["id"], b1_units[1]["id"]),
        (b2["id"], b2_units[0]["id"]),
    ]


async def test_preflight_detects_missing_pages_and_runs_compound_prepare_pipeline(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    httpx_mock: HTTPXMock,
) -> None:
    """测试 3：前置盘点缺失文本页/VLM扫描页/知识点，并通过 TaskManager 一键串联补齐并生成细目表。"""
    _clear_env_vars(monkeypatch)
    loader, db, router, task_manager, parser, knowledge_engine, image_parser = _build_test_env(
        tmp_path
    )
    spec_generator = SpecGenerator(db, router, knowledge_engine)
    planner = ScopePlanner(db, parser, knowledge_engine, task_manager, spec_generator)

    # 单元 1（p1 文本 + p2 扫描 + p3 扫描），单元 2（p4-p5 文本）
    tb, units = _seed_textbook_with_units(
        loader,
        db,
        router,
        filename="prepare_pipeline.pdf",
        title="高中数学 必修一",
        stage="senior",
        grade="高一",
        term="上册",
        subject="数学",
        page_modes=["text", "scan", "scan", "text", "text"],
        unit_specs=[
            ("unit", "第一章 集合与常用逻辑用语", 1, 3),
            ("unit", "第二章 一元二次函数与方程", 4, 5),
        ],
    )
    unit1_id = units[0]["id"]
    unit2_id = units[1]["id"]

    # 预先完成单元 2 的解析与知识点生成，模拟“部分就绪、单元 1 缺失”的真实场景
    await parser.parse_unit(unit2_id)
    httpx_mock.add_response(
        method="POST",
        url="https://mock-exam.invalid/v1/chat/completions",
        json=_openai_chat_json_response(_valid_knowledge_payload("第二章 一元二次函数与方程"), total_tokens=80),
        status_code=200,
    )
    await knowledge_engine.generate_guide(unit2_id)

    # 前置盘点：单元 1 缺失 1 文本页 + 2 VLM 扫描页 + 1 个缺失知识点单元
    report = planner.preflight_scope("senior", "数学", [unit1_id, unit2_id])
    assert report.valid is True
    assert report.needs_preparation is True
    assert report.missing_text_pages == 1
    assert report.missing_vlm_pages == 2
    assert report.missing_knowledge_unit_ids == [unit1_id]
    assert report.estimated_steps == 5

    blueprint = _make_sample_blueprint(stage="senior", subject="数学", exam_type="midterm")
    exam = planner.create_exam_draft(
        title="高一数学期中测试卷",
        stage="senior",
        grade="高一",
        subject="数学",
        exam_type="midterm",
        unit_ids=[unit1_id, unit2_id],
        blueprint=blueprint,
    )

    # 准备流水线阶段 2（单元 1 知识点生成）与阶段 3（双向细目表生成）的 LLM Mock 响应
    spec_payload = {
        "items": [
            {
                "item_no": "1",
                "section_index": 0,
                "section_title": "一、选择题",
                "question_type": "single_choice",
                "score": 5.0,
                "difficulty": "easy",
                "textbook_id": tb["id"],
                "unit_id": unit1_id,
                "knowledge_point": "集合的基本运算",
            },
            {
                "item_no": "2",
                "section_index": 0,
                "section_title": "一、选择题",
                "question_type": "single_choice",
                "score": 5.0,
                "difficulty": "medium",
                "textbook_id": tb["id"],
                "unit_id": unit2_id,
                "knowledge_point": "一元二次不等式求解",
            },
            {
                "item_no": "3",
                "section_index": 1,
                "section_title": "二、解答题",
                "question_type": "short_answer",
                "score": 10.0,
                "difficulty": "medium",
                "textbook_id": tb["id"],
                "unit_id": unit1_id,
                "knowledge_point": "充分条件与必要条件证明",
            },
            {
                "item_no": "4",
                "section_index": 1,
                "section_title": "二、解答题",
                "question_type": "short_answer",
                "score": 10.0,
                "difficulty": "hard",
                "textbook_id": tb["id"],
                "unit_id": unit2_id,
                "knowledge_point": "二次函数区间最值综合",
            },
        ]
    }
    httpx_mock.add_response(
        method="POST",
        url="https://mock-exam.invalid/v1/chat/completions",
        json=_openai_chat_json_response(_valid_knowledge_payload("第一章 集合与常用逻辑用语"), total_tokens=110),
        status_code=200,
    )
    httpx_mock.add_response(
        method="POST",
        url="https://mock-exam.invalid/v1/chat/completions",
        json=_openai_chat_json_response(spec_payload, total_tokens=140),
        status_code=200,
    )

    task_id = planner.submit_prepare_and_spec_pipeline(exam["id"])
    parent_record = await task_manager.wait_for_task(task_id, timeout=10.0)
    assert parent_record.status == "completed"
    assert parent_record.progress_percent == 100.0
    # 阶段 1（2 个扫描页×150=300）+ 阶段 2（110）+ 阶段 3（140）= 550
    assert parent_record.token_usage["total_tokens"] == 550

    # 验证 3 个子阶段任务按顺序创建且全部 completed
    children = task_manager.list_tasks(parent_task_id=task_id)
    child_types = {c.task_type: c.status for c in children}
    assert child_types == {
        "exam_parse_stage": "completed",
        "exam_knowledge_stage": "completed",
        "exam_spec_stage": "completed",
    }

    # 验证图像解析仅调用了 p2, p3 两个缺失扫描页
    assert image_parser.called_pages == [2, 3]
    # 验证单元 1 页面解析缓存与知识点讲义已落库
    assert len(parser.get_unit_parsed_pages(unit1_id)) == 3
    guide1 = knowledge_engine.get_guide(unit1_id)
    assert guide1 is not None

    # 验证试卷双向细目表落库及状态流转
    with db.connect() as conn:
        exam_row = conn.execute(
            "SELECT spec_table_json, status FROM exams WHERE id = ?",
            (exam["id"],),
        ).fetchone()
    assert exam_row is not None
    assert exam_row["status"] == "spec_ready"
    saved_spec = json.loads(exam_row["spec_table_json"])
    assert len(saved_spec) == 4
    assert sum(item["score"] for item in saved_spec) == 30.0

    # 流水线完成后再次盘点，全部前置依赖归零
    after_report = planner.preflight_scope("senior", "数学", [unit1_id, unit2_id])
    assert after_report.needs_preparation is False
    assert after_report.missing_text_pages == 0
    assert after_report.missing_vlm_pages == 0
    assert after_report.missing_knowledge_unit_ids == []


async def test_spec_table_validator_enforces_total_score_and_unit_coverage(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    httpx_mock: HTTPXMock,
) -> None:
    """测试 4：双向细目表刚性校验总分/大题分值/单元覆盖，及 AI 首次偏离后 1 次自动纠偏重试。"""
    _clear_env_vars(monkeypatch)
    loader, db, router, task_manager, parser, knowledge_engine, _ = _build_test_env(tmp_path)
    spec_generator = SpecGenerator(db, router, knowledge_engine)
    planner = ScopePlanner(db, parser, knowledge_engine, task_manager, spec_generator)

    tb, units = _seed_textbook_with_units(
        loader,
        db,
        router,
        filename="spec_validation.pdf",
        title="高中数学 必修一",
        stage="senior",
        grade="高一",
        term="上册",
        subject="数学",
        page_modes=["text", "text"],
        unit_specs=[
            ("unit", "第一章 集合", 1, 1),
            ("unit", "第二章 函数", 2, 2),
        ],
    )
    u1_id, u2_id = units[0]["id"], units[1]["id"]
    blueprint = _make_sample_blueprint(stage="senior", subject="数学", exam_type="final")
    unit_ids = [u1_id, u2_id]

    def _item(
        no: str,
        sec_idx: int,
        score: float,
        uid: str,
        difficulty: str = "medium",
    ) -> SpecTableItem:
        return SpecTableItem(
            item_no=no,
            section_index=sec_idx,
            section_title=blueprint.sections[sec_idx].title,
            question_type=blueprint.sections[sec_idx].question_type,
            score=score,
            difficulty=difficulty,  # type: ignore[arg-type]
            textbook_id=tb["id"],
            unit_id=uid,
            knowledge_point="核心考点",
        )

    # 1. 空列表抛 SpecValidationError
    with pytest.raises(SpecValidationError, match="不能为空"):
        spec_generator.validate_spec_table([], blueprint, unit_ids)

    # 2. 总分偏离蓝图总分（30 != 28）
    with pytest.raises(SpecValidationError, match="总分"):
        spec_generator.validate_spec_table(
            [
                _item("1", 0, 5.0, u1_id, "easy"),
                _item("2", 0, 5.0, u2_id, "medium"),
                _item("3", 1, 9.0, u1_id, "medium"),
                _item("4", 1, 9.0, u2_id, "hard"),
            ],
            blueprint,
            unit_ids,
        )

    # 3. 总分等于 30，但两大题分值配置不匹配（12 + 18 != 10 + 20）
    with pytest.raises(SpecValidationError, match="大题"):
        spec_generator.validate_spec_table(
            [
                _item("1", 0, 6.0, u1_id, "easy"),
                _item("2", 0, 6.0, u2_id, "medium"),
                _item("3", 1, 9.0, u1_id, "medium"),
                _item("4", 1, 9.0, u2_id, "hard"),
            ],
            blueprint,
            unit_ids,
        )

    # 4. 遗漏已选单元 u2_id
    with pytest.raises(SpecValidationError, match="未覆盖"):
        spec_generator.validate_spec_table(
            [
                _item("1", 0, 5.0, u1_id, "easy"),
                _item("2", 0, 5.0, u1_id, "medium"),
                _item("3", 1, 10.0, u1_id, "medium"),
                _item("4", 1, 10.0, u1_id, "hard"),
            ],
            blueprint,
            unit_ids,
        )

    # 5. 引用非法未选单元
    with pytest.raises(SpecValidationError, match="unit_id"):
        spec_generator.validate_spec_table(
            [
                _item("1", 0, 5.0, u1_id, "easy"),
                _item("2", 0, 5.0, "unknown-unit", "medium"),
                _item("3", 1, 10.0, u1_id, "medium"),
                _item("4", 1, 10.0, u2_id, "hard"),
            ],
            blueprint,
            unit_ids,
        )

    # 5b. 难度分布严重偏离蓝图 difficulty_ratio（如全 hard）必须抛 SpecValidationError
    with pytest.raises(SpecValidationError, match="难度"):
        spec_generator.validate_spec_table(
            [
                _item("1", 0, 5.0, u1_id, "hard"),
                _item("2", 0, 5.0, u2_id, "hard"),
                _item("3", 1, 10.0, u1_id, "hard"),
                _item("4", 1, 10.0, u2_id, "hard"),
            ],
            blueprint,
            unit_ids,
        )

    # 6. 验证 generate_spec_table() 在首次 AI 返回总分与覆盖错误时自动附带错误信息重试 1 次并成功落库
    await parser.parse_unit(u1_id)
    await parser.parse_unit(u2_id)
    exam = planner.create_exam_draft(
        title="高一数学细目表纠偏测试卷",
        stage="senior",
        grade="高一",
        subject="数学",
        exam_type="final",
        unit_ids=unit_ids,
        blueprint=blueprint,
    )

    bad_first_payload = {
        "items": [
            {"item_no": "1", "section_index": 0, "score": 4.0, "difficulty": "easy", "textbook_id": tb["id"], "unit_id": u1_id, "knowledge_point": "集合"},
            {"item_no": "2", "section_index": 0, "score": 5.0, "difficulty": "medium", "textbook_id": tb["id"], "unit_id": u1_id, "knowledge_point": "命题"},
            {"item_no": "3", "section_index": 1, "score": 10.0, "difficulty": "medium", "textbook_id": tb["id"], "unit_id": u1_id, "knowledge_point": "逻辑"},
            {"item_no": "4", "section_index": 1, "score": 10.0, "difficulty": "hard", "textbook_id": tb["id"], "unit_id": u1_id, "knowledge_point": "综合"},
        ]
    }
    good_retry_payload = {
        "items": [
            {"item_no": "1", "section_index": 0, "score": 5.0, "difficulty": "easy", "textbook_id": tb["id"], "unit_id": u1_id, "knowledge_point": "集合运算"},
            {"item_no": "2", "section_index": 0, "score": 5.0, "difficulty": "medium", "textbook_id": tb["id"], "unit_id": u2_id, "knowledge_point": "函数单调性"},
            {"item_no": "3", "section_index": 1, "score": 10.0, "difficulty": "medium", "textbook_id": tb["id"], "unit_id": u1_id, "knowledge_point": "充分必要条件"},
            {"item_no": "4", "section_index": 1, "score": 10.0, "difficulty": "hard", "textbook_id": tb["id"], "unit_id": u2_id, "knowledge_point": "函数最值综合"},
        ]
    }
    httpx_mock.add_response(
        method="POST",
        url="https://mock-exam.invalid/v1/chat/completions",
        json=_openai_chat_json_response(bad_first_payload, total_tokens=100),
        status_code=200,
    )
    httpx_mock.add_response(
        method="POST",
        url="https://mock-exam.invalid/v1/chat/completions",
        json=_openai_chat_json_response(good_retry_payload, total_tokens=110),
        status_code=200,
    )

    generated_items = await spec_generator.generate_spec_table(exam["id"], blueprint, unit_ids)
    assert len(generated_items) == 4
    assert sum(item.score for item in generated_items) == 30.0
    assert {item.unit_id for item in generated_items} == {u1_id, u2_id}

    requests = httpx_mock.get_requests()
    assert len(requests) == 2
    retry_body = json.loads(requests[1].content.decode("utf-8"))
    retry_text = json.dumps(retry_body["messages"], ensure_ascii=False)
    assert "总分" in retry_text or "29" in retry_text

    # 验证人工调整保存 save_spec_table
    adjusted = [item.model_copy(update={"difficulty": "hard"}) if item.item_no == "2" else item for item in generated_items]
    saved_adjusted = spec_generator.save_spec_table(exam["id"], adjusted)
    assert saved_adjusted[1].difficulty == "hard"

    # 若两次 AI 返回均不合规，必须抛出 SpecValidationError
    httpx_mock.add_response(
        method="POST",
        url="https://mock-exam.invalid/v1/chat/completions",
        json=_openai_chat_json_response(bad_first_payload),
        status_code=200,
    )
    httpx_mock.add_response(
        method="POST",
        url="https://mock-exam.invalid/v1/chat/completions",
        json=_openai_chat_json_response(bad_first_payload),
        status_code=200,
    )
    with pytest.raises(SpecValidationError):
        await spec_generator.generate_spec_table(exam["id"], blueprint, unit_ids)


async def test_prepare_pipeline_checkpoint_resume_skips_completed_stages(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    httpx_mock: HTTPXMock,
) -> None:
    """补充测试：复合流水线阶段 3 失败后从断点续跑，跳过已落库的阶段 1 与阶段 2。"""
    _clear_env_vars(monkeypatch)
    loader, db, router, task_manager, parser, knowledge_engine, image_parser = _build_test_env(
        tmp_path
    )
    spec_generator = SpecGenerator(db, router, knowledge_engine)
    planner = ScopePlanner(db, parser, knowledge_engine, task_manager, spec_generator)

    tb, units = _seed_textbook_with_units(
        loader,
        db,
        router,
        filename="resume_pipeline.pdf",
        title="高中数学 必修一",
        stage="senior",
        grade="高一",
        term="上册",
        subject="数学",
        page_modes=["scan", "text"],
        unit_specs=[("unit", "第一章 集合", 1, 2)],
    )
    u1_id = units[0]["id"]
    blueprint = _make_sample_blueprint(stage="senior", subject="数学", exam_type="unit")
    exam = planner.create_exam_draft(
        title="断点续跑测试卷",
        stage="senior",
        grade="高一",
        subject="数学",
        exam_type="unit",
        unit_ids=[u1_id],
        blueprint=blueprint,
    )

    # 阶段 2 成功，阶段 3 连续两次返错导致第一次运行失败
    bad_spec = {"items": [{"item_no": "1", "section_index": 0, "score": 1.0, "difficulty": "easy", "textbook_id": tb["id"], "unit_id": u1_id, "knowledge_point": "集合"}]}
    httpx_mock.add_response(
        method="POST",
        url="https://mock-exam.invalid/v1/chat/completions",
        json=_openai_chat_json_response(_valid_knowledge_payload("第一章 集合"), total_tokens=60),
        status_code=200,
    )
    httpx_mock.add_response(
        method="POST",
        url="https://mock-exam.invalid/v1/chat/completions",
        json=_openai_chat_json_response(bad_spec, total_tokens=20),
        status_code=200,
    )
    httpx_mock.add_response(
        method="POST",
        url="https://mock-exam.invalid/v1/chat/completions",
        json=_openai_chat_json_response(bad_spec, total_tokens=20),
        status_code=200,
    )

    task_id = planner.submit_prepare_and_spec_pipeline(exam["id"])
    failed_record = await task_manager.wait_for_task(task_id, timeout=10.0)
    assert failed_record.status == "failed"
    assert failed_record.checkpoint.get("completed_stages") == ["parse", "knowledge"]
    assert image_parser.called_pages == [1]

    # 修复阶段 3 响应后从断点续跑，不得重复调用图像解析或知识点生成
    good_spec = {
        "items": [
            {"item_no": "1", "section_index": 0, "score": 5.0, "difficulty": "easy", "textbook_id": tb["id"], "unit_id": u1_id, "knowledge_point": "集合表示"},
            {"item_no": "2", "section_index": 0, "score": 5.0, "difficulty": "medium", "textbook_id": tb["id"], "unit_id": u1_id, "knowledge_point": "集合运算"},
            {"item_no": "3", "section_index": 1, "score": 10.0, "difficulty": "medium", "textbook_id": tb["id"], "unit_id": u1_id, "knowledge_point": "子集关系"},
            {"item_no": "4", "section_index": 1, "score": 10.0, "difficulty": "hard", "textbook_id": tb["id"], "unit_id": u1_id, "knowledge_point": "含参集合综合"},
        ]
    }
    httpx_mock.add_response(
        method="POST",
        url="https://mock-exam.invalid/v1/chat/completions",
        json=_openai_chat_json_response(good_spec, total_tokens=90),
        status_code=200,
    )

    task_manager.resume_task(task_id)
    resumed_record = await task_manager.wait_for_task(task_id, timeout=10.0)
    assert resumed_record.status == "completed"
    # 图像解析只调用过最初的 1 次
    assert image_parser.called_pages == [1]
    # 总共只发过 4 次 HTTP 请求：1 次知识点 + 2 次失败细目表 + 1 次续跑成功细目表
    assert len(httpx_mock.get_requests()) == 4


async def test_grouped_listening_blueprint_and_two_level_toc_forbidden_topics(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    httpx_mock: HTTPXMock,
) -> None:
    """补充测试：两级目录树（unit+lesson）精确禁区计算、禁区 Prompt 注入及英语听力材料题组细目表对齐。"""
    _clear_env_vars(monkeypatch)
    loader, db, router, task_manager, parser, knowledge_engine, _ = _build_test_env(tmp_path)
    spec_generator = SpecGenerator(db, router, knowledge_engine)
    planner = ScopePlanner(db, parser, knowledge_engine, task_manager, spec_generator)

    source = LocalPdfSource(loader, db)
    pdf_bytes = _build_mixed_pdf(["text"] * 6)
    tb = source.import_uploaded_pdf(
        filename="english_two_level.pdf",
        content=pdf_bytes,
        metadata={
            "title": "高中英语 必修一",
            "stage": "senior",
            "grade": "高一",
            "term": "上册",
            "subject": "英语",
            "publisher_version": "外研版",
            "edition_year": "2024",
        },
    )
    extractor = TocExtractor(loader, db, router)
    saved_units = extractor.save_units(
        tb["id"],
        [
            TocNode(id="u1", level="unit", title="Unit 1 A new start", sort_order=1, start_page=1, end_page=3),
            TocNode(id="l1_1", parent_id="u1", level="lesson", title="Lesson 1 Starting out", sort_order=2, start_page=1, end_page=2),
            TocNode(id="l1_2", parent_id="u1", level="lesson", title="Lesson 2 Understanding ideas", sort_order=3, start_page=3, end_page=3),
            TocNode(id="u2", level="unit", title="Unit 2 Exploring English", sort_order=4, start_page=4, end_page=6),
            TocNode(id="l2_1", parent_id="u2", level="lesson", title="Lesson 3 Developing ideas", sort_order=5, start_page=4, end_page=6),
        ],
    )
    assert len(saved_units) == 5

    # 1. 选定整单元 u1：其下属 l1_1/l1_2 不得进入禁区，仅后续 u2 进入禁区
    report_u1 = planner.preflight_scope("senior", "英语", ["u1"])
    assert report_u1.forbidden_future_topics == ["Unit 2 Exploring English"]

    # 2. 仅选子课节 l1_1：u1 中排在 l1_1 之后的 l1_2 与后续 u2 均进入禁区
    report_l1 = planner.preflight_scope("senior", "英语", ["l1_1"])
    assert report_l1.forbidden_future_topics == [
        "Lesson 2 Understanding ideas",
        "Unit 2 Exploring English",
    ]

    # 3. 验证英语听力分组蓝图生成细目表时强制对齐 is_grouped / is_listening / sub_question_count
    await parser.parse_unit("u1")
    eng_blueprint = ExamBlueprint(
        id="test_senior_english_unit",
        name="高一英语测试蓝图",
        stage="senior",
        subject="英语",
        exam_type="unit",
        total_score=35.0,
        duration_minutes=45,
        difficulty_ratio={"easy": 0.6, "medium": 0.3, "hard": 0.1},
        sections=[
            BlueprintSection(
                title="一、听力理解",
                question_type="listening_choice",
                count=1,
                section_total_score=15.0,
                is_grouped=True,
                is_listening=True,
                sub_question_count_per_group=5,
            ),
            BlueprintSection(
                title="二、阅读理解",
                question_type="reading_comprehension",
                count=1,
                section_total_score=20.0,
                is_grouped=True,
                sub_question_count_per_group=4,
            ),
        ],
    )
    exam = planner.create_exam_draft(
        title="高一英语 Unit 1 听力+阅读单元卷",
        stage="senior",
        grade="高一",
        subject="英语",
        exam_type="unit",
        unit_ids=["u1"],
        blueprint=eng_blueprint,
    )

    # 模拟模型漏传 is_grouped/is_listening 与 textbook_id，甚至错传 sub_question_count=1
    llm_spec = {
        "items": [
            {
                "item_no": "1",
                "section_index": 0,
                "score": 15.0,
                "difficulty": "easy",
                "unit_id": "u1",
                "knowledge_point": "校园生活听力对话理解",
                "sub_question_count": 1,
            },
            {
                "item_no": "2",
                "section_index": 1,
                "score": 20.0,
                "difficulty": "medium",
                "unit_id": "u1",
                "knowledge_point": "高中开学记叙文细节理解",
            },
        ]
    }
    httpx_mock.add_response(
        method="POST",
        url="https://mock-exam.invalid/v1/chat/completions",
        json=_openai_chat_json_response(llm_spec, total_tokens=95),
        status_code=200,
    )

    items = await spec_generator.generate_spec_table(exam["id"], eng_blueprint, ["u1"])
    assert len(items) == 2
    assert items[0].is_grouped is True
    assert items[0].is_listening is True
    assert items[0].sub_question_count == 5
    assert items[0].textbook_id == tb["id"]
    assert items[1].is_grouped is True
    assert items[1].is_listening is False
    assert items[1].sub_question_count == 4

    # 校验发给 LLM 的 Prompt 中准确注入了跨册禁区标题
    req_body = json.loads(httpx_mock.get_requests()[0].content.decode("utf-8"))
    prompt_blob = json.dumps(req_body["messages"], ensure_ascii=False)
    assert "Unit 2 Exploring English" in prompt_blob


async def test_cross_book_spec_rejects_mismatched_textbook_id_and_retries(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    httpx_mock: HTTPXMock,
) -> None:
    """Fix Round 1 测试：跨册生成细目表时校验 textbook_id 与 unit_id 所属关系一致并触发纠偏重试。"""
    _clear_env_vars(monkeypatch)
    loader, db, router, task_manager, parser, knowledge_engine, _ = _build_test_env(tmp_path)
    spec_generator = SpecGenerator(db, router, knowledge_engine)
    planner = ScopePlanner(db, parser, knowledge_engine, task_manager, spec_generator)

    b1, b1_units = _seed_textbook_with_units(
        loader,
        db,
        router,
        filename="cross_b1.pdf",
        title="高中数学 必修第一册",
        stage="senior",
        grade="高一",
        term="上册",
        subject="数学",
        page_modes=["text"],
        unit_specs=[("unit", "必修一第一章 集合", 1, 1)],
    )
    b2, b2_units = _seed_textbook_with_units(
        loader,
        db,
        router,
        filename="cross_b2.pdf",
        title="高中数学 必修第二册",
        stage="senior",
        grade="高一",
        term="下册",
        subject="数学",
        page_modes=["text"],
        unit_specs=[("unit", "必修二第六章 平面向量", 1, 1)],
    )
    u1_id = b1_units[0]["id"]
    u2_id = b2_units[0]["id"]
    await parser.parse_unit(u1_id)
    await parser.parse_unit(u2_id)

    blueprint = _make_sample_blueprint(stage="senior", subject="数学", exam_type="final")
    unit_ids = [u1_id, u2_id]
    exam = planner.create_exam_draft(
        title="高一数学跨册映射校验卷",
        stage="senior",
        grade="高一",
        subject="数学",
        exam_type="final",
        unit_ids=unit_ids,
        blueprint=blueprint,
    )

    # 1. 直接调用 validate_spec_table 时若传入 unit_to_textbook 且错配，必须抛 SpecValidationError
    with pytest.raises(SpecValidationError, match="textbook_id"):
        spec_generator.validate_spec_table(
            [
                SpecTableItem(item_no="1", section_index=0, section_title="一、选择题", question_type="single_choice", score=5.0, difficulty="easy", textbook_id=b2["id"], unit_id=u1_id, knowledge_point="集合"),
                SpecTableItem(item_no="2", section_index=0, section_title="一、选择题", question_type="single_choice", score=5.0, difficulty="medium", textbook_id=b2["id"], unit_id=u2_id, knowledge_point="向量"),
                SpecTableItem(item_no="3", section_index=1, section_title="二、解答题", question_type="short_answer", score=10.0, difficulty="medium", textbook_id=b1["id"], unit_id=u1_id, knowledge_point="逻辑"),
                SpecTableItem(item_no="4", section_index=1, section_title="二、解答题", question_type="short_answer", score=10.0, difficulty="hard", textbook_id=b2["id"], unit_id=u2_id, knowledge_point="向量综合"),
            ],
            blueprint,
            unit_ids,
            unit_to_textbook={u1_id: b1["id"], u2_id: b2["id"]},
        )

    # 2. 模型首次把 A 册 u1_id 错填成 B 册 b2["id"]，必须拦截并触发 1 次纠偏重试
    mismatched_tb_payload = {
        "items": [
            {"item_no": "1", "section_index": 0, "score": 5.0, "difficulty": "easy", "textbook_id": b2["id"], "unit_id": u1_id, "knowledge_point": "集合"},
            {"item_no": "2", "section_index": 0, "score": 5.0, "difficulty": "medium", "textbook_id": b2["id"], "unit_id": u2_id, "knowledge_point": "向量"},
            {"item_no": "3", "section_index": 1, "score": 10.0, "difficulty": "medium", "textbook_id": b1["id"], "unit_id": u1_id, "knowledge_point": "充要条件"},
            {"item_no": "4", "section_index": 1, "score": 10.0, "difficulty": "hard", "textbook_id": b2["id"], "unit_id": u2_id, "knowledge_point": "向量应用"},
        ]
    }
    corrected_tb_payload = {
        "items": [
            {"item_no": "1", "section_index": 0, "score": 5.0, "difficulty": "easy", "textbook_id": b1["id"], "unit_id": u1_id, "knowledge_point": "集合"},
            {"item_no": "2", "section_index": 0, "score": 5.0, "difficulty": "medium", "textbook_id": b2["id"], "unit_id": u2_id, "knowledge_point": "向量"},
            {"item_no": "3", "section_index": 1, "score": 10.0, "difficulty": "medium", "textbook_id": b1["id"], "unit_id": u1_id, "knowledge_point": "充要条件"},
            {"item_no": "4", "section_index": 1, "score": 10.0, "difficulty": "hard", "textbook_id": b2["id"], "unit_id": u2_id, "knowledge_point": "向量应用"},
        ]
    }
    httpx_mock.add_response(
        method="POST",
        url="https://mock-exam.invalid/v1/chat/completions",
        json=_openai_chat_json_response(mismatched_tb_payload, total_tokens=80),
        status_code=200,
    )
    httpx_mock.add_response(
        method="POST",
        url="https://mock-exam.invalid/v1/chat/completions",
        json=_openai_chat_json_response(corrected_tb_payload, total_tokens=90),
        status_code=200,
    )

    items = await spec_generator.generate_spec_table(exam["id"], blueprint, unit_ids)
    assert [item.textbook_id for item in items] == [b1["id"], b2["id"], b1["id"], b2["id"]]
    reqs = httpx_mock.get_requests()
    assert len(reqs) == 2
    retry_msg_blob = json.dumps(json.loads(reqs[1].content.decode("utf-8"))["messages"], ensure_ascii=False)
    assert "textbook_id" in retry_msg_blob

    # 3. 再次验证连续两次错填 textbook_id 时，重试耗尽抛 SpecValidationError 且不覆写库中已通过的细目表
    httpx_mock.add_response(
        method="POST",
        url="https://mock-exam.invalid/v1/chat/completions",
        json=_openai_chat_json_response(mismatched_tb_payload, total_tokens=80),
        status_code=200,
    )
    httpx_mock.add_response(
        method="POST",
        url="https://mock-exam.invalid/v1/chat/completions",
        json=_openai_chat_json_response(mismatched_tb_payload, total_tokens=80),
        status_code=200,
    )
    with pytest.raises(SpecValidationError, match="textbook_id"):
        await spec_generator.generate_spec_table(exam["id"], blueprint, unit_ids)
