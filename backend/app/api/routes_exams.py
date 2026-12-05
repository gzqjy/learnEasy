"""智能组卷、跨册防超纲检验、双向细目表、分大题命题、二次验算、精编调序与三格式导出路由。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.api.deps import (
    AppContainer,
    build_artifact_response,
    get_container,
    list_dict_response,
    serialize_model_data,
)
from app.exam import BankMixOptions, ExamType, SpecTableItem, SpecValidationError
from app.tianjin import ExamBlueprint

router = APIRouter(prefix="/api", tags=["exams"])


class PreflightRequest(BaseModel):
    """跨册选单元范围校验与前置缺页/知识点盘点请求体。"""

    model_config = ConfigDict(extra="ignore")

    stage: str
    subject: str
    unit_ids: list[str] = Field(default_factory=list)


class CreateExamRequest(BaseModel):
    """创建试卷草稿请求体（支持直接传 blueprint 对象或传 blueprint_id 引用）。"""

    model_config = ConfigDict(extra="ignore")

    title: str
    stage: str
    grade: str = ""
    subject: str
    exam_type: ExamType
    unit_ids: list[str] = Field(default_factory=list)
    blueprint_id: str | None = None
    blueprint: ExamBlueprint | None = None
    audit_enabled: bool = True


class RegenerateRequest(BaseModel):
    """单题或共享材料题组 AI 重出请求体。"""

    model_config = ConfigDict(extra="ignore")

    instruction: str = ""


class GenerateExamRequest(BaseModel):
    """智能命题任务提交请求体（可选支持二期本地题库混排抽题与风格样本注入配置）。"""

    model_config = ConfigDict(extra="ignore")

    bank_mix: BankMixOptions | None = None
    bank_mix_ratio: float | None = None
    prefer_real_exam: bool | None = None
    avoid_history_duplicates: bool | None = None
    inject_style_samples: bool | None = None
    max_style_samples: int | None = None
    exclude_bank_ids: list[str] | None = None

    def resolve_bank_mix(self) -> BankMixOptions | None:
        """提取并校验题库混排选项；未传入任何混排参数时返回 None 保持一期兼容行为。"""
        if self.bank_mix is not None:
            return self.bank_mix
        top_fields = {
            key: val
            for key, val in {
                "bank_mix_ratio": self.bank_mix_ratio,
                "prefer_real_exam": self.prefer_real_exam,
                "avoid_history_duplicates": self.avoid_history_duplicates,
                "inject_style_samples": self.inject_style_samples,
                "max_style_samples": self.max_style_samples,
                "exclude_bank_ids": self.exclude_bank_ids,
            }.items()
            if val is not None
        }
        if not top_fields:
            return None
        return BankMixOptions.model_validate(top_fields)


class DepositBankRequest(BaseModel):
    """将已生成试卷中的普通单题沉淀回流至本地题库请求体。"""

    model_config = ConfigDict(extra="ignore")

    only_passed: bool | None = None
    include_unpassed: bool | None = None


@router.get("/textbooks/{textbook_id}/suggest-units")
async def suggest_default_units(
    textbook_id: str,
    exam_type: ExamType = Query(default="unit"),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """按考试类型（单元/月考/期中/期末）自动推荐默认考查单元范围。"""
    unit_ids = container.scope_planner.suggest_default_units(textbook_id, exam_type)
    all_units = container.toc_extractor.list_units(textbook_id)
    unit_by_id = {str(u["id"]): u for u in all_units}
    selected_units = [unit_by_id[uid] for uid in unit_ids if uid in unit_by_id]
    return {
        "textbook_id": textbook_id,
        "exam_type": exam_type,
        "unit_ids": unit_ids,
        "units": selected_units,
    }


@router.post("/exams/preflight")
async def preflight_exam_scope(
    body: PreflightRequest,
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """强校验同段同科跨册范围合法性、计算未学禁区并统计待补齐页数与知识点。"""
    report = container.scope_planner.preflight_scope(
        body.stage, body.subject, body.unit_ids
    )
    return report.model_dump()


@router.post("/exams")
async def create_exam(
    body: CreateExamRequest,
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """校验范围与蓝图后创建试卷草稿并写入跨册源单元关联表。"""
    if body.blueprint is not None:
        resolved_blueprint = body.blueprint
    elif body.blueprint_id and body.blueprint_id.strip():
        resolved_blueprint = container.tianjin_registry.get_blueprint(
            body.blueprint_id.strip()
        )
    else:
        matched = container.tianjin_registry.list_blueprints(
            stage=body.stage, subject=body.subject, exam_type=body.exam_type
        )
        if not matched:
            raise ValueError(
                f"未找到学段 '{body.stage}' 学科 '{body.subject}' 卷型 '{body.exam_type}' 的默认试卷蓝图，"
                "请显式传入 blueprint_id 或 blueprint 配置"
            )
        resolved_blueprint = matched[0]

    exam = container.scope_planner.create_exam_draft(
        title=body.title,
        stage=body.stage,
        grade=body.grade,
        subject=body.subject,
        exam_type=body.exam_type,
        unit_ids=body.unit_ids,
        blueprint=resolved_blueprint,
        audit_enabled=body.audit_enabled,
    )
    return serialize_model_data(exam)


@router.get("/exams")
async def list_exams(
    stage: str | None = Query(default=None),
    subject: str | None = Query(default=None),
    exam_type: str | None = Query(default=None),
    status: str | None = Query(default=None),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """查询试卷列表，支持按学段、学科、卷型与状态筛选。"""
    with container.db.connect() as conn:
        rows = conn.execute(
            """
            SELECT
                e.*,
                (SELECT COUNT(*) FROM exam_source_units esu WHERE esu.exam_id = e.id) AS unit_count,
                (SELECT COUNT(*) FROM exam_questions eq WHERE eq.exam_id = e.id) AS question_count
            FROM exams e
            ORDER BY e.created_at DESC, e.rowid DESC
            """
        ).fetchall()

    items: list[dict[str, Any]] = []
    for row in rows:
        if stage and str(row["stage"]) != stage:
            continue
        if subject and str(row["subject"]) != subject:
            continue
        if exam_type and str(row["exam_type"]) != exam_type:
            continue
        if status and str(row["status"]) != status:
            continue
        items.append(
            {
                "id": str(row["id"]),
                "title": str(row["title"]),
                "stage": str(row["stage"]),
                "grade": str(row["grade"]),
                "subject": str(row["subject"]),
                "exam_type": str(row["exam_type"]),
                "primary_textbook_id": (
                    str(row["primary_textbook_id"])
                    if row["primary_textbook_id"] is not None
                    else None
                ),
                "total_score": float(row["total_score"]),
                "duration_minutes": int(row["duration_minutes"]),
                "audit_enabled": bool(row["audit_enabled"]),
                "status": str(row["status"]),
                "created_at": str(row["created_at"]),
                "unit_count": int(row["unit_count"]),
                "question_count": int(row["question_count"]),
            }
        )
    return list_dict_response(items)


@router.get("/exams/{exam_id}")
async def get_exam_detail(
    exam_id: str,
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """获取试卷完整详情（元信息、蓝图、细目表、大题分组与挂接配图资产）。"""
    detail = container.exam_editor.get_exam_detail(exam_id)
    return serialize_model_data(detail)


@router.delete("/exams/{exam_id}")
async def delete_exam(
    exam_id: str,
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """级联删除试卷、题组、题目记录及全部关联配图磁盘文件。"""
    exam_record = container.scope_planner.get_exam(exam_id)
    clean_id = exam_record["id"]
    container.question_generator._delete_section_figures(clean_id)
    with container.db.connect() as conn:
        conn.execute("BEGIN IMMEDIATE;")
        conn.execute("DELETE FROM exams WHERE id = ?", (clean_id,))
    return {"deleted": True, "id": clean_id}


@router.post("/exams/{exam_id}/prepare-and-spec")
async def start_prepare_and_spec(
    exam_id: str,
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """提交“自动补齐解析 → 自动补齐知识点 → 生成双向细目表”复合异步任务。"""
    task_id = container.scope_planner.submit_prepare_and_spec_pipeline(exam_id)
    return {
        "task_id": task_id,
        "status": "pending",
        "exam_id": exam_id,
    }


@router.put("/exams/{exam_id}/spec")
async def save_exam_spec(
    exam_id: str,
    payload: list[dict[str, Any]] | dict[str, Any],
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """保存人工调整后的双向细目表（执行总分/大题/单元覆盖刚性校验）。"""
    raw_items: Any
    if isinstance(payload, list):
        raw_items = payload
    elif isinstance(payload, dict):
        if isinstance(payload.get("items"), list):
            raw_items = payload["items"]
        elif isinstance(payload.get("spec_table"), list):
            raw_items = payload["spec_table"]
        else:
            raise SpecValidationError("请求体必须包含 items 或 spec_table 细目表列表")
    else:
        raise SpecValidationError("双向细目表请求体格式无效")

    validated_items: list[SpecTableItem] = []
    for idx, entry in enumerate(raw_items, start=1):
        try:
            validated_items.append(SpecTableItem.model_validate(entry))
        except (ValidationError, ValueError) as exc:
            raise SpecValidationError(f"第 {idx} 条细目表数据格式非法: {exc}") from exc

    saved_items = container.spec_generator.save_spec_table(exam_id, validated_items)
    return {
        "exam_id": exam_id,
        "items": [item.model_dump() for item in saved_items],
        "total": len(saved_items),
    }


@router.post("/exams/{exam_id}/generate")
async def start_exam_generation(
    exam_id: str,
    body: GenerateExamRequest | None = Body(default=None),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """提交按细目表分大题智能命题异步任务（支持可选题库混排与真题风格注入参数）。"""
    exam_record = container.scope_planner.get_exam(exam_id)
    if not exam_record["spec_table"]:
        raise ValueError(
            f"试卷 {exam_record['id']} 尚未确认双向细目表，请先生成或保存细目表后再命题"
        )
    task_payload: dict[str, Any] = {"exam_id": exam_record["id"]}
    bank_mix = body.resolve_bank_mix() if body is not None else None
    if bank_mix is not None:
        task_payload["bank_mix"] = bank_mix.model_dump(mode="json")

    task_id = container.task_manager.submit_task(
        "exam_generate",
        exam_record["id"],
        task_payload,
        stage_name="exam_generate",
    )
    return {
        "task_id": task_id,
        "status": "pending",
        "exam_id": exam_record["id"],
    }


@router.post("/exams/{exam_id}/audit")
async def start_exam_audit(
    exam_id: str,
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """提交独立二次验算与规则审校异步任务。"""
    exam_record = container.scope_planner.get_exam(exam_id)
    with container.db.connect() as conn:
        q_row = conn.execute(
            "SELECT 1 FROM exam_questions WHERE exam_id = ? LIMIT 1",
            (exam_record["id"],),
        ).fetchone()
    if q_row is None:
        raise ValueError(f"试卷 {exam_record['id']} 尚无已生成的试题，无法执行审校")

    task_id = container.task_manager.submit_task(
        "exam_audit",
        exam_record["id"],
        {"exam_id": exam_record["id"]},
        stage_name="exam_audit",
    )
    return {
        "task_id": task_id,
        "status": "pending",
        "exam_id": exam_record["id"],
    }


@router.put("/questions/{question_id}")
async def update_question(
    question_id: str,
    patch: dict[str, Any],
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """修订单道试题内容、分值或人工确认审校状态，实时重算试卷总分。"""
    return container.exam_editor.update_question(question_id, patch)


@router.post("/questions/{question_id}/regenerate")
async def regenerate_question(
    question_id: str,
    body: RegenerateRequest | None = Body(default=None),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """根据审校意见与用户修订指令 AI 重出单道试题。"""
    instruction = body.instruction if body is not None else ""
    return await container.exam_editor.regenerate_question(
        question_id, instruction=instruction
    )


@router.put("/question-groups/{group_id}")
async def update_question_group(
    group_id: str,
    patch: dict[str, Any],
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """在线修订共享材料题组标题、材料正文或英语听力原文脚本。"""
    return container.exam_editor.update_group(group_id, patch)


@router.post("/question-groups/{group_id}/regenerate")
async def regenerate_question_group(
    group_id: str,
    body: RegenerateRequest | None = Body(default=None),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """整组重出共享材料/听力原文脚本及全部子题（严守题量与子题分值不变）。"""
    instruction = body.instruction if body is not None else ""
    return await container.exam_editor.regenerate_group(
        group_id, instruction=instruction
    )


@router.put("/exams/{exam_id}/sections/{section_index}/reorder")
async def reorder_section_items(
    exam_id: str,
    section_index: int,
    payload: list[dict[str, str]] | dict[str, Any],
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """大题内原子调序（严禁将共享材料题组下属子题拆散为独立单题），并重排全卷题号。"""
    raw_entries: Any
    if isinstance(payload, list):
        raw_entries = payload
    elif isinstance(payload, dict):
        if isinstance(payload.get("ordered_entries"), list):
            raw_entries = payload["ordered_entries"]
        elif isinstance(payload.get("items"), list):
            raw_entries = payload["items"]
        else:
            raise ValueError("请求体必须包含 ordered_entries 或 items 排序列表")
    else:
        raise ValueError("排序请求体格式无效")

    items = container.exam_editor.reorder_section_items(
        exam_id, section_index, raw_entries
    )
    return {
        "exam_id": exam_id,
        "section_index": section_index,
        "items": items,
    }


@router.post("/exams/{exam_id}/deposit-bank")
async def deposit_exam_to_bank(
    exam_id: str,
    body: DepositBankRequest | None = Body(default=None),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """一键将指定试卷中的独立普通单题沉淀至本地题库并关联 source_bank_id。"""
    only_passed = True
    if body is not None:
        if body.only_passed is not None:
            only_passed = body.only_passed
        elif body.include_unpassed is not None:
            only_passed = not body.include_unpassed
    stats = container.question_bank.deposit_from_exam(exam_id, only_passed=only_passed)
    return {"exam_id": exam_id, **stats}


@router.get("/exams/{exam_id}/export")
async def export_exam(
    exam_id: str,
    fmt: str = Query(default="md", alias="format"),
    variant: str = Query(default="student"),
    layout: str = Query(default="a4"),
    container: AppContainer = Depends(get_container),
) -> FileResponse:
    """导出学生空白卷、教师答案解析卷或配套答题卡（支持 pdf/docx/md 与 a4/a3_double 版式）。"""
    artifact = container.document_exporter.export_exam(
        exam_id, fmt, variant, layout=layout  # type: ignore[arg-type]
    )
    return build_artifact_response(artifact)
