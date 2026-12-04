"""四类试卷范围规划、同科跨册校验、前置依赖盘点与断点续跑复合流水线编排引擎。"""

from __future__ import annotations

import json
import math
import uuid
from typing import Any

from app.db.connection import DatabaseManager
from app.exam.models import (
    VALID_EXAM_TYPES,
    VALID_STAGES,
    ExamType,
    ScopePreflightReport,
    compute_forbidden_future_topics,
    deduplicate_unit_ids,
    fetch_selected_units_with_textbooks,
    load_exam_record_with_units,
)
from app.exam.spec_generator import SpecGenerator
from app.knowledge import KnowledgeEngine
from app.parser import HybridUnitParser
from app.tasks import TaskContext, TaskManager
from app.tianjin import ExamBlueprint


class _UnitParseProgressProxy:
    """将单单元解析进度平稳映射至跨单元解析阶段全局步数的 TaskContext 适配器。"""

    def __init__(
        self,
        parent_ctx: TaskContext,
        *,
        base_offset: int,
        grand_total: int,
        completed_unit_ids: list[str],
    ) -> None:
        self._parent_ctx = parent_ctx
        self._base_offset = max(0, int(base_offset))
        self._grand_total = max(1, int(grand_total))
        self._completed_unit_ids = completed_unit_ids

    def is_cancelled(self) -> bool:
        """透传子阶段取消状态检查。"""
        return self._parent_ctx.is_cancelled()

    def raise_if_cancelled(self) -> None:
        """透传子阶段协同取消断言。"""
        self._parent_ctx.raise_if_cancelled()

    def get_checkpoint(self) -> dict[str, Any]:
        """透传子阶段已持久化检查点。"""
        return self._parent_ctx.get_checkpoint()

    def update_progress(
        self,
        completed: int,
        total: int,
        message: str,
        *,
        stage_name: str | None = None,
        checkpoint: dict[str, Any] | None = None,
        token_delta: dict[str, int] | None = None,
    ) -> None:
        """把单元内页码步数偏移叠加后写入父子阶段，并完整透传 Token 消耗。"""
        del total, stage_name
        global_completed = min(self._grand_total, self._base_offset + max(0, int(completed)))
        merged_cp: dict[str, Any] = {
            "completed_parse_unit_ids": list(self._completed_unit_ids),
        }
        if checkpoint:
            merged_cp.update(checkpoint)
        self._parent_ctx.update_progress(
            global_completed,
            self._grand_total,
            message,
            stage_name="exam_parse_stage",
            checkpoint=merged_cp,
            token_delta=token_delta,
        )


def _extract_token_delta(usage_dict: Any) -> dict[str, int] | None:
    """从知识点生成返回值中提取非零 Token 增量。"""
    if not isinstance(usage_dict, dict):
        return None
    prompt = int(usage_dict.get("prompt_tokens") or 0)
    completion = int(usage_dict.get("completion_tokens") or 0)
    total = int(usage_dict.get("total_tokens") or 0)
    if prompt <= 0 and completion <= 0 and total <= 0:
        return None
    return {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": total,
    }


class ScopePlanner:
    """四类试卷选单元规划器：范围推荐、同段同科跨册校验、前置盘点与一键补齐编排。"""

    def __init__(
        self,
        db: DatabaseManager,
        parser: HybridUnitParser,
        knowledge_engine: KnowledgeEngine,
        task_manager: TaskManager,
        spec_generator: SpecGenerator | None = None,
    ) -> None:
        self._db = db
        self._parser = parser
        self._knowledge_engine = knowledge_engine
        self._task_manager = task_manager
        self._spec_generator = spec_generator
        self._handlers_registered = False
        if spec_generator is not None:
            self.register_task_handlers(spec_generator)

    def suggest_default_units(
        self,
        textbook_id: str,
        exam_type: ExamType,
    ) -> list[str]:
        """按四类试卷规则推荐默认单元范围：unit=1，monthly=前2，midterm=前ceil(N/2)，final=全册。"""
        clean_book_id = (textbook_id or "").strip()
        if not clean_book_id:
            raise ValueError("教材 ID textbook_id 不能为空")
        if exam_type not in VALID_EXAM_TYPES:
            raise ValueError(
                f"不支持的试卷类型 '{exam_type}'，仅支持 unit、monthly、midterm 或 final"
            )

        with self._db.connect() as conn:
            tb_row = conn.execute(
                "SELECT id FROM textbooks WHERE id = ?",
                (clean_book_id,),
            ).fetchone()
            if tb_row is None:
                raise ValueError(f"教材不存在: {clean_book_id}")

            unit_rows = conn.execute(
                """
                SELECT id FROM textbook_units
                WHERE textbook_id = ? AND level = 'unit'
                ORDER BY sort_order ASC, start_page ASC, rowid ASC
                """,
                (clean_book_id,),
            ).fetchall()

            if not unit_rows:
                unit_rows = conn.execute(
                    """
                    SELECT id FROM textbook_units
                    WHERE textbook_id = ? AND parent_id IS NULL
                    ORDER BY sort_order ASC, start_page ASC, rowid ASC
                    """,
                    (clean_book_id,),
                ).fetchall()

        all_ids = [str(row["id"]) for row in unit_rows]
        total = len(all_ids)
        if total == 0:
            return []

        if exam_type == "unit":
            take = 1
        elif exam_type == "monthly":
            take = min(2, total)
        elif exam_type == "midterm":
            take = math.ceil(total / 2)
        else:
            take = total
        return all_ids[:take]

    def preflight_scope(
        self,
        stage: str,
        subject: str,
        unit_ids: list[str],
    ) -> ScopePreflightReport:
        """强制校验同段同科跨册合法性、计算未学禁区并盘点缺失页面与缺失知识点讲义。"""
        clean_stage = (stage or "").strip()
        if clean_stage not in VALID_STAGES:
            raise ValueError(
                f"无效学段 '{stage}'，仅支持 primary、junior 或 senior"
            )
        clean_subject = (subject or "").strip()
        if not clean_subject:
            raise ValueError("目标学科 subject 不能为空")

        deduped_unit_ids = deduplicate_unit_ids(unit_ids)
        selected_units = fetch_selected_units_with_textbooks(self._db, deduped_unit_ids)

        # 钉死 Review Focus #4 前半：严格拦截混选不同学段或不同学科的单元
        for unit in selected_units:
            if unit["stage"] != clean_stage:
                raise ValueError(
                    f"单元「{unit['title']}」（教材：{unit['textbook_title']}）所属学段为 "
                    f"'{unit['stage']}'，与目标试卷学段 '{clean_stage}' 不一致，禁止跨学段混选"
                )
            if unit["subject"] != clean_subject:
                raise ValueError(
                    f"单元「{unit['title']}」（教材：{unit['textbook_title']}）所属学科为 "
                    f"'{unit['subject']}'，与目标试卷学科 '{clean_subject}' 不一致，禁止跨学科混选"
                )

        source_textbook_ids, forbidden_topics = compute_forbidden_future_topics(
            self._db, selected_units
        )

        parse_work = self._parser.estimate_units_parse_work(deduped_unit_ids)
        missing_text_pages = int(parse_work["missing_text_pages"])
        missing_vlm_pages = int(parse_work["missing_vlm_pages"])

        missing_knowledge_unit_ids: list[str] = []
        for unit in selected_units:
            uid = str(unit["unit_id"])
            has_guide = self._knowledge_engine.get_guide(uid) is not None
            unit["has_knowledge_guide"] = has_guide
            if not has_guide:
                missing_knowledge_unit_ids.append(uid)

        needs_preparation = (
            missing_text_pages > 0
            or missing_vlm_pages > 0
            or len(missing_knowledge_unit_ids) > 0
        )
        estimated_steps = (
            missing_text_pages
            + missing_vlm_pages
            + len(missing_knowledge_unit_ids)
            + 1
        )

        return ScopePreflightReport(
            valid=True,
            stage=clean_stage,
            subject=clean_subject,
            selected_units=selected_units,
            source_textbook_ids=source_textbook_ids,
            forbidden_future_topics=forbidden_topics,
            missing_text_pages=missing_text_pages,
            missing_vlm_pages=missing_vlm_pages,
            missing_knowledge_unit_ids=missing_knowledge_unit_ids,
            estimated_steps=estimated_steps,
            needs_preparation=needs_preparation,
        )

    def create_exam_draft(
        self,
        title: str,
        stage: str,
        grade: str,
        subject: str,
        exam_type: ExamType,
        unit_ids: list[str],
        blueprint: ExamBlueprint,
        *,
        audit_enabled: bool = True,
    ) -> dict[str, Any]:
        """校验跨册选单元范围合法性后，创建试卷草稿并写入 exams 与 exam_source_units。"""
        clean_title = (title or "").strip()
        if not clean_title:
            raise ValueError("试卷标题 title 不能为空")
        if exam_type not in VALID_EXAM_TYPES:
            raise ValueError(
                f"不支持的试卷类型 '{exam_type}'，仅支持 unit、monthly、midterm 或 final"
            )

        clean_stage = (stage or "").strip()
        clean_subject = (subject or "").strip()
        clean_grade = (grade or "").strip()

        if blueprint.stage != clean_stage:
            raise ValueError(
                f"试卷蓝图学段 '{blueprint.stage}' 与目标学段 '{clean_stage}' 不一致"
            )
        if blueprint.subject != clean_subject:
            raise ValueError(
                f"试卷蓝图学科 '{blueprint.subject}' 与目标学科 '{clean_subject}' 不一致"
            )

        report = self.preflight_scope(clean_stage, clean_subject, unit_ids)
        exam_id = uuid.uuid4().hex
        primary_textbook_id = (
            report.source_textbook_ids[0] if report.source_textbook_ids else None
        )
        blueprint_json = json.dumps(blueprint.model_dump(), ensure_ascii=False)

        with self._db.connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            conn.execute(
                """
                INSERT INTO exams (
                    id, title, stage, grade, subject, exam_type,
                    primary_textbook_id, blueprint_json, spec_table_json,
                    total_score, duration_minutes, audit_enabled, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, '[]', ?, ?, ?, 'draft')
                """,
                (
                    exam_id,
                    clean_title,
                    report.stage,
                    clean_grade,
                    report.subject,
                    exam_type,
                    primary_textbook_id,
                    blueprint_json,
                    float(blueprint.total_score),
                    int(blueprint.duration_minutes),
                    1 if audit_enabled else 0,
                ),
            )
            for idx, unit in enumerate(report.selected_units):
                conn.execute(
                    """
                    INSERT INTO exam_source_units (
                        id, exam_id, textbook_id, unit_id, sort_order
                    ) VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        uuid.uuid4().hex,
                        exam_id,
                        str(unit["textbook_id"]),
                        str(unit["unit_id"]),
                        idx,
                    ),
                )

        exam_record = load_exam_record_with_units(self._db, exam_id)
        exam_record["preflight"] = report.model_dump()
        return exam_record

    def get_exam(self, exam_id: str) -> dict[str, Any]:
        """加载指定试卷详情、蓝图、双向细目表与跨册源单元。"""
        return load_exam_record_with_units(self._db, exam_id)

    def register_task_handlers(self, spec_generator: SpecGenerator) -> None:
        """向 TaskManager 注册前置解析、知识点生成、细目表生成与复合总控处理器。"""
        self._spec_generator = spec_generator

        async def _handle_parse_stage(
            ctx: TaskContext,
            payload: dict[str, Any],
        ) -> dict[str, Any]:
            unit_ids = deduplicate_unit_ids(list(payload.get("unit_ids") or []))
            work = self._parser.estimate_units_parse_work(unit_ids)
            breakdown = list(work["unit_breakdown"])
            grand_total = max(1, sum(int(item["total_pages"]) for item in breakdown))

            cp = ctx.get_checkpoint()
            completed_unit_ids = [
                str(uid) for uid in cp.get("completed_parse_unit_ids", [])
            ]
            completed_set = set(completed_unit_ids)

            ctx.update_progress(
                0,
                grand_total,
                f"阶段 1：开始检查并补齐 {len(unit_ids)} 个单元页面解析",
                stage_name="exam_parse_stage",
                checkpoint={"completed_parse_unit_ids": completed_unit_ids},
            )

            offset = 0
            total_text_parsed = 0
            total_image_parsed = 0
            total_cache_hits = 0

            for item in breakdown:
                ctx.raise_if_cancelled()
                uid = str(item["unit_id"])
                u_pages = int(item["total_pages"])

                if uid in completed_set and len(self._parser.get_unit_parsed_pages(uid)) >= u_pages:
                    offset += u_pages
                    total_cache_hits += u_pages
                    ctx.update_progress(
                        offset,
                        grand_total,
                        f"单元「{item['title']}」命中阶段检查点，已跳过",
                        stage_name="exam_parse_stage",
                        checkpoint={"completed_parse_unit_ids": completed_unit_ids},
                    )
                    continue

                proxy = _UnitParseProgressProxy(
                    ctx,
                    base_offset=offset,
                    grand_total=grand_total,
                    completed_unit_ids=completed_unit_ids,
                )
                unit_result = await self._parser.parse_unit(uid, task_ctx=proxy)
                total_text_parsed += int(unit_result.get("text_pages_parsed") or 0)
                total_image_parsed += int(unit_result.get("image_pages_parsed") or 0)
                total_cache_hits += int(unit_result.get("cache_hits") or 0)

                offset += u_pages
                if uid not in completed_set:
                    completed_set.add(uid)
                    completed_unit_ids.append(uid)
                ctx.update_progress(
                    offset,
                    grand_total,
                    f"已完成单元「{item['title']}」页面解析",
                    stage_name="exam_parse_stage",
                    checkpoint={"completed_parse_unit_ids": completed_unit_ids},
                )

            return {
                "unit_ids": unit_ids,
                "text_pages_parsed": total_text_parsed,
                "image_pages_parsed": total_image_parsed,
                "cache_hits": total_cache_hits,
            }

        async def _handle_knowledge_stage(
            ctx: TaskContext,
            payload: dict[str, Any],
        ) -> dict[str, Any]:
            unit_ids = deduplicate_unit_ids(list(payload.get("unit_ids") or []))
            total_units = len(unit_ids)
            cp = ctx.get_checkpoint()
            completed_ids = [
                str(uid) for uid in cp.get("completed_knowledge_unit_ids", [])
            ]
            completed_set = set(completed_ids)

            ctx.update_progress(
                0,
                total_units,
                f"阶段 2：开始检查并补齐 {total_units} 个单元知识点讲义",
                stage_name="exam_knowledge_stage",
                checkpoint={"completed_knowledge_unit_ids": completed_ids},
            )

            generated_count = 0
            skipped_count = 0
            for idx, uid in enumerate(unit_ids, start=1):
                ctx.raise_if_cancelled()
                existing = self._knowledge_engine.get_guide(uid)
                if existing is not None:
                    skipped_count += 1
                    if uid not in completed_set:
                        completed_set.add(uid)
                        completed_ids.append(uid)
                    ctx.update_progress(
                        idx,
                        total_units,
                        f"单元 {uid} 已有知识点讲义，直接复用（{idx}/{total_units}）",
                        stage_name="exam_knowledge_stage",
                        checkpoint={"completed_knowledge_unit_ids": completed_ids},
                    )
                    continue

                guide = await self._knowledge_engine.generate_guide(uid)
                generated_count += 1
                if uid not in completed_set:
                    completed_set.add(uid)
                    completed_ids.append(uid)
                token_delta = _extract_token_delta(guide.get("token_usage"))
                ctx.update_progress(
                    idx,
                    total_units,
                    f"已补齐单元 {uid} 知识点讲义（{idx}/{total_units}）",
                    stage_name="exam_knowledge_stage",
                    checkpoint={"completed_knowledge_unit_ids": completed_ids},
                    token_delta=token_delta,
                )

            return {
                "unit_ids": unit_ids,
                "generated_count": generated_count,
                "skipped_count": skipped_count,
            }

        async def _handle_spec_stage(
            ctx: TaskContext,
            payload: dict[str, Any],
        ) -> dict[str, Any]:
            exam_id = str(payload.get("exam_id") or "").strip()
            exam_record = load_exam_record_with_units(self._db, exam_id)
            unit_ids: list[str] = list(payload.get("unit_ids") or exam_record["unit_ids"])
            items = await spec_generator.generate_spec_table(
                exam_id,
                exam_record["blueprint"],
                unit_ids,
                task_ctx=ctx,
            )
            return {
                "exam_id": exam_id,
                "spec_item_count": len(items),
            }

        async def _handle_prepare_and_spec(
            ctx: TaskContext,
            payload: dict[str, Any],
        ) -> dict[str, Any]:
            exam_id = str(payload.get("exam_id") or "").strip()
            exam_record = load_exam_record_with_units(self._db, exam_id)
            unit_ids: list[str] = exam_record["unit_ids"]
            if not unit_ids:
                raise ValueError(f"试卷 {exam_id} 未关联任何教材单元，无法启动准备流水线")

            cp = ctx.get_checkpoint()
            completed_stages = [str(s) for s in cp.get("completed_stages", [])]

            if "parse" not in completed_stages:
                ctx.update_progress(
                    0,
                    3,
                    "阶段 1/3：正在补齐缺失教材页面解析",
                    stage_name="exam_parse_stage",
                    checkpoint={"completed_stages": completed_stages},
                )
                await ctx.run_child_stage(
                    "exam_parse_stage",
                    exam_id,
                    {"exam_id": exam_id, "unit_ids": unit_ids},
                    stage_name="补齐教材页面解析",
                )
                completed_stages.append("parse")
                ctx.update_progress(
                    1,
                    3,
                    "阶段 1/3 完成：选中单元页面已全部解析就绪",
                    stage_name="exam_parse_stage",
                    checkpoint={"completed_stages": completed_stages},
                )

            if "knowledge" not in completed_stages:
                ctx.update_progress(
                    1,
                    3,
                    "阶段 2/3：正在补齐缺失单元知识点讲义",
                    stage_name="exam_knowledge_stage",
                    checkpoint={"completed_stages": completed_stages},
                )
                await ctx.run_child_stage(
                    "exam_knowledge_stage",
                    exam_id,
                    {"exam_id": exam_id, "unit_ids": unit_ids},
                    stage_name="补齐单元知识点讲义",
                )
                completed_stages.append("knowledge")
                ctx.update_progress(
                    2,
                    3,
                    "阶段 2/3 完成：选中单元知识点讲义已全部就绪",
                    stage_name="exam_knowledge_stage",
                    checkpoint={"completed_stages": completed_stages},
                )

            spec_result: dict[str, Any] = {}
            if "spec" not in completed_stages:
                ctx.update_progress(
                    2,
                    3,
                    "阶段 3/3：正在生成并校验双向细目表",
                    stage_name="exam_spec_stage",
                    checkpoint={"completed_stages": completed_stages},
                )
                spec_result = await ctx.run_child_stage(
                    "exam_spec_stage",
                    exam_id,
                    {"exam_id": exam_id, "unit_ids": unit_ids},
                    stage_name="生成双向细目表",
                )
                completed_stages.append("spec")
                ctx.update_progress(
                    3,
                    3,
                    "阶段 3/3 完成：双向细目表已生成并落库",
                    stage_name="exam_spec_stage",
                    checkpoint={"completed_stages": completed_stages},
                )

            return {
                "exam_id": exam_id,
                "unit_ids": unit_ids,
                "completed_stages": completed_stages,
                "spec_item_count": int(spec_result.get("spec_item_count") or 0),
            }

        self._task_manager.register_handler("exam_parse_stage", _handle_parse_stage)
        self._task_manager.register_handler("exam_knowledge_stage", _handle_knowledge_stage)
        self._task_manager.register_handler("exam_spec_stage", _handle_spec_stage)
        self._task_manager.register_handler("exam_prepare_and_spec", _handle_prepare_and_spec)
        self._handlers_registered = True

    def submit_prepare_and_spec_pipeline(self, exam_id: str) -> str:
        """提交“补齐解析 → 补齐知识点 → 生成双向细目表”父复合异步任务并返回 task_id。"""
        exam_record = load_exam_record_with_units(self._db, exam_id)
        if not exam_record["unit_ids"]:
            raise ValueError(f"试卷 {exam_record['id']} 未关联任何教材单元，无法执行准备流水线")

        if not self._handlers_registered:
            if self._spec_generator is not None:
                self.register_task_handlers(self._spec_generator)
            else:
                raise ValueError(
                    "尚未注册试卷准备流水线任务处理器，请先传入 spec_generator 或调用 register_task_handlers()"
                )

        return self._task_manager.submit_task(
            "exam_prepare_and_spec",
            exam_record["id"],
            {"exam_id": exam_record["id"]},
            stage_name="prepare_and_spec",
        )
