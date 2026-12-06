#!/usr/bin/env bash
# LearnEasy v2 Linux 通用打包脚本（产出 .tar.gz + .deb）
# 用法：
#   bash desktop/linux/build_linux_pkg.sh <arch_label> <deb_arch> <mode> [version]
# 示例：
#   bash desktop/linux/build_linux_pkg.sh amd64 amd64 frozen 2.0.0
#   bash desktop/linux/build_linux_pkg.sh arm64 arm64 frozen 2.0.0
#   bash desktop/linux/build_linux_pkg.sh mips64el mips64el portable 2.0.0
#   bash desktop/linux/build_linux_pkg.sh loongarch64 loong64 portable 2.0.0
set -euo pipefail

ARCH_LABEL="${1:?missing arch_label (amd64|arm64|mips64el|loongarch64)}"
DEB_ARCH="${2:?missing deb_arch (amd64|arm64|mips64el|loong64)}"
MODE="${3:?missing mode (frozen|portable)}"
VERSION="${4:-2.0.0}"
VERSION="${VERSION#v}"

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
OUT_DIR="${ROOT}/dist-release"
WORK_DIR="${ROOT}/build-linux-${ARCH_LABEL}"
STAGE_OPT="${WORK_DIR}/opt/learneasy"
DEB_ROOT="${WORK_DIR}/deb-root"

rm -rf "${WORK_DIR}"
mkdir -p "${OUT_DIR}" "${STAGE_OPT}" "${DEB_ROOT}/DEBIAN" \
  "${DEB_ROOT}/opt" "${DEB_ROOT}/usr/bin" \
  "${DEB_ROOT}/usr/share/applications" \
  "${DEB_ROOT}/usr/share/icons/hicolor/256x256/apps"

if [ "${MODE}" = "frozen" ]; then
  if [ ! -d "${ROOT}/dist/LearnEasy" ]; then
    echo "ERROR: PyInstaller dist/LearnEasy not found for frozen build." >&2
    exit 1
  fi
  cp -a "${ROOT}/dist/LearnEasy/." "${STAGE_OPT}/"
  chmod +x "${STAGE_OPT}/LearnEasy"
  EXEC_TARGET="/opt/learneasy/LearnEasy"
  DEPENDS="libc6, libstdc++6, xdg-utils"
else
  # portable 模式（面向 mips64el / loongarch64 龙芯等信创 Linux，复用系统原生包 + 预置纯 Python wheels）
  mkdir -p "${STAGE_OPT}/backend" "${STAGE_OPT}/configs" "${STAGE_OPT}/desktop" "${STAGE_OPT}/frontend" "${STAGE_OPT}/wheels"
  cp -a "${ROOT}/backend/app" "${STAGE_OPT}/backend/"
  cp -a "${ROOT}/backend/pyproject.toml" "${STAGE_OPT}/backend/"
  cp -a "${ROOT}/configs/settings.yaml" "${STAGE_OPT}/configs/"
  cp -a "${ROOT}/desktop/launcher.py" "${STAGE_OPT}/desktop/"
  cp -a "${ROOT}/desktop/linux/learneasy-launcher.sh" "${STAGE_OPT}/learneasy"
  chmod +x "${STAGE_OPT}/learneasy"
  if [ -d "${ROOT}/frontend/dist" ]; then
    cp -a "${ROOT}/frontend/dist" "${STAGE_OPT}/frontend/"
  fi
  if [ -d "${ROOT}/build-pure-wheels" ]; then
    cp -a "${ROOT}/build-pure-wheels/." "${STAGE_OPT}/wheels/" || true
  fi
  EXEC_TARGET="/opt/learneasy/learneasy"
  DEPENDS="python3 (>= 3.10), python3-venv, python3-pip, xdg-utils"
fi

# 附带免 dpkg 一键安装脚本（方便任意 Linux / UOS / 麒麟 / Loongnix 解压即用）
cat > "${STAGE_OPT}/install.sh" <<EOF
#!/usr/bin/env bash
set -euo pipefail
SRC="\$(cd "\$(dirname "\$0")" && pwd)"
PREFIX="\${1:-\$HOME/.local}"
APP_DIR="\${PREFIX}/opt/learneasy"
mkdir -p "\${APP_DIR}" "\${PREFIX}/bin" "\${PREFIX}/share/applications" "\${PREFIX}/share/icons/hicolor/256x256/apps"
cp -a "\${SRC}/." "\${APP_DIR}/"
if [ -x "\${APP_DIR}/LearnEasy" ]; then
  ln -sf "\${APP_DIR}/LearnEasy" "\${PREFIX}/bin/learneasy"
else
  ln -sf "\${APP_DIR}/learneasy" "\${PREFIX}/bin/learneasy"
fi
if [ -f "\${APP_DIR}/learneasy.png" ]; then
  cp -f "\${APP_DIR}/learneasy.png" "\${PREFIX}/share/icons/hicolor/256x256/apps/learneasy.png"
fi
sed "s|Exec=/usr/bin/learneasy|Exec=\${PREFIX}/bin/learneasy|g" "\${APP_DIR}/learneasy.desktop" > "\${PREFIX}/share/applications/learneasy.desktop"
echo "✅ LearnEasy 已安装到 \${APP_DIR}，运行 \${PREFIX}/bin/learneasy 即可启动！"
EOF
chmod +x "${STAGE_OPT}/install.sh"

cp -f "${ROOT}/desktop/linux/learneasy.desktop" "${STAGE_OPT}/learneasy.desktop"
if [ -f "${ROOT}/desktop/assets/icon.png" ]; then
  cp -f "${ROOT}/desktop/assets/icon.png" "${STAGE_OPT}/learneasy.png"
  cp -f "${ROOT}/desktop/assets/icon.png" "${DEB_ROOT}/usr/share/icons/hicolor/256x256/apps/learneasy.png"
fi

# 1. 产出 .tar.gz 压缩包
TAR_PATH="${OUT_DIR}/LearnEasy-Linux-${ARCH_LABEL}-${VERSION}.tar.gz"
tar -C "${WORK_DIR}/opt" -czf "${TAR_PATH}" learneasy
echo "Built tarball: ${TAR_PATH}"

# 2. 产出 .deb 安装包（若系统有 dpkg-deb）
if command -v dpkg-deb >/dev/null 2>&1; then
  mkdir -p "${DEB_ROOT}/opt/learneasy"
  cp -a "${STAGE_OPT}/." "${DEB_ROOT}/opt/learneasy/"
  ln -sf "${EXEC_TARGET}" "${DEB_ROOT}/usr/bin/learneasy"
  cp -f "${ROOT}/desktop/linux/learneasy.desktop" "${DEB_ROOT}/usr/share/applications/learneasy.desktop"
  cat > "${DEB_ROOT}/DEBIAN/control" <<EOF
Package: learneasy
Version: ${VERSION}
Section: education
Priority: optional
Architecture: ${DEB_ARCH}
Maintainer: LearnEasy <noreply@learneasy.local>
Depends: ${DEPENDS}
Recommends: python3-pil, python3-yaml, python3-jinja2, chromium | firefox
Description: LearnEasy v2 AI Learning & Exam Studio (${ARCH_LABEL})
 K-12 AI learning closed-loop system with textbook parsing, knowledge guides,
 breakthrough drills, smart exam generation, and FSRS mistake tracking.
EOF
  DEB_PATH="${OUT_DIR}/LearnEasy-Linux-${ARCH_LABEL}-${VERSION}.deb"
  chmod 0755 "${DEB_ROOT}/DEBIAN"
  chmod 0644 "${DEB_ROOT}/DEBIAN/control"
  dpkg-deb --root-owner-group --build "${DEB_ROOT}" "${DEB_PATH}"
  echo "Built deb: ${DEB_PATH}"
fi
