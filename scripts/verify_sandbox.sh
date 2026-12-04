#!/usr/bin/env bash
# LearnEasy MVP 一键全链路沙箱验收脚本
# 执行范围：工具链探测 -> 前端 Vitest 与 Vite 生产构建 -> 后端全量单元测试（-W error） -> 小/初/高全链路离线 E2E 测试（-W error，含真实 Pandoc 与真实 Chrome）

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

# 确保用户级本地二进制目录（例如 ~/.local/bin 中的 npm / node）位于 PATH 中
if [[ -d "${HOME}/.local/bin" && ":${PATH}:" != *":${HOME}/.local/bin:"* ]]; then
  export PATH="${HOME}/.local/bin:${PATH}"
fi

# 清理可能干扰离线可复现测试的环境变量
unset LEARNEASY_LIVE_TEST || true
for env_name in $(env | awk -F= '/^LEARNEASY_/{print $1}'); do
  unset "$env_name"
done

PYTEST_BIN="${REPO_ROOT}/.venv/bin/pytest"
if [[ ! -x "$PYTEST_BIN" ]]; then
  echo "[错误] 未找到后端测试 runner: ${PYTEST_BIN}" >&2
  exit 1
fi

for tool in pandoc google-chrome npm node; do
  if ! command -v "$tool" >/dev/null 2>&1; then
    echo "[错误] 缺少必需系统工具: ${tool}（当前 PATH=${PATH}）" >&2
    exit 1
  fi
done

KATEX_DIR="${REPO_ROOT}/backend/app/exporter/static/katex"
if [[ ! -f "${KATEX_DIR}/katex.min.js" || ! -f "${KATEX_DIR}/katex.min.css" ]]; then
  echo "[错误] 离线 KaTeX 静态资源不完整: ${KATEX_DIR}" >&2
  exit 1
fi

echo "============================================================"
echo "LearnEasy 全链路本地沙箱验收启动"
echo "工作目录: ${REPO_ROOT}"
echo "Pandoc:   $(pandoc --version | head -n 1)"
echo "Chrome:   $(google-chrome --version)"
echo "Node/npm: $(node --version) / $(npm --version)"
echo "Pytest:   $("$PYTEST_BIN" --version)"
echo "============================================================"

echo ""
echo "[1/3] 运行前端 Vitest 单元测试与生产构建（确保最新 frontend/dist SPA 产物就绪）..."
npm --prefix "${REPO_ROOT}/frontend" test -- --run
npm --prefix "${REPO_ROOT}/frontend" run build

if [[ ! -f "${REPO_ROOT}/frontend/dist/index.html" ]]; then
  echo "[错误] 前端生产构建完成但未生成 frontend/dist/index.html" >&2
  exit 1
fi

echo ""
echo "[2/3] 运行后端全套单元测试（严格模式 -W error）..."
"$PYTEST_BIN" -W error "${REPO_ROOT}/backend/tests/unit" -v

echo ""
echo "[3/3] 运行小/初/高全链路离线 E2E 测试（真实 Pandoc + 真实 Chrome，默认跳过 manual_live）..."
"$PYTEST_BIN" -W error -m "not manual_live" "${REPO_ROOT}/backend/tests/e2e" -v

echo ""
echo "============================================================"
echo "[PASS] LearnEasy 沙箱全链路验收 100% 通过（零警告）！"
echo "提示：如需手工运行真实在线大模型冒烟测试，请设置 LEARNEASY_LIVE_TEST=1 与对应模型环境变量。"
echo "============================================================"
