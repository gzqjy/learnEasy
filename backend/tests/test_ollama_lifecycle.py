"""按需 Ollama 生命周期托管（选用自动开启、未选自动关闭）与方案 B 集成测试。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from app.api.container import AppContainer
from app.infra.ollama_manager import OllamaProcessManager, is_local_ollama_url, is_ollama_selected


def _make_cfg(tmp_path: Path) -> Path:
    cfg = tmp_path / "settings.yaml"
    cfg.write_text(
        f"""
server:
  host: "127.0.0.1"
  port: 8765
paths:
  data_dir: "{tmp_path / 'data'}"
  db_path: "{tmp_path / 'data' / 'test.db'}"
  secrets_path: "{tmp_path / 'data' / 'secrets.json'}"
  uploads_dir: "{tmp_path / 'data' / 'uploads'}"
  exports_dir: "{tmp_path / 'data' / 'exports'}"
  katex_dir: "{Path(__file__).resolve().parents[1] / 'app' / 'infra' / 'katex'}"
""",
        encoding="utf-8",
    )
    return cfg


def test_is_ollama_selected_and_local_url() -> None:
    assert is_ollama_selected({"active_text_provider": "gemini_free", "active_vision_provider": "gemini_free"}) is False
    # 仅回退渠道为默认 ollama_local 时不应常驻拉起 Ollama
    assert is_ollama_selected({"active_text_provider": "gemini_free", "fallback_provider": "ollama_local"}) is False
    assert is_ollama_selected({"active_text_provider": "ollama_local"}) is True
    assert is_ollama_selected({"active_vision_provider": "ollama_local"}) is True
    assert is_ollama_selected({"active_strong_provider": "ollama_local"}) is True

    assert is_local_ollama_url("http://127.0.0.1:11434") is True
    assert is_local_ollama_url("http://localhost:11434") is True
    assert is_local_ollama_url("http://192.168.1.50:11434") is False


@pytest.mark.asyncio
async def test_ollama_manager_starts_when_selected_and_stops_when_unselected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mgr = OllamaProcessManager(tmp_path / "data", binary_finder=lambda: "/fake/bin/ollama", auto_manage=True)
    state = {"running": False, "spawned": 0, "stopped": 0, "unloaded": 0}

    class FakeProc:
        pid = 43210

        def poll(self) -> int | None:
            return None if state["running"] else 0

    async def fake_probe(_base_url: str, timeout: float = 1.2) -> tuple[bool, list[str]]:
        del timeout
        return (True, ["qwen2.5:3b"]) if state["running"] else (False, [])

    async def fake_unload(_base_url: str) -> int:
        if state["running"]:
            state["unloaded"] += 1
            return 1
        return 0

    def fake_spawn(_bin: str, _base_url: str) -> Any:
        state["spawned"] += 1
        state["running"] = True
        mgr._proc = FakeProc()  # type: ignore[assignment]
        return mgr._proc

    def fake_stop() -> bool:
        if state["running"]:
            state["stopped"] += 1
            state["running"] = False
            mgr._proc = None
            return True
        return False

    monkeypatch.setattr(mgr, "_probe_tags", fake_probe)
    monkeypatch.setattr(mgr, "_unload_running_models", fake_unload)
    monkeypatch.setattr(mgr, "_spawn_process", fake_spawn)
    monkeypatch.setattr(mgr, "_stop_managed_sync", fake_stop)

    # 1. 未选中 Ollama -> 保持关闭不拉起
    res_idle = await mgr.reconcile({"active_text_provider": "gemini_free", "active_vision_provider": "gemini_free"})
    assert res_idle["selected"] is False
    assert res_idle["action"] == "already_stopped"
    assert state["spawned"] == 0

    # 2. 选中 Ollama -> 自动拉起
    res_start = await mgr.reconcile({"active_text_provider": "ollama_local", "active_vision_provider": "gemini_free"})
    assert res_start["selected"] is True
    assert res_start["running"] is True
    assert res_start["action"] == "started"
    assert state["spawned"] == 1

    # 3. 切回云端（不再选择 Ollama） -> 自动卸载模型并关闭托管进程
    res_stop = await mgr.reconcile({"active_text_provider": "gemini_free", "active_vision_provider": "gemini_free"})
    assert res_stop["selected"] is False
    assert res_stop["running"] is False
    assert res_stop["action"] == "stopped"
    assert state["unloaded"] == 1
    assert state["stopped"] == 1


@pytest.mark.asyncio
async def test_offline_toggle_reconciles_ollama_lifecycle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _make_cfg(tmp_path)
    c = AppContainer.from_config(config_path=cfg)
    c.startup()

    events: list[str] = []

    async def fake_started(base_url: str = "http://127.0.0.1:11434", *, wait_seconds: float = 10.0) -> dict[str, Any]:
        del base_url, wait_seconds
        events.append("started")
        return {"ok": True, "action": "started", "running": True, "managed": True, "models": ["qwen2.5:3b"]}

    async def fake_stopped(base_url: str = "http://127.0.0.1:11434") -> dict[str, Any]:
        del base_url
        events.append("stopped")
        return {"ok": True, "action": "stopped", "running": False, "managed": False}

    async def fake_detect(base_url: str = "http://127.0.0.1:11434") -> dict[str, Any]:
        del base_url
        is_up = bool(events and events[-1] == "started")
        return {"available": is_up, "models": ["qwen2.5:3b"] if is_up else []}

    monkeypatch.setattr(c.ollama_manager, "ensure_started", fake_started)
    monkeypatch.setattr(c.ollama_manager, "ensure_stopped", fake_stopped)
    monkeypatch.setattr(c.ai, "detect_ollama", fake_detect)

    # 开启离线模式 -> 自动开启 Ollama 并自动选中已安装的 qwen2.5:3b
    st_on = await c.offline.toggle_offline_mode(enabled=True)
    assert st_on["offline_mode_active"] is True
    assert st_on["ollama"]["selected"] is True
    assert st_on["ollama"]["text_model"] == "qwen2.5:3b"
    assert "started" in events

    # 切回在线模式 -> 未选用 Ollama，自动关闭释放内存
    st_off = await c.offline.toggle_offline_mode(enabled=False)
    assert st_off["offline_mode_active"] is False
    assert st_off["ollama"]["selected"] is False
    assert events[-1] == "stopped"
