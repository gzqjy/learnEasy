"""本地 0600 权限凭据存储与日志脱敏过滤器。"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
from collections.abc import Iterable
from pathlib import Path

# 识别需要纳入日志脱敏扫描的环境变量关键词
_ENV_SECRET_MARKERS = ("API_KEY", "API_TOKEN", "PRINT_TOKEN", "COOKIE", "X_ND_AUTH", "ACCESS_TOKEN", "MAC_KEY", "SECRET")


class SecretsStore:
    """管理本地 0600 权限 JSON 凭据文件，并提供内存版本号快照与统一掩码脱敏工具。"""

    def __init__(self, secrets_path: Path | str) -> None:
        self.secrets_path = Path(secrets_path)
        self._lock = threading.RLock()
        self._version: int = 0
        self._cached_data: dict[str, str] | None = None
        self._cached_file_sig: tuple[int, int, int] | None = None

    @staticmethod
    def _stat_signature(path: Path) -> tuple[int, int, int] | None:
        """获取文件 inode、纳秒修改时间与字节大小的签名元组。"""
        if not path.exists():
            return None
        try:
            st = path.stat()
            return (st.st_ino, st.st_mtime_ns, st.st_size)
        except OSError:
            return None

    def _read_disk_unlocked(self) -> tuple[dict[str, str], tuple[int, int, int] | None]:
        """在持锁前提下从磁盘读取并校验凭据 JSON 文件。"""
        if not self.secrets_path.exists():
            return {}, None
        try:
            sig = self._stat_signature(self.secrets_path)
            raw_text = self.secrets_path.read_text(encoding="utf-8")
        except OSError as exc:
            raise RuntimeError(f"读取本地凭据文件失败: {exc}") from exc

        if not raw_text.strip():
            return {}, sig
        try:
            payload = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            raise ValueError(f"本地凭据文件 JSON 格式无效: {exc}") from exc

        if not isinstance(payload, dict):
            raise ValueError("本地凭据文件根节点必须为 JSON 对象")

        parsed = {
            str(key): str(val)
            for key, val in payload.items()
            if val is not None and str(val) != ""
        }
        return parsed, sig

    def snapshot(self) -> tuple[int, dict[str, str]]:
        """返回受锁保护的 `(单调版本号, 凭据快照副本)`，用于高速无漏刷缓存校验。"""
        with self._lock:
            disk_sig = self._stat_signature(self.secrets_path)
            if self._cached_data is None or disk_sig != self._cached_file_sig:
                parsed, actual_sig = self._read_disk_unlocked()
                self._cached_data = parsed
                self._cached_file_sig = actual_sig
                self._version += 1
            return self._version, dict(self._cached_data)

    def load(self) -> dict[str, str]:
        """读取全部本地敏感凭据键值对；文件不存在时返回空字典。"""
        with self._lock:
            _, data = self.snapshot()
            return data

    def save(
        self,
        updates: dict[str, str],
        *,
        delete_keys: Iterable[str] | None = None,
    ) -> None:
        """以原子写方式批量删除与更新凭据，强制设置为 0600 权限并递增内存版本号。"""
        with self._lock:
            current = self.load()
            if delete_keys is not None:
                for del_key in delete_keys:
                    norm_del = str(del_key).strip()
                    if norm_del:
                        current.pop(norm_del, None)

            for key, value in updates.items():
                norm_key = str(key).strip()
                if not norm_key:
                    continue
                if value is None or str(value) == "":
                    current.pop(norm_key, None)
                else:
                    current[norm_key] = str(value)

            self._write_atomic_0600(current)
            self._cached_data = dict(current)
            self._cached_file_sig = self._stat_signature(self.secrets_path)
            self._version += 1

    def delete_key(self, key: str) -> None:
        """从本地凭据文件中删除指定键，保持 0600 文件权限并递增内存版本号。"""
        with self._lock:
            if not self.secrets_path.exists():
                return
            current = self.load()
            if key not in current:
                return
            current.pop(key, None)
            self._write_atomic_0600(current)
            self._cached_data = dict(current)
            self._cached_file_sig = self._stat_signature(self.secrets_path)
            self._version += 1

    def _write_atomic_0600(self, data: dict[str, str]) -> None:
        """在同目录先创建 0600 临时文件并刷盘，再原子替换目标凭据文件。"""
        self.secrets_path.parent.mkdir(parents=True, exist_ok=True)
        serialized = json.dumps(data, ensure_ascii=False, indent=2) + "\n"

        fd, tmp_name = tempfile.mkstemp(
            prefix=".secrets_",
            suffix=".tmp",
            dir=str(self.secrets_path.parent),
        )
        tmp_path = Path(tmp_name)
        try:
            # 在写入明文之前先收紧权限为仅当前用户可读写（0600）
            os.chmod(tmp_path, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(serialized)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, self.secrets_path)
            os.chmod(self.secrets_path, 0o600)
        except Exception:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
            raise

    @staticmethod
    def mask_secret(value: str) -> str:
        """对敏感凭据执行首尾掩码脱敏，绝不回显完整明文。"""
        if not value:
            return ""
        stripped = value.lstrip()
        if stripped.startswith("{") and "private_key" in stripped:
            try:
                sa = json.loads(stripped)
                pid = str(sa.get("project_id") or sa.get("client_email") or "GCP").strip()
                return f"SA JSON ({pid})"
            except Exception:
                return "SA JSON (****)"
        length = len(value)
        if length <= 4:
            return "****"
        if length <= 8:
            return f"{value[0]}***{value[-1]}"
        if length <= 12:
            return f"{value[:2]}****{value[-2:]}"
        return f"{value[:4]}****{value[-4:]}"


class SecretMaskingFilter(logging.Filter):
    """日志脱敏过滤器：线程安全刷新凭据快照，并对日志正文、异常堆栈与调用栈执行就地脱敏。"""

    def __init__(
        self,
        secrets_store: SecretsStore | None = None,
        extra_secrets: Iterable[str] | None = None,
    ) -> None:
        super().__init__()
        self._lock = threading.RLock()
        self._secrets_store = secrets_store
        self._extra_secrets: list[str] = [s for s in (extra_secrets or ()) if s]
        self._cached_version: int | None = None
        self._cached_store_values: list[str] = []
        self._exception_formatter = logging.Formatter()

    def rebind_store(self, secrets_store: SecretsStore) -> None:
        """线程安全更新绑定的凭据库实例并立即使本地缓存版本号失效。"""
        with self._lock:
            self._secrets_store = secrets_store
            self._cached_version = None
            self._cached_store_values = []

    def _collect_secret_values(self) -> list[str]:
        """在锁保护下收集凭据库、环境变量与附加秘密中的有效明文列表（按长度降序排列）。"""
        with self._lock:
            values: set[str] = set(self._extra_secrets)

            if self._secrets_store is not None:
                try:
                    version, loaded = self._secrets_store.snapshot()
                    if version != self._cached_version:
                        self._cached_store_values = [v for v in loaded.values() if v]
                        self._cached_version = version
                    values.update(self._cached_store_values)
                except (OSError, ValueError, RuntimeError):
                    pass

            for env_key, env_val in os.environ.items():
                if not env_val:
                    continue
                if env_key.startswith("LEARNEASY_") and any(
                    marker in env_key for marker in _ENV_SECRET_MARKERS
                ):
                    values.add(env_val)

            # 按长度降序排列，防止较短的片段先替换破坏较长凭据的匹配
            return sorted((v for v in values if len(v) >= 4), key=len, reverse=True)

    def _mask_text(self, text: str, secrets: list[str]) -> str:
        """对给定文本执行全部已知密文替换。"""
        masked = text
        for secret in secrets:
            if secret in masked:
                masked = masked.replace(secret, SecretsStore.mask_secret(secret))
        return masked

    def filter(self, record: logging.LogRecord) -> bool:
        """对日志正文、exc_info/exc_text 与 stack_info 实施就地脱敏，始终返回 True。"""
        secrets = self._collect_secret_values()
        if not secrets:
            return True

        try:
            rendered = record.getMessage()
        except Exception:
            rendered = str(record.msg)

        masked_message = self._mask_text(rendered, secrets)
        if masked_message != rendered:
            record.msg = masked_message
            record.args = None

        # logging.Handler 先调用 filter 再格式化 exc_info；提前渲染并脱敏 exc_text 避免明文泄露
        if record.exc_info and not record.exc_text:
            try:
                record.exc_text = self._exception_formatter.formatException(record.exc_info)
            except Exception:
                record.exc_text = None

        if record.exc_text:
            record.exc_text = self._mask_text(record.exc_text, secrets)

        if isinstance(record.stack_info, str) and record.stack_info:
            record.stack_info = self._mask_text(record.stack_info, secrets)

        return True


def _attach_filter_to_target(
    target: logging.Filterer,
    secrets_store: SecretsStore,
) -> SecretMaskingFilter:
    """将脱敏过滤器幂等绑定到 Logger 或 Handler，若遇同路径或已失效旧 store 则原地重绑。"""
    target_path = secrets_store.secrets_path.resolve()
    for flt in target.filters:
        if isinstance(flt, SecretMaskingFilter):
            bound_store = getattr(flt, "_secrets_store", None)
            if bound_store is secrets_store:
                return flt
            if bound_store is not None:
                bound_path = bound_store.secrets_path.resolve()
                if bound_path == target_path or not bound_path.exists():
                    flt.rebind_store(secrets_store)
                    return flt

    new_filter = SecretMaskingFilter(secrets_store=secrets_store)
    target.addFilter(new_filter)
    return new_filter


def install_secret_masking_handlers(secrets_store: SecretsStore) -> None:
    """将 SecretMaskingFilter 安装到 root 及应用/Uvicorn 各级活跃 Handler 与应用 Logger。"""
    logger_names = ("", "app", "uvicorn", "uvicorn.error", "uvicorn.access", "httpx")
    seen_handlers: set[int] = set()
    for name in logger_names:
        target_logger = logging.getLogger(name)
        for handler in target_logger.handlers:
            handler_id = id(handler)
            if handler_id in seen_handlers:
                continue
            seen_handlers.add(handler_id)
            _attach_filter_to_target(handler, secrets_store)

    _attach_filter_to_target(logging.getLogger("app"), secrets_store)
