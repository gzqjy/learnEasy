# -*- mode: python ; coding: utf-8 -*-
"""LearnEasy v2 跨平台 PyInstaller 打包配置（支持 macOS .app 与 Windows .exe 目录包）。"""

import os
import sys
from pathlib import Path
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = Path(SPECPATH).resolve().parent
BACKEND = ROOT / "backend"
FRONTEND_DIST = ROOT / "frontend" / "dist"
ASSETS = ROOT / "desktop" / "assets"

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

excludes = ["tkinter", "matplotlib", "scipy", "pandas", "torch", "tensorflow"]
if sys.platform == "darwin":
    hiddenimports += collect_submodules("webview") + ["objc", "Foundation", "AppKit", "WebKit"]
elif sys.platform == "win32":
    hiddenimports += collect_submodules("webview") + ["clr", "pythonnet"]
    try:
        datas += collect_data_files("webview")
    except Exception:
        pass
else:
    # Linux 独立包不捆绑系统耦合的 GTK/Qt，启动器优先使用 Chromium/Chrome --app 独立窗口或系统浏览器（零报错）
    excludes.append("webview")

icon_file = None
if sys.platform == "darwin" and (ASSETS / "icon.icns").is_file():
    icon_file = str(ASSETS / "icon.icns")
elif sys.platform == "win32" and (ASSETS / "icon.ico").is_file():
    icon_file = str(ASSETS / "icon.ico")
elif (ASSETS / "icon.png").is_file():
    icon_file = str(ASSETS / "icon.png")

a = Analysis(
    [str(ROOT / "desktop" / "launcher.py")],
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
    name="LearnEasy",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=sys.platform.startswith("linux"),
    icon=icon_file,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="LearnEasy",
)

if sys.platform == "darwin":
    app = BUNDLE(
        coll,
        name="LearnEasy.app",
        icon=icon_file,
        bundle_identifier="com.learneasy.desktop",
        info_plist={
            "CFBundleShortVersionString": os.environ.get("APP_VERSION", "2.0.0"),
            "CFBundleName": "LearnEasy",
            "CFBundleDisplayName": "LearnEasy",
            "NSHighResolutionCapable": True,
            "NSLocalNetworkUsageDescription": "LearnEasy 需要开放局域网端口以供同一 Wi-Fi 下的手机与平板扫码连接。",
        },
    )
