"""LearnEasy v2 Antigravity MCP App 服务器端到端单元测试。"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.mcp_server import APP_URI, MIME_MCP_APP, LearnEasyMcpServer


@pytest.mark.asyncio
async def test_mcp_app_protocol_and_api_proxy(tmp_path: Path) -> None:
    cfg_file = tmp_path / "settings.yaml"
    cfg_file.write_text(
        f"""
server:
  host: "0.0.0.0"
  port: 8765
paths:
  data_dir: "{tmp_path / 'data'}"
  db_path: "{tmp_path / 'data' / 'mcp_test.db'}"
  secrets_path: "{tmp_path / 'data' / 'secrets.json'}"
  uploads_dir: "{tmp_path / 'data' / 'uploads'}"
  exports_dir: "{tmp_path / 'data' / 'exports'}"
  katex_dir: "{Path(__file__).resolve().parents[1] / 'app' / 'infra' / 'katex'}"
""",
        encoding="utf-8",
    )
    html_file = tmp_path / "app.html"
    html_file.write_text("<!doctype html><html><body>LearnEasy MCP App</body></html>", encoding="utf-8")

    server = LearnEasyMcpServer(config_path=cfg_file, html_path=html_file)

    # 1. initialize 握手
    init_res = await server.handle_message(
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}}
    )
    assert init_res is not None
    assert init_res["result"]["serverInfo"]["name"] == "learneasy"
    assert "tools" in init_res["result"]["capabilities"]
    assert "resources" in init_res["result"]["capabilities"]

    # 2. resources/list & resources/read 返回 text/html;profile=mcp-app
    res_list = await server.handle_message({"jsonrpc": "2.0", "id": 2, "method": "resources/list", "params": {}})
    assert res_list["result"]["resources"][0]["uri"] == APP_URI
    assert res_list["result"]["resources"][0]["mimeType"] == MIME_MCP_APP

    res_read = await server.handle_message(
        {"jsonrpc": "2.0", "id": 3, "method": "resources/read", "params": {"uri": APP_URI}}
    )
    content = res_read["result"]["contents"][0]
    assert content["mimeType"] == MIME_MCP_APP
    assert "LearnEasy MCP App" in content["text"]

    # 3. tools/list 声明 aux_pane 与 global 双入口及 app-only 代理工具
    tools_res = await server.handle_message({"jsonrpc": "2.0", "id": 4, "method": "tools/list", "params": {}})
    tools = {t["name"]: t for t in tools_res["result"]["tools"]}
    assert "open_learneasy" in tools
    assert "learneasy_api" in tools
    entrypoints = tools["open_learneasy"]["_meta"]["com.google.antigravity/ui"]["entrypoints"]
    assert {e["type"] for e in entrypoints} == {"aux_pane", "global"}
    assert tools["learneasy_api"]["_meta"]["ui"]["visibility"] == ["app"]

    # 4. open_learneasy 工具返回结构化 tab
    open_res = await server.handle_message(
        {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "open_learneasy", "arguments": {"tab": "mistakes"}}}
    )
    assert open_res["result"]["structuredContent"]["tab"] == "mistakes"

    # 5. learneasy_api 代理健康检查、学生列表与非法路径拦截
    health_res = await server.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 6,
            "method": "tools/call",
            "params": {"name": "learneasy_api", "arguments": {"method": "GET", "path": "/api/health"}},
        }
    )
    assert health_res["result"]["isError"] is False
    assert health_res["result"]["structuredContent"]["data"]["status"] == "ok"

    denied = await server.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 7,
            "method": "tools/call",
            "params": {"name": "learneasy_api", "arguments": {"method": "GET", "path": "/etc/passwd"}},
        }
    )
    assert denied["result"]["isError"] is True
    assert denied["result"]["structuredContent"]["status"] == 403

    # 6. tasks/overview 与 open_learneasy(tab="tasks") 正常响应
    tasks_res = await server.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 8,
            "method": "tools/call",
            "params": {"name": "learneasy_api", "arguments": {"method": "GET", "path": "/api/tasks/overview"}},
        }
    )
    assert tasks_res["result"]["isError"] is False
    assert "bookshelf_groups" in tasks_res["result"]["structuredContent"]["data"]
    assert "exam_groups" in tasks_res["result"]["structuredContent"]["data"]

    open_tasks = await server.handle_message(
        {"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {"name": "open_learneasy", "arguments": {"tab": "tasks"}}}
    )
    assert open_tasks["result"]["structuredContent"]["tab"] == "tasks"

    # 7. 配置 live_backend_url 时不急切初始化本地容器（避免启动时误打断 8765 活跃任务）
    proxy_srv = LearnEasyMcpServer(config_path=cfg_file, html_path=html_file, live_backend_url="http://127.0.0.1:18765")
    assert proxy_srv._container is None
    assert proxy_srv._transport is None
