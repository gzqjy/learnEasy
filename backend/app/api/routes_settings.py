"""模块 5：系统设置路由（AI 多协议与免费预设、学生档案、局域网/二维码设置、智慧教育平台登录）。"""

from __future__ import annotations

import hashlib
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from app.api.container import AppContainer, get_container
from app.core.network import resolve_mobile_base_url
from app.infra.chrome_pdf import detect_chrome_binary, is_electron_print_bridge_available
from app.infra.qr_generator import generate_qr_svg
from app.infra.zxx_auth import extract_zxx_credentials
from app.infra.zxx_browser_login import BrowserLoginError, parse_nd_uc_auth_payload

router = APIRouter(tags=["settings"])


class StudentCreateBody(BaseModel):
    name: str
    stage: str = "junior"
    grade: str = ""
    avatar_color: str = ""
    default_textbook_id: str | None = None


class StudentUpdateBody(BaseModel):
    name: str | None = None
    stage: str | None = None
    grade: str | None = None
    avatar_color: str | None = None
    default_textbook_id: str | None = None


class NetworkSettingsBody(BaseModel):
    public_base_url: str = ""
    default_qr_mode: str = "lan_web"


class ZxxCredentialsBody(BaseModel):
    nd_uc_auth_raw: str | None = None
    cookie: str | None = None
    x_nd_auth: str | None = None
    access_token: str | None = None
    mac_key: str | None = None


class OfflineToggleBody(BaseModel):
    enabled: bool
    base_url: str | None = None
    text_model: str | None = None
    vision_model: str | None = None


class OfflineExportBody(BaseModel):
    grade: str | None = None
    base_model: str = "Qwen/Qwen2.5-7B-Instruct"
    model_name: str = "learneasy-k12"


@router.get("/api/settings/overview")
async def get_settings_overview(c: AppContainer = Depends(get_container)) -> dict[str, Any]:
    settings = c.config_loader.load()
    mobile_base, lan_ip = resolve_mobile_base_url(settings)
    chrome_bin = detect_chrome_binary(settings.tools.chrome_bin)
    electron_pdf = is_electron_print_bridge_available()
    zxx_creds = extract_zxx_credentials(c.config_loader.secrets_store.load())

    return {
        "ai": c.ai.get_config_state(),
        "ai_usage": c.ai.get_usage_stats(),
        "network": {
            "host": settings.server.host,
            "port": settings.server.port,
            "lan_ip": lan_ip,
            "public_base_url": settings.server.public_base_url,
            "resolved_mobile_base_url": mobile_base,
            "home_url": f"{mobile_base}/knowledge",
            "home_qr_svg": generate_qr_svg(f"{mobile_base}/knowledge", scale=4),
            "default_qr_mode": settings.qr.default_mode,
        },
        "tools": {
            "chrome_available": bool(electron_pdf or chrome_bin),
            "chrome_path": "electron-builtin" if electron_pdf else (chrome_bin or ""),
            "pdf_engine": "electron" if electron_pdf else ("chrome" if chrome_bin else "none"),
        },
        "zxx": {
            "has_credentials": bool(
                zxx_creds["cookie"]
                or zxx_creds["x_nd_auth"]
                or (zxx_creds["access_token"] and zxx_creds["mac_key"])
            ),
            # 仅暴露单向 SHA-256 指纹用于桌面登录窗口跨重启跳过旧过期凭据，绝不泄露明文
            "access_token_sha256": (
                hashlib.sha256(zxx_creds["access_token"].encode("utf-8")).hexdigest()
                if zxx_creds["access_token"]
                else ""
            ),
            "login_url": settings.zxx_platform.login_url,
            "browser_login_timeout_seconds": settings.zxx_platform.browser_login_timeout_seconds,
            "browser_login": c.zxx_browser_login.get_status(),
        },
    }


@router.put("/api/settings/ai")
async def save_ai_settings(payload: dict[str, Any], c: AppContainer = Depends(get_container)) -> dict[str, Any]:
    saved = c.ai.save_config(payload)
    # 按模型路由自动启停本机 Ollama：任一角色选择 ollama_local 即开启，全部切回云端即关闭
    lifecycle = await c.offline.reconcile_ollama_lifecycle(saved)
    if lifecycle.get("selected") and lifecycle.get("running"):
        try:
            await c.ai.list_provider_models("ollama_local", persist=True)
            saved = c.ai.get_config_state()
        except Exception:
            pass
    return {**saved, "ollama_lifecycle": lifecycle}


@router.get("/api/settings/ai/usage")
async def get_ai_usage(c: AppContainer = Depends(get_container)) -> dict[str, Any]:
    return c.ai.get_usage_stats()


@router.post("/api/settings/ai/usage/reset")
async def reset_ai_usage(c: AppContainer = Depends(get_container)) -> dict[str, Any]:
    return c.ai.reset_usage_stats()


class FetchModelsBody(BaseModel):
    base_url: str | None = None
    protocol: str | None = None
    api_key: str | None = None
    persist: bool = True


@router.post("/api/settings/ai/test/{provider_id}")
async def test_ai_provider(
    provider_id: str,
    role: str = "text",
    c: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    return await c.ai.test_provider(provider_id, role=role)


@router.post("/api/settings/ai/models/refresh-all")
async def refresh_all_ai_models(c: AppContainer = Depends(get_container)) -> dict[str, Any]:
    return await c.ai.refresh_configured_provider_models()


@router.get("/api/settings/ai/models/{provider_id}")
async def list_ai_provider_models(provider_id: str, c: AppContainer = Depends(get_container)) -> dict[str, Any]:
    return await c.ai.list_provider_models(provider_id, persist=True)


@router.post("/api/settings/ai/models/{provider_id}")
async def fetch_ai_provider_models(
    provider_id: str,
    body: FetchModelsBody,
    c: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    return await c.ai.list_provider_models(
        provider_id,
        persist=body.persist,
        override_base_url=body.base_url,
        override_protocol=body.protocol,
        override_api_key=body.api_key,
    )


@router.get("/api/settings/ai/ollama/detect")
async def detect_local_ollama(
    base_url: str = "http://127.0.0.1:11434",
    c: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    return await c.ai.detect_ollama(base_url)


@router.get("/api/settings/offline/status")
async def get_offline_model_status(
    grade: str | None = None,
    c: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    return await c.offline.get_offline_status(grade=grade)


@router.post("/api/settings/offline/toggle")
async def toggle_offline_model_mode(
    body: OfflineToggleBody,
    c: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    return await c.offline.toggle_offline_mode(
        enabled=body.enabled,
        base_url=body.base_url,
        text_model=body.text_model,
        vision_model=body.vision_model,
    )


@router.post("/api/settings/offline/export-training")
async def export_offline_training_kit(
    body: OfflineExportBody | None = None,
    c: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    req = body or OfflineExportBody()
    meta = c.offline.export_training_bundle(
        grade=req.grade,
        base_model=req.base_model,
        model_name=req.model_name,
    )
    return {"ok": True, "export": meta}


@router.get("/api/settings/offline/training-zip")
async def download_offline_training_zip(c: AppContainer = Depends(get_container)) -> FileResponse:
    try:
        zip_path = c.offline.get_latest_zip_path()
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return FileResponse(path=str(zip_path), filename=zip_path.name, media_type="application/zip")


@router.put("/api/settings/network")
async def save_network_settings(body: NetworkSettingsBody, c: AppContainer = Depends(get_container)) -> dict[str, Any]:
    mode = body.default_qr_mode if body.default_qr_mode in ("lan_web", "offline_text", "both") else "lan_web"
    c.db.set_setting(
        "network_qr_settings",
        {
            "server": {"public_base_url": body.public_base_url.strip()},
            "qr": {"default_mode": mode},
        },
    )
    settings = c.config_loader.load()
    mobile_base, lan_ip = resolve_mobile_base_url(settings)
    return {
        "lan_ip": lan_ip,
        "public_base_url": settings.server.public_base_url,
        "resolved_mobile_base_url": mobile_base,
        "default_qr_mode": settings.qr.default_mode,
    }


@router.put("/api/settings/zxx/credentials")
async def save_zxx_credentials(body: ZxxCredentialsBody, c: AppContainer = Depends(get_container)) -> dict[str, Any]:
    updates: dict[str, str] = {}
    deletes: list[str] = []

    if body.nd_uc_auth_raw and body.nd_uc_auth_raw.strip():
        raw_val = body.nd_uc_auth_raw.strip()
        parsed = parse_nd_uc_auth_payload(raw_val)
        if parsed is not None:
            access_token, mac_key = parsed
            updates["zxx_platform.access_token"] = access_token
            updates["zxx_platform.mac_key"] = mac_key
            deletes.extend(["zxx_platform.x_nd_auth", "zxx.x_nd_auth"])
        elif raw_val.upper().startswith("MAC "):
            updates["zxx_platform.x_nd_auth"] = raw_val
        elif "=" in raw_val:
            updates["zxx_platform.cookie"] = raw_val
        else:
            raise HTTPException(
                status_code=400,
                detail="无法识别粘贴内容：请粘贴浏览器 localStorage 中的 ND_UC_AUTH 整段 JSON、MAC 头或完整 Cookie",
            )

    for field_name in ("cookie", "x_nd_auth", "access_token", "mac_key"):
        val = getattr(body, field_name)
        if val is None:
            continue
        cleaned = val.strip()
        if cleaned == "__CLEAR__" or cleaned == "":
            deletes.append(f"zxx_platform.{field_name}")
        else:
            updates[f"zxx_platform.{field_name}"] = cleaned
    c.config_loader.secrets_store.save(updates, delete_keys=deletes)
    creds = extract_zxx_credentials(c.config_loader.secrets_store.load())
    return {
        "has_credentials": bool(
            creds["cookie"] or creds["x_nd_auth"] or (creds["access_token"] and creds["mac_key"])
        )
    }


@router.post("/api/settings/zxx/browser-login/start")
async def start_zxx_browser_login(c: AppContainer = Depends(get_container)) -> dict[str, Any]:
    try:
        return await c.zxx_browser_login.start_login()
    except BrowserLoginError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/api/settings/zxx/browser-login/status")
async def get_zxx_browser_login_status(c: AppContainer = Depends(get_container)) -> dict[str, Any]:
    return c.zxx_browser_login.get_status()


@router.post("/api/settings/zxx/browser-login/cancel")
async def cancel_zxx_browser_login(c: AppContainer = Depends(get_container)) -> dict[str, Any]:
    return await c.zxx_browser_login.cancel_login()


# ---------- 学生档案管理 ----------


@router.get("/api/students")
async def list_students(c: AppContainer = Depends(get_container)) -> dict[str, Any]:
    return {"items": c.students.list_students()}


@router.post("/api/students")
async def create_student(body: StudentCreateBody, c: AppContainer = Depends(get_container)) -> dict[str, Any]:
    try:
        return c.students.create_student(**body.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.put("/api/students/{student_id}")
async def update_student(
    student_id: str,
    body: StudentUpdateBody,
    c: AppContainer = Depends(get_container),
) -> dict[str, Any]:
    try:
        return c.students.update_student(student_id, body.model_dump(exclude_none=True))
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/api/students/{student_id}")
async def delete_student(student_id: str, c: AppContainer = Depends(get_container)) -> dict[str, Any]:
    try:
        c.students.delete_student(student_id)
        return {"deleted": True}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
