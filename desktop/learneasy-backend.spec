# -*- mode: python ; coding: utf-8 -*-
"""LearnEasy v2 Electron 桌面端内嵌纯后端 PyInstaller 打包配置（macOS / Windows / Linux 通用）。"""

import sys
from pathlib import Path
from PyInstaller.utils.hooks import collect_submodules

ROOT = Path(SPECPATH).resolve().parent
BACKEND = ROOT / "backend"
FRONTEND_DIST = ROOT / "frontend" / "dist"

datas = [
    (str(ROOT / "configs" / "settings.yaml"), "configs"),
    (str(BACKEND / "app" / "templates"), "app/templates"),
]
if FRONTEND_DIST.is_dir():
    datas.append((str(FRONTEND_DIST), "frontend/dist"))
katex_dir = BACKEND / "app" / "infra" / "katex"
if katex_dir.is_dir():
    datas.append((str(katex_dir), "backend/app/infra/katex"))

hiddenimports = (
    collect_submodules("app")
    + collect_submodules("uvicorn")
    + collect_submodules("fastapi")
    + collect_submodules("starlette")
    + collect_submodules("pydantic")
    + [
        "multipart",
        "python_multipart",
        "jinja2",
        "yaml",
        "httpx",
        "socksio",
        "fitz",
        "pymupdf",
        "pydantic_core",
        "PIL",
        "segno",
    ]
)

# 纯后端包彻底排除一切 GUI 桌面依赖，大幅减小体积并零 GTK/Qt/WebView 耦合
excludes = [
    "webview",
    "tkinter",
    "matplotlib",
    "scipy",
    "pandas",
    "torch",
    "tensorflow",
    "PyQt5",
    "PyQt6",
    "PySide6",
    "gi",
]

a = Analysis(
    [str(ROOT / "desktop" / "backend_entry.py")],
    pathex=[str(BACKEND), str(ROOT)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="learneasy-backend",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    # Windows 下不弹出黑色控制台窗口
    console=not sys.platform.startswith("win"),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="learneasy-backend",
)
