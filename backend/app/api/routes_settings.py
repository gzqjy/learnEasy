"""系统配置、脱敏凭据管理、LLM 连通探针、工具链自检及天津版本/蓝图管理路由。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query

from app.api.deps import AppContainer, get_container, list_dict_response
from app.config.loader import (
    _PATH_ALIASES,
    _SECRET_CANONICAL_PATHS,
    _canonicalize_path,
    _flatten_dict,
)
from app.llm import VALID_LLM_ROLES
from app.tianjin import ExamBlueprint, TextbookVersionEntry

router = APIRouter(prefix="/api", tags=["settings"])


@router.get("/settings")
async def get_settings(
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """获取当前系统配置（敏感凭据严格掩码脱敏，并附带 locked_fields 环境锁标记）。"""
    settings = container.config_loader.load()
    return container.config_loader.to_masked_dict(settings)


@router.put("/settings")
async def update_settings(
    payload: dict[str, Any],
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """更新非敏感系统配置到 SQLite 持久化层，返回脱敏配置视图。"""
    if not isinstance(payload, dict) or not payload:
        raise ValueError("配置更新请求体必须为非空 JSON 对象")
    flat_patch = _flatten_dict(payload)
    for raw_path in flat_patch:
        if _canonicalize_path(raw_path) in _SECRET_CANONICAL_PATHS:
            raise ValueError(
                f"敏感凭据字段 '{raw_path}' 请通过 PUT /api/settings/secrets 接口提交"
            )
    updated = container.config_loader.update_web_settings(payload)
    return container.config_loader.to_masked_dict(updated)


@router.put("/settings/secrets")
async def update_secrets(
    payload: dict[str, Any],
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """将 API Key 与平台凭据写入 0600 权限 secrets.json，绝不回显明文并保留环境锁保护。"""
    if not isinstance(payload, dict) or not payload:
        raise ValueError("凭据更新请求体必须为非空 JSON 对象")

    raw_secrets: dict[str, Any]
    if set(payload.keys()) == {"secrets"} and isinstance(payload["secrets"], dict):
        raw_secrets = payload["secrets"]
    else:
        raw_secrets = payload

    flat_secrets = _flatten_dict(raw_secrets)
    if not flat_secrets:
        raise ValueError("凭据更新载荷不能为空")

    for raw_path in flat_secrets:
        canonical = _canonicalize_path(raw_path)
        if canonical not in _SECRET_CANONICAL_PATHS:
            raise ValueError(
                f"不允许通过凭据接口写入非敏感或未知字段: '{raw_path}'"
            )

    updated = container.config_loader.update_web_settings(flat_secrets)
    return container.config_loader.to_masked_dict(updated)


@router.delete("/settings/secrets/{key:path}")
async def delete_secret(
    key: str,
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """从本地 0600 凭据存储中删除单个凭据键（含别名键），返回最新脱敏配置视图。"""
    clean_key = (key or "").strip()
    canonical = _canonicalize_path(clean_key)
    if canonical not in _SECRET_CANONICAL_PATHS:
        raise ValueError(f"未知或非法的凭据键名: '{clean_key}'")

    keys_to_delete = [clean_key, canonical]
    for alias_key, target_canonical in _PATH_ALIASES.items():
        if target_canonical == canonical and alias_key not in keys_to_delete:
            keys_to_delete.append(alias_key)

    for del_key in keys_to_delete:
        container.secrets_store.delete_key(del_key)

    settings = container.config_loader.load()
    return container.config_loader.to_masked_dict(settings)


@router.post("/settings/zxx/browser-login/start")
async def start_zxx_browser_login(
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """拉起本机可见 Chrome 打开官方登录页，待用户本人完成登录后自动提取 ND_UC_AUTH 写入 0600 凭据。"""
    return await container.zxx_browser_login.start_login()


@router.get("/settings/zxx/browser-login/status")
async def get_zxx_browser_login_status(
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """查询本机可见 Chrome 官方登录引导的实时脱敏状态（严禁返回明文凭据）。"""
    return container.zxx_browser_login.get_status()


@router.post("/settings/zxx/browser-login/cancel")
async def cancel_zxx_browser_login(
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """主动取消正在等待中的官方登录引导并关闭 Chrome 引导窗口。"""
    return await container.zxx_browser_login.cancel_login()


@router.post("/settings/llm/test/{role}")
async def test_llm_connection(
    role: str,
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """对指定大模型角色槽位（vision / generation / verification）执行连通性探测。"""
    if role not in VALID_LLM_ROLES:
        raise ValueError(
            f"不支持的大模型角色 '{role}'，合法角色仅限: {', '.join(VALID_LLM_ROLES)}"
        )
    return await container.llm_router.test_connection(role)  # type: ignore[arg-type]


@router.get("/settings/toolchain")
async def get_toolchain_status(
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """实时检测本机 Pandoc、Google Chrome 与离线 KaTeX 静态资源可用性。"""
    return container.document_exporter.check_toolchain()


@router.get("/tianjin/versions")
async def list_tianjin_versions(
    stage: str | None = Query(default=None),
    subject: str | None = Query(default=None),
    district: str | None = Query(default=None),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """查询合并后的天津教材版本映射清单（出厂基线 + 区县 + SQLite 覆写）。"""
    entries = container.tianjin_registry.list_versions(
        stage=stage, subject=subject, district=district
    )
    return list_dict_response([entry.model_dump(mode="json") for entry in entries])


@router.put("/tianjin/versions/override")
async def upsert_tianjin_version_override(
    entry: TextbookVersionEntry,
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """保存或覆写一条天津教材版本映射至 SQLite 覆写表（只读基线 YAML 保持不变）。"""
    saved = container.tianjin_registry.upsert_version_override(
        entry, district=entry.district
    )
    return saved.model_dump(mode="json")


@router.post("/tianjin/versions/reset")
async def reset_tianjin_versions(
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """清空 SQLite 中的教材版本覆写记录，一键恢复天津出厂基线。"""
    reset_count = container.tianjin_registry.reset_version_overrides()
    return {
        "reset_count": reset_count,
        "message": "已恢复天津教材版本映射默认基线",
    }


@router.get("/tianjin/blueprints")
async def list_tianjin_blueprints(
    stage: str | None = Query(default=None),
    subject: str | None = Query(default=None),
    exam_type: str | None = Query(default=None),
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """查询合并后的天津试卷蓝图清单（出厂基线 + SQLite 自定义/覆写蓝图）。"""
    blueprints = container.tianjin_registry.list_blueprints(
        stage=stage, subject=subject, exam_type=exam_type
    )
    return list_dict_response([bp.model_dump(mode="json") for bp in blueprints])


@router.post("/tianjin/blueprints")
async def save_tianjin_blueprint(
    blueprint: ExamBlueprint,
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """保存或覆写自定义天津试卷蓝图至 SQLite（严格校验分值与难度占比）。"""
    saved = container.tianjin_registry.save_custom_blueprint(blueprint)
    return saved.model_dump(mode="json")


@router.post("/tianjin/blueprints/reset")
async def reset_tianjin_blueprints(
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """清空用户自定义/覆写试卷蓝图，恢复出厂基线。"""
    reset_count = container.tianjin_registry.reset_custom_blueprints()
    return {
        "reset_count": reset_count,
        "message": "已恢复天津试卷蓝图默认基线",
    }


@router.get("/tianjin/export")
async def export_tianjin_bundle(
    container: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    """导出当前天津教材版本映射与试卷蓝图配置包（含基线合并视图与自定义覆写）。"""
    return container.tianjin_registry.export_bundle()


@router.post("/tianjin/import")
async def import_tianjin_bundle(
    payload: dict[str, Any],
    container: AppContainer = Depends(get_container),
) -> dict[str, int]:
    """校验并在单事务中原子导入天津教材版本覆写与自定义试卷蓝图。"""
    return container.tianjin_registry.import_bundle(payload)
