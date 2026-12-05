"""四级配置加载器：ENV > Web 持久化层 (SQLite + 0600 secrets.json) > YAML > 基础安全回退。"""

from __future__ import annotations

import copy
import json
import os
import shutil
from pathlib import Path
from typing import Any, get_args, get_origin

import yaml
from pydantic import BaseModel

from app.config.models import AppSettings
from app.config.secrets_store import SecretsStore
from app.db.connection import DatabaseManager

# 敏感配置规范路径集合：无论何种途径写入，均绝不进入明文 SQLite 表
_SECRET_CANONICAL_PATHS: frozenset[str] = frozenset(
    {
        "llm.default.api_key",
        "llm.vision.api_key",
        "llm.generation.api_key",
        "llm.verification.api_key",
        "zxx_platform.cookie",
        "zxx_platform.x_nd_auth",
        "zxx_platform.access_token",
        "zxx_platform.mac_key",
        "parser.ocr.api_token",
    }
)

# 兼容简写键名别名映射到 AppSettings 规范字段路径
_PATH_ALIASES: dict[str, str] = {
    "zxx.cookie": "zxx_platform.cookie",
    "zxx.x_nd_auth": "zxx_platform.x_nd_auth",
    "zxx.access_token": "zxx_platform.access_token",
    "zxx.mac_key": "zxx_platform.mac_key",
}


def _collect_leaf_paths(model_cls: type[BaseModel], prefix: str = "") -> set[str]:
    """从 Pydantic 模型定义自动递归收集全部合法叶子字段路径，保持单一事实源。"""
    paths: set[str] = set()
    for field_name, field_info in model_cls.model_fields.items():
        if prefix == "" and field_name == "locked_fields":
            continue
        full_path = f"{prefix}.{field_name}" if prefix else field_name
        annotation = field_info.annotation
        # 兼容 Optional / Union 包装提取内层类型
        sub_model: type[BaseModel] | None = None
        if isinstance(annotation, type) and issubclass(annotation, BaseModel):
            sub_model = annotation
        else:
            origin = get_origin(annotation)
            if origin is not None:
                for arg in get_args(annotation):
                    if isinstance(arg, type) and issubclass(arg, BaseModel):
                        sub_model = arg
                        break

        if sub_model is not None:
            paths.update(_collect_leaf_paths(sub_model, full_path))
        else:
            paths.add(full_path)
    return paths


_KNOWN_LEAF_PATHS: frozenset[str] = frozenset(_collect_leaf_paths(AppSettings))
_REPO_ROOT = Path(__file__).resolve().parents[3]


def resolve_config_relative_path(
    raw_path: str,
    config_path: Path | str | None = None,
    *,
    must_exist: bool = False,
) -> Path:
    """统一解析配置中的相对/绝对路径，确保无论从项目根目录或子目录启动基准一致。"""
    candidate = Path(raw_path).expanduser()
    if candidate.is_absolute():
        return candidate.resolve()

    project_base: Path | None = None
    if config_path is not None:
        cfg_abs = Path(config_path).expanduser().resolve()
        if cfg_abs.parent.name == "configs" and (cfg_abs.parent.parent / "configs").is_dir():
            # 仓库 configs/settings.yaml 中的相对路径统一锚定到仓库根目录
            project_base = cfg_abs.parent.parent
        elif cfg_abs.is_file() or (
            cfg_abs.parent != Path.cwd().resolve()
            and Path.cwd().resolve() == (_REPO_ROOT / "backend")
        ):
            project_base = cfg_abs.parent

    if must_exist:
        cwd_resolved = candidate.resolve()
        if cwd_resolved.exists():
            return cwd_resolved
        search_bases: list[Path] = []
        if project_base is not None:
            search_bases.append(project_base)
        if config_path is not None:
            cfg_abs = Path(config_path).expanduser().resolve()
            search_bases.extend([cfg_abs.parent, cfg_abs.parent.parent])
        search_bases.append(_REPO_ROOT)
        for base in search_bases:
            probe = (base / candidate).resolve()
            if probe.exists():
                return probe
        return (project_base / candidate).resolve() if project_base is not None else cwd_resolved

    if project_base is not None:
        return (project_base / candidate).resolve()
    return candidate.resolve()


def _canonicalize_path(dot_path: str) -> str:
    """将别名路径规范化为 AppSettings 内部标准路径。"""
    return _PATH_ALIASES.get(dot_path, dot_path)


def _set_nested_value(target: dict[str, Any], dot_path: str, value: Any) -> None:
    """按点分路径向嵌套字典写入字段值。"""
    parts = dot_path.split(".")
    cursor = target
    for part in parts[:-1]:
        node = cursor.get(part)
        if not isinstance(node, dict):
            node = {}
            cursor[part] = node
        cursor = node
    cursor[parts[-1]] = value


def _get_nested_value(source: dict[str, Any], dot_path: str, default: Any = None) -> Any:
    """按点分路径安全读取嵌套字典字段值。"""
    cursor: Any = source
    for part in dot_path.split("."):
        if not isinstance(cursor, dict) or part not in cursor:
            return default
        cursor = cursor[part]
    return cursor


def _deep_merge(
    base: dict[str, Any], override: dict[str, Any], *, allow_none_override: bool = False
) -> dict[str, Any]:
    """递归深度合并配置字典；YAML 层默认跳过 None，避免模板占位空值抹掉基础回退值。"""
    result = copy.deepcopy(base)
    for key, val in override.items():
        if isinstance(val, dict) and isinstance(result.get(key), dict):
            result[key] = _deep_merge(
                result[key], val, allow_none_override=allow_none_override
            )
        elif allow_none_override or val is not None:
            result[key] = copy.deepcopy(val)
    return result


def _flatten_dict(data: dict[str, Any], prefix: str = "") -> dict[str, Any]:
    """将嵌套字典展平为点分路径到值的映射。"""
    flat: dict[str, Any] = {}
    for key, val in data.items():
        full_key = f"{prefix}.{key}" if prefix else str(key)
        if isinstance(val, dict):
            flat.update(_flatten_dict(val, full_key))
        else:
            flat[full_key] = val
    return flat


class ConfigLoader:
    """四级优先级配置加载与更新器。"""

    def __init__(
        self,
        config_path: Path | str,
        db_manager: DatabaseManager,
        secrets_store: SecretsStore,
    ) -> None:
        self.config_path = Path(config_path)
        self.db_manager = db_manager
        self.secrets_store = secrets_store

    def _load_yaml_layer(self) -> dict[str, Any]:
        """读取配置文件层（Tier 3）。文件不存在返回空字典。"""
        if not self.config_path.exists():
            return {}
        try:
            raw = self.config_path.read_text(encoding="utf-8")
            parsed = yaml.safe_load(raw)
        except Exception as exc:
            raise ValueError(f"解析配置文件 {self.config_path} 失败: {exc}") from exc

        if parsed is None:
            return {}
        if not isinstance(parsed, dict):
            raise ValueError(f"配置文件 {self.config_path} 根节点必须为 YAML 映射对象")
        return parsed

    def _load_db_layer(self) -> dict[str, Any]:
        """读取 SQLite app_settings 持久化层（Tier 2 非敏感项）。"""
        if not self.db_manager.db_path.exists():
            return {}

        merged_db: dict[str, Any] = {}
        with self.db_manager.connect() as conn:
            table_exists = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='app_settings'"
            ).fetchone()
            if not table_exists:
                return {}
            rows = conn.execute("SELECT key, value_json FROM app_settings").fetchall()

        for row in rows:
            raw_key = str(row["key"])
            try:
                value = json.loads(row["value_json"])
            except json.JSONDecodeError as exc:
                raise ValueError(f"SQLite app_settings 配置项 {raw_key} JSON 解析失败: {exc}") from exc

            if isinstance(value, dict):
                for sub_key, sub_val in _flatten_dict(value, raw_key).items():
                    canonical = _canonicalize_path(sub_key)
                    if canonical in _SECRET_CANONICAL_PATHS or canonical not in _KNOWN_LEAF_PATHS:
                        continue
                    _set_nested_value(merged_db, canonical, sub_val)
            else:
                canonical = _canonicalize_path(raw_key)
                if canonical in _SECRET_CANONICAL_PATHS or canonical not in _KNOWN_LEAF_PATHS:
                    continue
                _set_nested_value(merged_db, canonical, value)
        return merged_db

    def _load_secrets_layer(self) -> dict[str, Any]:
        """读取 0600 凭据存储层（Tier 2 敏感凭据项）。"""
        secrets_map = self.secrets_store.load()
        merged_secrets: dict[str, Any] = {}
        for key, value in secrets_map.items():
            canonical = _canonicalize_path(key)
            if canonical in _KNOWN_LEAF_PATHS:
                _set_nested_value(merged_secrets, canonical, value)
        return merged_secrets

    def _load_env_layer(self) -> tuple[dict[str, Any], set[str]]:
        """解析 LEARNEASY_* 嵌套环境变量覆写层（Tier 1），并收集被锁定字段路径。"""
        env_overrides: dict[str, Any] = {}
        locked_fields: set[str] = set()

        for env_key, raw_val in os.environ.items():
            if not env_key.startswith("LEARNEASY_") or raw_val == "":
                continue
            stripped = env_key[len("LEARNEASY_") :]
            if not stripped:
                continue
            parts = [part.lower() for part in stripped.split("__") if part]
            if not parts:
                continue
            candidate_path = _canonicalize_path(".".join(parts))
            if candidate_path not in _KNOWN_LEAF_PATHS:
                # 忽略测试开关（如 LEARNEASY_LIVE_TEST）等非配置项环境变量
                continue
            _set_nested_value(env_overrides, candidate_path, raw_val)
            locked_fields.add(candidate_path)

        return env_overrides, locked_fields

    def load(self) -> AppSettings:
        """按四级优先级合并加载系统配置，返回强类型 AppSettings 实例。"""
        # Tier 4: 基础安全回退默认结构
        merged: dict[str, Any] = AppSettings().model_dump(exclude={"locked_fields"})

        # Tier 3: configs/settings.yaml
        yaml_layer = self._load_yaml_layer()
        merged = _deep_merge(merged, yaml_layer)

        # Tier 2: Web 持久化层（SQLite 非敏感项 + 0600 secrets.json 敏感项）
        db_layer = self._load_db_layer()
        merged = _deep_merge(merged, db_layer, allow_none_override=True)

        secrets_layer = self._load_secrets_layer()
        merged = _deep_merge(merged, secrets_layer)

        # Tier 1: LEARNEASY_* 环境变量覆写并记录锁定集合
        env_layer, locked_fields = self._load_env_layer()
        merged = _deep_merge(merged, env_layer)

        merged["locked_fields"] = locked_fields
        return AppSettings.model_validate(merged)

    def update_web_settings(self, patch: dict[str, Any]) -> AppSettings:
        """持久化 Web 端配置修改：非敏感项入 SQLite，敏感凭据仅写入 0600 secrets.json。"""
        if not isinstance(patch, dict):
            raise ValueError("配置更新载荷必须为字典对象")

        current = self.load()
        flat_patch = _flatten_dict(patch)

        # 先校验全部字段路径合法性，再执行写入，确保原子一致
        validated_items: list[tuple[str, str, Any]] = []
        for raw_path, value in flat_patch.items():
            canonical = _canonicalize_path(raw_path)
            if canonical not in _KNOWN_LEAF_PATHS:
                raise ValueError(f"未知的配置字段路径: {raw_path}")
            validated_items.append((raw_path, canonical, value))

        secret_updates: dict[str, str] = {}
        secret_deletes: set[str] = set()
        non_secret_updates: dict[str, Any] = {}
        for raw_path, canonical, value in validated_items:
            if canonical in current.locked_fields:
                # 环境变量锁定的配置项只读保护，忽略 Web 写入以防误覆写
                continue
            if canonical in _SECRET_CANONICAL_PATHS:
                secret_updates[raw_path] = "" if value is None else str(value)
                # 仅在内存记录待清理的别名/规范键，待全量预校验通过后再落盘
                if raw_path != canonical:
                    secret_deletes.add(canonical)
                else:
                    for alias_key, target_canonical in _PATH_ALIASES.items():
                        if target_canonical == canonical:
                            secret_deletes.add(alias_key)
            else:
                non_secret_updates[canonical] = value

        # 在任何磁盘或数据库写入前通过 Pydantic 预校验全部变更，确保校验失败时零副作用
        if non_secret_updates or secret_updates:
            candidate_dict = current.model_dump(exclude={"locked_fields"})
            for key, value in non_secret_updates.items():
                _set_nested_value(candidate_dict, key, value)
            for raw_path, value in secret_updates.items():
                _set_nested_value(candidate_dict, _canonicalize_path(raw_path), value)
            try:
                AppSettings.model_validate(candidate_dict)
            except Exception as exc:
                raise ValueError(f"配置项校验失败，拒绝持久化写入: {exc}") from exc

        if secret_updates or secret_deletes:
            self.secrets_store.save(secret_updates, delete_keys=secret_deletes)

        if non_secret_updates:
            self.db_manager.run_migrations()
            with self.db_manager.connect() as conn:
                for key, value in non_secret_updates.items():
                    conn.execute(
                        """
                        INSERT INTO app_settings (key, value_json, updated_at)
                        VALUES (?, ?, datetime('now'))
                        ON CONFLICT(key) DO UPDATE SET
                            value_json = excluded.value_json,
                            updated_at = excluded.updated_at
                        """,
                        (key, json.dumps(value, ensure_ascii=False)),
                    )

        return self.load()

    def to_masked_dict(self, settings: AppSettings) -> dict[str, Any]:
        """将 AppSettings 序列化为脱敏配置视图，所有凭据仅保留首尾掩码并附带环境锁标注。"""
        data = settings.model_dump(exclude={"locked_fields"})
        for secret_path in _SECRET_CANONICAL_PATHS:
            raw_secret = _get_nested_value(data, secret_path, "")
            if raw_secret:
                _set_nested_value(data, secret_path, SecretsStore.mask_secret(str(raw_secret)))

        sorted_locks = sorted(settings.locked_fields)
        data["locked_fields"] = sorted_locks
        data["locked_by_env"] = {field_path: True for field_path in sorted_locks}
        return data

    @staticmethod
    def resolve_tool_binary(configured: str, candidates: list[str]) -> str | None:
        """解析外部工具（Pandoc / Chrome）可执行文件路径，支持 auto 自动从 PATH 探测。"""
        raw = (configured or "").strip()
        if not raw or raw.lower() == "auto":
            for candidate in candidates:
                resolved = shutil.which(candidate)
                if resolved:
                    return resolved
            return None

        explicit_path = Path(raw)
        if explicit_path.is_file() and os.access(explicit_path, os.X_OK):
            return str(explicit_path)

        return shutil.which(raw)
