"""Task 3 单元测试：三角色 LLMRouter 路由回退、指数退避重试、JSON 容错修复与脱敏安全。"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from pytest_httpx import HTTPXMock

from app.config.loader import ConfigLoader
from app.config.secrets_store import SecretsStore
from app.db.connection import DatabaseManager
from app.llm import (
    JSONRepairError,
    LLMConfigError,
    LLMRequestError,
    LLMResponse,
    LLMRouter,
    TokenUsage,
    parse_structured_json,
)


def _clear_learneasy_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """清理测试环境中的 LEARNEASY_* 与系统代理变量，避免宿主机环境变量干扰离线测试。"""
    proxy_vars = {
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "NO_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
        "no_proxy",
    }
    for key in list(os.environ.keys()):
        if key.startswith("LEARNEASY_") or key in proxy_vars:
            monkeypatch.delenv(key, raising=False)


def _build_loader(
    tmp_path: Path,
    llm_yaml: dict[str, Any],
    secrets_map: dict[str, str] | None = None,
) -> ConfigLoader:
    """构造仅面向单测的临时四级配置加载器。"""
    db = DatabaseManager(tmp_path / "test_llm.db")
    db.run_migrations()
    secrets = SecretsStore(tmp_path / "secrets.json")
    if secrets_map:
        secrets.save(secrets_map)

    yaml_path = tmp_path / "settings.yaml"
    yaml_path.write_text(
        yaml.safe_dump({"llm": llm_yaml}, allow_unicode=True),
        encoding="utf-8",
    )
    return ConfigLoader(yaml_path, db, secrets)


def test_role_fallback_to_default_and_independent_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证三角色缺省自动回退至 default、独立字段覆盖（含 0/0.0 值保留）及缺失必填配置抛错。"""
    _clear_learneasy_env(monkeypatch)

    loader = _build_loader(
        tmp_path,
        llm_yaml={
            "default": {
                "base_url": "https://default.llm.invalid/v1",
                "api_key": "",
                "model": "default-chat-model",
                "timeout_seconds": 30.0,
                "max_retries": 3,
                "temperature": 0.4,
                "max_concurrency": 2,
            },
            "vision": {
                "base_url": "",
                "model": "",
                "timeout_seconds": None,
                "max_retries": None,
                "temperature": None,
                "max_concurrency": None,
            },
            "verification": {
                "base_url": "https://verify.llm.invalid/v2/",
                "model": "verify-reasoning-model",
                "max_retries": 0,
                "temperature": 0.0,
            },
        },
        secrets_map={
            "llm.default.api_key": "sk-default-secret-11223344",
            "llm.verification.api_key": "sk-verify-secret-55667788",
        },
    )
    router = LLMRouter(loader)

    # 1. vision / generation 应完整继承 default
    vision_cfg = router.resolve_role_config("vision")
    assert vision_cfg.base_url == "https://default.llm.invalid/v1"
    assert vision_cfg.api_key == "sk-default-secret-11223344"
    assert vision_cfg.model == "default-chat-model"
    assert vision_cfg.timeout_seconds == 30.0
    assert vision_cfg.max_retries == 3
    assert vision_cfg.temperature == 0.4
    assert vision_cfg.max_concurrency == 2

    gen_cfg = router.resolve_role_config("generation")
    assert gen_cfg.base_url == "https://default.llm.invalid/v1"
    assert gen_cfg.model == "default-chat-model"

    # 2. verification 独立覆盖 URL/模型/密钥及零值参数（0 和 0.0 不能误回退）
    verify_cfg = router.resolve_role_config("verification")
    assert verify_cfg.base_url == "https://verify.llm.invalid/v2/"
    assert verify_cfg.api_key == "sk-verify-secret-55667788"
    assert verify_cfg.model == "verify-reasoning-model"
    assert verify_cfg.max_retries == 0
    assert verify_cfg.temperature == 0.0
    assert verify_cfg.timeout_seconds == 30.0
    assert verify_cfg.max_concurrency == 2

    # 3. 缺失必填字段或非法角色应抛出 LLMConfigError
    empty_loader = _build_loader(tmp_path / "empty_case", llm_yaml={"default": {}})
    empty_router = LLMRouter(empty_loader)
    with pytest.raises(LLMConfigError, match="base_url"):
        empty_router.resolve_role_config("generation")

    no_model_loader = _build_loader(
        tmp_path / "no_model_case",
        llm_yaml={"default": {"base_url": "https://only-url.invalid/v1"}},
    )
    with pytest.raises(LLMConfigError, match="model"):
        LLMRouter(no_model_loader).resolve_role_config("vision")

    with pytest.raises(LLMConfigError):
        router.resolve_role_config("unknown_role")  # type: ignore[arg-type]


async def test_llm_router_retries_on_429_with_backoff(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    httpx_mock: HTTPXMock,
) -> None:
    """钉死 Review Focus #5：429 指数退避重试成功累计 TokenUsage；超限抛 LLMRequestError 且严格脱敏。"""
    _clear_learneasy_env(monkeypatch)
    secret_key = "sk-learneasy-super-secret-99887766"

    loader = _build_loader(
        tmp_path,
        llm_yaml={
            "default": {
                "base_url": "https://api.mockllm.invalid/v1",
                "model": "tj-math-gen",
                "timeout_seconds": 10.0,
                "max_retries": 2,
                "temperature": 0.2,
                "max_concurrency": 2,
            }
        },
        secrets_map={"llm.default.api_key": secret_key},
    )

    sleep_calls: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleep_calls.append(seconds)

    router = LLMRouter(loader, sleep_func=fake_sleep)

    # 场景 A：前两次 429，第三次 200 成功
    httpx_mock.add_response(
        url="https://api.mockllm.invalid/v1/chat/completions",
        method="POST",
        status_code=429,
        json={"error": {"message": "rate limit exceeded"}},
    )
    httpx_mock.add_response(
        url="https://api.mockllm.invalid/v1/chat/completions",
        method="POST",
        status_code=429,
        json={"error": {"message": "still rate limited"}},
    )
    httpx_mock.add_response(
        url="https://api.mockllm.invalid/v1/chat/completions",
        method="POST",
        status_code=200,
        json={
            "model": "tj-math-gen",
            "choices": [{"message": {"role": "assistant", "content": "第1题解答完成"}}],
            "usage": {"prompt_tokens": 120, "completion_tokens": 45, "total_tokens": 165},
        },
    )

    resp = await router.chat("generation", [{"role": "user", "content": "出题"}])
    assert isinstance(resp, LLMResponse)
    assert resp.content == "第1题解答完成"
    assert resp.role == "generation"
    assert resp.model == "tj-math-gen"
    assert resp.usage.prompt_tokens == 120
    assert resp.usage.completion_tokens == 45
    assert resp.usage.total_tokens == 165

    # 断言发生两次退避等待且呈严格递增指数退避
    assert len(sleep_calls) == 2
    assert sleep_calls[0] > 0
    assert sleep_calls[1] > sleep_calls[0]

    # 验证 TokenUsage.add() 累加
    total_usage = TokenUsage()
    total_usage.add(resp.usage)
    total_usage.add(TokenUsage(prompt_tokens=30, completion_tokens=15, total_tokens=45))
    assert total_usage.prompt_tokens == 150
    assert total_usage.completion_tokens == 60
    assert total_usage.total_tokens == 210

    # 场景 B：连续 429 超过 max_retries（共 3 次尝试均失败），且服务端回显密钥明文时错误消息必须脱敏
    sleep_calls.clear()
    for _ in range(3):
        httpx_mock.add_response(
            url="https://api.mockllm.invalid/v1/chat/completions",
            method="POST",
            status_code=429,
            text=f"Too many requests for key {secret_key}",
        )

    with pytest.raises(LLMRequestError) as exc_info:
        await router.chat("generation", [{"role": "user", "content": "重试超限"}])

    assert len(sleep_calls) == 2
    err_text = str(exc_info.value)
    assert secret_key not in err_text
    assert "429" in err_text

    # 场景 C：503 / ReadTimeout 同样支持重试直到成功
    sleep_calls.clear()
    httpx_mock.add_exception(
        httpx.ReadTimeout("read timed out"),
        url="https://api.mockllm.invalid/v1/chat/completions",
        method="POST",
    )
    httpx_mock.add_response(
        url="https://api.mockllm.invalid/v1/chat/completions",
        method="POST",
        status_code=503,
        text="Service Unavailable",
    )
    httpx_mock.add_response(
        url="https://api.mockllm.invalid/v1/chat/completions",
        method="POST",
        status_code=200,
        json={
            "model": "tj-math-gen",
            "choices": [{"message": {"role": "assistant", "content": "恢复成功"}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        },
    )

    recovered = await router.chat("generation", [{"role": "user", "content": "超时恢复"}])
    assert recovered.content == "恢复成功"
    assert len(sleep_calls) == 2

    # 场景 D：401 客户端鉴权错误不重试且立即脱敏抛错
    sleep_calls.clear()
    httpx_mock.add_response(
        url="https://api.mockllm.invalid/v1/chat/completions",
        method="POST",
        status_code=401,
        text=f"Invalid token Bearer {secret_key}",
    )
    with pytest.raises(LLMRequestError) as auth_exc:
        await router.chat("generation", [{"role": "user", "content": "鉴权失败"}])
    assert sleep_calls == []
    assert secret_key not in str(auth_exc.value)


def test_json_repair_malformed_and_fenced() -> None:
    """钉死 Review Focus #2：围栏剥离、前后说明过滤、尾随逗号、未转义 LaTeX 反斜杠修复与异常拒绝。"""
    # 1. 代码围栏 + 前后中文解释（含干扰花括号）+ 尾随逗号 + 未转义 LaTeX 反斜杠
    single_slash_raw = (
        "好的，以下是为您生成的数学题目结构化数据（注意参考 {模板字段}）：\n"
        "```json\n"
        "{\n"
        r'  "stem": "计算 $\frac{a}{b} + \sqrt{2} \times \alpha - \beta$，且 $x \neq 0$，求 $\right)$ 的值，保留 , ] 符号",' + "\n"
        '  "steps": [\n'
        r'    "先通分 $\underline{a+b}$",' + "\n"
        r'    "再约分 $\text{最简结果}$",' + "\n"
        "  ],\n"
        "}\n"
        "```\n"
        "以上内容请查收，如有需要请继续告知。"
    )

    parsed = parse_structured_json(single_slash_raw)
    assert isinstance(parsed, dict)
    assert r"\frac{a}{b}" in parsed["stem"]
    assert r"\sqrt{2}" in parsed["stem"]
    assert r"\times" in parsed["stem"]
    assert r"\alpha" in parsed["stem"]
    assert r"\beta" in parsed["stem"]
    assert r"\neq" in parsed["stem"]
    assert r"\right)" in parsed["stem"]
    assert ", ]" in parsed["stem"]
    assert parsed["steps"] == [
        r"先通分 $\underline{a+b}$",
        r"再约分 $\text{最简结果}$",
    ]

    # 2. 已经正确双重转义的合法 JSON 与普通换行符不得被二次破坏
    already_escaped = json.dumps(
        {
            "stem": r"解方程 $\frac{1}{2}x \times 3 = \neq 0$",
            "note": "第一行\nnext line",
        },
        ensure_ascii=False,
    )
    parsed_valid = parse_structured_json(already_escaped)
    assert isinstance(parsed_valid, dict)
    assert parsed_valid["stem"] == r"解方程 $\frac{1}{2}x \times 3 = \neq 0$"
    assert parsed_valid["note"] == "第一行\nnext line"

    # 3. 顶层 JSON 数组 + 无围栏前后多余说明 + 尾随逗号 + 字符串内物理换行
    raw_array = (
        '分析结果如下：\n[{"id": 1, "val": '
        + r'"\sqrt{3}"'
        + ', "desc": "第一行\n第二行"}, {"id": 2,},]\n结束。'
    )
    parsed_list = parse_structured_json(raw_array)
    assert isinstance(parsed_list, list)
    assert len(parsed_list) == 2
    assert parsed_list[0]["val"] == r"\sqrt{3}"
    assert parsed_list[0]["desc"] == "第一行\n第二行"

    # 4. 纯垃圾文本、空字符串、非法截断与非结构化标量必须抛出 JSONRepairError
    for bad_input in [
        "",
        "   \n  ",
        "抱歉，我今天无法提供该题目的输出。",
        '{"unclosed": [1, 2',
        '"只是一个普通字符串"',
        "12345",
    ]:
        with pytest.raises(JSONRepairError):
            parse_structured_json(bad_input)


async def test_vision_extract_builds_openai_image_url_payload(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    httpx_mock: HTTPXMock,
) -> None:
    """验证 vision_extract 发送符合 OpenAI 多模态规范的 image_url base64 Data URI 载荷至 vision 端点。"""
    _clear_learneasy_env(monkeypatch)
    vision_key = "sk-vision-secret-445566"

    loader = _build_loader(
        tmp_path,
        llm_yaml={
            "default": {
                "base_url": "https://default.invalid/v1",
                "model": "default-text-model",
                "timeout_seconds": 30.0,
                "max_retries": 1,
                "temperature": 0.2,
                "max_concurrency": 2,
            },
            "vision": {
                "base_url": "https://vision.invalid/v1",
                "model": "qwen-vl-max",
            },
        },
        secrets_map={"llm.vision.api_key": vision_key},
    )
    router = LLMRouter(loader)

    fake_png = b"\x89PNG\r\n\x1a\nfake-image-payload"
    expected_b64 = base64.b64encode(fake_png).decode("ascii")

    httpx_mock.add_response(
        url="https://vision.invalid/v1/chat/completions",
        method="POST",
        status_code=200,
        json={
            "model": "qwen-vl-max",
            "choices": [
                {"message": {"role": "assistant", "content": "# 第一章 有理数\n$$\\frac{1}{2}$$"}}
            ],
            "usage": {"prompt_tokens": 200, "completion_tokens": 50, "total_tokens": 250},
        },
    )

    result = await router.vision_extract(fake_png, "image/png", "请识别教材目录并输出 Markdown")
    assert result.role == "vision"
    assert result.model == "qwen-vl-max"
    assert "第一章 有理数" in result.content
    assert result.usage.total_tokens == 250

    requests = httpx_mock.get_requests()
    assert len(requests) == 1
    req = requests[0]
    assert req.headers["Authorization"] == f"Bearer {vision_key}"
    sent_payload = json.loads(req.content.decode("utf-8"))
    assert sent_payload["model"] == "qwen-vl-max"
    assert sent_payload["temperature"] == 0.2
    user_msg = sent_payload["messages"][0]
    assert user_msg["role"] == "user"
    content_parts = user_msg["content"]
    assert isinstance(content_parts, list)
    assert content_parts[0] == {"type": "text", "text": "请识别教材目录并输出 Markdown"}
    assert content_parts[1] == {
        "type": "image_url",
        "image_url": {"url": f"data:image/png;base64,{expected_b64}"},
    }


async def test_chat_json_test_connection_and_no_secret_in_logs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    httpx_mock: HTTPXMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """验证 chat_json 集成修复、test_connection 探针输出及日志零明文密钥泄露。"""
    _clear_learneasy_env(monkeypatch)
    secret_key = "sk-log-leak-guard-77889900"

    loader = _build_loader(
        tmp_path,
        llm_yaml={
            "default": {
                "base_url": "https://gen.invalid/v1/",
                "model": "gen-pro",
                "timeout_seconds": 15.0,
                "max_retries": 1,
                "temperature": 0.1,
                "max_concurrency": 2,
            }
        },
        secrets_map={"llm.default.api_key": secret_key},
    )
    router = LLMRouter(loader, sleep_func=lambda _s: asyncio.sleep(0))

    # 1. chat_json 携带 response_format 且自动修复模型输出的围栏 + LaTeX
    httpx_mock.add_response(
        url="https://gen.invalid/v1/chat/completions",
        method="POST",
        status_code=200,
        json={
            "model": "gen-pro",
            "choices": [
                {
                    "message": {
                        "role": "assistant",
                        "content": '```json\n{"formula": "$\\frac{1}{3}$",}\n```',
                    }
                }
            ],
            "usage": {"prompt_tokens": 50, "completion_tokens": 20},
        },
    )
    parsed, usage = await router.chat_json(
        "generation", [{"role": "user", "content": "输出 JSON"}]
    )
    assert parsed == {"formula": r"$\frac{1}{3}$"}
    assert usage.total_tokens == 70

    req_payload = json.loads(httpx_mock.get_requests()[0].content.decode("utf-8"))
    assert req_payload["response_format"] == {"type": "json_object"}

    # 2. test_connection 成功探针
    httpx_mock.add_response(
        url="https://gen.invalid/v1/chat/completions",
        method="POST",
        status_code=200,
        json={
            "model": "gen-pro",
            "choices": [{"message": {"role": "assistant", "content": "OK"}}],
            "usage": {"prompt_tokens": 5, "completion_tokens": 1, "total_tokens": 6},
        },
    )
    probe_ok = await router.test_connection("generation")
    assert probe_ok["ok"] is True
    assert probe_ok["role"] == "generation"
    assert probe_ok["model"] == "gen-pro"
    assert probe_ok["base_url"] == "https://gen.invalid/v1/"
    assert isinstance(probe_ok["latency_ms"], (int, float))
    assert probe_ok["latency_ms"] >= 0
    assert secret_key not in json.dumps(probe_ok, ensure_ascii=False)

    # 3. test_connection 失败探针且日志脱敏
    with caplog.at_level(logging.WARNING):
        httpx_mock.add_response(
            url="https://gen.invalid/v1/chat/completions",
            method="POST",
            status_code=403,
            text=f"Forbidden for api key {secret_key}",
        )
        probe_fail = await router.test_connection("verification")

    assert probe_fail["ok"] is False
    assert probe_fail["role"] == "verification"
    assert secret_key not in probe_fail["message"]
    assert secret_key not in caplog.text


async def test_role_concurrency_limit_and_local_ollama_without_api_key(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证按角色 max_concurrency 并发限流与本地 Ollama 无密钥直连模式。"""
    _clear_learneasy_env(monkeypatch)

    loader = _build_loader(
        tmp_path,
        llm_yaml={
            "default": {
                "base_url": "http://127.0.0.1:11434/v1/chat/completions",
                "api_key": "",
                "model": "qwen2.5:14b",
                "timeout_seconds": 20.0,
                "max_retries": 0,
                "max_concurrency": 1,
            }
        },
    )

    active_count = 0
    max_observed = 0

    class _TrackingTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            nonlocal active_count, max_observed
            # 验证无 api_key 时不发送 Authorization 请求头，且 URL 未重复拼接 /chat/completions
            assert "authorization" not in {k.lower() for k in request.headers.keys()}
            assert str(request.url) == "http://127.0.0.1:11434/v1/chat/completions"

            active_count += 1
            max_observed = max(max_observed, active_count)
            await asyncio.sleep(0.02)
            active_count -= 1
            return httpx.Response(
                status_code=200,
                json={
                    "model": "qwen2.5:14b",
                    "choices": [{"message": {"role": "assistant", "content": "ok"}}],
                    "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
                },
            )

    async with httpx.AsyncClient(transport=_TrackingTransport()) as custom_client:
        router = LLMRouter(loader, http_client=custom_client)
        results = await asyncio.gather(
            router.chat("generation", [{"role": "user", "content": "1"}]),
            router.chat("generation", [{"role": "user", "content": "2"}]),
            router.chat("generation", [{"role": "user", "content": "3"}]),
        )

    assert len(results) == 3
    assert max_observed == 1


async def test_repo_settings_yaml_inheritance_and_loopback_proxy_isolation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    httpx_mock: HTTPXMock,
) -> None:
    """验证加载仓库 configs/settings.yaml 的默认参数继承，以及回环地址不被系统 SOCKS 代理阻断。"""
    _clear_learneasy_env(monkeypatch)
    repo_root = Path(__file__).resolve().parents[3]
    repo_yaml = repo_root / "configs" / "settings.yaml"

    db = DatabaseManager(tmp_path / "repo_cfg.db")
    db.run_migrations()
    secrets = SecretsStore(tmp_path / "secrets.json")
    loader = ConfigLoader(repo_yaml, db, secrets)

    monkeypatch.setenv("LEARNEASY_LLM__DEFAULT__BASE_URL", "http://127.0.0.1:11434/v1")
    monkeypatch.setenv("LEARNEASY_LLM__DEFAULT__MODEL", "qwen2.5:7b")
    # 模拟宿主机存在 SOCKS5 全局代理但测试访问本地回环模型端口
    monkeypatch.setenv("ALL_PROXY", "socks5://127.0.0.1:10809")

    router = LLMRouter(loader)
    cfg = router.resolve_role_config("vision")
    assert cfg.timeout_seconds == 60.0
    assert cfg.max_retries == 3
    assert cfg.temperature == 0.2
    assert cfg.max_concurrency == 2

    httpx_mock.add_response(
        url="http://127.0.0.1:11434/v1/chat/completions",
        method="POST",
        status_code=200,
        json={
            "model": "qwen2.5:7b",
            "choices": [{"message": {"role": "assistant", "content": "local-ok"}}],
            "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
        },
    )
    resp = await router.chat("vision", [{"role": "user", "content": "hi"}])
    assert resp.content == "local-ok"
