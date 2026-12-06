#!/usr/bin/env bash
# LearnEasy v2 Linux 启动器（用于 mips64el / loongarch64 等架构的系统 Python + 预置离线 wheel 模式）
set -euo pipefail

APP_ROOT="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
DATA_DIR="${LEARNEASY_DATA_DIR:-${XDG_DATA_HOME:-$HOME/.local/share}/LearnEasy}"
VENV_DIR="${DATA_DIR}/.venv"
mkdir -p "${DATA_DIR}"

export LEARNEASY_DATA_DIR="${DATA_DIR}"
export LEARNEASY_CONFIG_PATH="${APP_ROOT}/configs/settings.yaml"
export LEARNEASY_FRONTEND_DIST="${APP_ROOT}/frontend/dist"
export PYTHONPATH="${APP_ROOT}/backend:${PYTHONPATH:-}"

PYTHON_BIN="${LEARNEASY_PYTHON:-python3}"
if ! command -v "${PYTHON_BIN}" >/dev/null 2>&1; then
  echo "[LearnEasy] 未检测到 python3，请先安装 python3（如 sudo apt install python3 python3-venv）" >&2
  exit 1
fi

# 首次启动时建立复用系统原生包（--system-site-packages）的轻量环境并补齐随包纯 Python wheel
MARKER="${VENV_DIR}/.deps_ready_v2"
if [ ! -f "${MARKER}" ]; then
  echo "[LearnEasy] 首次启动正在初始化运行环境..."
  "${PYTHON_BIN}" -m venv --system-site-packages "${VENV_DIR}" || true
  if [ -x "${VENV_DIR}/bin/python" ] && [ -d "${APP_ROOT}/wheels" ]; then
    "${VENV_DIR}/bin/pip" install --no-index --find-links="${APP_ROOT}/wheels" \
      fastapi uvicorn pydantic pyyaml jinja2 python-multipart segno httpx socksio 2>/dev/null || true
    touch "${MARKER}"
  fi
fi

RUN_PY="${PYTHON_BIN}"
if [ -x "${VENV_DIR}/bin/python" ]; then
  RUN_PY="${VENV_DIR}/bin/python"
fi

exec "${RUN_PY}" "${APP_ROOT}/desktop/launcher.py" "$@"
