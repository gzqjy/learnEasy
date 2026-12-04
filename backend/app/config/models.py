"""配置系统 Pydantic v2 数据模型定义。"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, field_validator


def _coerce_none_to_empty_str(value: object) -> str:
    """将配置中的 None 安全转换为空字符串，防止 YAML 空值导致校验失败。"""
    if value is None:
        return ""
    return str(value)


class ServerConfig(BaseModel):
    """Web 服务监听配置（仅含基础安全回退值）。"""

    model_config = ConfigDict(extra="ignore")

    host: str = "127.0.0.1"
    port: int = 8000

    @field_validator("host", mode="before")
    @classmethod
    def _normalize_host(cls, value: object) -> str:
        return _coerce_none_to_empty_str(value) or "127.0.0.1"

    @field_validator("port")
    @classmethod
    def _validate_port(cls, value: int) -> int:
        if value < 1 or value > 65535:
            raise ValueError("服务端口必须在 1 至 65535 之间")
        return value


class PathsConfig(BaseModel):
    """本地数据、数据库、凭据与导出目录路径配置。"""

    model_config = ConfigDict(extra="ignore")

    data_dir: str = "./data"
    db_path: str = "./data/learneasy.db"
    secrets_path: str = "./data/secrets.json"
    tianjin_config_dir: str = "./configs/tianjin"
    local_import_dir: str = "./data/local_imports"
    export_dir: str = "./data/exports"

    @field_validator(
        "data_dir",
        "db_path",
        "secrets_path",
        "tianjin_config_dir",
        "local_import_dir",
        "export_dir",
        mode="before",
    )
    @classmethod
    def _normalize_path_str(cls, value: object) -> str:
        return _coerce_none_to_empty_str(value)


class ToolsConfig(BaseModel):
    """外部导出工具链（Pandoc 与 Chrome）可执行路径配置。"""

    model_config = ConfigDict(extra="ignore")

    pandoc_bin: str = "auto"
    chrome_bin: str = "auto"

    @field_validator("pandoc_bin", "chrome_bin", mode="before")
    @classmethod
    def _normalize_bin(cls, value: object) -> str:
        return _coerce_none_to_empty_str(value) or "auto"


class ZxxPlatformConfig(BaseModel):
    """国家中小学智慧教育平台现行目录模板与合规凭据配置（绝不在源码中硬编码端点或密钥）。"""

    model_config = ConfigDict(extra="ignore")

    version_url: str = ""
    catalog_base_url: str = ""
    detail_url_template: str = ""
    pdf_url_template: str = ""
    preview_url_template: str = ""
    timeout_seconds: float | None = None
    user_agent: str = ""
    # 敏感凭据字段：仅由环境变量或 0600 secrets.json 注入，绝不入库明文 SQLite
    cookie: str = ""
    x_nd_auth: str = ""
    access_token: str = ""
    mac_key: str = ""

    @field_validator(
        "version_url",
        "catalog_base_url",
        "detail_url_template",
        "pdf_url_template",
        "preview_url_template",
        "user_agent",
        "cookie",
        "x_nd_auth",
        "access_token",
        "mac_key",
        mode="before",
    )
    @classmethod
    def _normalize_str_fields(cls, value: object) -> str:
        return _coerce_none_to_empty_str(value)


class ParserConfig(BaseModel):
    """PDF 目录识别与文本/视觉混合解析阈值配置（具体阈值由配置文件或环境变量提供）。"""

    model_config = ConfigDict(extra="ignore")

    toc_scan_pages: int | None = None
    render_dpi: int | None = None
    min_text_chars_per_page: int | None = None
    max_image_coverage_ratio: float | None = None


class LLMRoleConfig(BaseModel):
    """单个 OpenAI 兼容模型角色配置槽位。"""

    model_config = ConfigDict(extra="ignore")

    base_url: str = ""
    api_key: str = ""
    model: str = ""
    timeout_seconds: float | None = None
    max_retries: int | None = None
    temperature: float | None = None
    max_concurrency: int | None = None

    @field_validator("base_url", "api_key", "model", mode="before")
    @classmethod
    def _normalize_str_fields(cls, value: object) -> str:
        return _coerce_none_to_empty_str(value)


class LLMConfig(BaseModel):
    """四槽位大模型路由配置（default 为公共基础回退槽位）。"""

    model_config = ConfigDict(extra="ignore")

    default: LLMRoleConfig = Field(default_factory=LLMRoleConfig)
    vision: LLMRoleConfig = Field(default_factory=LLMRoleConfig)
    generation: LLMRoleConfig = Field(default_factory=LLMRoleConfig)
    verification: LLMRoleConfig = Field(default_factory=LLMRoleConfig)


class ExportConfig(BaseModel):
    """PDF / Word / Markdown 导出排版与离线资源配置。"""

    model_config = ConfigDict(extra="ignore")

    blank_lines_short_answer: int | None = None
    blank_lines_essay: int | None = None
    chrome_timeout_seconds: int | None = None
    katex_asset_dir: str = ""
    reference_docx_path: str = ""

    @field_validator("katex_asset_dir", "reference_docx_path", mode="before")
    @classmethod
    def _normalize_export_paths(cls, value: object) -> str:
        return _coerce_none_to_empty_str(value)


class AppSettings(BaseModel):
    """LearnEasy 全局配置聚合根模型。"""

    model_config = ConfigDict(extra="ignore")

    server: ServerConfig = Field(default_factory=ServerConfig)
    paths: PathsConfig = Field(default_factory=PathsConfig)
    tools: ToolsConfig = Field(default_factory=ToolsConfig)
    zxx_platform: ZxxPlatformConfig = Field(default_factory=ZxxPlatformConfig)
    parser: ParserConfig = Field(default_factory=ParserConfig)
    llm: LLMConfig = Field(default_factory=LLMConfig)
    export: ExportConfig = Field(default_factory=ExportConfig)
    locked_fields: set[str] = Field(default_factory=set)

    def is_locked(self, field_path: str) -> bool:
        """判断指定配置路径当前是否被环境变量覆写锁定。"""
        return field_path in self.locked_fields
