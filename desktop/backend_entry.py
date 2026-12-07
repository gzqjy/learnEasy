"""LearnEasy v2 Electron 托管无头纯后端服务入口（供 PyInstaller 打包与开发态直跑共用）。

职责边界：
1. 仅负责启动 FastAPI + Uvicorn HTTP 服务（不拉起 pywebview 或外部浏览器）；
2. 自动将数据目录映射至系统用户应用目录，同步实际监听 host/port 至环境变量以对齐局域网手机扫码二维码；
3. 接收 SIGTERM / SIGINT 后优雅退出，触发 FastAPI lifespan 完整清理后台任务与按需 Ollama 进程。
"""

from __future__ import annotations

import argparse
import os
import signal
import sys
from pathlib import Path

# 确保开发环境直接运行本脚本时也能导入 backend/app
_THIS_DIR = Path(__file__).resolve().parent
_BACKEND_DIR = _THIS_DIR.parent / "backend"
if not getattr(sys, "frozen", False) and _BACKEND_DIR.is_dir():
    sys.path.insert(0, str(_BACKEND_DIR))

import uvicorn  # noqa: E402

from app.core.config import get_bundle_root, get_user_data_dir  # noqa: E402
from app.main import create_app  # noqa: E402


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="LearnEasy v2 Electron 托管纯后端服务")
    parser.add_argument(
        "--host",
        default=os.environ.get("LEARNEASY_SERVER__HOST", "0.0.0.0"),
        help="监听地址（默认 0.0.0.0 支持家庭局域网扫码）",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("LEARNEASY_SERVER__PORT", "8765") or "8765"),
        help="监听端口（由 Electron 动态分配并传入）",
    )
    parser.add_argument(
        "--log-level",
        default=os.environ.get("LEARNEASY_LOG_LEVEL", "warning"),
        help="Uvicorn 日志级别",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.port < 1 or args.port > 65535:
        sys.stderr.write(f"[LearnEasy Backend] 非法端口号: {args.port}\n")
        return 2

    data_dir = get_user_data_dir()
    data_dir.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("LEARNEASY_DATA_DIR", str(data_dir))
    # 强制同步实际监听 host/port，确保局域网二维码 URL 带上真实端口
    os.environ["LEARNEASY_SERVER__HOST"] = str(args.host)
    os.environ["LEARNEASY_SERVER__PORT"] = str(args.port)

    bundle_root = get_bundle_root()
    cfg_file = bundle_root / "configs" / "settings.yaml"
    if cfg_file.is_file():
        os.environ.setdefault("LEARNEASY_CONFIG_PATH", str(cfg_file))

    dist_dir = bundle_root / "frontend" / "dist"
    if dist_dir.is_dir():
        os.environ.setdefault("LEARNEASY_FRONTEND_DIST", str(dist_dir))

    app = create_app(frontend_dist_dir=dist_dir if dist_dir.is_dir() else None)
    uv_cfg = uvicorn.Config(
        app,
        host=str(args.host),
        port=int(args.port),
        log_level=str(args.log_level).lower(),
        access_log=False,
    )
    server = uvicorn.Server(uv_cfg)

    def _handle_stop(_signum: int = 0, _frame: object = None) -> None:
        server.should_exit = True

    for sig_name in ("SIGTERM", "SIGINT"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                signal.signal(sig, _handle_stop)
            except Exception:
                pass

    print(
        f"[LearnEasy Backend] starting on http://{args.host}:{args.port} (data={data_dir})",
        flush=True,
    )
    server.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
