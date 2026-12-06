#!/usr/bin/env bash
# 在目标架构 Linux 容器（arm64 / mips64el / loongarch64）内构建 PyInstaller 独立可执行一体包。
# 核心提速策略：优先通过 Debian apt 预装预编译的原生 C/C++/Rust 扩展（python3-fitz / python3-pil /
# python3-pydantic / python3-yaml），再利用 --system-site-packages venv 仅现场编译 PyInstaller 极小的
# C bootloader 并补齐缺失纯 Python 依赖，避免在 QEMU 下耗时数小时编译 MuPDF / Rust。
set -euo pipefail

ARCH_LABEL="${1:?missing arch_label (mips64el|loongarch64|arm64)}"
DEB_ARCH="${2:?missing deb_arch (mips64el|loong64|arm64)}"
APP_VERSION="${3:-2.0.0}"

export DEBIAN_FRONTEND=noninteractive
echo "=== [LearnEasy] Building PyInstaller frozen bundle inside $(uname -m) container (${ARCH_LABEL}) ==="

apt-get update
apt-get install -y --no-install-recommends \
  ca-certificates \
  binutils \
  build-essential \
  dpkg \
  python3 \
  python3-dev \
  python3-pip \
  python3-venv \
  zlib1g-dev \
  python3-pil \
  python3-yaml \
  python3-jinja2

# 按发行版可用性尽量通过 apt 预装预编译的原生/重型 Python 依赖（任一包在当前镜像不存在时平滑跳过）
for pkg in \
  python3-fitz \
  python3-pymupdf \
  python3-pydantic \
  python3-pydantic-core \
  python3-fastapi \
  python3-starlette \
  python3-uvicorn \
  python3-httpx \
  python3-socksio \
  python3-multipart \
  python3-segno \
  python3-anyio; do
  apt-get install -y --no-install-recommends "${pkg}" 2>/dev/null || true
done

VENV="/tmp/learneasy-pyi-venv"
rm -rf "${VENV}"
python3 -m venv --system-site-packages "${VENV}"
# shellcheck disable=SC1091
source "${VENV}/bin/activate"

# 仅补齐系统 apt 未覆盖到的依赖（已有系统原生扩展直接命中满足，不触发重编译）
python -m pip install --no-cache-dir --prefer-binary \
  fastapi uvicorn pydantic httpx socksio pyyaml jinja2 python-multipart segno pillow

# 确保 PyMuPDF 可导入（若 apt 未提供 python3-fitz 则回退 pip 安装）
if ! python -c "import fitz" 2>/dev/null && ! python -c "import pymupdf" 2>/dev/null; then
  python -m pip install --no-cache-dir --prefer-binary pymupdf
fi

# 安装 PyInstaller（若当前架构无预编译 bootloader，pip 会自动调用 gcc 编译极小的 C bootloader）
python -m pip install --no-cache-dir pyinstaller

# 生成图标并用 PyInstaller 打包独立可执行一体包
python desktop/generate_icons.py
rm -rf build dist
pyinstaller --noconfirm desktop/learneasy.spec

# 验证产出的 ELF 二进制
ls -lh dist/LearnEasy/LearnEasy
file dist/LearnEasy/LearnEasy || true

# 打包为 .tar.gz 与 .deb
bash desktop/linux/build_linux_pkg.sh "${ARCH_LABEL}" "${DEB_ARCH}" frozen "${APP_VERSION}"
