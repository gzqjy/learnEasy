"""Task P2-1 单元测试：数据库 V002 迁移、二期配置扩展、题库 CRUD、去重防污染与四格式真题导入。"""

from __future__ import annotations

import io
import json
import logging
import os
import stat
import subprocess
from pathlib import Path

import pymupdf
import pytest
import yaml

from app.bank import (
    BankQuestionInput,
    BankSearchFilter,
    QuestionBankService,
    compute_question_content_hash,
)
from app.config.loader import ConfigLoader
from app.config.secrets_store import SecretMaskingFilter, SecretsStore
from app.db.connection import DatabaseManager
from app.db.migrations import MIGRATIONS


def _build_loader_and_db(
    tmp_path: Path,
    yaml_override: dict | None = None,
) -> tuple[DatabaseManager, SecretsStore, ConfigLoader]:
    """构造测试专用的隔离 SQLite 数据库、0600 凭据库与配置加载器。"""
    db = DatabaseManager(tmp_path / "learneasy_p2_1.db")
    db.run_migrations()
    secrets = SecretsStore(tmp_path / "secrets.json")
    yaml_path = tmp_path / "settings.yaml"
    if yaml_override is not None:
        yaml_path.write_text(
            yaml.safe_dump(yaml_override, allow_unicode=True),
            encoding="utf-8",
        )
    else:
        yaml_path.write_text("server:\n  port: 8000\n", encoding="utf-8")
    loader = ConfigLoader(yaml_path, db, secrets)
    return db, secrets, loader


def test_v002_migration_idempotent_and_creates_topic_review_table(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证 V002 迁移幂等性、topic_review_guides 精确表结构、题库索引及二期配置与敏感键脱敏。"""
    for key in list(os.environ.keys()):
        if key.startswith("LEARNEASY_"):
            monkeypatch.delenv(key, raising=False)

    db = DatabaseManager(tmp_path / "v002_schema.db")
    first_applied = db.run_migrations()
    assert first_applied == len(MIGRATIONS)
    assert first_applied >= 2

    # 再次运行保持严格幂等
    assert db.run_migrations() == 0

    with db.connect() as conn:
        # 1. 验证迁移记录包含 V001 与 V002
        versions = {
            int(r["version"])
            for r in conn.execute("SELECT version FROM _schema_migrations").fetchall()
        }
        assert {1, 2}.issubset(versions)

        # 2. 验证 topic_review_guides 表与全部精确列存在
        cols_info = conn.execute("PRAGMA table_info(topic_review_guides);").fetchall()
        actual_cols = {str(r["name"]) for r in cols_info}
        expected_cols = {
            "id",
            "title",
            "stage",
            "grade",
            "subject",
            "unit_ids_json",
            "sections_json",
            "is_user_edited",
            "version",
            "previous_snapshot_json",
            "created_at",
            "updated_at",
        }
        assert expected_cols.issubset(actual_cols)

        # 3. 验证 V002 新增的 3 个索引均已创建
        index_rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
        index_names = {str(r["name"]) for r in index_rows}
        assert {
            "idx_question_bank_hash",
            "idx_question_bank_lookup",
            "idx_topic_review_stage_subject",
        }.issubset(index_names)

    # 4. 验证仓库 configs/settings.yaml 加载全部二期新增配置段
    repo_root = Path(__file__).resolve().parents[3]
    repo_yaml = repo_root / "configs" / "settings.yaml"
    secrets = SecretsStore(tmp_path / "secrets.json")
    repo_loader = ConfigLoader(repo_yaml, db, secrets)
    repo_settings = repo_loader.load()

    assert repo_settings.parser.provider == "vlm"
    assert repo_settings.parser.ocr.engine_type == "generic"
    assert repo_settings.parser.ocr.endpoint_url == ""
    assert repo_settings.parser.ocr.timeout_seconds == 60.0
    assert repo_settings.parser.ocr.api_token == ""
    assert repo_settings.diagram.crop_dpi == 220
    assert repo_settings.diagram.plot.timeout_seconds == 15.0
    assert repo_settings.diagram.plot.max_memory_mb == 512
    assert repo_settings.diagram.plot.dpi == 180
    assert "Noto Sans CJK SC" in repo_settings.diagram.plot.font_families
    assert repo_settings.bank.max_import_batch == 200

    # 5. 验证 parser.ocr.api_token 纳入 0600 凭据存储与日志/接口脱敏，绝不写入 SQLite
    ocr_token = "ocr-secret-token-tj-998877"
    updated = repo_loader.update_web_settings(
        {
            "parser": {
                "provider": "ocr",
                "ocr": {
                    "engine_type": "mineru",
                    "endpoint_url": "http://127.0.0.1:18000/parse",
                    "api_token": ocr_token,
                },
            },
            "bank": {"max_import_batch": 150},
        }
    )
    assert updated.parser.provider == "ocr"
    assert updated.parser.ocr.engine_type == "mineru"
    assert updated.parser.ocr.api_token == ocr_token
    assert updated.bank.max_import_batch == 150

    assert secrets.secrets_path.exists()
    assert stat.S_IMODE(os.stat(secrets.secrets_path).st_mode) == 0o600

    with db.connect() as conn:
        rows = conn.execute("SELECT key, value_json FROM app_settings").fetchall()
    db_dump = json.dumps({str(r["key"]): str(r["value_json"]) for r in rows}, ensure_ascii=False)
    assert ocr_token not in db_dump
    assert "parser.ocr.api_token" not in db_dump

    masked = repo_loader.to_masked_dict(updated)
    assert ocr_token not in json.dumps(masked, ensure_ascii=False)
    assert masked["parser"]["ocr"]["api_token"] == SecretsStore.mask_secret(ocr_token)

    # 6. 验证环境变量覆写锁定与日志过滤器脱敏 LEARNEASY_PARSER__OCR__API_TOKEN
    env_ocr_token = "ocr-env-override-token-556644"
    monkeypatch.setenv("LEARNEASY_PARSER__OCR__API_TOKEN", env_ocr_token)
    monkeypatch.setenv("LEARNEASY_DIAGRAM__CROP_DPI", "300")
    env_settings = repo_loader.load()
    assert env_settings.parser.ocr.api_token == env_ocr_token
    assert env_settings.diagram.crop_dpi == 300
    assert "parser.ocr.api_token" in env_settings.locked_fields
    assert "diagram.crop_dpi" in env_settings.locked_fields

    log_stream = io.StringIO()
    handler = logging.StreamHandler(log_stream)
    handler.addFilter(SecretMaskingFilter(secrets))
    logger = logging.getLogger("test_p2_1_ocr_token_masking")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    logger.handlers.clear()
    logger.addHandler(handler)
    logger.info("OCR 请求鉴权失败 token=%s", env_ocr_token)
    assert env_ocr_token not in log_stream.getvalue()
    assert SecretsStore.mask_secret(env_ocr_token) in log_stream.getvalue()


def test_bank_deduplication_and_multi_format_import(tmp_path: Path) -> None:
    """钉死 Review Focus #3 前半：哈希归一化防重、JSON/MD/DOCX/PDF 四格式导入与上限约束。"""
    db, _, loader = _build_loader_and_db(tmp_path)
    service = QuestionBankService(db, loader)

    # 1. 验证 compute_question_content_hash 空白/标点/全半角归一化及防碰撞边界
    h1 = compute_question_content_hash(
        "已知二次函数 $y = x^2 - 2x - 3$，求顶点坐标。",
        ["A. (1, -4)", "B. (-1, 4)", "C. (1, 4)", "D. (-1, -4)"],
        "答案：A.",
    )
    h2 = compute_question_content_hash(
        "已知二次函数 $y=x^{2}-2x-3$ ,  求顶点坐标",
        ["A、(1, -4)", "B、（-1, 4）", "C. (1,4)", "D. (-1,-4)"],
        "a",
    )
    assert h1 == h2

    # 数学运算符与小数点、不同答案不得发生误碰撞
    h_plus = compute_question_content_hash("已知 x + 1 = 0，求 x。", [], "-1")
    h_minus = compute_question_content_hash("已知 x - 1 = 0，求 x。", [], "1")
    h_dec = compute_question_content_hash("计算 1.5 + 2 的结果", [], "3.5")
    h_int = compute_question_content_hash("计算 15 + 2 的结果", [], "17")
    assert h_plus != h_minus
    assert h_dec != h_int

    # 验证 add_question() 对空白标点变体题目的去重拦截
    first_rec, is_dup_first = service.add_question(
        BankQuestionInput(
            stage="junior",
            grade="九年级",
            subject="数学",
            source_origin="manual",
            question_type="single_choice",
            difficulty="medium",
            stem_md="已知二次函数 $y = x^2 - 2x - 3$，求顶点坐标。",
            options=["A. (1, -4)", "B. (-1, 4)", "C. (1, 4)", "D. (-1, -4)"],
            answer_md="A",
        )
    )
    assert is_dup_first is False
    dup_rec, is_dup_second = service.add_question(
        BankQuestionInput(
            stage="junior",
            grade="九年级",
            subject="数学",
            source_origin="manual",
            question_type="single_choice",
            difficulty="medium",
            stem_md="已知二次函数 $y=x^{2}-2x-3$ , 求顶点坐标",
            options=["A、(1, -4)", "B、（-1, 4）", "C. (1,4)", "D. (-1,-4)"],
            answer_md="答案：A.",
        )
    )
    assert is_dup_second is True
    assert dup_rec.id == first_rec.id

    # 2. 格式一：JSON 批量导入（含 {questions: [...]} 包装）+ 二次导入 100% 哈希去重
    json_payload = json.dumps(
        {
            "questions": [
                {
                    "question_type": "single_choice",
                    "difficulty": "easy",
                    "stem_md": "2024 天津中考真题：计算 $(-3) \\times 2$ 的结果是（ ）",
                    "options": ["A. -6", "B. 6", "C. -5", "D. 5"],
                    "answer_md": "A",
                    "analysis_md": "异号两数相乘得负。",
                    "knowledge_tags": ["有理数乘法"],
                },
                {
                    "question_type": "fill_blank",
                    "difficulty": "medium",
                    "stem_md": "分解因式：$a^2 - 4b^2 = $ ______。",
                    "options": [],
                    "answer_md": "$(a+2b)(a-2b)$",
                    "analysis_md": "利用平方差公式。",
                    "knowledge_tags": ["因式分解"],
                },
            ]
        },
        ensure_ascii=False,
    ).encode("utf-8")

    json_res1 = service.import_real_exam_payload(
        "json",
        json_payload,
        stage="junior",
        grade="七年级",
        subject="数学",
        exam_year="2024",
        district="天津",
    )
    assert json_res1.total_parsed == 2
    assert json_res1.imported_count == 2
    assert json_res1.duplicate_count == 0
    assert json_res1.failed_count == 0

    json_res2 = service.import_real_exam_payload(
        "json",
        json_payload,
        stage="junior",
        grade="七年级",
        subject="数学",
        exam_year="2024",
        district="天津",
    )
    assert json_res2.imported_count == 0
    assert json_res2.duplicate_count == 2

    # 验证 JSON 纯数组形式与同批次内部自重复题目去重（2 条中第 2 条为空白标点变体）
    json_array_payload = json.dumps(
        [
            {
                "question_type": "fill_blank",
                "difficulty": "easy",
                "stem_md": "计算：$2^3 = $ ______。",
                "answer_md": "8",
            },
            {
                "question_type": "fill_blank",
                "difficulty": "easy",
                "stem_md": "计算: $2^{3} =$ ______",
                "answer_md": "答案：8",
            },
        ],
        ensure_ascii=False,
    ).encode("utf-8")
    json_arr_res = service.import_real_exam_payload(
        "json",
        json_array_payload,
        stage="junior",
        grade="七年级",
        subject="数学",
        exam_year="2024",
        district="天津",
    )
    assert json_arr_res.total_parsed == 2
    assert json_arr_res.imported_count == 1
    assert json_arr_res.duplicate_count == 1

    # 3. 格式二：Markdown 批量导入 + 二次导入 100% 哈希去重
    md_payload = """# 2023年天津市中考数学真题节选

## 一、选择题

1. 下列图形中，既是轴对称图形又是中心对称图形的是（ ）
A. 等边三角形
B. 平行四边形
C. 矩形
D. 正五边形
**答案**：C
**解析**：矩形既是轴对称图形，也是中心对称图形。
**考点**：图形的对称性

## 二、解答题

2. 解不等式组，并写出其正整数解：$\\begin{cases} 2x - 1 > 1 \\\\ x + 2 \\le 5 \\end{cases}$
【答案】$1 < x \\le 3$，正整数解为 $2, 3$
【解析】1. 解第一个不等式得 $x > 1$；2. 解第二个不等式得 $x \\le 3$。
【评分标准】求对两个不等式各得 2 分，写出正整数解得 2 分。
""".encode("utf-8")

    md_res1 = service.import_real_exam_payload(
        "md",
        md_payload,
        stage="junior",
        grade="八年级",
        subject="数学",
        exam_year="2023",
        district="和平区",
    )
    assert md_res1.total_parsed == 2
    assert md_res1.imported_count == 2
    assert md_res1.duplicate_count == 0

    imported_md_records = [service.get_question(qid) for qid in md_res1.imported_ids]
    assert all(rec is not None for rec in imported_md_records)
    assert imported_md_records[0] is not None
    assert imported_md_records[0].question_type == "single_choice"
    assert len(imported_md_records[0].options) == 4
    assert imported_md_records[0].answer_md == "C"
    assert imported_md_records[0].source_origin == "tj_real_exam"
    assert imported_md_records[1] is not None
    assert imported_md_records[1].question_type == "short_answer"
    assert "1. 解第一个不等式" in imported_md_records[1].analysis_md

    md_res2 = service.import_real_exam_payload(
        "md",
        md_payload,
        stage="junior",
        grade="八年级",
        subject="数学",
        exam_year="2023",
        district="和平区",
    )
    assert md_res2.imported_count == 0
    assert md_res2.duplicate_count == 2

    # 4. 格式三：真实本机 Pandoc 构造的 .docx 导入 + 二次导入 100% 去重
    pandoc_bin = ConfigLoader.resolve_tool_binary(loader.load().tools.pandoc_bin, ["pandoc"])
    assert pandoc_bin is not None, "测试环境必须具备真实 pandoc"
    docx_source_md = """# 2024年天津市南开区物理模拟真题

## 一、单项选择题

1. 下列物理量中，以科学家牛顿的名字作为单位的是（ ）
A. 质量
B. 压强
C. 力
D. 功

**答案**：C
**解析**：力的国际单位是牛顿，简称牛（N）。

2. 声音在空气中的传播速度约为 $340\\text{ m/s}$，下列关于声现象说法正确的是（ ）
A. 声音可以在真空中传播
B. 声音是由物体振动产生的
C. 音调高低由振幅决定
D. 响度只与频率有关

答案：B
解析：一切发声的物体都在振动，真空不能传声。
"""
    docx_md_path = tmp_path / "real_exam.md"
    docx_path = tmp_path / "real_exam.docx"
    docx_md_path.write_text(docx_source_md, encoding="utf-8")
    subprocess.run(
        [
            pandoc_bin,
            str(docx_md_path),
            "-f",
            "markdown+tex_math_dollars",
            "-t",
            "docx",
            "-o",
            str(docx_path),
        ],
        check=True,
    )
    docx_bytes = docx_path.read_bytes()

    docx_res1 = service.import_real_exam_payload(
        "docx",
        docx_bytes,
        stage="junior",
        grade="八年级",
        subject="物理",
        exam_year="2024",
        district="南开区",
    )
    assert docx_res1.total_parsed == 2
    assert docx_res1.imported_count == 2
    assert docx_res1.duplicate_count == 0

    docx_res2 = service.import_real_exam_payload(
        "docx",
        docx_bytes,
        stage="junior",
        grade="八年级",
        subject="物理",
        exam_year="2024",
        district="南开区",
    )
    assert docx_res2.imported_count == 0
    assert docx_res2.duplicate_count == 2

    # 5. 格式四：PyMuPDF 构造的文本 .pdf 导入 + 二次导入 100% 去重
    pdf_doc = pymupdf.open()
    try:
        page = pdf_doc.new_page(width=595, height=842)
        pdf_text = (
            "2024年天津市河西区化学模拟真题\n"
            "一、选择题\n"
            "1. 下列变化中属于化学变化的是（ ）\n"
            "A. 冰雪融化\n"
            "B. 酒精挥发\n"
            "C. 铁锅生锈\n"
            "D. 玻璃破碎\n"
            "答案：C\n"
            "解析：铁锅生锈有新物质氧化铁生成，属于化学变化。\n"
            "2. 空气中体积分数约占 78% 的气体是（ ）\n"
            "A. 氧气  B. 氮气  C. 二氧化碳  D. 稀有气体\n"
            "答案：B\n"
            "解析：空气成分中氮气约占 78%，氧气约占 21%。\n"
        )
        page.insert_textbox(
            pymupdf.Rect(50, 50, 545, 790),
            pdf_text,
            fontname="china-s",
            fontsize=11,
            lineheight=1.5,
        )
        pdf_bytes = pdf_doc.tobytes()
    finally:
        pdf_doc.close()

    pdf_res1 = service.import_real_exam_payload(
        "pdf",
        pdf_bytes,
        stage="junior",
        grade="九年级",
        subject="化学",
        exam_year="2024",
        district="河西区",
    )
    assert pdf_res1.total_parsed == 2
    assert pdf_res1.imported_count == 2
    assert pdf_res1.duplicate_count == 0

    pdf_res2 = service.import_real_exam_payload(
        "pdf",
        pdf_bytes,
        stage="junior",
        grade="九年级",
        subject="化学",
        exam_year="2024",
        district="河西区",
    )
    assert pdf_res2.imported_count == 0
    assert pdf_res2.duplicate_count == 2

    # 验证数据库题库总行数精确等于 1 + 2 + 1 + 2 + 2 + 2 = 10，没有任何重复污染
    with db.connect() as conn:
        total_rows = conn.execute("SELECT COUNT(*) AS cnt FROM question_bank").fetchone()["cnt"]
    assert total_rows == 10

    # 6. 验证超出 max_import_batch 配置上限时严格报错且不入库
    loader.update_web_settings({"bank": {"max_import_batch": 2}})
    oversize_json = json.dumps(
        [
            {"question_type": "fill_blank", "stem_md": "超限题1", "answer_md": "1"},
            {"question_type": "fill_blank", "stem_md": "超限题2", "answer_md": "2"},
            {"question_type": "fill_blank", "stem_md": "超限题3", "answer_md": "3"},
        ],
        ensure_ascii=False,
    ).encode("utf-8")
    with pytest.raises(ValueError, match="超过配置上限"):
        service.import_real_exam_payload(
            "json",
            oversize_json,
            stage="primary",
            subject="数学",
        )
    with db.connect() as conn:
        after_err_rows = conn.execute("SELECT COUNT(*) AS cnt FROM question_bank").fetchone()["cnt"]
    assert after_err_rows == 10

    # 7. 验证纯扫描图片无文本层 PDF 明确拒绝并提示中文错误
    blank_pdf = pymupdf.open()
    try:
        blank_pdf.new_page()
        blank_pdf_bytes = blank_pdf.tobytes()
    finally:
        blank_pdf.close()
    with pytest.raises(ValueError, match="文本层"):
        service.import_real_exam_payload(
            "pdf",
            blank_pdf_bytes,
            stage="junior",
            subject="数学",
        )


def test_deposit_from_exam_filters_failed_questions_and_links_source_bank_id(
    tmp_path: Path,
) -> None:
    """验证试卷沉淀题库：仅沉淀 passed 普通单题、排除 failed/warning 与共享材料子题并回写 source_bank_id。"""
    db, _, loader = _build_loader_and_db(tmp_path)
    service = QuestionBankService(db, loader)

    with db.connect() as conn:
        conn.execute(
            """
            INSERT INTO textbooks (id, title, stage, grade, term, subject, publisher_version, source_type, file_path, sha256, page_count)
            VALUES ('tb_math', '九年级数学上册', 'junior', '九年级', '上册', '数学', '人教版', 'local', '/tmp/math.pdf', 'sha_math_1', 120)
            """
        )
        conn.execute(
            """
            INSERT INTO exams (id, title, stage, grade, subject, exam_type, primary_textbook_id, total_score, duration_minutes)
            VALUES ('exam_1', '九年级数学阶段检测', 'junior', '九年级', '数学', 'unit', 'tb_math', 100, 90)
            """
        )
        conn.execute(
            """
            INSERT INTO exam_question_groups (id, exam_id, section_index, section_title, group_type, title, material_md, sort_order)
            VALUES ('grp_1', 'exam_1', 2, '三、阅读材料题', 'material', '综合阅读材料', '请阅读以下函数材料并作答。', 0)
            """
        )

        # 插入 6 道题目：2 passed 单题、1 failed 单题、1 warning 单题、2 passed 材料题组子题
        questions_seed = [
            ("q_pass_1", None, 0, "一、选择题", 1, "single_choice", 3.0, "easy", '["二次函数"]', "已知 $y=x^2$，开口方向为（ ）", '["A. 向上","B. 向下"]', "A", "a>0 开口向上。", "passed", 0),
            ("q_pass_2", None, 1, "二、解答题", 2, "short_answer", 10.0, "hard", '["一元二次方程"]', "解方程 $x^2 - 5x + 6 = 0$。", "[]", "$x_1=2, x_2=3$", "因式分解 $(x-2)(x-3)=0$。", "passed", 1),
            ("q_fail_1", None, 0, "一、选择题", 3, "single_choice", 3.0, "medium", '["概率"]', "抛掷硬币正面朝上的概率是（ ）。", '["A. 0.5","B. 1"]', "A", "错了的题。", "failed", 2),
            ("q_warn_1", None, 0, "一、选择题", 4, "single_choice", 3.0, "medium", '["几何"]', "存疑待审的几何题。", '["A. 1","B. 2"]', "B", "待核验。", "warning", 3),
            ("q_grp_1", "grp_1", 2, "三、阅读材料题", 5, "short_answer", 5.0, "medium", '["综合应用"]', "根据材料第一问求解。", "[]", "答案1", "解析1", "passed", 0),
            ("q_grp_2", "grp_1", 2, "三、阅读材料题", 6, "short_answer", 5.0, "hard", '["综合应用"]', "根据材料第二问求解。", "[]", "答案2", "解析2", "passed", 1),
        ]
        for (
            qid, gid, sec_idx, sec_title, q_no, q_type, score, diff, tags_json,
            stem, opts_json, ans, ana, audit_st, sort_ord
        ) in questions_seed:
            conn.execute(
                """
                INSERT INTO exam_questions (
                    id, exam_id, group_id, section_index, section_title, question_no,
                    question_type, score, difficulty, knowledge_tags_json, stem_md,
                    options_json, answer_md, analysis_md, scoring_rubric_md,
                    audit_status, sort_order
                ) VALUES (?, 'exam_1', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '分步给分', ?, ?)
                """,
                (qid, gid, sec_idx, sec_title, q_no, q_type, score, diff, tags_json, stem, opts_json, ans, ana, audit_st, sort_ord),
            )

    res1 = service.deposit_from_exam("exam_1", only_passed=True)
    assert res1 == {"deposited": 2, "duplicates": 0, "skipped": 4}

    with db.connect() as conn:
        bank_rows = conn.execute("SELECT * FROM question_bank ORDER BY id").fetchall()
        assert len(bank_rows) == 2
        assert all(str(r["source_origin"]) == "ai_verified" for r in bank_rows)
        assert all(str(r["publisher_version"]) == "人教版" for r in bank_rows)

        q_links = {
            str(r["id"]): r["source_bank_id"]
            for r in conn.execute("SELECT id, source_bank_id FROM exam_questions WHERE exam_id = 'exam_1'").fetchall()
        }

    assert q_links["q_pass_1"] is not None
    assert q_links["q_pass_2"] is not None
    assert q_links["q_fail_1"] is None
    assert q_links["q_warn_1"] is None
    assert q_links["q_grp_1"] is None
    assert q_links["q_grp_2"] is None

    # 二次沉淀：已沉淀题走哈希去重计入 duplicates，仍旧跳过 4 题
    res2 = service.deposit_from_exam("exam_1", only_passed=True)
    assert res2 == {"deposited": 0, "duplicates": 2, "skipped": 4}

    # 验证 only_passed=False 时会继续沉淀其余非材料子题（q_fail_1 与 q_warn_1）
    res3 = service.deposit_from_exam("exam_1", only_passed=False)
    assert res3 == {"deposited": 2, "duplicates": 2, "skipped": 2}


def test_search_and_select_for_slot_respects_filters_and_exclude_ids(
    tmp_path: Path,
) -> None:
    """验证多维筛选、更新刷新哈希、严禁跨段跨科错抽、exclude_ids 与低频优先排序。"""
    db, _, loader = _build_loader_and_db(tmp_path)
    service = QuestionBankService(db, loader)

    q_math_ai, _ = service.add_question(
        BankQuestionInput(
            stage="junior",
            grade="八年级",
            subject="数学",
            unit_tag="全等三角形",
            source_origin="ai_verified",
            exam_year="",
            district="天津",
            question_type="single_choice",
            difficulty="medium",
            stem_md="判定两个三角形全等的条件不包括（ ）",
            options=["A. SSS", "B. SAS", "C. AAA", "D. ASA"],
            answer_md="C",
            knowledge_tags=["全等三角形"],
        )
    )
    q_math_real, _ = service.add_question(
        BankQuestionInput(
            stage="junior",
            grade="八年级",
            subject="数学",
            unit_tag="全等三角形",
            source_origin="tj_real_exam",
            exam_year="2024",
            district="和平区",
            question_type="single_choice",
            difficulty="medium",
            stem_md="如图，已知 $\\triangle ABC \\cong \\triangle DEF$，若 $\\angle A=50^\\circ$，则 $\\angle D=$（ ）",
            options=["A. 40°", "B. 50°", "C. 60°", "D. 70°"],
            answer_md="B",
            knowledge_tags=["全等三角形", "对应角相等"],
        )
    )
    q_math_other_unit, _ = service.add_question(
        BankQuestionInput(
            stage="junior",
            grade="八年级",
            subject="数学",
            unit_tag="轴对称",
            source_origin="tj_real_exam",
            exam_year="2023",
            district="南开区",
            question_type="single_choice",
            difficulty="medium",
            stem_md="等腰三角形顶角为 $80^\\circ$，则底角为（ ）",
            options=["A. 40°", "B. 50°", "C. 60°", "D. 80°"],
            answer_md="B",
            knowledge_tags=["等腰三角形"],
        )
    )
    # 不同学科（英语）与不同学段（primary）
    q_english, _ = service.add_question(
        BankQuestionInput(
            stage="junior",
            grade="八年级",
            subject="英语",
            unit_tag="Module 1",
            source_origin="tj_real_exam",
            exam_year="2024",
            question_type="single_choice",
            difficulty="medium",
            stem_md="— How about going shopping?\n— ______.",
            options=["A. Good idea", "B. Thank you", "C. Yes, I do", "D. Never mind"],
            answer_md="A",
        )
    )
    q_primary_math, _ = service.add_question(
        BankQuestionInput(
            stage="primary",
            grade="三年级",
            subject="数学",
            unit_tag="时分秒",
            source_origin="tj_real_exam",
            exam_year="2024",
            question_type="single_choice",
            difficulty="medium",
            stem_md="1 分等于多少秒？（ ）",
            options=["A. 10", "B. 30", "C. 60", "D. 100"],
            answer_md="C",
        )
    )

    # 1. 多维查询过滤
    tj_math_list = service.search_questions(
        BankSearchFilter(
            stage="junior",
            subject="数学",
            source_origin="tj_real_exam",
            keyword="全等",
        )
    )
    assert [q.id for q in tj_math_list] == [q_math_real.id]

    # 2. select_for_slot 严禁跨科跨学段，且 prefer_real_exam=True + unit_tags 命中优先
    picked_first = service.select_for_slot(
        stage="junior",
        subject="数学",
        question_type="single_choice",
        difficulty="medium",
        unit_tags=["全等三角形"],
        prefer_real_exam=True,
        limit=1,
    )
    assert len(picked_first) == 1
    assert picked_first[0].id == q_math_real.id

    # 严格不出现英语题或小学数学题
    all_junior_math = service.select_for_slot(
        stage="junior",
        subject="数学",
        question_type="single_choice",
        limit=10,
    )
    all_ids = {q.id for q in all_junior_math}
    assert q_english.id not in all_ids
    assert q_primary_math.id not in all_ids
    assert all_ids == {q_math_ai.id, q_math_real.id, q_math_other_unit.id}

    # 3. 递增 used_count 后，优先选择低频题（q_math_ai 的 used_count 仍为 0）
    service.increment_used_count([q_math_real.id])
    reloaded_real = service.get_question(q_math_real.id)
    assert reloaded_real is not None and reloaded_real.used_count == 1

    picked_low_freq = service.select_for_slot(
        stage="junior",
        subject="数学",
        question_type="single_choice",
        difficulty="medium",
        unit_tags=["全等三角形"],
        prefer_real_exam=True,
        limit=1,
    )
    assert len(picked_low_freq) == 1
    assert picked_low_freq[0].id == q_math_ai.id

    # 4. exclude_ids 严格排除指定题 ID
    picked_excluded = service.select_for_slot(
        stage="junior",
        subject="数学",
        question_type="single_choice",
        difficulty="medium",
        exclude_ids={q_math_ai.id, q_math_real.id},
        limit=5,
    )
    assert [q.id for q in picked_excluded] == [q_math_other_unit.id]

    # 5. update_question 同步刷新 content_hash 且防止更新碰撞已有题；delete_question 正常删除
    old_hash = q_math_ai.content_hash
    updated_ai = service.update_question(
        q_math_ai.id,
        {"stem_md": "下列各组条件中，不能判定两个三角形全等的是（ ）", "difficulty": "easy"},
    )
    assert updated_ai.difficulty == "easy"
    assert updated_ai.content_hash != old_hash

    with pytest.raises(ValueError, match="重复"):
        service.update_question(
            q_math_ai.id,
            {
                "stem_md": q_math_real.stem_md,
                "options": q_math_real.options,
                "answer_md": q_math_real.answer_md,
            },
        )

    assert service.delete_question(q_math_ai.id) is True
    assert service.get_question(q_math_ai.id) is None
    assert service.delete_question(q_math_ai.id) is False


def test_markdown_import_preserves_year_district_and_score_brackets(tmp_path: Path) -> None:
    """Fix Round 1 回归：未命中题型词表的标题与题干开头出处/分值括号不得污染 question_type 或被吞掉。"""
    db, _, loader = _build_loader_and_db(tmp_path)
    service = QuestionBankService(db, loader)

    md_payload = """# 2024年天津中考数学真题

1. （2024·河西）已知一次函数 $y = 2x - 1$，其图像经过（ ）
A. 第一、二、三象限
B. 第一、三、四象限
C. 第一、二、四象限
D. 第二、三、四象限
答案：B
解析：斜率 $k=2>0$，截距 $b=-1<0$，图像经过第一、三、四象限。

2. （5分）计算：$| -3 | + (\\pi - 1)^0 - \\sqrt{4}$。
答案：2
解析：原式 $= 3 + 1 - 2 = 2$。
""".encode("utf-8")

    result = service.import_real_exam_payload(
        "md",
        md_payload,
        stage="junior",
        grade="九年级",
        subject="数学",
        exam_year="2024",
        district="河西区",
    )
    assert result.total_parsed == 2
    assert result.imported_count == 2
    assert result.failed_count == 0

    rec1 = service.get_question(result.imported_ids[0])
    rec2 = service.get_question(result.imported_ids[1])
    assert rec1 is not None and rec2 is not None

    assert rec1.question_type == "single_choice"
    assert rec1.stem_md.startswith("（2024·河西）")
    assert len(rec1.options) == 4
    assert rec1.answer_md == "B"

    assert rec2.question_type == "short_answer"
    assert rec2.stem_md.startswith("（5分）")
    assert rec2.answer_md == "2"

