"""Task P2-2 单元测试：题库混排抽题、历史防重题、天津真题风格样本注入与一期向后兼容。"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pymupdf
import pytest
import yaml
from pytest_httpx import HTTPXMock

from app.bank import BankQuestionInput, QuestionBankService
from app.config.loader import ConfigLoader
from app.config.secrets_store import SecretsStore
from app.db.connection import DatabaseManager
from app.diagram import DiagramManager
from app.exam import (
    BankMixOptions,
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
    """测试占位的空图像解析器。"""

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
    total_tokens: int = 100,
) -> dict[str, Any]:
    """包装 OpenAI 兼容 chat/completions JSON 响应体。"""
    prompt_tokens = total_tokens // 2
    completion_tokens = total_tokens - prompt_tokens
    return {
        "id": "chatcmpl-p2-2-test",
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


def _build_p2_2_env(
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
    QuestionBankService,
]:
    """构造包含题库服务与组卷引擎全套组件测试环境。"""
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "learneasy_p2_2.db"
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
    bank_service = QuestionBankService(db, loader)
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
        bank_service,
    )


async def _seed_textbook_and_exam(
    loader: ConfigLoader,
    db: DatabaseManager,
    router: LLMRouter,
    parser: HybridUnitParser,
    planner: ScopePlanner,
    spec_generator: SpecGenerator,
    *,
    stage: str = "junior",
    grade: str = "七年级",
    subject: str = "数学",
    exam_title: str = "七年级数学测试卷",
    blueprint: ExamBlueprint,
    spec_items: list[SpecTableItem],
    tb_suffix: str = "1",
) -> dict[str, Any]:
    """导入测试教材、解析单元、创建草稿并保存双向细目表。"""
    pdf_bytes = _build_text_pdf(
        [
            f"单元一 {subject}核心知识点讲解与基础例题练习 {tb_suffix}。",
            f"单元二 {subject}后续扩展章节（禁止超纲） {tb_suffix}。",
        ]
    )
    source = LocalPdfSource(loader, db)
    tb = source.import_uploaded_pdf(
        filename=f"{stage}_{subject}_{tb_suffix}.pdf",
        content=pdf_bytes,
        metadata={
            "title": f"{grade}{subject}教材_{tb_suffix}",
            "stage": stage,
            "grade": grade,
            "term": "上册",
            "subject": subject,
            "publisher_version": "人教版",
            "edition_year": "2024",
        },
    )
    extractor = TocExtractor(loader, db, router)
    units = extractor.save_units(
        tb["id"],
        [
            TocNode(
                id=f"u_{tb['id'][:6]}_1",
                level="unit",
                title="第一章 有理数与整式",
                sort_order=1,
                start_page=1,
                end_page=1,
            ),
            TocNode(
                id=f"u_{tb['id'][:6]}_2",
                level="unit",
                title="第二章 后续未学章节",
                sort_order=2,
                start_page=2,
                end_page=2,
            ),
        ],
    )
    await parser.parse_unit(units[0]["id"])
    exam = planner.create_exam_draft(
        title=exam_title,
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
    return planner.get_exam(exam["id"])


def test_bank_mix_options_validation() -> None:
    """校验 BankMixOptions 比例范围、真题样本上限、布尔强转与排除 ID 清洗。"""
    defaults = BankMixOptions()
    assert defaults.bank_mix_ratio == 0.0
    assert defaults.prefer_real_exam is True
    assert defaults.avoid_history_duplicates is True
    assert defaults.inject_style_samples is True
    assert defaults.max_style_samples == 3
    assert defaults.exclude_bank_ids == []

    custom = BankMixOptions(
        bank_mix_ratio=0.5,
        prefer_real_exam=False,
        avoid_history_duplicates="false",  # type: ignore[arg-type]
        inject_style_samples=True,
        max_style_samples=10,
        exclude_bank_ids=[" id1 ", "", "id2", "id1"],
    )
    assert custom.bank_mix_ratio == 0.5
    assert custom.prefer_real_exam is False
    assert custom.avoid_history_duplicates is False
    assert custom.max_style_samples == 10
    assert custom.exclude_bank_ids == ["id1", "id2"]

    for bad_ratio in (-0.1, 1.01, float("nan"), float("inf"), True):
        with pytest.raises(ValueError):
            BankMixOptions(bank_mix_ratio=bad_ratio)  # type: ignore[arg-type]

    for bad_samples in (-1, 11, 2.5, True):
        with pytest.raises(ValueError):
            BankMixOptions(max_style_samples=bad_samples)  # type: ignore[arg-type]


async def test_bank_mix_respects_subject_stage_and_history_dedup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    httpx_mock: HTTPXMock,
) -> None:
    """钉死 Review Focus #3 后半：同段同科同题型过滤 + 历史试卷 source_bank_id 跨卷防重。"""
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
        bank_service,
    ) = _build_p2_2_env(tmp_path)

    # 1. 预置题库：4 道初中数学单选 + 2 道初中物理单选 + 2 道高中数学单选 + 2 道初中数学填空
    junior_math_ids: set[str] = set()
    for idx in range(1, 5):
        rec, dup = bank_service.add_question(
            BankQuestionInput(
                stage="junior",
                grade="七年级",
                subject="数学",
                unit_tag="第一章 有理数与整式",
                source_origin="ai_verified",
                question_type="single_choice",
                difficulty="medium" if idx <= 2 else "easy",
                stem_md=f"[初中数学库题-{idx}] 下列计算结果为 {idx} 的是（  ）",
                options=[f"A. {idx}", f"B. {idx + 1}", f"C. {idx + 2}", f"D. {idx + 3}"],
                answer_md="A",
                analysis_md=f"解析 {idx}",
                scoring_rubric_md="选 A 得 3 分。",
                knowledge_tags=["有理数运算"],
            )
        )
        assert not dup
        junior_math_ids.add(rec.id)

    forbidden_cross_ids: set[str] = set()
    for idx in range(1, 3):
        phy_rec, _ = bank_service.add_question(
            BankQuestionInput(
                stage="junior",
                grade="八年级",
                subject="物理",
                unit_tag="第一章 有理数与整式",
                source_origin="tj_real_exam",
                question_type="single_choice",
                difficulty="easy",
                stem_md=f"[初中物理库题-{idx}] 关于声音传播的说法正确的是（  ）",
                options=["A. 真空能传声", "B. 声速固定", "C. 振动发声", "D. 以上都错"],
                answer_md="C",
                knowledge_tags=["有理数运算"],
            )
        )
        forbidden_cross_ids.add(phy_rec.id)

        senior_rec, _ = bank_service.add_question(
            BankQuestionInput(
                stage="senior",
                grade="高一",
                subject="数学",
                unit_tag="第一章 有理数与整式",
                source_origin="tj_real_exam",
                question_type="single_choice",
                difficulty="easy",
                stem_md=f"[高中数学库题-{idx}] 集合 $A=\\{{1,{idx + 1}\\}}$ 的子集个数为（  ）",
                options=["A. 2", "B. 4", "C. 6", "D. 8"],
                answer_md="B",
                knowledge_tags=["有理数运算"],
            )
        )
        forbidden_cross_ids.add(senior_rec.id)

        fill_rec, _ = bank_service.add_question(
            BankQuestionInput(
                stage="junior",
                grade="七年级",
                subject="数学",
                unit_tag="第一章 有理数与整式",
                source_origin="ai_verified",
                question_type="fill_blank",
                difficulty="easy",
                stem_md=f"[初中数学填空-{idx}] 计算 $1+{idx}=$ ____。",
                options=[],
                answer_md=str(1 + idx),
                knowledge_tags=["有理数运算"],
            )
        )
        forbidden_cross_ids.add(fill_rec.id)

    blueprint = ExamBlueprint(
        id="bp_p2_2_choice4",
        name="4道单选混排测试蓝图",
        stage="junior",
        subject="数学",
        exam_type="unit",
        total_score=12.0,
        duration_minutes=30,
        difficulty_ratio={"easy": 0.5, "medium": 0.25, "hard": 0.25},
        sections=[
            BlueprintSection(
                title="一、选择题",
                question_type="single_choice",
                count=4,
                score_per_question=3.0,
            )
        ],
    )
    spec_items = [
        SpecTableItem(
            item_no=str(i),
            section_index=0,
            section_title="一、选择题",
            question_type="single_choice",
            score=3.0,
            difficulty=diff,  # type: ignore[arg-type]
            textbook_id="tb",
            unit_id="u1",
            knowledge_point="有理数运算",
        )
        for i, diff in enumerate(["easy", "easy", "medium", "hard"], start=1)
    ]

    exam1 = await _seed_textbook_and_exam(
        loader,
        db,
        router,
        parser,
        planner,
        spec_generator,
        stage="junior",
        grade="七年级",
        subject="数学",
        exam_title="初中数学第1份测试卷",
        blueprint=blueprint,
        spec_items=spec_items,
        tb_suffix="exam1",
    )

    # AI 只需补充剩余 2 道单选
    httpx_mock.add_response(
        method="POST",
        url="https://mock-gen.invalid/v1/chat/completions",
        json=_openai_chat_json_response(
            {
                "items": [
                    {
                        "question_type": "single_choice",
                        "score": 3.0,
                        "difficulty": "medium",
                        "stem_md": "[AI补题-卷1-A] $-5$ 的相反数是（  ）",
                        "options": ["A. 5", "B. -5", "C. 1/5", "D. -1/5"],
                        "answer_md": "A",
                        "analysis_md": "相反数符号相反。",
                        "scoring_rubric_md": "3分",
                    },
                    {
                        "question_type": "single_choice",
                        "score": 3.0,
                        "difficulty": "hard",
                        "stem_md": "[AI补题-卷1-B] 绝对值等于 3 的数是（  ）",
                        "options": ["A. 3", "B. -3", "C. ±3", "D. 0"],
                        "answer_md": "C",
                        "analysis_md": "正负 3 的绝对值均为 3。",
                        "scoring_rubric_md": "3分",
                    },
                ]
            },
            total_tokens=90,
        ),
        status_code=200,
    )

    generator = QuestionGenerator(
        db,
        router,
        knowledge_engine,
        diagram_manager,
        planner,
        bank_service=bank_service,
    )
    mix_opts = BankMixOptions(
        bank_mix_ratio=0.5,
        prefer_real_exam=True,
        avoid_history_duplicates=True,
        inject_style_samples=False,
    )
    res1 = await generator.generate_exam_questions(exam1["id"], bank_mix=mix_opts)
    assert res1["question_count"] == 4
    assert res1["bank_drawn_count"] == 2
    assert res1["ai_generated_count"] == 2
    assert abs(res1["total_score"] - 12.0) < 1e-6

    with db.connect() as conn:
        q_rows1 = conn.execute(
            "SELECT * FROM exam_questions WHERE exam_id = ? ORDER BY question_no ASC",
            (exam1["id"],),
        ).fetchall()
    assert [int(r["question_no"]) for r in q_rows1] == [1, 2, 3, 4]
    assert all(abs(float(r["score"]) - 3.0) < 1e-6 for r in q_rows1)

    drawn_rows1 = [r for r in q_rows1 if r["source_bank_id"] is not None]
    ai_rows1 = [r for r in q_rows1 if r["source_bank_id"] is None]
    assert len(drawn_rows1) == 2
    assert len(ai_rows1) == 2

    drawn_ids_1 = {str(r["source_bank_id"]) for r in drawn_rows1}
    assert drawn_ids_1.issubset(junior_math_ids)
    assert drawn_ids_1.isdisjoint(forbidden_cross_ids)
    for row in drawn_rows1:
        assert row["audit_status"] == "passed"
        assert "本地已核验题库" in str(row["audit_notes"])
        assert "[初中数学库题-" in str(row["stem_md"])
        bank_rec = bank_service.get_question(str(row["source_bank_id"]))
        assert bank_rec is not None
        assert bank_rec.used_count == 1
    for row in ai_rows1:
        assert row["audit_status"] == "pending"
        assert "[AI补题-卷1-" in str(row["stem_md"])

    # 2. 创建第 2 份同段同科卷：开启 avoid_history_duplicates=True，不得抽到第 1 份卷已抽 ID
    exam2 = await _seed_textbook_and_exam(
        loader,
        db,
        router,
        parser,
        planner,
        spec_generator,
        stage="junior",
        grade="七年级",
        subject="数学",
        exam_title="初中数学第2份测试卷",
        blueprint=blueprint,
        spec_items=spec_items,
        tb_suffix="exam2",
    )
    httpx_mock.add_response(
        method="POST",
        url="https://mock-gen.invalid/v1/chat/completions",
        json=_openai_chat_json_response(
            {
                "items": [
                    {
                        "question_type": "single_choice",
                        "score": 3.0,
                        "difficulty": "medium",
                        "stem_md": "[AI补题-卷2-A] 数轴上原点表示的数是（  ）",
                        "options": ["A. 0", "B. 1", "C. -1", "D. 2"],
                        "answer_md": "A",
                        "analysis_md": "原点为 0。",
                        "scoring_rubric_md": "3分",
                    },
                    {
                        "question_type": "single_choice",
                        "score": 3.0,
                        "difficulty": "hard",
                        "stem_md": "[AI补题-卷2-B] $(-2)^3$ 等于（  ）",
                        "options": ["A. 6", "B. -6", "C. 8", "D. -8"],
                        "answer_md": "D",
                        "analysis_md": "负数的奇次幂为负。",
                        "scoring_rubric_md": "3分",
                    },
                ]
            },
            total_tokens=90,
        ),
        status_code=200,
    )

    res2 = await generator.generate_exam_questions(exam2["id"], bank_mix=mix_opts)
    assert res2["question_count"] == 4
    assert res2["bank_drawn_count"] == 2
    assert res2["ai_generated_count"] == 2

    with db.connect() as conn:
        q_rows2 = conn.execute(
            "SELECT * FROM exam_questions WHERE exam_id = ? ORDER BY question_no ASC",
            (exam2["id"],),
        ).fetchall()
    drawn_ids_2 = {str(r["source_bank_id"]) for r in q_rows2 if r["source_bank_id"] is not None}
    assert len(drawn_ids_2) == 2
    assert drawn_ids_2.issubset(junior_math_ids)
    assert drawn_ids_2.isdisjoint(drawn_ids_1)
    assert drawn_ids_2.isdisjoint(forbidden_cross_ids)
    assert drawn_ids_1 | drawn_ids_2 == junior_math_ids
    for bid in junior_math_ids:
        rec = bank_service.get_question(bid)
        assert rec is not None and rec.used_count == 1

    # 3. 第 3 份卷：同段同科 4 道单选已全被历史试卷用光，开启 avoid_history_duplicates=True 时必须退回全量 AI 命题，绝不跨科/复抽
    exam3 = await _seed_textbook_and_exam(
        loader,
        db,
        router,
        parser,
        planner,
        spec_generator,
        stage="junior",
        grade="七年级",
        subject="数学",
        exam_title="初中数学第3份测试卷",
        blueprint=blueprint,
        spec_items=spec_items,
        tb_suffix="exam3",
    )
    httpx_mock.add_response(
        method="POST",
        url="https://mock-gen.invalid/v1/chat/completions",
        json=_openai_chat_json_response(
            {
                "items": [
                    {
                        "item_no": str(k),
                        "question_type": "single_choice",
                        "score": 3.0,
                        "difficulty": "easy",
                        "stem_md": f"[AI全量补题-卷3-{k}] 计算 $2+{k}=$（  ）",
                        "options": ["A. 1", "B. 2", "C. 3", "D. 4"],
                        "answer_md": "C",
                        "analysis_md": "直接相加。",
                        "scoring_rubric_md": "3分",
                    }
                    for k in range(1, 5)
                ]
            },
            total_tokens=140,
        ),
        status_code=200,
    )
    res3 = await generator.generate_exam_questions(exam3["id"], bank_mix=mix_opts)
    assert res3["question_count"] == 4
    assert res3["bank_drawn_count"] == 0
    assert res3["ai_generated_count"] == 4

    # 4. 验证关闭 avoid_history_duplicates 但显式传 exclude_bank_ids 时生效
    excluded_explicit = sorted(drawn_ids_1)
    exam4 = await _seed_textbook_and_exam(
        loader,
        db,
        router,
        parser,
        planner,
        spec_generator,
        stage="junior",
        grade="七年级",
        subject="数学",
        exam_title="初中数学第4份测试卷",
        blueprint=blueprint,
        spec_items=spec_items,
        tb_suffix="exam4",
    )
    httpx_mock.add_response(
        method="POST",
        url="https://mock-gen.invalid/v1/chat/completions",
        json=_openai_chat_json_response(
            {
                "items": [
                    {
                        "question_type": "single_choice",
                        "score": 3.0,
                        "difficulty": "medium",
                        "stem_md": f"[AI补题-卷4-{k}] 基础运算题 {k}",
                        "options": ["A. 1", "B. 2", "C. 3", "D. 4"],
                        "answer_md": "A",
                        "analysis_md": "解析",
                        "scoring_rubric_md": "3分",
                    }
                    for k in range(1, 3)
                ]
            },
            total_tokens=90,
        ),
        status_code=200,
    )
    res4 = await generator.generate_exam_questions(
        exam4["id"],
        bank_mix=BankMixOptions(
            bank_mix_ratio=0.5,
            prefer_real_exam=True,
            avoid_history_duplicates=False,
            inject_style_samples=False,
            exclude_bank_ids=excluded_explicit,
        ),
    )
    assert res4["bank_drawn_count"] == 2
    with db.connect() as conn:
        drawn_ids_4 = {
            str(r["source_bank_id"])
            for r in conn.execute(
                "SELECT source_bank_id FROM exam_questions WHERE exam_id = ? AND source_bank_id IS NOT NULL",
                (exam4["id"],),
            ).fetchall()
        }
    assert drawn_ids_4.isdisjoint(set(excluded_explicit))
    assert drawn_ids_4 == drawn_ids_2
    for bid in drawn_ids_4:
        rec = bank_service.get_question(bid)
        assert rec is not None and rec.used_count == 2


async def test_real_exam_style_samples_injected_into_ai_prompt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    httpx_mock: HTTPXMock,
) -> None:
    """导入 2 道 tj_real_exam 天津真题并开启 inject_style_samples=True，断言 Prompt 精确注入风格样本。"""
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
        bank_service,
    ) = _build_p2_2_env(tmp_path)

    # 导入 2 道初中数学 tj_real_exam 天津真题
    tj_payload = json.dumps(
        [
            {
                "question_type": "single_choice",
                "difficulty": "easy",
                "stem_md": "【2024天津中考样本一】计算 $(-3) + 5$ 的结果等于（  ）",
                "options": ["A. 2", "B. -2", "C. 8", "D. -8"],
                "answer_md": "A",
                "analysis_md": "异号两数相加。",
                "knowledge_tags": ["有理数加法"],
            },
            {
                "question_type": "single_choice",
                "difficulty": "medium",
                "stem_md": "【2023天津河西样本二】若 $|x - 2| = 3$，则 $x$ 的值为（  ）",
                "options": ["A. 5", "B. -1", "C. 5或-1", "D. 1"],
                "answer_md": "C",
                "analysis_md": "分两种情况讨论。",
                "knowledge_tags": ["绝对值方程"],
            },
        ],
        ensure_ascii=False,
    ).encode("utf-8")
    imp_res = bank_service.import_real_exam_payload(
        "json",
        tj_payload,
        stage="junior",
        grade="七年级",
        subject="数学",
        exam_year="2024",
        district="河西区",
    )
    assert imp_res.imported_count == 2

    # 额外放入干扰项：1 道高中数学真题、1 道初中物理真题、1 道非真题 manual 初中数学题
    bank_service.add_question(
        BankQuestionInput(
            stage="senior",
            subject="数学",
            source_origin="tj_real_exam",
            question_type="single_choice",
            stem_md="【高中数学干扰真题】不应该被注入到初中数学 Prompt 中",
            options=["A. 1", "B. 2", "C. 3", "D. 4"],
            answer_md="A",
        )
    )
    bank_service.add_question(
        BankQuestionInput(
            stage="junior",
            subject="物理",
            source_origin="tj_real_exam",
            question_type="single_choice",
            stem_md="【初中物理干扰真题】不应该被注入到初中数学 Prompt 中",
            options=["A. 1", "B. 2", "C. 3", "D. 4"],
            answer_md="A",
        )
    )
    bank_service.add_question(
        BankQuestionInput(
            stage="junior",
            subject="数学",
            source_origin="manual",
            question_type="single_choice",
            stem_md="【手工录入非真题】不应混入天津真题风格样本",
            options=["A. 1", "B. 2", "C. 3", "D. 4"],
            answer_md="A",
        )
    )

    blueprint = ExamBlueprint(
        id="bp_p2_2_style",
        name="真题风格注入测试蓝图",
        stage="junior",
        subject="数学",
        exam_type="unit",
        total_score=6.0,
        duration_minutes=20,
        difficulty_ratio={"easy": 0.5, "medium": 0.5, "hard": 0.0},
        sections=[
            BlueprintSection(
                title="一、选择题",
                question_type="single_choice",
                count=2,
                score_per_question=3.0,
            )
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
            knowledge_point="有理数运算",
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
            knowledge_point="绝对值性质",
        ),
    ]
    exam = await _seed_textbook_and_exam(
        loader,
        db,
        router,
        parser,
        planner,
        spec_generator,
        stage="junior",
        grade="七年级",
        subject="数学",
        exam_title="真题风格参考试卷",
        blueprint=blueprint,
        spec_items=spec_items,
        tb_suffix="style",
    )

    mock_gen_payload = {
        "items": [
            {
                "item_no": "1",
                "question_type": "single_choice",
                "score": 3.0,
                "difficulty": "easy",
                "stem_md": "计算 $(-4) + 7$ 的结果为（  ）",
                "options": ["A. 3", "B. -3", "C. 11", "D. -11"],
                "answer_md": "A",
                "analysis_md": "异号相加取绝对值较大符号。",
                "scoring_rubric_md": "3分",
            },
            {
                "item_no": "2",
                "question_type": "single_choice",
                "score": 3.0,
                "difficulty": "medium",
                "stem_md": "若 $|y + 1| = 2$，则 $y$ 的值为（  ）",
                "options": ["A. 1", "B. -3", "C. 1或-3", "D. 2"],
                "answer_md": "C",
                "analysis_md": "绝对值等于 2 的数有正负两个。",
                "scoring_rubric_md": "3分",
            },
        ]
    }
    httpx_mock.add_response(
        method="POST",
        url="https://mock-gen.invalid/v1/chat/completions",
        json=_openai_chat_json_response(mock_gen_payload),
        status_code=200,
    )
    httpx_mock.add_response(
        method="POST",
        url="https://mock-gen.invalid/v1/chat/completions",
        json=_openai_chat_json_response(mock_gen_payload),
        status_code=200,
    )

    generator = QuestionGenerator(
        db,
        router,
        knowledge_engine,
        diagram_manager,
        planner,
        bank_service=bank_service,
    )
    res = await generator.generate_exam_questions(
        exam["id"],
        bank_mix=BankMixOptions(
            bank_mix_ratio=0.0,
            inject_style_samples=True,
            max_style_samples=3,
        ),
    )
    assert res["bank_drawn_count"] == 0
    assert res["ai_generated_count"] == 2

    reqs = httpx_mock.get_requests()
    assert len(reqs) == 1
    sent_prompt = json.dumps(json.loads(reqs[0].content.decode("utf-8"))["messages"], ensure_ascii=False)
    assert "天津真题命题风格参考（严禁照抄原题）" in sent_prompt
    assert "2024天津中考样本一" in sent_prompt
    assert "2023天津河西样本二" in sent_prompt
    assert "高中数学干扰真题" not in sent_prompt
    assert "初中物理干扰真题" not in sent_prompt
    assert "手工录入非真题" not in sent_prompt

    # 验证 max_style_samples=1 严格限流至 1 条样本
    await generator.generate_exam_questions(
        exam["id"],
        bank_mix=BankMixOptions(
            bank_mix_ratio=0.0,
            inject_style_samples=True,
            max_style_samples=1,
        ),
    )
    reqs_after = httpx_mock.get_requests()
    assert len(reqs_after) == 2
    second_prompt = json.dumps(
        json.loads(reqs_after[1].content.decode("utf-8"))["messages"], ensure_ascii=False
    )
    sample_hits = sum(
        1 for marker in ("2024天津中考样本一", "2023天津河西样本二") if marker in second_prompt
    )
    assert sample_hits == 1


async def test_default_none_bank_mix_keeps_phase1_behavior_identical(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    httpx_mock: HTTPXMock,
) -> None:
    """bank_mix=None 或 bank_service=None 时完全不抽题、不注入风格样本，与一期流程零回归一致。"""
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
        bank_service,
    ) = _build_p2_2_env(tmp_path)

    # 预置题库真题（均不得被使用或注入）
    rec, _ = bank_service.add_question(
        BankQuestionInput(
            stage="junior",
            grade="七年级",
            subject="数学",
            source_origin="tj_real_exam",
            question_type="single_choice",
            difficulty="easy",
            stem_md="【一期回归隔离真题】不应被抽中也不应出现在 Prompt 中",
            options=["A. 1", "B. 2", "C. 3", "D. 4"],
            answer_md="A",
        )
    )

    blueprint = ExamBlueprint(
        id="bp_p2_2_compat",
        name="一期兼容测试蓝图",
        stage="junior",
        subject="数学",
        exam_type="unit",
        total_score=6.0,
        duration_minutes=20,
        difficulty_ratio={"easy": 1.0, "medium": 0.0, "hard": 0.0},
        sections=[
            BlueprintSection(
                title="一、选择题",
                question_type="single_choice",
                count=2,
                score_per_question=3.0,
            )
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
            knowledge_point="有理数运算",
        ),
        SpecTableItem(
            item_no="2",
            section_index=0,
            section_title="一、选择题",
            question_type="single_choice",
            score=3.0,
            difficulty="easy",
            textbook_id="tb",
            unit_id="u1",
            knowledge_point="有理数运算",
        ),
    ]
    exam = await _seed_textbook_and_exam(
        loader,
        db,
        router,
        parser,
        planner,
        spec_generator,
        stage="junior",
        grade="七年级",
        subject="数学",
        exam_title="一期兼容测试卷",
        blueprint=blueprint,
        spec_items=spec_items,
        tb_suffix="compat",
    )

    ai_payload = {
        "items": [
            {
                "item_no": "1",
                "question_type": "single_choice",
                "score": 3.0,
                "difficulty": "easy",
                "stem_md": "一期 AI 原题 1",
                "options": ["A. 1", "B. 2", "C. 3", "D. 4"],
                "answer_md": "A",
                "analysis_md": "解析1",
                "scoring_rubric_md": "3分",
            },
            {
                "item_no": "2",
                "question_type": "single_choice",
                "score": 3.0,
                "difficulty": "easy",
                "stem_md": "一期 AI 原题 2",
                "options": ["A. 1", "B. 2", "C. 3", "D. 4"],
                "answer_md": "B",
                "analysis_md": "解析2",
                "scoring_rubric_md": "3分",
            },
        ]
    }
    for _ in range(3):
        httpx_mock.add_response(
            method="POST",
            url="https://mock-gen.invalid/v1/chat/completions",
            json=_openai_chat_json_response(ai_payload),
            status_code=200,
        )

    # 场景 A：bank_service=None，即使传了 bank_mix 也不抽题/不改 Prompt
    gen_no_bank = QuestionGenerator(db, router, knowledge_engine, diagram_manager, planner)
    res_a = await gen_no_bank.generate_exam_questions(
        exam["id"],
        bank_mix=BankMixOptions(bank_mix_ratio=1.0, inject_style_samples=True),
    )
    assert res_a["bank_drawn_count"] == 0
    assert res_a["ai_generated_count"] == 2

    # 场景 B：注入了 bank_service，但 bank_mix=None（一期默认调用方式）
    gen_with_bank = QuestionGenerator(
        db, router, knowledge_engine, diagram_manager, planner, bank_service=bank_service
    )
    res_b = await gen_with_bank.generate_exam_questions(exam["id"])
    assert res_b["bank_drawn_count"] == 0
    assert res_b["ai_generated_count"] == 2

    # 场景 C：注入了 bank_service，但 ratio=0.0 且不注入样本
    res_c = await gen_with_bank.generate_exam_questions(
        exam["id"],
        bank_mix=BankMixOptions(bank_mix_ratio=0.0, inject_style_samples=False),
    )
    assert res_c["bank_drawn_count"] == 0
    assert res_c["ai_generated_count"] == 2

    # 校验 3 次发出的 Prompt 内容完全一致且不含真题样本文字
    reqs = httpx_mock.get_requests()
    assert len(reqs) == 3
    prompts = [
        json.dumps(json.loads(r.content.decode("utf-8"))["messages"], ensure_ascii=False)
        for r in reqs
    ]
    assert prompts[0] == prompts[1] == prompts[2]
    assert "一期回归隔离真题" not in prompts[0]
    assert "天津真题命题风格参考" not in prompts[0]

    # 校验题库 used_count 仍为 0，且试题表中无 source_bank_id
    latest_rec = bank_service.get_question(rec.id)
    assert latest_rec is not None and latest_rec.used_count == 0
    with db.connect() as conn:
        q_rows = conn.execute(
            "SELECT source_bank_id, audit_status FROM exam_questions WHERE exam_id = ?",
            (exam["id"],),
        ).fetchall()
    assert len(q_rows) == 2
    assert all(r["source_bank_id"] is None and r["audit_status"] == "pending" for r in q_rows)


async def test_mixed_grouped_and_full_bank_section_with_checkpoint_resume(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    httpx_mock: HTTPXMock,
) -> None:
    """验证普通题满额全题库抽题（0 LLM请求）+ 共享材料题组（AI生成）+ 真题优先 + 断点续跑不重算 used_count。"""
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
        bank_service,
    ) = _build_p2_2_env(tmp_path)

    # 入库 1 道 manual 单选与 1 道 tj_real_exam 单选（检验 prefer_real_exam=True 优先真题）
    manual_rec, _ = bank_service.add_question(
        BankQuestionInput(
            stage="junior",
            subject="英语",
            unit_tag="第一章 有理数与整式",
            source_origin="manual",
            question_type="single_choice",
            difficulty="easy",
            stem_md="[手工英语单选] He ____ to school every day.",
            options=["A. go", "B. goes", "C. going", "D. went"],
            answer_md="B",
        )
    )
    real_rec, _ = bank_service.add_question(
        BankQuestionInput(
            stage="junior",
            subject="英语",
            unit_tag="第一章 有理数与整式",
            source_origin="tj_real_exam",
            question_type="single_choice",
            difficulty="easy",
            stem_md="[天津真题英语单选] Look! The boys ____ football on the playground.",
            options=["A. play", "B. plays", "C. are playing", "D. played"],
            answer_md="C",
        )
    )

    blueprint = ExamBlueprint(
        id="bp_p2_2_grouped_mix",
        name="全库抽题与阅读题组混排蓝图",
        stage="junior",
        subject="英语",
        exam_type="unit",
        total_score=10.0,
        duration_minutes=30,
        difficulty_ratio={"easy": 0.5, "medium": 0.5, "hard": 0.0},
        sections=[
            BlueprintSection(
                title="一、单项选择",
                question_type="single_choice",
                count=2,
                score_per_question=2.0,
            ),
            BlueprintSection(
                title="二、阅读理解",
                question_type="reading_choice",
                count=1,
                section_total_score=6.0,
                is_grouped=True,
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
            score=2.0,
            difficulty="easy",
            textbook_id="tb",
            unit_id="u1",
            knowledge_point="一般现在时与现在进行时",
        ),
        SpecTableItem(
            item_no="2",
            section_index=0,
            section_title="一、单项选择",
            question_type="single_choice",
            score=2.0,
            difficulty="easy",
            textbook_id="tb",
            unit_id="u1",
            knowledge_point="一般现在时与现在进行时",
        ),
        SpecTableItem(
            item_no="3",
            section_index=1,
            section_title="二、阅读理解",
            question_type="reading_choice",
            is_grouped=True,
            sub_question_count=2,
            score=6.0,
            difficulty="medium",
            textbook_id="tb",
            unit_id="u1",
            knowledge_point="阅读细节理解",
        ),
    ]
    exam = await _seed_textbook_and_exam(
        loader,
        db,
        router,
        parser,
        planner,
        spec_generator,
        stage="junior",
        grade="七年级",
        subject="英语",
        exam_title="七年级英语混排断点卷",
        blueprint=blueprint,
        spec_items=spec_items,
        tb_suffix="grouped",
    )

    generator = QuestionGenerator(
        db, router, knowledge_engine, diagram_manager, planner, bank_service=bank_service
    )

    async def _handler(ctx: TaskContext, payload: dict[str, Any]) -> dict[str, Any]:
        return await generator.generate_exam_questions(
            str(payload["exam_id"]),
            task_ctx=ctx,
            bank_mix=BankMixOptions(
                bank_mix_ratio=1.0,
                prefer_real_exam=True,
                avoid_history_duplicates=True,
                inject_style_samples=True,
            ),
        )

    task_manager.register_handler("exam_gen_p2_2", _handler)

    # 第 0 大题被题库全抽满（0次LLM调用），第 1 大题为材料题组（AI调用）先模拟失败后恢复
    httpx_mock.add_response(
        method="POST",
        url="https://mock-gen.invalid/v1/chat/completions",
        status_code=400,
        json={"error": {"message": "simulated section 1 error"}},
    )
    tid = task_manager.submit_task("exam_gen_p2_2", exam["id"], {"exam_id": exam["id"]})
    failed = await task_manager.wait_for_task(tid, timeout=10.0)
    assert failed.status == "failed"
    assert failed.checkpoint.get("completed_sections") == [0]

    # 恢复第 1 大题阅读题组响应
    httpx_mock.add_response(
        method="POST",
        url="https://mock-gen.invalid/v1/chat/completions",
        json=_openai_chat_json_response(
            {
                "items": [
                    {
                        "item_no": "3",
                        "group_type": "reading",
                        "title": "Read the passage and choose the best answers.",
                        "material_md": "Tom likes reading in the school library on Sundays.",
                        "listening_script_md": "",
                        "sub_questions": [
                            {
                                "question_type": "reading_choice",
                                "score": 3.0,
                                "difficulty": "medium",
                                "stem_md": "Where does Tom like reading?",
                                "options": ["A. At home", "B. In the library", "C. In the park", "D. At school gate"],
                                "answer_md": "B",
                                "analysis_md": "文中提到 in the school library。",
                                "scoring_rubric_md": "3分",
                            },
                            {
                                "question_type": "reading_choice",
                                "score": 3.0,
                                "difficulty": "medium",
                                "stem_md": "When does Tom go there?",
                                "options": ["A. On Mondays", "B. On Fridays", "C. On Sundays", "D. On Saturdays"],
                                "answer_md": "C",
                                "analysis_md": "文中提到 on Sundays。",
                                "scoring_rubric_md": "3分",
                            },
                        ],
                    }
                ]
            },
            total_tokens=110,
        ),
        status_code=200,
    )
    task_manager.resume_task(tid)
    done = await task_manager.wait_for_task(tid, timeout=10.0)
    assert done.status == "completed"
    assert done.result is not None
    assert done.result["question_count"] == 4
    assert done.result["group_count"] == 1
    assert done.result["bank_drawn_count"] == 2
    assert done.result["ai_generated_count"] == 2
    assert abs(done.result["total_score"] - 10.0) < 1e-6

    # 第 0 大题断点跳过不重复增加 used_count，两题均只增加 1 次
    assert bank_service.get_question(real_rec.id).used_count == 1  # type: ignore[union-attr]
    assert bank_service.get_question(manual_rec.id).used_count == 1  # type: ignore[union-attr]

    with db.connect() as conn:
        q_rows = conn.execute(
            "SELECT * FROM exam_questions WHERE exam_id = ? ORDER BY question_no ASC",
            (exam["id"],),
        ).fetchall()
    assert [int(r["question_no"]) for r in q_rows] == [1, 2, 3, 4]
    # 题号 1 应是优先选出的天津真题
    assert q_rows[0]["source_bank_id"] == real_rec.id
    assert q_rows[1]["source_bank_id"] == manual_rec.id
    assert q_rows[2]["group_id"] is not None
    assert q_rows[3]["group_id"] is not None


async def test_intra_exam_cross_section_dedup_and_partial_ai_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    httpx_mock: HTTPXMock,
) -> None:
    """验证同卷不同大题相同题型绝不重抽同一题，且题库余量不足时精准交由 AI 补齐。"""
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
        bank_service,
    ) = _build_p2_2_env(tmp_path)

    # 题库仅放入 3 道初中数学单选
    bank_ids: list[str] = []
    for idx in range(1, 4):
        rec, _ = bank_service.add_question(
            BankQuestionInput(
                stage="junior",
                subject="数学",
                unit_tag="第一章 有理数与整式",
                source_origin="ai_verified",
                question_type="single_choice",
                difficulty="easy",
                stem_md=f"[同卷跨大题防重题-{idx}] 下列有理数小于 {idx} 的是（  ）",
                options=["A. -5", "B. 10", "C. 20", "D. 30"],
                answer_md="A",
            )
        )
        bank_ids.append(rec.id)

    blueprint = ExamBlueprint(
        id="bp_p2_2_cross_sec",
        name="双大题同题型防重蓝图",
        stage="junior",
        subject="数学",
        exam_type="unit",
        total_score=12.0,
        duration_minutes=30,
        difficulty_ratio={"easy": 1.0, "medium": 0.0, "hard": 0.0},
        sections=[
            BlueprintSection(
                title="一、基础单选",
                question_type="single_choice",
                count=2,
                score_per_question=3.0,
            ),
            BlueprintSection(
                title="二、拓展单选",
                question_type="single_choice",
                count=2,
                score_per_question=3.0,
            ),
        ],
    )
    spec_items = [
        SpecTableItem(
            item_no="1",
            section_index=0,
            section_title="一、基础单选",
            question_type="single_choice",
            score=3.0,
            difficulty="easy",
            textbook_id="tb",
            unit_id="u1",
            knowledge_point="有理数大小比较",
        ),
        SpecTableItem(
            item_no="2",
            section_index=0,
            section_title="一、基础单选",
            question_type="single_choice",
            score=3.0,
            difficulty="easy",
            textbook_id="tb",
            unit_id="u1",
            knowledge_point="有理数大小比较",
        ),
        SpecTableItem(
            item_no="3",
            section_index=1,
            section_title="二、拓展单选",
            question_type="single_choice",
            score=3.0,
            difficulty="easy",
            textbook_id="tb",
            unit_id="u1",
            knowledge_point="有理数大小比较",
        ),
        SpecTableItem(
            item_no="4",
            section_index=1,
            section_title="二、拓展单选",
            question_type="single_choice",
            score=3.0,
            difficulty="easy",
            textbook_id="tb",
            unit_id="u1",
            knowledge_point="有理数大小比较",
        ),
    ]
    exam = await _seed_textbook_and_exam(
        loader,
        db,
        router,
        parser,
        planner,
        spec_generator,
        stage="junior",
        grade="七年级",
        subject="数学",
        exam_title="同卷跨大题防重卷",
        blueprint=blueprint,
        spec_items=spec_items,
        tb_suffix="crosssec",
    )

    # 第 0 大题被抽满 2 道（0 LLM）；第 1 大题只能抽第 3 道，剩余 1 道交 AI 补齐
    httpx_mock.add_response(
        method="POST",
        url="https://mock-gen.invalid/v1/chat/completions",
        json=_openai_chat_json_response(
            {
                "items": [
                    {
                        "item_no": "4",
                        "question_type": "single_choice",
                        "score": 3.0,
                        "difficulty": "easy",
                        "stem_md": "[AI余量补齐] $-10$ 与 $-2$ 中较小的是（  ）",
                        "options": ["A. -10", "B. -2", "C. 一样大", "D. 无法确定"],
                        "answer_md": "A",
                        "analysis_md": "负数绝对值越大反而越小。",
                        "scoring_rubric_md": "3分",
                    }
                ]
            }
        ),
        status_code=200,
    )

    generator = QuestionGenerator(
        db, router, knowledge_engine, diagram_manager, planner, bank_service=bank_service
    )
    res = await generator.generate_exam_questions(
        exam["id"],
        bank_mix=BankMixOptions(
            bank_mix_ratio=1.0,
            avoid_history_duplicates=False,
            inject_style_samples=False,
        ),
    )
    assert res["question_count"] == 4
    assert res["bank_drawn_count"] == 3
    assert res["ai_generated_count"] == 1
    assert abs(res["total_score"] - 12.0) < 1e-6

    reqs = httpx_mock.get_requests()
    assert len(reqs) == 1
    prompt_text = json.dumps(json.loads(reqs[0].content.decode("utf-8"))["messages"], ensure_ascii=False)
    assert "本大题已由题库抽取的题目" in prompt_text
    assert "同卷跨大题防重题-" in prompt_text

    with db.connect() as conn:
        q_rows = conn.execute(
            "SELECT question_no, source_bank_id, section_index FROM exam_questions WHERE exam_id = ? ORDER BY question_no ASC",
            (exam["id"],),
        ).fetchall()
    assert [int(r["question_no"]) for r in q_rows] == [1, 2, 3, 4]
    drawn_ids = [str(r["source_bank_id"]) for r in q_rows if r["source_bank_id"] is not None]
    assert len(drawn_ids) == 3
    assert len(set(drawn_ids)) == 3
    assert set(drawn_ids) == set(bank_ids)
    assert q_rows[3]["source_bank_id"] is None

