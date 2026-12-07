"""LearnEasy v2 统一配置模型与加载器（YAML 基线 + DB 覆写 + 0600 密钥库 + 环境变量）。"""

from __future__ import annotations

import json
import os
import platform
import shutil
import sys
import threading
from pathlib import Path
from typing import Any, Callable, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

from app.core.secrets import SecretsStore

_REPO_ROOT = Path(__file__).resolve().parents[3]


def is_frozen_bundle() -> bool:
    return bool(getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"))


_PYI_LIB_ENV_VARS: tuple[str, ...] = (
    "LD_LIBRARY_PATH",
    "DYLD_LIBRARY_PATH",
    "DYLD_FALLBACK_LIBRARY_PATH",
    "LIBPATH",
)


def _is_path_within(candidate: str, root: Path) -> bool:
    """判断环境变量路径段是否指向 PyInstaller _MEIPASS 目录或其子目录。"""
    raw = (candidate or "").strip()
    if not raw:
        return False
    try:
        resolved = Path(raw).expanduser().resolve()
        return resolved == root or resolved.is_relative_to(root)
    except (OSError, ValueError):
        return False


def build_clean_subprocess_env(
    extra_env: dict[str, str] | None = None,
    *,
    base_env: dict[str, str] | None = None,
) -> dict[str, str]:
    """构造外部系统命令专用干净环境变量，剥离 PyInstaller 冻结包注入的动态库路径。

    解决 Linux/macOS PyInstaller 独立包中 LD_LIBRARY_PATH=/opt/learneasy/_internal 污染
    google-chrome / bash / openssl / ollama / nvidia-smi 等外部二进制引发 glibc 冲突的问题。
    """
    env = dict(os.environ if base_env is None else base_env)

    # 1. 优先遵循 PyInstaller 官方约定：若存在 *_ORIG 则精确恢复启动前原值
    for var_name in _PYI_LIB_ENV_VARS:
        orig_key = f"{var_name}_ORIG"
        if orig_key in env:
            orig_val = env.pop(orig_key)
            if orig_val:
                env[var_name] = orig_val
            else:
                env.pop(var_name, None)

    # 2. 若未提供 *_ORIG 且处于冻结态，按 _MEIPASS 精准过滤剔除捆绑库目录，保留用户其他路径
    if is_frozen_bundle():
        meipass_raw = getattr(sys, "_MEIPASS", None)
        if meipass_raw:
            meipass_root = Path(str(meipass_raw)).expanduser().resolve()
            for var_name in (*_PYI_LIB_ENV_VARS, "PYTHONPATH", "QT_PLUGIN_PATH"):
                current_val = env.get(var_name)
                if not current_val:
                    continue
                kept = [
                    seg
                    for seg in current_val.split(os.pathsep)
                    if seg and not _is_path_within(seg, meipass_root)
                ]
                if kept:
                    env[var_name] = os.pathsep.join(kept)
                else:
                    env.pop(var_name, None)

            pyhome = env.get("PYTHONHOME")
            if pyhome and _is_path_within(pyhome, meipass_root):
                env.pop("PYTHONHOME", None)

    # 3. 剥离内部桌面打印桥令牌，防止泄露给第三方外部子进程（如 ollama / chrome / openssl）
    env.pop("LEARNEASY_ELECTRON_PRINT_TOKEN", None)

    if extra_env:
        env.update(extra_env)
    return env


def get_bundle_root() -> Path:
    if is_frozen_bundle():
        return Path(getattr(sys, "_MEIPASS")).resolve()
    return _REPO_ROOT


def get_user_data_dir() -> Path:
    env_dir = os.environ.get("LEARNEASY_DATA_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser().resolve()
    sys_name = platform.system().lower()
    if sys_name == "darwin":
        return (Path.home() / "Library" / "Application Support" / "LearnEasy").resolve()
    if sys_name == "windows":
        appdata = os.environ.get("APPDATA", "").strip()
        base = Path(appdata) if appdata else (Path.home() / "AppData" / "Roaming")
        return (base / "LearnEasy").resolve()
    xdg = os.environ.get("XDG_DATA_HOME", "").strip()
    base = Path(xdg) if xdg else (Path.home() / ".local" / "share")
    return (base / "LearnEasy").resolve()


_DEFAULT_CONFIG_PATH = get_bundle_root() / "configs" / "settings.yaml"

QrMode = Literal["lan_web", "offline_text", "both"]


class ServerConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")

    host: str = "0.0.0.0"
    port: int = 8765
    public_base_url: str = ""


class PathsConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")

    data_dir: str = "./data"
    db_path: str = "./data/learneasy_v2.db"
    secrets_path: str = "./data/secrets.json"
    uploads_dir: str = "./data/uploads"
    exports_dir: str = "./data/exports"
    katex_dir: str = "./backend/app/infra/katex"


class ToolsConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")

    chrome_bin: str = "auto"
    chrome_timeout_seconds: int = 45


class QrConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")

    default_mode: QrMode = "lan_web"


class ParserConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")

    toc_scan_pages: int = 12
    render_dpi: int = 115
    min_text_chars_per_page: int = 80
    max_image_coverage_ratio: float = 0.55
    sufficient_text_chars_override: int = 180


class ZxxPlatformConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")

    version_url: str = "https://s-file-1.ykt.cbern.com.cn/zxx/ndrs/resources/tch_material/version/data_version.json"
    catalog_base_url: str = "https://s-file-1.ykt.cbern.com.cn/zxx/ndrs/resources/tch_material/part"
    detail_url_template: str = "https://s-file-1.ykt.cbern.com.cn/zxx/ndrv2/resources/tch_material/details/{content_id}.json"
    pdf_url_template: str = ""
    preview_url_template: str = "https://basic.smartedu.cn/tchMaterial/detail?contentType=assets_document&contentId={content_id}&catalogType=tchMaterial&subCatalog=tchMaterial"
    login_url: str = "https://basic.smartedu.cn/tchMaterial"
    browser_profile_dir: str = "./data/zxx_browser_profile"
    browser_login_timeout_seconds: float = 180.0
    browser_login_poll_interval_seconds: float = 1.5
    timeout_seconds: float = 30.0
    user_agent: str = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    cookie: str = ""
    x_nd_auth: str = ""
    access_token: str = ""
    mac_key: str = ""


class AppConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")

    server: ServerConfig = Field(default_factory=ServerConfig)
    paths: PathsConfig = Field(default_factory=PathsConfig)
    tools: ToolsConfig = Field(default_factory=ToolsConfig)
    qr: QrConfig = Field(default_factory=QrConfig)
    parser: ParserConfig = Field(default_factory=ParserConfig)
    zxx_platform: ZxxPlatformConfig = Field(default_factory=ZxxPlatformConfig)
    locked_fields: set[str] = Field(default_factory=set)


def _infer_project_root(config_path: Path) -> Path:
    resolved = config_path.expanduser().resolve()
    if resolved.parent.name == "configs":
        return resolved.parent.parent
    return get_bundle_root()


def resolve_config_relative_path(
    raw_path: str | Path,
    config_path: Path | str | None = None,
    *,
    must_exist: bool = False,
) -> Path:
    """将配置中的相对路径稳定解析为绝对路径（冻结桌面版或配置 LEARNEASY_DATA_DIR 时自动将 ./data 映射至系统用户目录）。"""
    raw_str = str(raw_path or "").strip()
    p = Path(raw_str).expanduser()
    if p.is_absolute():
        resolved = p.resolve()
    else:
        norm_rel = raw_str.replace("\\", "/").lstrip("./")
        use_user_data = bool(os.environ.get("LEARNEASY_DATA_DIR", "").strip()) or is_frozen_bundle()
        if use_user_data and (norm_rel == "data" or norm_rel.startswith("data/")):
            sub = norm_rel[5:] if norm_rel.startswith("data/") else ""
            data_root = get_user_data_dir()
            resolved = (data_root / sub).resolve() if sub else data_root
        else:
            base = _infer_project_root(Path(config_path)) if config_path else get_bundle_root()
            resolved = (base / p).resolve()
    if must_exist and not resolved.exists():
        raise FileNotFoundError(f"路径不存在: {resolved}")
    return resolved


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(merged.get(k), dict):
            merged[k] = _deep_merge(merged[k], v)
        elif v is not None:
            merged[k] = v
    return merged


def _extract_env_overrides() -> dict[str, Any]:
    """解析 LEARNEASY_<SECTION>__<FIELD> 环境变量覆写。"""
    overrides: dict[str, Any] = {}
    prefix = "LEARNEASY_"
    for env_key, raw_val in os.environ.items():
        if not env_key.startswith(prefix):
            continue
        rest = env_key[len(prefix):]
        if "__" not in rest:
            continue
        parts = [p.strip().lower() for p in rest.split("__") if p.strip()]
        if len(parts) < 2:
            continue
        cursor = overrides
        for part in parts[:-1]:
            if not isinstance(cursor.get(part), dict):
                cursor[part] = {}
            cursor = cursor[part]
        cursor[parts[-1]] = raw_val
    return overrides


def _collect_dotted_keys(mapping: dict[str, Any], prefix: str = "") -> set[str]:
    keys: set[str] = set()
    for k, v in mapping.items():
        full = f"{prefix}.{k}" if prefix else str(k)
        if isinstance(v, dict):
            keys.update(_collect_dotted_keys(v, full))
        else:
            keys.add(full)
    return keys


class ConfigLoader:
    """线程安全的配置加载器，合并 YAML、SQLite 持久化设置、0600 密钥库与环境变量。"""

    def __init__(
        self,
        config_path: Path | str | None = None,
        db_overrides_getter: Callable[[], dict[str, Any]] | None = None,
    ) -> None:
        env_cfg = os.environ.get("LEARNEASY_CONFIG_PATH", "").strip()
        if config_path is not None:
            self.config_path = Path(config_path).expanduser().resolve()
        elif env_cfg:
            self.config_path = Path(env_cfg).expanduser().resolve()
        else:
            self.config_path = _DEFAULT_CONFIG_PATH.resolve()

        self._lock = threading.RLock()
        self._db_overrides_getter = db_overrides_getter
        initial = self._load_yaml_and_env()
        secrets_path = resolve_config_relative_path(initial.paths.secrets_path, self.config_path)
        self.secrets_store = SecretsStore(secrets_path)

    def bind_db_overrides(self, getter: Callable[[], dict[str, Any]]) -> None:
        with self._lock:
            self._db_overrides_getter = getter

    def _load_yaml_raw(self) -> dict[str, Any]:
        if not self.config_path.is_file():
            return {}
        try:
            loaded = yaml.safe_load(self.config_path.read_text(encoding="utf-8"))
            return loaded if isinstance(loaded, dict) else {}
        except Exception:
            return {}

    def _load_yaml_and_env(self) -> AppConfig:
        raw = self._load_yaml_raw()
        env_ov = _extract_env_overrides()
        merged = _deep_merge(raw, env_ov)
        return AppConfig.model_validate(merged)

    def load(self) -> AppConfig:
        with self._lock:
            merged = self._load_yaml_raw()
            if self._db_overrides_getter is not None:
                try:
                    db_ov = self._db_overrides_getter() or {}
                    if isinstance(db_ov, dict):
                        merged = _deep_merge(merged, db_ov)
                except Exception:
                    pass
            # 合并 0600 凭据库中的 zxx 凭据
            try:
                secrets = self.secrets_store.load()
                zxx_sec: dict[str, str] = {}
                for field_name in ("cookie", "x_nd_auth", "access_token", "mac_key"):
                    val = secrets.get(f"zxx_platform.{field_name}") or secrets.get(f"zxx.{field_name}")
                    if val:
                        zxx_sec[field_name] = val
                if zxx_sec:
                    merged = _deep_merge(merged, {"zxx_platform": zxx_sec})
            except Exception:
                pass
            env_ov = _extract_env_overrides()
            merged = _deep_merge(merged, env_ov)
            merged["locked_fields"] = _collect_dotted_keys(env_ov)
            return AppConfig.model_validate(merged)

    def resolve_path(self, raw_path: str | Path) -> Path:
        return resolve_config_relative_path(raw_path, self.config_path)

    @staticmethod
    def resolve_tool_binary(configured: str, candidates: list[str] | tuple[str, ...]) -> str | None:
        cleaned = (configured or "").strip()
        if cleaned and cleaned.lower() != "auto":
            p = Path(cleaned).expanduser()
            if p.is_file() and os.access(p, os.X_OK):
                return str(p.resolve())
            found = shutil.which(cleaned)
            return found
        for cand in candidates:
            found = shutil.which(cand)
            if found:
                return found
        return None
