"""本地题库 CRUD 与天津历年真题多格式批量导入 REST 路由。"""

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile

from app.api.deps import AppContainer, get_container
from app.bank import BankSearchFilter, ImportFormat

router = APIRouter(prefix="/api", tags=["bank"])

_MAX_BANK_IMPORT_BYTES: int = 50 * 1024 * 1024  # 50 MiB 上传文件体积安全上限
_IMPORT_CHUNK_BYTES: int = 1024 * 1024
_ALLOWED_IMPORT_EXT_MAP: dict[str, ImportFormat] = {
    ".json": "json",
    ".md": "md",
    ".markdown": "md",
    ".docx": "docx",
    ".pdf": "pdf",
}

_SOURCE_TAG_ALIASES: dict[str, str] = {
    "ai_generated": "ai_verified",
    "ai_verified": "ai_verified",
    "tj_real_exam": "tj_real_exam",
    "manual": "manual",
}


def _normalize_source_origin_alias(raw_val: str | None) -> str | None:
    """将请求参数中的来源标签别名规范化为底层枚举（兼容 ai_generated -> ai_verified）。"""
    if raw_val is None:
        return None
    cleaned = raw_val.strip().lower()
    if not cleaned:
        return None
    return _SOURCE_TAG_ALIASES.get(cleaned, cleaned)


def _normalize_bank_question_payload(
    payload: dict[str, Any],
    *,
    partial: bool = False,
) -> dict[str, Any]:
    """规范化题库题目请求体，兼容标准字段与外部表单别名字段。"""
    if not isinstance(payload, dict):
        raise ValueError("题库题目请求体必须为 JSON 对象")
    normalized = dict(payload)

    if "source_origin" not in normalized and "source_tag" in normalized:
        mapped_origin = _normalize_source_origin_alias(
            str(normalized.get("source_tag") or "")
        )
        if mapped_origin is not None:
            normalized["source_origin"] = mapped_origin
    elif "source_origin" in normalized and isinstance(normalized["source_origin"], str):
        mapped = _normalize_source_origin_alias(normalized["source_origin"])
        if mapped is not None:
            normalized["source_origin"] = mapped

    if "exam_year" not in normalized and "source_year" in normalized:
        raw_year = normalized.get("source_year")
        normalized["exam_year"] = "" if raw_year is None else str(raw_year).strip()

    if "district" not in normalized and "region" in normalized:
        normalized["district"] = str(normalized.get("region") or "").strip()

    if "publisher_version" not in normalized and "source_name" in normalized:
        normalized["publisher_version"] = str(normalized.get("source_name") or "").strip()

    if partial and not normalized:
        raise ValueError("更新题库题目的请求体不能为空")
    return normalized


@router.get("/bank/questions")
async def list_bank_questions(
    stage: str | None = Query(default=None),
    grade: str | None = Query(default=None),
    subject: str | None = Query(default=None),
    publisher_version: str | None = Query(default=None),
    unit_tag: str | None = Query(default=None),
    source_origin: str | None = Query(default=None),
    source_tag: str | None = Query(default=None),
    exam_year: str | None = Query(default=None),
    district: str | None = Query(default=None),
    question_type: str | None = Query(default=None),
    difficulty: str | None = Query(default=None),
    keyword: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """多条件筛选检索本地题库与天津历年真题（支持分页并统计匹配总条数）。"""
    effective_origin = _normalize_source_origin_alias(
        source_origin if source_origin is not None else source_tag
    )
    flt = BankSearchFilter(
        stage=stage,
        grade=grade,
        subject=subject,
        publisher_version=publisher_version,
        unit_tag=unit_tag,
        source_origin=effective_origin,  # type: ignore[arg-type]
        exam_year=exam_year,
        district=district,
        question_type=question_type,
        difficulty=difficulty,
        keyword=keyword,
        limit=limit,
        offset=offset,
    )
    records = container.question_bank.search_questions(flt)
    if offset == 0 and len(records) < limit:
        total = len(records)
    else:
        total = container.question_bank.count_questions(flt)
    return {
        "items": [rec.model_dump(mode="json") for rec in records],
        "total": total,
    }


@router.post("/bank/questions")
async def create_bank_question(
    payload: dict[str, Any],
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """手工新增单道题目至本地题库（自动计算归一化 SHA-256 指纹去重）。"""
    normalized = _normalize_bank_question_payload(payload)
    record, is_duplicate = container.question_bank.add_question(normalized)
    result = record.model_dump(mode="json")
    result["duplicate"] = is_duplicate
    result["deduplicated"] = is_duplicate
    return result


@router.get("/bank/questions/{question_id}")
async def get_bank_question_detail(
    question_id: str,
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """按主键 ID 查询单道题库题目详情（不存在返回 404）。"""
    record = container.question_bank.get_question(question_id)
    if record is None:
        raise HTTPException(status_code=404, detail=f"题库题目不存在: {question_id}")
    return record.model_dump(mode="json")


@router.put("/bank/questions/{question_id}")
async def update_bank_question(
    question_id: str,
    payload: dict[str, Any],
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """局部更新题库题目内容并重新计算防重指纹（冲突拒绝 400，不存在 404）。"""
    normalized = _normalize_bank_question_payload(payload, partial=True)
    updated = container.question_bank.update_question(question_id, normalized)
    return updated.model_dump(mode="json")


@router.delete("/bank/questions/{question_id}")
async def delete_bank_question(
    question_id: str,
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """删除本地题库指定题目（不存在返回 404）。"""
    deleted = container.question_bank.delete_question(question_id)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"题库题目不存在: {question_id}")
    return {"deleted": True, "id": question_id}


@router.post("/bank/import")
async def import_real_exam_to_bank(
    file: UploadFile = File(...),
    stage: str = Form(...),
    subject: str = Form(...),
    grade: str = Form(default=""),
    publisher_version: str = Form(default=""),
    unit_tag: str = Form(default=""),
    exam_year: str = Form(default=""),
    district: str = Form(default="天津"),
    source_name: str | None = Form(default=None),
    source_year: str | None = Form(default=None),
    region: str | None = Form(default=None),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """上传 JSON/Markdown/Word/PDF 真题文件至安全临时目录，校验并批量去重入库。"""
    raw_filename = str(file.filename or "")
    if "\x00" in raw_filename:
        raise ValueError("上传文件名包含非法控制字符")

    safe_ext = Path(raw_filename).suffix.lower()
    fmt = _ALLOWED_IMPORT_EXT_MAP.get(safe_ext)
    if fmt is None:
        raise ValueError(
            f"不支持的真题导入文件格式 '{safe_ext or '未知'}'，仅支持 .json、.md、.docx 或 .pdf"
        )

    eff_year = (exam_year or "").strip() or (source_year or "").strip()
    eff_district = (region or "").strip() or (district or "").strip() or "天津"
    eff_pub = (publisher_version or "").strip() or (source_name or "").strip()

    tmp_dir = Path(tempfile.mkdtemp(prefix="learneasy_bank_import_"))
    tmp_file_path = (tmp_dir / f"import_payload{safe_ext}").resolve()
    total_size = 0
    try:
        with tmp_file_path.open("wb") as handle:
            while True:
                chunk = await file.read(_IMPORT_CHUNK_BYTES)
                if not chunk:
                    break
                total_size += len(chunk)
                if total_size > _MAX_BANK_IMPORT_BYTES:
                    raise ValueError("导入文件体积超过安全上限（50 MB），请拆分后分批导入")
                handle.write(chunk)
        if total_size == 0:
            raise ValueError("上传的真题导入文件内容为空")
        raw_bytes = tmp_file_path.read_bytes()
    finally:
        await file.close()
        shutil.rmtree(tmp_dir, ignore_errors=True)

    batch_result = container.question_bank.import_real_exam_payload(
        fmt,
        raw_bytes,
        stage=stage,
        grade=grade,
        subject=subject,
        exam_year=eff_year,
        district=eff_district,
        publisher_version=eff_pub,
        unit_tag=unit_tag,
    )
    payload = batch_result.model_dump(mode="json")
    payload["skipped_duplicate_count"] = batch_result.duplicate_count
    return payload
