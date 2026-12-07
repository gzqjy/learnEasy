"""本机 Ollama 按需进程生命周期管理器（支持 Linux / macOS / Windows / Android Termux）。

核心策略：
- 只要 AI 路由（常规文本 / 视觉 / 强推理 / 回退）任一项选用 `ollama_local`，自动拉起本机 `ollama serve`；
- 一旦全部切回云端模型（未选用 `ollama_local`），自动卸载模型并关闭由 LearnEasy 托管的 `ollama serve` 进程，立即释放内存与 CPU；
- 服务退出时同步清理托管子进程，避免后台残留占内存。
"""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import signal
import subprocess
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

import httpx

from app.core.config import build_clean_subprocess_env

logger = logging.getLogger(__name__)

_LOCAL_HOSTS = {"", "127.0.0.1", "localhost", "0.0.0.0", "::1"}


def is_ollama_selected(ai_state: dict[str, Any] | None) -> bool:
    """判断当前 AI 主模型路由（常规文本 / 常规视觉 / 强推理）中是否有任一角色主动选用了本机 Ollama。

    注意：不包含默认回退渠道 `fallback_provider`，避免用户使用云端模型时因出厂默认回退项为 ollama_local 而误常驻占用内存。
    """
    if not isinstance(ai_state, dict):
        return False
    for key in (
        "active_text_provider",
        "active_vision_provider",
        "active_strong_provider",
    ):
        if str(ai_state.get(key) or "").strip().lower() == "ollama_local":
            return True
    return False


def get_ollama_base_url(ai_state: dict[str, Any] | None) -> str:
    if isinstance(ai_state, dict):
        for p in ai_state.get("providers") or []:
            if isinstance(p, dict) and str(p.get("id") or "").lower() == "ollama_local":
                raw = str(p.get("base_url") or "").strip()
                if raw:
                    return raw.rstrip("/")
    return "http://127.0.0.1:11434"


def is_local_ollama_url(base_url: str) -> bool:
    raw = (base_url or "").strip()
    if not raw:
        return True
    if "://" not in raw:
        raw = f"http://{raw}"
    try:
        host = (urlparse(raw).hostname or "").strip().lower()
    except Exception:
        return False
    return host in _LOCAL_HOSTS


def find_ollama_binary() -> str | None:
    """跨平台定位本机 ollama 可执行文件（含 ~/.local/bin 与 Android Termux $PREFIX/bin）。"""
    env_bin = os.environ.get("LEARNEASY_OLLAMA_BIN", "").strip()
    if env_bin:
        p = Path(env_bin).expanduser()
        if p.is_file():
            return str(p)

    found = shutil.which("ollama")
    if found:
        return found

    candidates: list[Path] = [
        Path.home() / ".local" / "bin" / "ollama",
        Path("/usr/local/bin/ollama"),
        Path("/usr/bin/ollama"),
        Path("/opt/homebrew/bin/ollama"),
    ]
    prefix = os.environ.get("PREFIX", "").strip()
    if prefix:
        candidates.insert(0, Path(prefix) / "bin" / "ollama")
    if os.name == "nt":
        local_app = os.environ.get("LOCALAPPDATA", "").strip()
        if local_app:
            candidates.insert(0, Path(local_app) / "Programs" / "Ollama" / "ollama.exe")

    for cand in candidates:
        try:
            if cand.is_file() and os.access(cand, os.X_OK):
                return str(cand)
        except OSError:
            continue
    return None


def _is_pid_ollama(pid: int) -> bool:
    if pid <= 1:
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    # Linux/Termux 上验证 /proc/<pid>/cmdline 避免 PID 复用误杀无关进程
    cmdline = Path(f"/proc/{pid}/cmdline")
    if cmdline.is_file():
        try:
            raw = cmdline.read_bytes().decode("utf-8", errors="ignore").lower()
            return "ollama" in raw
        except OSError:
            return False
    return True


def _terminate_pid(pid: int, timeout: float = 4.0) -> None:
    if pid <= 1:
        return
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        return
    deadline = time.monotonic() + max(0.5, timeout)
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except OSError:
            return
        time.sleep(0.15)
    try:
        os.kill(pid, signal.SIGKILL)
    except OSError:
        pass


class OllamaProcessManager:
    """按需拉起与自动关闭本机 `ollama serve` 托管进程。"""

    def __init__(
        self,
        data_dir: Path | str,
        *,
        binary_finder: Callable[[], str | None] | None = None,
        auto_manage: bool | None = None,
    ) -> None:
        self._data_dir = Path(data_dir).expanduser()
        self._pid_file = self._data_dir / "ollama_managed.pid"
        self._log_file = self._data_dir / "ollama_serve.log"
        self._binary_finder = binary_finder or find_ollama_binary
        if auto_manage is None:
            in_pytest = bool(os.environ.get("PYTEST_CURRENT_TEST"))
            env_flag = os.environ.get("LEARNEASY_OLLAMA_AUTO_MANAGE", "0" if in_pytest else "1").strip().lower()
            self._auto_manage = env_flag not in ("0", "false", "off", "no")
        else:
            self._auto_manage = bool(auto_manage)
        self._proc: subprocess.Popen[Any] | None = None
        self._lock: asyncio.Lock | None = None
        self._lock_loop: asyncio.AbstractEventLoop | None = None
        self._last_action: str = "idle"
        self._last_error: str = ""

    def _get_lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        if self._lock is None or self._lock_loop is not loop:
            self._lock = asyncio.Lock()
            self._lock_loop = loop
        return self._lock

    def _read_pid_file(self) -> int | None:
        if not self._pid_file.is_file():
            return None
        try:
            pid = int(self._pid_file.read_text(encoding="utf-8").strip())
            return pid if pid > 1 else None
        except Exception:
            return None

    def _clear_pid_file(self) -> None:
        try:
            self._pid_file.unlink(missing_ok=True)
        except OSError:
            pass

    def _managed_pid(self) -> int | None:
        if self._proc is not None and self._proc.poll() is None:
            return self._proc.pid
        pid = self._read_pid_file()
        if pid is not None and _is_pid_ollama(pid):
            return pid
        if pid is not None:
            self._clear_pid_file()
        return None

    async def _probe_tags(self, base_url: str, timeout: float = 1.2) -> tuple[bool, list[str]]:
        url = f"{base_url.rstrip('/')}/api/tags"
        try:
            async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
                resp = await client.get(url)
            if resp.status_code == 200:
                data = resp.json()
                models = [
                    str(m.get("name") or "").strip()
                    for m in (data.get("models") or [])
                    if isinstance(m, dict) and str(m.get("name") or "").strip()
                ]
                return True, models
        except Exception:
            pass
        return False, []

    async def _unload_running_models(self, base_url: str) -> int:
        """向本机 Ollama 发送 keep_alive=0 立即卸载内存中的模型权重。"""
        base = base_url.rstrip("/")
        unloaded = 0
        try:
            async with httpx.AsyncClient(timeout=2.5, trust_env=False) as client:
                ps_resp = await client.get(f"{base}/api/ps")
                if ps_resp.status_code != 200:
                    return 0
                models = ps_resp.json().get("models") or []
                for m in models:
                    name = str((m or {}).get("name") or "").strip()
                    if not name:
                        continue
                    try:
                        await client.post(
                            f"{base}/api/generate",
                            json={"model": name, "keep_alive": 0},
                            timeout=3.0,
                        )
                        unloaded += 1
                    except Exception:
                        pass
        except Exception:
            pass
        return unloaded

    def _spawn_process(self, bin_path: str, base_url: str) -> subprocess.Popen[Any]:
        self._data_dir.mkdir(parents=True, exist_ok=True)
        parsed = urlparse(base_url if "://" in base_url else f"http://{base_url}")
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or 11434

        env = build_clean_subprocess_env()
        env["OLLAMA_HOST"] = f"{host}:{port}"
        # 移动端（Android Termux）与轻薄本默认限制同时驻留 1 个模型，防止内存溢出
        env.setdefault("OLLAMA_MAX_LOADED_MODELS", "1")
        env.setdefault("OLLAMA_NUM_PARALLEL", "1")
        env.setdefault("OLLAMA_KEEP_ALIVE", "5m")

        popen_kwargs: dict[str, Any] = {
            "stdin": subprocess.DEVNULL,
            "env": env,
        }
        if os.name == "nt":
            popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        else:
            popen_kwargs["start_new_session"] = True

        with self._log_file.open("ab") as log_fh:
            proc = subprocess.Popen(
                [bin_path, "serve"],
                stdout=log_fh,
                stderr=subprocess.STDOUT,
                **popen_kwargs,
            )
        self._proc = proc
        try:
            self._pid_file.write_text(str(proc.pid), encoding="utf-8")
        except OSError:
            pass
        return proc

    def _stop_managed_sync(self) -> bool:
        stopped = False
        if self._proc is not None:
            proc = self._proc
            self._proc = None
            if proc.poll() is None:
                try:
                    proc.terminate()
                    proc.wait(timeout=4.0)
                except Exception:
                    try:
                        proc.kill()
                        proc.wait(timeout=2.0)
                    except Exception:
                        pass
                stopped = True

        pid = self._read_pid_file()
        if pid is not None:
            if _is_pid_ollama(pid):
                _terminate_pid(pid, timeout=4.0)
                stopped = True
            self._clear_pid_file()
        return stopped

    async def ensure_started(
        self,
        base_url: str = "http://127.0.0.1:11434",
        *,
        wait_seconds: float = 10.0,
    ) -> dict[str, Any]:
        async with self._get_lock():
            self._last_error = ""
            if not is_local_ollama_url(base_url):
                reachable, models = await self._probe_tags(base_url)
                self._last_action = "remote"
                return {
                    "ok": reachable,
                    "action": "remote",
                    "running": reachable,
                    "managed": False,
                    "models": models,
                    "binary_installed": bool(self._binary_finder()),
                    "auto_manage": self._auto_manage,
                }

            reachable, models = await self._probe_tags(base_url)
            if reachable:
                pid = self._managed_pid()
                self._last_action = "already_running"
                return {
                    "ok": True,
                    "action": "already_running",
                    "running": True,
                    "managed": pid is not None,
                    "pid": pid,
                    "models": models,
                    "binary_installed": bool(self._binary_finder()),
                    "auto_manage": self._auto_manage,
                }

            if not self._auto_manage:
                self._last_action = "auto_manage_disabled"
                return {
                    "ok": False,
                    "action": "auto_manage_disabled",
                    "running": False,
                    "managed": False,
                    "models": [],
                    "binary_installed": bool(self._binary_finder()),
                    "auto_manage": False,
                }

            bin_path = self._binary_finder()
            if not bin_path:
                self._last_action = "binary_missing"
                self._last_error = "本机尚未安装 Ollama，请先安装 Ollama 或运行移动端 Termux 脚本"
                return {
                    "ok": False,
                    "action": "binary_missing",
                    "running": False,
                    "managed": False,
                    "models": [],
                    "binary_installed": False,
                    "auto_manage": self._auto_manage,
                    "error": self._last_error,
                }

            try:
                proc = self._spawn_process(bin_path, base_url)
            except Exception as exc:
                self._last_action = "start_failed"
                self._last_error = f"拉起 Ollama 失败: {exc}"
                logger.warning("按需拉起本机 Ollama 失败: %s", exc)
                return {
                    "ok": False,
                    "action": "start_failed",
                    "running": False,
                    "managed": False,
                    "models": [],
                    "binary_installed": True,
                    "auto_manage": self._auto_manage,
                    "error": self._last_error,
                }

            deadline = time.monotonic() + max(1.0, float(wait_seconds))
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    break
                ok, models = await self._probe_tags(base_url, timeout=1.0)
                if ok:
                    self._last_action = "started"
                    logger.info("已按需自动启动本机 Ollama（PID %s，监听 %s）", proc.pid, base_url)
                    return {
                        "ok": True,
                        "action": "started",
                        "running": True,
                        "managed": True,
                        "pid": proc.pid,
                        "models": models,
                        "binary_installed": True,
                        "auto_manage": self._auto_manage,
                    }
                await asyncio.sleep(0.25)

            self._last_action = "start_timeout"
            self._last_error = "本机 Ollama 启动超时，请检查 ollama_serve.log"
            return {
                "ok": False,
                "action": "start_timeout",
                "running": False,
                "managed": self._managed_pid() is not None,
                "pid": self._managed_pid(),
                "models": [],
                "binary_installed": True,
                "auto_manage": self._auto_manage,
                "error": self._last_error,
            }

    async def ensure_stopped(self, base_url: str = "http://127.0.0.1:11434") -> dict[str, Any]:
        async with self._get_lock():
            self._last_error = ""
            if not is_local_ollama_url(base_url):
                self._last_action = "remote_untouched"
                return {
                    "ok": True,
                    "action": "remote_untouched",
                    "running": False,
                    "managed": False,
                    "binary_installed": bool(self._binary_finder()),
                    "auto_manage": self._auto_manage,
                }

            unloaded = await self._unload_running_models(base_url)
            stopped = await asyncio.to_thread(self._stop_managed_sync)
            still_up, _ = await self._probe_tags(base_url, timeout=0.8)

            if stopped:
                self._last_action = "stopped"
                logger.info("未选用 Ollama 模型，已自动关闭本机托管 Ollama 释放内存")
            elif still_up:
                self._last_action = "unloaded_external" if unloaded > 0 else "external_running"
            else:
                self._last_action = "already_stopped"

            return {
                "ok": True,
                "action": self._last_action,
                "running": still_up,
                "managed": False,
                "unloaded_models": unloaded,
                "binary_installed": bool(self._binary_finder()),
                "auto_manage": self._auto_manage,
            }

    async def reconcile(self, ai_state: dict[str, Any]) -> dict[str, Any]:
        """根据当前 AI 路由配置自动对齐：选中 Ollama 即开启，未选中即关闭。"""
        selected = is_ollama_selected(ai_state)
        base_url = get_ollama_base_url(ai_state)
        if selected:
            res = await self.ensure_started(base_url)
        else:
            res = await self.ensure_stopped(base_url)
        return {**res, "selected": selected, "base_url": base_url}

    def get_lifecycle_summary(self, ai_state: dict[str, Any] | None = None) -> dict[str, Any]:
        selected = is_ollama_selected(ai_state)
        pid = self._managed_pid()
        return {
            "auto_manage": self._auto_manage,
            "selected": selected,
            "managed_running": pid is not None,
            "managed_pid": pid,
            "binary_installed": bool(self._binary_finder()),
            "last_action": self._last_action,
            "last_error": self._last_error,
        }

    async def shutdown(self) -> None:
        """应用退出时关闭由 LearnEasy 托管启动的 Ollama 进程。"""
        if self._managed_pid() is not None:
            await asyncio.to_thread(self._stop_managed_sync)
            self._last_action = "shutdown"
