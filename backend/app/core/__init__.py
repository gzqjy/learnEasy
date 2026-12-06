"""LearnEasy v2 核心基础设施包。"""

from app.core.config import AppConfig, ConfigLoader, resolve_config_relative_path
from app.core.database import DatabaseManager
from app.core.json_repair import JSONRepairError, parse_structured_json
from app.core.network import detect_lan_ip, resolve_mobile_base_url
from app.core.secrets import SecretsStore, install_secret_masking_handlers

__all__ = [
    "AppConfig",
    "ConfigLoader",
    "DatabaseManager",
    "JSONRepairError",
    "SecretsStore",
    "detect_lan_ip",
    "install_secret_masking_handlers",
    "parse_structured_json",
    "resolve_config_relative_path",
    "resolve_mobile_base_url",
]
