"""LearnEasy FastAPI 应用工厂、生命周期管理、CORS 与前端静态产物 SPA 托管入口。"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from app.api import (
    AppContainer,
    bank_router,
    exams_router,
    knowledge_router,
    register_exception_handlers,
    settings_router,
    tasks_router,
    textbooks_router,
)
from app.config import install_secret_masking_handlers

_REPO_ROOT = Path(__file__).resolve().parents[2]
_CACHED_DEFAULT_APP: FastAPI | None = None


def _resolve_frontend_dist_dir() -> Path | None:
    """定位已构建的 frontend/dist 静态资源目录（支持 LEARNEASY_FRONTEND_DIST 覆写）。"""
    env_dir = os.environ.get("LEARNEASY_FRONTEND_DIST", "").strip()
    candidate = Path(env_dir).expanduser() if env_dir else (_REPO_ROOT / "frontend" / "dist")
    if candidate.is_dir() and (candidate / "index.html").is_file():
        return candidate.resolve()
    return None


def _parse_cors_origins_from_env() -> list[str]:
    """仅从 LEARNEASY_CORS_ORIGINS 环境变量读取允许的跨域来源，绝不在源码硬编码。"""
    raw = os.environ.get("LEARNEASY_CORS_ORIGINS", "").strip()
    if not raw:
        return []
    return [origin.strip() for origin in raw.split(",") if origin.strip()]


def _mount_frontend_spa(app: FastAPI, dist_dir: Path) -> None:
    """配置前端构建产物目录与 /assets 静态文件挂载（SPA 回退交由 404 异常处理器精准控制）。"""
    app.state.frontend_dist_dir = dist_dir
    assets_dir = dist_dir / "assets"
    if assets_dir.is_dir():
        app.mount(
            "/assets",
            StaticFiles(directory=str(assets_dir)),
            name="frontend-assets",
        )


def create_app(
    config_path: Path | str | None = None,
    *,
    container: AppContainer | None = None,
    frontend_dist_dir: Path | str | None = None,
) -> FastAPI:
    """创建并装配完整 LearnEasy FastAPI 应用实例。"""
    active_container = (
        container
        if container is not None
        else AppContainer.from_config(config_path=config_path)
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        install_secret_masking_handlers(active_container.secrets_store)
        active_container.db.run_migrations()
        active_container.task_manager.recover_interrupted_tasks()
        active_container.register_all_task_handlers()
        try:
            yield
        finally:
            await active_container.zxx_browser_login.shutdown()
            await active_container.task_manager.shutdown()

    app = FastAPI(
        title="LearnEasy 天津全学段教材知识点梳理与智能组卷系统",
        version="0.1.0",
        description="提供教材获取解析、六大板块知识点精编、智能组卷审校、三格式导出及实时任务进度推送接口。",
        lifespan=lifespan,
    )
    app.state.container = active_container

    cors_origins = _parse_cors_origins_from_env()
    if cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=cors_origins,
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )

    register_exception_handlers(app)

    @app.get("/api/health", tags=["system"])
    async def health_check() -> dict[str, Any]:
        """服务存活健康检查接口。"""
        return {"status": "ok"}

    app.include_router(settings_router)
    app.include_router(textbooks_router)
    app.include_router(knowledge_router)
    app.include_router(exams_router)
    app.include_router(bank_router)
    app.include_router(tasks_router)

    resolved_dist: Path | None = None
    if frontend_dist_dir is not None:
        cand = Path(frontend_dist_dir).expanduser()
        if cand.is_dir() and (cand / "index.html").is_file():
            resolved_dist = cand.resolve()
    else:
        resolved_dist = _resolve_frontend_dist_dir()

    if resolved_dist is not None:
        _mount_frontend_spa(app, resolved_dist)

    return app


def __getattr__(name: str) -> Any:
    """按需懒创建模块级 ASGI app 实例，避免测试导入 create_app 时触发额外初始化。"""
    global _CACHED_DEFAULT_APP
    if name == "app":
        if _CACHED_DEFAULT_APP is None:
            _CACHED_DEFAULT_APP = create_app()
        return _CACHED_DEFAULT_APP
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def run() -> None:
    """按 ConfigLoader 配置中的 host 与 port 启动本地 Uvicorn 服务。"""
    container = AppContainer.from_config()
    settings = container.config_loader.load()
    application = create_app(container=container)
    uvicorn.run(
        application,
        host=settings.server.host,
        port=settings.server.port,
    )


if __name__ == "__main__":
    run()
