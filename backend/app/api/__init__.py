"""LearnEasy v2 FastAPI 路由注册集合。"""

from app.api.container import AppContainer, get_container
from app.api.routes_breakthrough import router as breakthrough_router
from app.api.routes_exams import router as exams_router
from app.api.routes_knowledge import router as knowledge_router
from app.api.routes_mistakes import router as mistakes_router
from app.api.routes_photo import router as photo_router
from app.api.routes_settings import router as settings_router
from app.api.routes_tasks import router as tasks_router
from app.api.routes_textbooks import router as textbooks_router

__all__ = [
    "AppContainer",
    "breakthrough_router",
    "exams_router",
    "get_container",
    "knowledge_router",
    "mistakes_router",
    "photo_router",
    "settings_router",
    "tasks_router",
    "textbooks_router",
]
