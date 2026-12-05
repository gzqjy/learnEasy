"""本地题库核心业务服务：CRUD、哈希去重、试卷沉淀回写、四格式真题导入与防重抽题。"""

from __future__ import annotations

import json
import sqlite3
import uuid
from typing import Any

from app.bank.importers import ImportFormat, parse_real_exam_payload
from app.bank.models import (
    BankQuestionInput,
    BankQuestionRecord,
    BankSearchFilter,
    ImportBatchResult,
    compute_question_content_hash,
    normalize_bank_options,
    normalize_bank_tags,
)
from app.config.loader import ConfigLoader
from app.db.connection import DatabaseManager

_UPDATABLE_BANK_FIELDS: frozenset[str] = frozenset(
    {
        "stage",
        "grade",
        "subject",
        "publisher_version",
        "unit_tag",
        "source_origin",
        "exam_year",
        "district",
        "question_type",
        "difficulty",
        "stem_md",
        "options",
        "answer_md",
        "analysis_md",
        "scoring_rubric_md",
        "knowledge_tags",
    }
)


def _escape_sql_like(keyword: str) -> str:
    """对 SQL LIKE 查询通配符进行安全转义。"""
    return keyword.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _build_content_json(item: BankQuestionInput) -> str:
    """将题库题目主体内容序列化为持久化 content_json。"""
    payload = {
        "stem_md": item.stem_md,
        "options": item.options,
        "answer_md": item.answer_md,
        "analysis_md": item.analysis_md,
        "scoring_rubric_md": item.scoring_rubric_md,
        "knowledge_tags": item.knowledge_tags,
    }
    return json.dumps(payload, ensure_ascii=False)


def _row_to_bank_record(row: sqlite3.Row) -> BankQuestionRecord:
    """将 question_bank 数据库行转换为强类型 BankQuestionRecord。"""
    try:
        content = json.loads(str(row["content_json"] or "{}"))
        if not isinstance(content, dict):
            content = {}
    except ValueError:
        content = {}

    return BankQuestionRecord(
        id=str(row["id"]),
        stage=str(row["stage"]),
        grade=str(row["grade"]),
        subject=str(row["subject"]),
        publisher_version=str(row["publisher_version"]),
        unit_tag=str(row["unit_tag"]),
        source_origin=str(row["source_origin"]),  # type: ignore[arg-type]
        exam_year=str(row["exam_year"]),
        district=str(row["district"]),
        question_type=str(row["question_type"]),
        difficulty=str(row["difficulty"]),
        stem_md=str(content.get("stem_md") or ""),
        options=normalize_bank_options(content.get("options")),
        answer_md=str(content.get("answer_md") or ""),
        analysis_md=str(content.get("analysis_md") or ""),
        scoring_rubric_md=str(content.get("scoring_rubric_md") or ""),
        knowledge_tags=normalize_bank_tags(content.get("knowledge_tags")),
        content_hash=str(row["content_hash"]),
        used_count=int(row["used_count"]),
        created_at=str(row["created_at"]),
    )


def _compute_unit_match_score(
    record: BankQuestionRecord,
    unit_tags: list[str] | None,
) -> int:
    """计算题目与期望单元/考点标签集合的匹配得分（精确=2，包含=1，未命中=0）。"""
    if not unit_tags:
        return 0
    clean_targets = [t.strip().lower() for t in unit_tags if str(t or "").strip()]
    if not clean_targets:
        return 0

    candidates = [record.unit_tag, *record.knowledge_tags]
    clean_candidates = [c.strip().lower() for c in candidates if str(c or "").strip()]
    if not clean_candidates:
        return 0

    for target in clean_targets:
        if any(cand == target for cand in clean_candidates):
            return 2
    for target in clean_targets:
        if any((target in cand or cand in target) for cand in clean_candidates):
            return 1
    return 0


class QuestionBankService:
    """本地题库与天津真题服务：负责入库去重、检索、试卷沉淀与槽位防重抽取。"""

    def __init__(self, db: DatabaseManager, config_loader: ConfigLoader) -> None:
        self._db = db
        self._config_loader = config_loader

    def add_question(
        self,
        item: BankQuestionInput | dict[str, Any],
    ) -> tuple[BankQuestionRecord, bool]:
        """新增题库题目并按 content_hash 严格去重，返回 (记录, 是否重复)。"""
        validated = (
            item
            if isinstance(item, BankQuestionInput)
            else BankQuestionInput.model_validate(item)
        )
        content_hash = compute_question_content_hash(
            validated.stem_md, validated.options, validated.answer_md
        )
        content_json = _build_content_json(validated)

        with self._db.connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            existing = conn.execute(
                "SELECT * FROM question_bank WHERE content_hash = ? LIMIT 1",
                (content_hash,),
            ).fetchone()
            if existing is not None:
                return _row_to_bank_record(existing), True

            bank_id = uuid.uuid4().hex
            conn.execute(
                """
                INSERT INTO question_bank (
                    id, stage, grade, subject, publisher_version, unit_tag,
                    source_origin, exam_year, district, question_type, difficulty,
                    content_json, content_hash, used_count
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
                """,
                (
                    bank_id,
                    validated.stage,
                    validated.grade,
                    validated.subject,
                    validated.publisher_version,
                    validated.unit_tag,
                    validated.source_origin,
                    validated.exam_year,
                    validated.district,
                    validated.question_type,
                    validated.difficulty,
                    content_json,
                    content_hash,
                ),
            )
            inserted = conn.execute(
                "SELECT * FROM question_bank WHERE id = ?",
                (bank_id,),
            ).fetchone()
            assert inserted is not None
            return _row_to_bank_record(inserted), False

    def get_question(self, bank_id: str) -> BankQuestionRecord | None:
        """按主键 ID 查询单道题库题目，不存在返回 None。"""
        clean_id = (bank_id or "").strip()
        if not clean_id:
            return None
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM question_bank WHERE id = ?",
                (clean_id,),
            ).fetchone()
        return _row_to_bank_record(row) if row is not None else None

    def update_question(
        self,
        bank_id: str,
        patch: dict[str, Any],
    ) -> BankQuestionRecord:
        """局部更新题库题目并在内容变更时同步重算 content_hash 与防重校验。"""
        clean_id = (bank_id or "").strip()
        if not clean_id:
            raise ValueError("题库题目 ID 不能为空")
        if not isinstance(patch, dict):
            raise ValueError("题目更新载荷必须为字典对象")

        filtered_patch = {k: v for k, v in patch.items() if k in _UPDATABLE_BANK_FIELDS}

        with self._db.connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            row = conn.execute(
                "SELECT * FROM question_bank WHERE id = ?",
                (clean_id,),
            ).fetchone()
            if row is None:
                raise ValueError(f"题库题目不存在: {clean_id}")

            current = _row_to_bank_record(row)
            merged_dict = current.model_dump(exclude={"id", "content_hash", "used_count", "created_at"})
            merged_dict.update(filtered_patch)
            validated = BankQuestionInput.model_validate(merged_dict)

            new_hash = compute_question_content_hash(
                validated.stem_md, validated.options, validated.answer_md
            )
            conflict = conn.execute(
                "SELECT id FROM question_bank WHERE content_hash = ? AND id != ? LIMIT 1",
                (new_hash, clean_id),
            ).fetchone()
            if conflict is not None:
                raise ValueError("更新后的题目内容与题库中已有题目重复，已拒绝覆盖")

            conn.execute(
                """
                UPDATE question_bank
                SET stage = ?, grade = ?, subject = ?, publisher_version = ?, unit_tag = ?,
                    source_origin = ?, exam_year = ?, district = ?, question_type = ?,
                    difficulty = ?, content_json = ?, content_hash = ?
                WHERE id = ?
                """,
                (
                    validated.stage,
                    validated.grade,
                    validated.subject,
                    validated.publisher_version,
                    validated.unit_tag,
                    validated.source_origin,
                    validated.exam_year,
                    validated.district,
                    validated.question_type,
                    validated.difficulty,
                    _build_content_json(validated),
                    new_hash,
                    clean_id,
                ),
            )
            updated = conn.execute(
                "SELECT * FROM question_bank WHERE id = ?",
                (clean_id,),
            ).fetchone()
            assert updated is not None
            return _row_to_bank_record(updated)

    def delete_question(self, bank_id: str) -> bool:
        """按 ID 删除题库题目（受外键 ON DELETE SET NULL 保护）。"""
        clean_id = (bank_id or "").strip()
        if not clean_id:
            return False
        with self._db.connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            cur = conn.execute("DELETE FROM question_bank WHERE id = ?", (clean_id,))
            return cur.rowcount > 0

    @staticmethod
    def _build_search_where(query_filter: BankSearchFilter) -> tuple[str, list[Any]]:
        """构造多条件筛选的 SQL WHERE 子句及对应参数列表（供分页查询与计数共用）。"""
        conditions: list[str] = []
        params: list[Any] = []

        exact_fields = (
            "stage",
            "grade",
            "subject",
            "publisher_version",
            "unit_tag",
            "source_origin",
            "exam_year",
            "district",
            "question_type",
            "difficulty",
        )
        for field_name in exact_fields:
            val = getattr(query_filter, field_name)
            if val is not None:
                conditions.append(f"{field_name} = ?")
                params.append(val)

        if query_filter.keyword is not None:
            escaped = _escape_sql_like(query_filter.keyword)
            like_pattern = f"%{escaped}%"
            conditions.append(
                "(content_json LIKE ? ESCAPE '\\' OR unit_tag LIKE ? ESCAPE '\\' "
                "OR publisher_version LIKE ? ESCAPE '\\' OR exam_year LIKE ? ESCAPE '\\')"
            )
            params.extend([like_pattern, like_pattern, like_pattern, like_pattern])

        where_sql = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        return where_sql, params

    def count_questions(self, flt: BankSearchFilter | None = None) -> int:
        """统计满足筛选条件的本地题库总题目数，供分页计算。"""
        query_filter = flt if flt is not None else BankSearchFilter()
        where_sql, params = self._build_search_where(query_filter)
        sql = f"SELECT COUNT(*) AS cnt FROM question_bank {where_sql}"
        with self._db.connect() as conn:
            row = conn.execute(sql, params).fetchone()
        return int(row["cnt"]) if row is not None else 0

    def search_questions(
        self,
        flt: BankSearchFilter | None = None,
    ) -> list[BankQuestionRecord]:
        """按学段、学科、来源、真题年份、题型、难度与关键词多维筛选题库。"""
        query_filter = flt if flt is not None else BankSearchFilter()
        where_sql, params = self._build_search_where(query_filter)
        sql = (
            f"SELECT * FROM question_bank {where_sql} "
            "ORDER BY created_at DESC, rowid DESC LIMIT ? OFFSET ?"
        )
        params.extend([query_filter.limit, query_filter.offset])

        with self._db.connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [_row_to_bank_record(row) for row in rows]

    def deposit_from_exam(
        self,
        exam_id: str,
        *,
        only_passed: bool = True,
    ) -> dict[str, int]:
        """从已生成试卷中抽取普通单题沉淀至本地题库并回写 exam_questions.source_bank_id。"""
        clean_exam_id = (exam_id or "").strip()
        if not clean_exam_id:
            raise ValueError("试卷 ID exam_id 不能为空")

        with self._db.connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            exam_row = conn.execute(
                "SELECT * FROM exams WHERE id = ?",
                (clean_exam_id,),
            ).fetchone()
            if exam_row is None:
                raise ValueError(f"试卷不存在: {clean_exam_id}")

            # 优先从关联主教材或首个源单元所属教材提取教材版本元数据
            publisher_version = ""
            primary_tb_id = exam_row["primary_textbook_id"]
            if primary_tb_id:
                tb_row = conn.execute(
                    "SELECT publisher_version FROM textbooks WHERE id = ?",
                    (str(primary_tb_id),),
                ).fetchone()
                if tb_row is not None:
                    publisher_version = str(tb_row["publisher_version"] or "")
            if not publisher_version:
                src_tb = conn.execute(
                    """
                    SELECT t.publisher_version
                    FROM exam_source_units esu
                    INNER JOIN textbooks t ON t.id = esu.textbook_id
                    WHERE esu.exam_id = ?
                    ORDER BY esu.sort_order ASC, esu.rowid ASC
                    LIMIT 1
                    """,
                    (clean_exam_id,),
                ).fetchone()
                if src_tb is not None:
                    publisher_version = str(src_tb["publisher_version"] or "")

            q_rows = conn.execute(
                """
                SELECT * FROM exam_questions
                WHERE exam_id = ?
                ORDER BY section_index ASC, sort_order ASC, question_no ASC, rowid ASC
                """,
                (clean_exam_id,),
            ).fetchall()

            deposited = 0
            duplicates = 0
            skipped = 0

            for q_row in q_rows:
                # 共享材料/听力题组子题依赖题组上下文，不直接拆入单题库
                if q_row["group_id"] is not None:
                    skipped += 1
                    continue

                audit_status = str(q_row["audit_status"] or "").strip().lower()
                if only_passed and audit_status != "passed":
                    skipped += 1
                    continue

                stem_md = str(q_row["stem_md"] or "").strip()
                if not stem_md:
                    skipped += 1
                    continue

                options = normalize_bank_options(q_row["options_json"])
                knowledge_tags = normalize_bank_tags(q_row["knowledge_tags_json"])
                unit_tag = knowledge_tags[0] if knowledge_tags else ""

                candidate = BankQuestionInput(
                    stage=str(exam_row["stage"]),
                    grade=str(exam_row["grade"] or ""),
                    subject=str(exam_row["subject"]),
                    publisher_version=publisher_version,
                    unit_tag=unit_tag,
                    source_origin="ai_verified",
                    exam_year="",
                    district="天津",
                    question_type=str(q_row["question_type"]),
                    difficulty=str(q_row["difficulty"] or "medium"),
                    stem_md=stem_md,
                    options=options,
                    answer_md=str(q_row["answer_md"] or ""),
                    analysis_md=str(q_row["analysis_md"] or ""),
                    scoring_rubric_md=str(q_row["scoring_rubric_md"] or ""),
                    knowledge_tags=knowledge_tags,
                )

                content_hash = compute_question_content_hash(
                    candidate.stem_md, candidate.options, candidate.answer_md
                )
                existing = conn.execute(
                    "SELECT id FROM question_bank WHERE content_hash = ? LIMIT 1",
                    (content_hash,),
                ).fetchone()

                if existing is not None:
                    target_bank_id = str(existing["id"])
                    duplicates += 1
                else:
                    target_bank_id = uuid.uuid4().hex
                    conn.execute(
                        """
                        INSERT INTO question_bank (
                            id, stage, grade, subject, publisher_version, unit_tag,
                            source_origin, exam_year, district, question_type, difficulty,
                            content_json, content_hash, used_count
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
                        """,
                        (
                            target_bank_id,
                            candidate.stage,
                            candidate.grade,
                            candidate.subject,
                            candidate.publisher_version,
                            candidate.unit_tag,
                            candidate.source_origin,
                            candidate.exam_year,
                            candidate.district,
                            candidate.question_type,
                            candidate.difficulty,
                            _build_content_json(candidate),
                            content_hash,
                        ),
                    )
                    deposited += 1

                conn.execute(
                    "UPDATE exam_questions SET source_bank_id = ? WHERE id = ?",
                    (target_bank_id, str(q_row["id"])),
                )

        return {
            "deposited": deposited,
            "duplicates": duplicates,
            "skipped": skipped,
        }

    def import_real_exam_payload(
        self,
        fmt: ImportFormat,
        raw_bytes: bytes,
        *,
        stage: str,
        grade: str = "",
        subject: str,
        exam_year: str = "",
        district: str = "天津",
        publisher_version: str = "",
        unit_tag: str = "",
    ) -> ImportBatchResult:
        """批量解析并去重导入 JSON / Markdown / DOCX / PDF 天津真题（受 max_import_batch 约束）。"""
        settings = self._config_loader.load()
        max_batch = settings.bank.max_import_batch
        pandoc_bin = (
            ConfigLoader.resolve_tool_binary(settings.tools.pandoc_bin, ["pandoc"])
            if (fmt or "").strip().lower() == "docx"
            else None
        )
        pandoc_timeout = (
            float(settings.export.chrome_timeout_seconds)
            if settings.export.chrome_timeout_seconds is not None
            else settings.parser.ocr.timeout_seconds
        )

        parsed_entries = parse_real_exam_payload(
            fmt,
            raw_bytes,
            max_import_batch=max_batch,
            stage=stage,
            grade=grade,
            subject=subject,
            exam_year=exam_year,
            district=district,
            publisher_version=publisher_version,
            unit_tag=unit_tag,
            pandoc_bin=pandoc_bin,
            pandoc_timeout_seconds=pandoc_timeout,
        )

        imported_count = 0
        duplicate_count = 0
        failed_count = 0
        errors: list[str] = []
        imported_ids: list[str] = []

        with self._db.connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            for idx, raw_entry in enumerate(parsed_entries, start=1):
                try:
                    validated = BankQuestionInput.model_validate(raw_entry)
                except Exception as exc:
                    failed_count += 1
                    errors.append(f"第 {idx} 题校验失败: {exc}")
                    continue

                content_hash = compute_question_content_hash(
                    validated.stem_md, validated.options, validated.answer_md
                )
                existing = conn.execute(
                    "SELECT id FROM question_bank WHERE content_hash = ? LIMIT 1",
                    (content_hash,),
                ).fetchone()
                if existing is not None:
                    duplicate_count += 1
                    continue

                bank_id = uuid.uuid4().hex
                conn.execute(
                    """
                    INSERT INTO question_bank (
                        id, stage, grade, subject, publisher_version, unit_tag,
                        source_origin, exam_year, district, question_type, difficulty,
                        content_json, content_hash, used_count
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
                    """,
                    (
                        bank_id,
                        validated.stage,
                        validated.grade,
                        validated.subject,
                        validated.publisher_version,
                        validated.unit_tag,
                        validated.source_origin,
                        validated.exam_year,
                        validated.district,
                        validated.question_type,
                        validated.difficulty,
                        _build_content_json(validated),
                        content_hash,
                    ),
                )
                imported_count += 1
                imported_ids.append(bank_id)

        return ImportBatchResult(
            total_parsed=len(parsed_entries),
            imported_count=imported_count,
            duplicate_count=duplicate_count,
            failed_count=failed_count,
            errors=errors,
            imported_ids=imported_ids,
        )

    def select_for_slot(
        self,
        *,
        stage: str,
        subject: str,
        question_type: str,
        difficulty: str | None = None,
        unit_tags: list[str] | None = None,
        exclude_ids: set[str] | None = None,
        prefer_real_exam: bool = False,
        limit: int = 1,
    ) -> list[BankQuestionRecord]:
        """按严格同段同科同题型过滤并排除历史已用 ID，优先选匹配单元、低频及真题。"""
        clean_stage = (stage or "").strip()
        clean_subject = (subject or "").strip()
        clean_qtype = (question_type or "").strip()
        if not clean_stage or not clean_subject or not clean_qtype:
            raise ValueError("抽取题库槽位时 stage、subject 与 question_type 均不能为空")
        if limit < 0:
            raise ValueError("抽题数量上限 limit 不能为负数")
        if limit == 0:
            return []

        conditions: list[str] = ["stage = ?", "subject = ?", "question_type = ?"]
        params: list[Any] = [clean_stage, clean_subject, clean_qtype]

        if difficulty is not None and difficulty.strip():
            conditions.append("difficulty = ?")
            params.append(difficulty.strip().lower())

        clean_excludes = sorted(
            {str(eid).strip() for eid in (exclude_ids or set()) if str(eid or "").strip()}
        )
        if clean_excludes:
            placeholders = ",".join("?" for _ in clean_excludes)
            conditions.append(f"id NOT IN ({placeholders})")
            params.extend(clean_excludes)

        sql = (
            f"SELECT * FROM question_bank WHERE {' AND '.join(conditions)} "
            "ORDER BY used_count ASC, created_at DESC, rowid DESC"
        )
        with self._db.connect() as conn:
            rows = conn.execute(sql, params).fetchall()

        records = [_row_to_bank_record(row) for row in rows]
        records.sort(
            key=lambda rec: (
                -_compute_unit_match_score(rec, unit_tags),
                rec.used_count,
                0 if (prefer_real_exam and rec.source_origin == "tj_real_exam") else 1,
            )
        )
        return records[:limit]

    def increment_used_count(self, bank_ids: list[str]) -> None:
        """原子递增指定题库题目的历史组卷使用频次 used_count。"""
        clean_ids = list(
            dict.fromkeys(str(bid).strip() for bid in (bank_ids or []) if str(bid or "").strip())
        )
        if not clean_ids:
            return
        placeholders = ",".join("?" for _ in clean_ids)
        with self._db.connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            conn.execute(
                f"UPDATE question_bank SET used_count = used_count + 1 WHERE id IN ({placeholders})",
                clean_ids,
            )
