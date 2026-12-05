"""FastAPI 依赖装配容器、异常状态码映射与共用序列化助手。"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import yaml
from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.responses import Response

from app.bank import QuestionBankService
from app.config import (
    ConfigLoader,
    SecretsStore,
    install_secret_masking_handlers,
    resolve_config_relative_path,
)
from app.config.models import AppSettings
from app.db import DatabaseManager
from app.diagram import (
    DiagramManager,
    PdfCropManager,
    PlotEngine,
    PlotSandboxError,
    SVGSanitizationError,
)
from app.exam import (
    BankMixOptions,
    ExamAuditor,
    ExamEditor,
    QuestionGenerator,
    ScopePlanner,
    SpecGenerator,
    SpecValidationError,
)
from app.exporter import DocumentExporter, ExportArtifact, ExporterError
from app.knowledge import KnowledgeEngine, UnitNotParsedError
from app.llm import JSONRepairError, LLMConfigError, LLMRequestError, LLMRouter
from app.parser import (
    ConfiguredImageParser,
    HybridUnitParser,
    LocalOcrHttpParser,
    OcrPluginError,
    TocExtractor,
    VlmPageImageParser,
)
from app.sources import (
    BrowserLoginError,
    LocalPdfSource,
    SourceAccessError,
    ZxxBrowserLoginManager,
    ZxxPlatformSource,
)
from app.tasks import TaskContext, TaskManager, TaskRecord
from app.tianjin import TianjinRegistry

_REPO_ROOT = Path(__file__).resolve().parents[3]
_DEFAULT_SETTINGS_FILE = _REPO_ROOT / "configs" / "settings.yaml"

_NOT_FOUND_PATTERN = re.compile(
    r"(?:教材|单元|教材单元|讲义|知识点讲义|专题讲义|专题|复习专题|试卷|题目|题库题目|题库|真题|共享材料题组|任务|配图资产|蓝图)\s*不存在"
)

_SOURCE_ERROR_STATUS_MAP: dict[str, int] = {
    "AUTH_MISSING": 401,
    "AUTH_EXPIRED": 401,
    "CAPTCHA_OR_FORBIDDEN": 403,
    "INVALID_PDF": 400,
    "PROTOCOL_CHANGED": 502,
    "NETWORK_ERROR": 502,
}


def resolve_default_config_path(config_path: Path | str | None = None) -> Path:
    """按参数 > LEARNEASY_CONFIG_PATH 环境变量 > 默认项目配置文件路径解析配置路径。"""
    if config_path is not None:
        return Path(config_path)
    env_cfg = os.environ.get("LEARNEASY_CONFIG_PATH", "").strip()
    if env_cfg:
        return Path(env_cfg)
    if _DEFAULT_SETTINGS_FILE.is_file():
        return _DEFAULT_SETTINGS_FILE
    return Path("configs/settings.yaml")


def resolve_config_path_value(
    raw_path: str,
    config_path: Path,
    *,
    must_exist: bool = False,
) -> Path:
    """统一委托 app.config.resolve_config_relative_path 解析相对或绝对配置路径。"""
    return resolve_config_relative_path(raw_path, config_path, must_exist=must_exist)


def _resolve_bootstrap_paths(config_path: Path) -> tuple[Path, Path]:
    """在不触发数据库读写的前提下，按 ENV > YAML > 默认模型 解析 db_path 与 secrets_path。"""
    defaults = AppSettings().paths
    yaml_paths: dict[str, Any] = {}
    if config_path.is_file():
        try:
            loaded = yaml.safe_load(config_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and isinstance(loaded.get("paths"), dict):
                yaml_paths = loaded["paths"]
        except Exception:
            yaml_paths = {}

    raw_db = (
        os.environ.get("LEARNEASY_PATHS__DB_PATH", "").strip()
        or str(yaml_paths.get("db_path") or "").strip()
        or defaults.db_path
    )
    raw_secrets = (
        os.environ.get("LEARNEASY_PATHS__SECRETS_PATH", "").strip()
        or str(yaml_paths.get("secrets_path") or "").strip()
        or defaults.secrets_path
    )
    db_path = resolve_config_relative_path(raw_db, config_path, must_exist=False)
    secrets_path = resolve_config_relative_path(raw_secrets, config_path, must_exist=False)
    return db_path, secrets_path


@dataclass
class AppContainer:
    """LearnEasy 全链路核心业务单例装配容器。"""

    config_path: Path
    config_loader: ConfigLoader
    secrets_store: SecretsStore
    db: DatabaseManager
    tianjin_registry: TianjinRegistry
    llm_router: LLMRouter
    task_manager: TaskManager
    zxx_source: ZxxPlatformSource
    local_pdf_source: LocalPdfSource
    toc_extractor: TocExtractor
    vlm_page_parser: VlmPageImageParser
    hybrid_parser: HybridUnitParser
    knowledge_engine: KnowledgeEngine
    diagram_manager: DiagramManager
    spec_generator: SpecGenerator
    scope_planner: ScopePlanner
    question_generator: QuestionGenerator
    exam_auditor: ExamAuditor
    exam_editor: ExamEditor
    document_exporter: DocumentExporter
    ocr_page_parser: LocalOcrHttpParser
    configured_image_parser: ConfiguredImageParser
    question_bank: QuestionBankService
    pdf_crop_manager: PdfCropManager
    plot_engine: PlotEngine
    zxx_browser_login: ZxxBrowserLoginManager

    @classmethod
    def from_config(
        cls,
        config_path: Path | str | None = None,
        *,
        llm_http_client: httpx.AsyncClient | None = None,
        zxx_http_client: httpx.AsyncClient | None = None,
        ocr_http_client: httpx.AsyncClient | None = None,
    ) -> AppContainer:
        """按配置优先级构建并装配全量核心单例（零硬编码）。"""
        resolved_cfg = resolve_default_config_path(config_path)
        db_path, secrets_path = _resolve_bootstrap_paths(resolved_cfg)

        db = DatabaseManager(db_path)
        secrets_store = SecretsStore(secrets_path)
        install_secret_masking_handlers(secrets_store)

        config_loader = ConfigLoader(resolved_cfg, db, secrets_store)
        settings = config_loader.load()

        tianjin_dir = resolve_config_path_value(
            settings.paths.tianjin_config_dir, resolved_cfg, must_exist=True
        )
        tianjin_registry = TianjinRegistry(
            tianjin_dir / "textbook_versions.yaml",
            tianjin_dir / "exam_blueprints.yaml",
            db,
        )

        llm_router = LLMRouter(config_loader, http_client=llm_http_client)
        task_manager = TaskManager(db)
        zxx_source = ZxxPlatformSource(
            config_loader, db, tianjin_registry, http_client=zxx_http_client
        )
        zxx_browser_login = ZxxBrowserLoginManager(config_loader)
        local_pdf_source = LocalPdfSource(config_loader, db)
        toc_extractor = TocExtractor(config_loader, db, llm_router)
        vlm_page_parser = VlmPageImageParser(llm_router)
        ocr_page_parser = LocalOcrHttpParser(config_loader, http_client=ocr_http_client)
        configured_image_parser = ConfiguredImageParser(
            config_loader, vlm_page_parser, ocr_page_parser
        )
        hybrid_parser = HybridUnitParser(config_loader, db, configured_image_parser)
        knowledge_engine = KnowledgeEngine(db, llm_router)
        diagram_manager = DiagramManager(config_loader, db)
        question_bank = QuestionBankService(db, config_loader)
        pdf_crop_manager = PdfCropManager(config_loader, db)
        plot_engine = PlotEngine(config_loader, db)
        spec_generator = SpecGenerator(db, llm_router, knowledge_engine)
        scope_planner = ScopePlanner(
            db,
            hybrid_parser,
            knowledge_engine,
            task_manager,
            spec_generator=spec_generator,
        )
        question_generator = QuestionGenerator(
            db,
            llm_router,
            knowledge_engine,
            diagram_manager,
            scope_planner=scope_planner,
            bank_service=question_bank,
        )
        exam_auditor = ExamAuditor(db, llm_router, scope_planner=scope_planner)
        exam_editor = ExamEditor(
            db,
            llm_router,
            knowledge_engine,
            diagram_manager,
            scope_planner=scope_planner,
        )
        document_exporter = DocumentExporter(config_loader, db)

        return cls(
            config_path=resolved_cfg,
            config_loader=config_loader,
            secrets_store=secrets_store,
            db=db,
            tianjin_registry=tianjin_registry,
            llm_router=llm_router,
            task_manager=task_manager,
            zxx_source=zxx_source,
            local_pdf_source=local_pdf_source,
            toc_extractor=toc_extractor,
            vlm_page_parser=vlm_page_parser,
            hybrid_parser=hybrid_parser,
            knowledge_engine=knowledge_engine,
            diagram_manager=diagram_manager,
            spec_generator=spec_generator,
            scope_planner=scope_planner,
            question_generator=question_generator,
            exam_auditor=exam_auditor,
            exam_editor=exam_editor,
            document_exporter=document_exporter,
            ocr_page_parser=ocr_page_parser,
            configured_image_parser=configured_image_parser,
            question_bank=question_bank,
            pdf_crop_manager=pdf_crop_manager,
            plot_engine=plot_engine,
            zxx_browser_login=zxx_browser_login,
        )

    def register_all_task_handlers(self) -> None:
        """向 TaskManager 注册全系统 5 大核心异步任务处理器及内部子阶段处理器。"""

        async def _handle_unit_parse(
            ctx: TaskContext, payload: dict[str, Any]
        ) -> dict[str, Any]:
            unit_id = str(payload.get("unit_id") or "").strip()
            force_reparse = bool(payload.get("force_reparse", False))
            return await self.hybrid_parser.parse_unit(
                unit_id, force_reparse=force_reparse, task_ctx=ctx
            )

        async def _handle_knowledge_generate(
            ctx: TaskContext, payload: dict[str, Any]
        ) -> dict[str, Any]:
            unit_id = str(payload.get("unit_id") or "").strip()
            granularity = str(payload.get("granularity") or "unit").strip()
            ctx.raise_if_cancelled()
            ctx.update_progress(
                0,
                1,
                f"正在提炼并生成知识点讲义（粒度：{granularity}）",
                stage_name="knowledge_generate",
                checkpoint={"unit_id": unit_id, "granularity": granularity},
            )
            guide = await self.knowledge_engine.generate_guide(
                unit_id, granularity=granularity  # type: ignore[arg-type]
            )
            token_delta: dict[str, int] | None = None
            raw_usage = guide.get("token_usage")
            if isinstance(raw_usage, dict):
                prompt = int(raw_usage.get("prompt_tokens") or 0)
                completion = int(raw_usage.get("completion_tokens") or 0)
                total = int(raw_usage.get("total_tokens") or 0)
                if prompt > 0 or completion > 0 or total > 0:
                    token_delta = {
                        "prompt_tokens": prompt,
                        "completion_tokens": completion,
                        "total_tokens": total,
                    }
            ctx.update_progress(
                1,
                1,
                "知识点讲义生成完成",
                stage_name="knowledge_generate",
                checkpoint={"unit_id": unit_id, "guide_id": guide["id"]},
                token_delta=token_delta,
            )
            return guide

        async def _handle_exam_generate(
            ctx: TaskContext, payload: dict[str, Any]
        ) -> dict[str, Any]:
            exam_id = str(payload.get("exam_id") or "").strip()
            raw_mix = payload.get("bank_mix")
            bank_mix = (
                BankMixOptions.model_validate(raw_mix)
                if raw_mix is not None
                else None
            )
            return await self.question_generator.generate_exam_questions(
                exam_id, task_ctx=ctx, bank_mix=bank_mix
            )

        async def _handle_exam_audit(
            ctx: TaskContext, payload: dict[str, Any]
        ) -> dict[str, Any]:
            exam_id = str(payload.get("exam_id") or "").strip()
            return await self.exam_auditor.audit_exam(exam_id, task_ctx=ctx)

        self.task_manager.register_handler("unit_parse", _handle_unit_parse)
        self.task_manager.register_handler("knowledge_generate", _handle_knowledge_generate)
        self.scope_planner.register_task_handlers(self.spec_generator)
        self.task_manager.register_handler("exam_generate", _handle_exam_generate)
        self.task_manager.register_handler("exam_audit", _handle_exam_audit)


def get_container(request: Request) -> AppContainer:
    """FastAPI 路由依赖：提取应用生命周期中装配的 AppContainer 单例。"""
    container: AppContainer | None = getattr(request.app.state, "container", None)
    if container is None:
        raise RuntimeError("应用依赖容器 AppContainer 尚未初始化")
    return container


def serialize_model_data(data: Any) -> Any:
    """递归将含 Pydantic BaseModel 的业务字典转换为纯 JSON 可序列化结构。"""
    if isinstance(data, BaseModel):
        return data.model_dump(mode="json")
    if isinstance(data, list):
        return [serialize_model_data(item) for item in data]
    if isinstance(data, dict):
        return {k: serialize_model_data(v) for k, v in data.items()}
    return data


def serialize_task_record(record: TaskRecord) -> dict[str, Any]:
    """将 TaskRecord 序列化为包含进度百分比与结果的 API 响应字典。"""
    payload = record.model_dump(mode="json")
    payload["progress_percent"] = record.progress_percent
    payload["result"] = record.result
    return payload


def build_artifact_response(artifact: ExportArtifact) -> FileResponse:
    """将 ExportArtifact 构造为带规范 MIME 与 Content-Disposition 的文件响应。"""
    return FileResponse(
        path=str(artifact.file_path),
        media_type=artifact.media_type,
        filename=artifact.download_name,
    )


def _error_response(
    status_code: int,
    code: str,
    message: str,
    **extra: Any,
) -> JSONResponse:
    """构造统一结构化中文 JSON 错误响应。"""
    body: dict[str, Any] = {
        "code": code,
        "message": message,
        "detail": message,
        **extra,
    }
    return JSONResponse(status_code=status_code, content=body)


_HTTP_STATUS_CODE_MAP: dict[int, str] = {
    400: "BAD_REQUEST",
    401: "UNAUTHORIZED",
    403: "FORBIDDEN",
    404: "NOT_FOUND",
    405: "METHOD_NOT_ALLOWED",
    409: "CONFLICT",
    422: "VALIDATION_ERROR",
}


def register_exception_handlers(app: FastAPI) -> None:
    """注册全局业务异常与 HTTP 异常映射，统一输出结构化中文错误并在 404 时按需回退前端 SPA。"""

    @app.exception_handler(StarletteHTTPException)
    async def _handle_http_exception(
        request: Request, exc: StarletteHTTPException
    ) -> Response:
        dist_dir: Path | None = getattr(request.app.state, "frontend_dist_dir", None)
        req_path = request.url.path or "/"
        is_api_path = req_path == "/api" or req_path.startswith("/api/")

        if (
            dist_dir is not None
            and exc.status_code == 404
            and request.method in ("GET", "HEAD")
            and not is_api_path
        ):
            clean_rel = req_path.lstrip("/")
            if clean_rel:
                candidate = (dist_dir / clean_rel).resolve()
                if candidate.is_relative_to(dist_dir) and candidate.is_file():
                    return FileResponse(str(candidate))
            index_file = dist_dir / "index.html"
            if index_file.is_file():
                return FileResponse(str(index_file))

        code = _HTTP_STATUS_CODE_MAP.get(exc.status_code, f"HTTP_{exc.status_code}")
        if isinstance(exc.detail, dict):
            message = str(
                exc.detail.get("message") or exc.detail.get("detail") or "请求失败"
            )
            extra = {
                k: v
                for k, v in exc.detail.items()
                if k not in {"code", "message", "detail"}
            }
            return _error_response(
                exc.status_code,
                str(exc.detail.get("code") or code),
                message,
                **extra,
            )

        raw_detail = str(exc.detail or "").strip()
        if exc.status_code == 404 and (not raw_detail or raw_detail == "Not Found"):
            message = "请求的接口或资源不存在"
        elif exc.status_code == 405 and (
            not raw_detail or raw_detail == "Method Not Allowed"
        ):
            message = "请求方法不被支持"
        else:
            message = raw_detail or "请求处理失败"
        return _error_response(exc.status_code, code, message)

    @app.exception_handler(SourceAccessError)
    async def _handle_source_access_error(
        _request: Request, exc: SourceAccessError
    ) -> JSONResponse:
        status_code = _SOURCE_ERROR_STATUS_MAP.get(exc.code, 502)
        return _error_response(
            status_code,
            exc.code,
            exc.message,
            preview_url=exc.preview_url,
            fallback_hint=exc.fallback_hint,
        )

    @app.exception_handler(UnitNotParsedError)
    async def _handle_unit_not_parsed(
        _request: Request, exc: UnitNotParsedError
    ) -> JSONResponse:
        return _error_response(400, "UNIT_NOT_PARSED", str(exc))

    @app.exception_handler(SpecValidationError)
    async def _handle_spec_validation(
        _request: Request, exc: SpecValidationError
    ) -> JSONResponse:
        return _error_response(422, "SPEC_VALIDATION_ERROR", str(exc))

    @app.exception_handler(SVGSanitizationError)
    async def _handle_svg_sanitization(
        _request: Request, exc: SVGSanitizationError
    ) -> JSONResponse:
        return _error_response(400, "SVG_SANITIZATION_ERROR", str(exc))

    # PlotSandboxError 继承自 ValueError，必须注册在 ValueError 之前避免被抢占
    @app.exception_handler(PlotSandboxError)
    async def _handle_plot_sandbox_error(
        _request: Request, exc: PlotSandboxError
    ) -> JSONResponse:
        return _error_response(400, "PLOT_SANDBOX_ERROR", str(exc))

    @app.exception_handler(OcrPluginError)
    async def _handle_ocr_plugin_error(
        _request: Request, exc: OcrPluginError
    ) -> JSONResponse:
        msg = str(exc)
        status_code = 400 if "未配置" in msg else 502
        return _error_response(status_code, "OCR_PLUGIN_ERROR", msg)

    @app.exception_handler(BrowserLoginError)
    async def _handle_browser_login_error(
        _request: Request, exc: BrowserLoginError
    ) -> JSONResponse:
        return _error_response(400, "BROWSER_LOGIN_ERROR", str(exc))

    @app.exception_handler(LLMConfigError)
    async def _handle_llm_config_error(
        _request: Request, exc: LLMConfigError
    ) -> JSONResponse:
        return _error_response(400, "LLM_CONFIG_ERROR", str(exc))

    @app.exception_handler(LLMRequestError)
    async def _handle_llm_request_error(
        _request: Request, exc: LLMRequestError
    ) -> JSONResponse:
        return _error_response(502, "LLM_REQUEST_ERROR", str(exc))

    @app.exception_handler(JSONRepairError)
    async def _handle_json_repair_error(
        _request: Request, exc: JSONRepairError
    ) -> JSONResponse:
        return _error_response(502, "LLM_JSON_PARSE_ERROR", str(exc))

    @app.exception_handler(ExporterError)
    async def _handle_exporter_error(
        _request: Request, exc: ExporterError
    ) -> JSONResponse:
        msg = str(exc)
        if "不存在" in msg:
            status_code = 404
            code = "NOT_FOUND"
        elif "不支持" in msg:
            status_code = 400
            code = "EXPORTER_INVALID_ARGUMENT"
        else:
            status_code = 422
            code = "EXPORTER_ERROR"
        return _error_response(status_code, code, msg)

    @app.exception_handler(FileNotFoundError)
    async def _handle_file_not_found(
        _request: Request, exc: FileNotFoundError
    ) -> JSONResponse:
        return _error_response(404, "NOT_FOUND", str(exc))

    @app.exception_handler(KeyError)
    async def _handle_key_error(_request: Request, exc: KeyError) -> JSONResponse:
        msg = exc.args[0] if exc.args else str(exc)
        return _error_response(404, "NOT_FOUND", str(msg))

    @app.exception_handler(ValueError)
    async def _handle_value_error(_request: Request, exc: ValueError) -> JSONResponse:
        msg = str(exc)
        if _NOT_FOUND_PATTERN.search(msg):
            return _error_response(404, "NOT_FOUND", msg)
        return _error_response(400, "BAD_REQUEST", msg)

    @app.exception_handler(RequestValidationError)
    async def _handle_request_validation(
        _request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        errors = exc.errors()
        summary = "；".join(
            f"{'.'.join(str(loc) for loc in err.get('loc', ()))}: {err.get('msg', '参数非法')}"
            for err in errors[:5]
        )
        return JSONResponse(
            status_code=422,
            content={
                "code": "VALIDATION_ERROR",
                "message": f"请求参数校验失败: {summary}",
                "detail": jsonable_encoder(errors),
            },
        )


def list_dict_response(items: list[Any]) -> dict[str, Any]:
    """统一列表接口响应包装。"""
    return {"items": items, "total": len(items)}
