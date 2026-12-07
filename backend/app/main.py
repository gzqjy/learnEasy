"""LearnEasy v2 FastAPI 应用入口（五大模块 API + 局域网移动 H5 + 静态产物托管）。"""

from __future__ import annotations

import os
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.api import (
    AppContainer,
    breakthrough_router,
    exams_router,
    knowledge_router,
    mistakes_router,
    photo_router,
    settings_router,
    tasks_router,
    textbooks_router,
)
from app.core.secrets import install_secret_masking_handlers

_REPO_ROOT = Path(__file__).resolve().parents[2]
_CACHED_APP: FastAPI | None = None


def _resolve_frontend_dist() -> Path | None:
    env_dir = os.environ.get("LEARNEASY_FRONTEND_DIST", "").strip()
    candidates: list[Path] = []
    if env_dir:
        candidates.append(Path(env_dir).expanduser())
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / "frontend" / "dist")
    candidates.append(_REPO_ROOT / "frontend" / "dist")
    for cand in candidates:
        if cand.is_dir() and (cand / "index.html").is_file():
            return cand.resolve()
    return None


def create_app(
    config_path: Path | str | None = None,
    *,
    container: AppContainer | None = None,
    frontend_dist_dir: Path | str | None = None,
) -> FastAPI:
    active_container = container if container is not None else AppContainer.from_config(config_path=config_path)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        install_secret_masking_handlers(active_container.config_loader.secrets_store)
        active_container.startup()
        active_container.pipeline.start_daily_zxx_checker()
        active_container.auto_heal.start()
        # 启动时按当前所选 AI 模型自动对齐本机 Ollama（选了 ollama_local 才启动，否则不启动）
        await active_container.offline.reconcile_ollama_lifecycle()
        try:
            yield
        finally:
            await active_container.zxx_browser_login.shutdown()
            await active_container.auto_heal.shutdown()
            await active_container.pipeline.shutdown()
            await active_container.ollama_manager.shutdown()

    app = FastAPI(
        title="LearnEasy v2 — 个人与家庭 AI 智能学习系统",
        version="2.0.0",
        description="知识点梳理、难点提高、四类智能组卷与双模式答案二维码、拍照讲解、FSRS 错题掌握闭环。",
        lifespan=lifespan,
    )
    app.state.container = active_container

    cors_raw = os.environ.get("LEARNEASY_CORS_ORIGINS", "*").strip()
    origins = [o.strip() for o in cors_raw.split(",") if o.strip()] if cors_raw else ["*"]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=False if origins == ["*"] else True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/api/health", tags=["system"])
    async def health() -> dict[str, Any]:
        return {"status": "ok", "version": "2.0.0"}

    app.include_router(settings_router)
    app.include_router(textbooks_router)
    app.include_router(knowledge_router)
    app.include_router(breakthrough_router)
    app.include_router(exams_router)
    app.include_router(mistakes_router)
    app.include_router(photo_router)
    app.include_router(tasks_router)

    # 挂载本地上传图片（拍题照片与试卷配图）
    uploads_dir = active_container.config_loader.resolve_path(active_container.config_loader.load().paths.uploads_dir)
    uploads_dir.mkdir(parents=True, exist_ok=True)
    app.mount("/uploads", StaticFiles(directory=str(uploads_dir)), name="uploads")

    # 挂载前端 SPA 产物与 /assets
    dist_dir = (
        Path(frontend_dist_dir).expanduser().resolve()
        if frontend_dist_dir is not None and (Path(frontend_dist_dir) / "index.html").is_file()
        else _resolve_frontend_dist()
    )
    app.state.frontend_dist_dir = dist_dir
    if dist_dir is not None:
        assets_dir = dist_dir / "assets"
        if assets_dir.is_dir():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="frontend-assets")

    @app.exception_handler(404)
    async def spa_fallback_handler(request: Request, exc: Any) -> Any:
        path = request.url.path
        if path.startswith("/api/") or path.startswith("/uploads/"):
            detail = getattr(exc, "detail", "Not Found")
            return JSONResponse(status_code=404, content={"detail": detail})
        if dist_dir is not None and (dist_dir / "index.html").is_file():
            return FileResponse(str(dist_dir / "index.html"))
        return JSONResponse(status_code=404, content={"detail": "Frontend not built"})

    return app


def __getattr__(name: str) -> Any:
    global _CACHED_APP
    if name == "app":
        if _CACHED_APP is None:
            _CACHED_APP = create_app()
        return _CACHED_APP
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def run() -> None:
    container = AppContainer.from_config()
    settings = container.config_loader.load()
    application = create_app(container=container)
    uvicorn.run(application, host=settings.server.host, port=settings.server.port)


if __name__ == "__main__":
    run()
