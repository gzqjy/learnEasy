"""LearnEasy v2 Antigravity MCP App 服务器（SEP-1865 / Antigravity App & App Remote 原生兼容）。

核心机制：
1. 通过 `ui://learneasy/app.html` (`text/html;profile=mcp-app`) 提供自包含单文件移动优先 Vue 3 应用；
2. 声明 `aux_pane`（右侧辅助面板）与 `global`（左侧全屏入口）双入口，支持桌面端与手机端 Antigravity App Remote 零端口映射直接交互；
3. 提供仅 App 可见的 `learneasy_api` 工具，直接通过进程内 ASGI Transport 转发所有 REST 请求、图片上传与 PDF 导出，与本地 SQLite WAL 数据库及 0600 密钥库实时共享状态。
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import sys
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import httpx

from app.api.container import AppContainer
from app.main import create_app

# 所有日志必须输出至 stderr，绝不污染 stdout JSON-RPC 通道
logging.basicConfig(
    level=logging.WARNING,
    stream=sys.stderr,
    format="[learneasy-mcp] %(levelname)s %(message)s",
)
logger = logging.getLogger("learneasy.mcp")

APP_URI = "ui://learneasy/app.html"
MIME_MCP_APP = "text/html;profile=mcp-app"
_REPO_ROOT = Path(__file__).resolve().parents[2]


def _resolve_mcp_html_path() -> Path:
    env_path = os.environ.get("LEARNEASY_MCP_APP_HTML", "").strip()
    if env_path:
        return Path(env_path).expanduser().resolve()
    return (_REPO_ROOT / "frontend" / "dist-mcp" / "index.html").resolve()


def _extract_filename_from_disposition(header_val: str) -> str:
    if not header_val:
        return "learneasy_export.pdf"
    for part in header_val.split(";"):
        part = part.strip()
        if part.lower().startswith("filename*="):
            raw = part.split("=", 1)[1].strip().strip('"')
            if "''" in raw:
                raw = raw.split("''", 1)[1]
            return unquote(raw) or "learneasy_export.pdf"
        if part.lower().startswith("filename="):
            return part.split("=", 1)[1].strip().strip('"') or "learneasy_export.pdf"
    return "learneasy_export.pdf"


class LearnEasyMcpServer:
    """零第三方依赖的标准 MCP JSON-RPC 2.0 服务端，内嵌 LearnEasy FastAPI ASGI 实例。"""

    def __init__(
        self,
        *,
        config_path: Path | str | None = None,
        html_path: Path | str | None = None,
        live_backend_url: str | None = None,
    ) -> None:
        self._config_path = config_path
        self._html_path_override = Path(html_path).resolve() if html_path else None
        self._container: AppContainer | None = None
        self._fastapi_app: Any | None = None
        self._transport: httpx.ASGITransport | None = None
        # 若显式传入测试用 config_path/html_path，默认隔离在进程内 ASGI；生产 MCP 优先透传实时本地 127.0.0.1:8765 后端，
        # 且惰性初始化进程内回退容器，避免 MCP 插件启动/重启时调用 startup() 误把 8765 正在执行的任务标为 interrupted
        if live_backend_url is not None:
            self._live_backend_url = live_backend_url.strip().rstrip("/")
        elif config_path is not None or html_path is not None:
            self._live_backend_url = ""
        else:
            env_url = os.environ.get("LEARNEASY_MCP_LIVE_BACKEND_URL", "http://127.0.0.1:8765").strip()
            self._live_backend_url = env_url.rstrip("/")

        if not self._live_backend_url:
            self._ensure_fallback_transport()

    def _ensure_fallback_transport(self) -> httpx.ASGITransport:
        if self._transport is None:
            self._container = AppContainer.from_config(config_path=self._config_path)
            self._container.startup()
            self._fastapi_app = create_app(container=self._container)
            self._transport = httpx.ASGITransport(app=self._fastapi_app)
        return self._transport

    def _read_app_html(self) -> str:
        path = self._html_path_override or _resolve_mcp_html_path()
        if not path.is_file():
            return (
                "<!doctype html><html lang='zh-CN'><meta charset='utf-8'/>"
                "<body style='font-family:sans-serif;padding:24px;'>"
                "<h3>LearnEasy MCP App 尚未构建</h3>"
                "<p>请在仓库根目录执行 <code>npm --prefix frontend run build:mcp</code> 后重新打开。</p>"
                "</body></html>"
            )
        return path.read_text(encoding="utf-8")

    def _tools_list(self) -> list[dict[str, Any]]:
        return [
            {
                "name": "open_learneasy",
                "title": "LearnEasy",
                "description": (
                    "打开 LearnEasy v2 智能学习工作台界面（支持手机端 Antigravity App Remote 与桌面端）："
                    "包含知识点梳理、难点提高、四类智能组卷与二维码、错题 FSRS 掌握算法、拍照讲解与系统设置。"
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "tab": {
                            "type": "string",
                            "enum": ["knowledge", "breakthrough", "exams", "mistakes", "settings", "tasks"],
                            "description": "可选默认展示的模块页签",
                        }
                    },
                    "additionalProperties": False,
                },
                "_meta": {
                    "ui": {"resourceUri": APP_URI},
                    "ui/resourceUri": APP_URI,
                    "com.google.antigravity/ui": {
                        "entrypoints": [
                            {"type": "aux_pane", "title": "LearnEasy"},
                            {"type": "global", "title": "LearnEasy"},
                        ]
                    },
                },
            },
            {
                "name": "learneasy_api",
                "title": "LearnEasy Internal API Proxy",
                "description": "App-only bridge forwarding LearnEasy MCP App UI calls to the local FastAPI backend.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "method": {"type": "string", "enum": ["GET", "POST", "PUT", "DELETE"]},
                        "path": {"type": "string"},
                        "body": {"type": "object"},
                        "form_fields": {"type": "object"},
                        "file_field": {"type": "string"},
                        "file_name": {"type": "string"},
                        "file_mime": {"type": "string"},
                        "file_base64": {"type": "string"},
                        "expect_binary": {"type": "boolean"},
                    },
                    "required": ["method", "path"],
                    "additionalProperties": True,
                },
                "_meta": {
                    "ui": {"visibility": ["app"]},
                },
            },
        ]

    async def _call_api_proxy(self, args: dict[str, Any]) -> dict[str, Any]:
        method = str(args.get("method") or "GET").upper().strip()
        path = str(args.get("path") or "").strip()
        if method not in ("GET", "POST", "PUT", "DELETE"):
            return {"ok": False, "status": 400, "error": f"不支持的 HTTP 方法: {method}"}
        if not (path.startswith("/api/") or path.startswith("/uploads/")):
            return {"ok": False, "status": 403, "error": f"仅允许访问 LearnEasy /api/ 与 /uploads/ 路径: {path}"}

        req_kwargs: dict[str, Any] = {}
        file_b64 = args.get("file_base64")
        if isinstance(file_b64, str) and file_b64:
            try:
                raw_bytes = base64.b64decode(file_b64)
            except Exception as exc:
                return {"ok": False, "status": 400, "error": f"无效的 Base64 文件数据: {exc}"}
            field_name = str(args.get("file_field") or "file")
            file_name = str(args.get("file_name") or "upload.bin")
            file_mime = str(args.get("file_mime") or "application/octet-stream")
            req_kwargs["files"] = {field_name: (file_name, raw_bytes, file_mime)}
            form_fields = args.get("form_fields")
            if isinstance(form_fields, dict):
                req_kwargs["data"] = {str(k): str(v) for k, v in form_fields.items() if v is not None}
        elif args.get("body") is not None:
            req_kwargs["json"] = args["body"]

        resp: httpx.Response | None = None
        if self._live_backend_url:
            try:
                live_timeout = httpx.Timeout(360.0, connect=1.5)
                async with httpx.AsyncClient(
                    base_url=self._live_backend_url,
                    timeout=live_timeout,
                    trust_env=False,
                ) as live_client:
                    resp = await live_client.request(method, path, **req_kwargs)
            except (httpx.ConnectError, httpx.ConnectTimeout):
                resp = None

        if resp is None:
            transport = self._ensure_fallback_transport()
            async with httpx.AsyncClient(
                transport=transport,
                base_url="http://learneasy.local",
                timeout=360.0,
            ) as client:
                resp = await client.request(method, path, **req_kwargs)

        ct = (resp.headers.get("content-type") or "").lower()
        want_binary = bool(args.get("expect_binary")) or ct.startswith("application/pdf") or ct.startswith("image/")
        if want_binary and resp.status_code < 400:
            b64_out = base64.b64encode(resp.content).decode("ascii")
            return {
                "ok": True,
                "status": resp.status_code,
                "binary_base64": b64_out,
                "content_type": ct.split(";")[0].strip() or "application/octet-stream",
                "filename": _extract_filename_from_disposition(resp.headers.get("content-disposition") or ""),
            }

        try:
            payload = resp.json()
        except Exception:
            payload = {"text": resp.text[:4000]}

        if resp.status_code >= 400:
            detail = payload.get("detail") if isinstance(payload, dict) else None
            err_msg = detail.get("message") if isinstance(detail, dict) else (str(detail) if detail else f"HTTP {resp.status_code}")
            return {"ok": False, "status": resp.status_code, "error": err_msg, "data": payload}

        return {"ok": True, "status": resp.status_code, "data": payload}

    async def handle_message(self, msg: dict[str, Any]) -> dict[str, Any] | None:
        method = msg.get("method")
        msg_id = msg.get("id")
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}

        # Notifications have no id -> no response required
        if msg_id is None:
            return None

        try:
            if method == "initialize":
                client_ver = str(params.get("protocolVersion") or "2025-03-26")
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "protocolVersion": client_ver,
                        "capabilities": {
                            "tools": {"listChanged": False},
                            "resources": {"subscribe": False, "listChanged": False},
                        },
                        "serverInfo": {"name": "learneasy", "version": "2.0.0"},
                    },
                }

            if method == "ping":
                return {"jsonrpc": "2.0", "id": msg_id, "result": {}}

            if method == "resources/list":
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "resources": [
                            {
                                "uri": APP_URI,
                                "name": "LearnEasy v2",
                                "description": "LearnEasy v2 个人与家庭 AI 智能学习系统（适配手机端 Antigravity App Remote 与桌面端）",
                                "mimeType": MIME_MCP_APP,
                                "_meta": {"ui": {"prefersBorder": False}},
                            }
                        ]
                    },
                }

            if method == "resources/read":
                uri = str(params.get("uri") or "")
                if uri != APP_URI:
                    return {
                        "jsonrpc": "2.0",
                        "id": msg_id,
                        "error": {"code": -32002, "message": f"Resource not found: {uri}"},
                    }
                html_text = self._read_app_html()
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "contents": [
                            {
                                "uri": APP_URI,
                                "mimeType": MIME_MCP_APP,
                                "text": html_text,
                                "_meta": {"ui": {"prefersBorder": False}},
                            }
                        ]
                    },
                }

            if method == "tools/list":
                return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": self._tools_list()}}

            if method == "tools/call":
                tool_name = str(params.get("name") or "")
                tool_args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}

                if tool_name == "open_learneasy":
                    tab = str(tool_args.get("tab") or "knowledge")
                    if tab not in ("knowledge", "breakthrough", "exams", "mistakes", "settings", "tasks"):
                        tab = "knowledge"
                    return {
                        "jsonrpc": "2.0",
                        "id": msg_id,
                        "result": {
                            "content": [{"type": "text", "text": f"已打开 LearnEasy v2（当前模块：{tab}）。"}],
                            "structuredContent": {"tab": tab, "version": "2.0.0"},
                        },
                    }

                if tool_name == "learneasy_api":
                    res = await self._call_api_proxy(tool_args)
                    return {
                        "jsonrpc": "2.0",
                        "id": msg_id,
                        "result": {
                            "content": [{"type": "text", "text": json.dumps({"ok": res.get("ok"), "status": res.get("status")}, ensure_ascii=False)}],
                            "structuredContent": res,
                            "isError": not bool(res.get("ok")),
                        },
                    }

                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "error": {"code": -32601, "message": f"Unknown tool: {tool_name}"},
                }

            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {"code": -32601, "message": f"Method not found: {method}"},
            }
        except Exception as exc:
            logger.exception("MCP 请求处理异常 (%s): %s", method, exc)
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {"code": -32603, "message": str(exc)},
            }

    async def run_stdio(self) -> None:
        loop = asyncio.get_running_loop()
        try:
            while True:
                raw_line = await loop.run_in_executor(None, sys.stdin.readline)
                if not raw_line:
                    break
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(msg, dict):
                    continue
                response = await self.handle_message(msg)
                if response is not None:
                    sys.stdout.write(json.dumps(response, ensure_ascii=False, separators=(",", ":")) + "\n")
                    sys.stdout.flush()
        finally:
            if self._container is not None:
                await self._container.pipeline.shutdown()


def main() -> None:
    server = LearnEasyMcpServer()
    asyncio.run(server.run_stdio())


if __name__ == "__main__":
    main()
