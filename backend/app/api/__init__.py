"""FastAPI 路由层与依赖容器包导出。"""

from app.api.deps import AppContainer, get_container, register_exception_handlers
from app.api.routes_bank import router as bank_router
from app.api.routes_exams import router as exams_router
from app.api.routes_knowledge import router as knowledge_router
from app.api.routes_settings import router as settings_router
from app.api.routes_tasks import router as tasks_router
from app.api.routes_textbooks import router as textbooks_router

__all__ = [
    "AppContainer",
    "bank_router",
    "exams_router",
    "get_container",
    "knowledge_router",
    "register_exception_handlers",
    "settings_router",
    "tasks_router",
    "textbooks_router",
]
