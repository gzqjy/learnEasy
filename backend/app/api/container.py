"""LearnEasy v2 应用服务依赖装配容器。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import Request

from app.ai.service import AIService
from app.core.config import ConfigLoader
from app.core.database import DatabaseManager
from app.infra.ollama_manager import OllamaProcessManager
from app.infra.zxx_browser_login import ZxxBrowserLoginManager
from app.infra.zxx_client import ZxxCatalogClient
from app.services import (
    BreakthroughService,
    ExamService,
    ExportService,
    KnowledgeService,
    MistakeService,
    OfflineModelService,
    PhotoService,
    StudentService,
    TaskAutoHealService,
    TaskCenterService,
    TextbookPipelineService,
    TextbookService,
)


class AppContainer:
    """统一装配并持有 LearnEasy v2 全部无状态/轻状态服务实例。"""

    def __init__(self, config_loader: ConfigLoader) -> None:
        self.config_loader = config_loader
        initial_cfg = config_loader.load()
        db_path = config_loader.resolve_path(initial_cfg.paths.db_path)
        self.db = DatabaseManager(db_path)

        # 将 SQLite 中持久化的网络与二维码设置注入配置加载器
        def _db_overrides() -> dict[str, Any]:
            net = self.db.get_setting("network_qr_settings")
            return net if isinstance(net, dict) else {}

        self.config_loader.bind_db_overrides(_db_overrides)

        self.ai = AIService(self.config_loader, self.db)
        self.zxx_client = ZxxCatalogClient(self.config_loader, self.db)
        self.zxx_browser_login = ZxxBrowserLoginManager(self.config_loader)
        self.students = StudentService(self.db)
        self.textbooks = TextbookService(self.config_loader, self.db, self.ai, self.zxx_client)
        self.mistakes = MistakeService(self.db, self.ai)
        self.knowledge = KnowledgeService(self.db, self.ai, self.textbooks)
        self.breakthrough = BreakthroughService(self.db, self.ai, self.textbooks, self.mistakes)
        self.pipeline = TextbookPipelineService(
            self.db,
            self.students,
            self.textbooks,
            self.knowledge,
            self.breakthrough,
        )
        self.tasks = TaskCenterService(self.db, self.pipeline)
        self.knowledge.bind_task_center(self.tasks)
        self.breakthrough.bind_task_center(self.tasks)
        self.exams = ExamService(self.config_loader, self.db, self.ai, self.textbooks, self.mistakes, tasks=self.tasks)
        self.auto_heal = TaskAutoHealService(
            self.db,
            tasks=self.tasks,
            pipeline=self.pipeline,
            students=self.students,
            exams=self.exams,
            knowledge=self.knowledge,
            breakthrough=self.breakthrough,
        )
        self.tasks.bind_auto_heal(self.auto_heal)
        self.photo = PhotoService(self.config_loader, self.db, self.ai, self.mistakes)
        data_dir = config_loader.resolve_path(initial_cfg.paths.data_dir)
        self.ollama_manager = OllamaProcessManager(data_dir)
        self.offline = OfflineModelService(
            self.config_loader,
            self.db,
            self.ai,
            ollama_manager=self.ollama_manager,
        )
        self.exporter = ExportService(self.config_loader)

    @classmethod
    def from_config(cls, config_path: Path | str | None = None) -> AppContainer:
        return cls(ConfigLoader(config_path=config_path))

    def startup(self) -> None:
        self.db.run_migrations()
        self.students.ensure_default_student()
        self.pipeline.mark_stale_jobs_interrupted()
        self.tasks.mark_stale_runs_interrupted()
        self.tasks.normalize_inline_svgs_and_resync_baselines()
        self.tasks.ensure_baseline_tasks_for_existing_exams()
        self.tasks.ensure_baseline_tasks_for_existing_guides()
        settings = self.config_loader.load()
        self.config_loader.resolve_path(settings.paths.uploads_dir).mkdir(parents=True, exist_ok=True)
        self.config_loader.resolve_path(settings.paths.exports_dir).mkdir(parents=True, exist_ok=True)


def get_container(request: Request) -> AppContainer:
    return request.app.state.container
