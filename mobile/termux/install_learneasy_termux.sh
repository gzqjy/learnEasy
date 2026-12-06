#!/data/data/com.termux/files/usr/bin/bash
# LearnEasy v2 — 方案 B：安卓手机 / 平板 Termux 单机纯离线一键安装脚本（免 Root）
#
# 核心特性：
# 1. 在安卓本地安装 Python FastAPI 后端 + 原生 Termux Ollama，彻底脱离家里电脑与外网即可导书、出卷、改图、刷错题；
# 2. 开启 LearnEasy 按需 Ollama 托管（LEARNEASY_OLLAMA_AUTO_MANAGE=1）：
#    - 在设置里选用 Ollama 时自动拉起本地模型服务；
#    - 切回云端模型或未选 Ollama 时立即自动关闭释放手机内存与电量；
# 3. 支持一键导入 Colab/Mac/PC 微调生成的专属 GGUF 模型（learneasy-import-gguf）。
#
# 用法：
#   bash install_learneasy_termux.sh
# 可选环境变量：
#   LEARNEASY_REPO="https://github.com/你的用户名/learnEasy.git"
#   LEARNEASY_DIR="$HOME/learneasy"
#   LEARNEASY_MODEL="qwen2.5:1.5b"   # 默认按手机内存自动选择 1.5b / 3b；填 skip 跳过拉取
#   LEARNEASY_GGUF="/sdcard/Download/learneasy-k12-q4_k_m.gguf"

set -euo pipefail

APP_DIR="${LEARNEASY_DIR:-$HOME/learneasy}"
REPO_URL="${LEARNEASY_REPO:-https://github.com/gzqjy/learnEasy.git}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

echo "============================================================"
echo " 📱 LearnEasy v2 安卓单机纯离线环境安装（Termux 方案 B）"
echo "============================================================"

# 1. 检测设备内存并给出模型建议
TOTAL_MEM_MB="$(free -m 2>/dev/null | awk '/Mem:/ {print $2}' || echo 4096)"
if [[ -n "${LEARNEASY_MODEL:-}" ]]; then
  TARGET_MODEL="${LEARNEASY_MODEL}"
elif [[ "${TOTAL_MEM_MB}" -ge 7000 ]]; then
  TARGET_MODEL="qwen2.5:3b"
else
  TARGET_MODEL="qwen2.5:1.5b"
fi
echo "▶ 检测到设备内存：${TOTAL_MEM_MB} MB，推荐本地离线模型：${TARGET_MODEL}"

# 2. 安装 Termux 系统依赖与原生 Ollama
echo "▶ [1/5] 更新 Termux 软件源并安装系统依赖..."
pkg update -y
pkg install -y python git curl clang cmake make pkg-config \
  libjpeg-turbo libpng freetype openjpeg zlib openssl libxml2 libxslt || true

echo "▶ [2/5] 安装原生 Ollama（支持选定自动开启、未选自动关闭）..."
if ! command -v ollama >/dev/null 2>&1; then
  pkg install -y ollama || echo "⚠️ 当前 Termux 镜像源未包含 ollama，可切换主源 (termux-change-repo) 后执行 pkg install ollama"
fi

# 3. 准备 LearnEasy 代码目录
echo "▶ [3/5] 准备 LearnEasy 项目目录：${APP_DIR}"
if [[ -f "${SCRIPT_DIR}/../../backend/app/main.py" ]] && [[ ! -d "${APP_DIR}/backend" ]]; then
  mkdir -p "${APP_DIR}"
  cp -a "${SCRIPT_DIR}/../.." "${APP_DIR}"
elif [[ -d "${APP_DIR}/.git" ]]; then
  git -C "${APP_DIR}" pull --ff-only || true
elif [[ ! -d "${APP_DIR}/backend" ]]; then
  git clone --depth 1 "${REPO_URL}" "${APP_DIR}"
fi

# 4. 安装 Python 运行环境（利用 Termux 原生 wheel 加速）
echo "▶ [4/5] 创建 Python 虚拟环境并安装后端依赖..."
python -m venv --system-site-packages "${APP_DIR}/.venv"
"${APP_DIR}/.venv/bin/pip" install --upgrade pip -i https://pypi.tuna.tsinghua.edu.cn/simple || true
"${APP_DIR}/.venv/bin/pip" install -i https://pypi.tuna.tsinghua.edu.cn/simple \
  fastapi "uvicorn[standard]" pydantic pyyaml httpx python-multipart qrcode pillow pypdf cryptography || \
"${APP_DIR}/.venv/bin/pip" install \
  fastapi "uvicorn[standard]" pydantic pyyaml httpx python-multipart qrcode pillow pypdf cryptography

# 尝试安装 PyMuPDF（若当前架构无预编译 wheel 则优雅降级到 pypdf，不影响启动）
"${APP_DIR}/.venv/bin/pip" install -i https://pypi.tuna.tsinghua.edu.cn/simple pymupdf || \
  echo "ℹ️ PyMuPDF 未提供当前安卓架构 wheel，将自动使用纯 Python PDF 引擎"

# 5. 生成便捷启停命令、GGUF 导入工具与桌面快捷方式（Termux:Widget）
echo "▶ [5/5] 生成一键启停脚本与桌面快捷方式..."
mkdir -p "$HOME/bin" "$HOME/.shortcuts"

cat > "$HOME/bin/learneasy-start" <<EOF
#!/data/data/com.termux/files/usr/bin/bash
set -euo pipefail
APP_DIR="${APP_DIR}"
PID_FILE="\${APP_DIR}/data/uvicorn.pid"
LOG_FILE="\${APP_DIR}/data/uvicorn.log"
mkdir -p "\${APP_DIR}/data"

if [[ -f "\${PID_FILE}" ]] && kill -0 "\$(cat "\${PID_FILE}")" 2>/dev/null; then
  echo "✅ LearnEasy 已在运行（PID \$(cat "\${PID_FILE}")）：http://127.0.0.1:8765"
  exit 0
fi

command -v termux-wake-lock >/dev/null 2>&1 && termux-wake-lock || true

# 严格开启按需 Ollama 托管：仅当在设置中选择 ollama_local 时自动启动，切回云端立即关闭释放内存
export LEARNEASY_OLLAMA_AUTO_MANAGE=1
export OLLAMA_MAX_LOADED_MODELS=1
export OLLAMA_NUM_PARALLEL=1
export OLLAMA_KEEP_ALIVE=5m

nohup "\${APP_DIR}/.venv/bin/uvicorn" app.main:app \
  --app-dir "\${APP_DIR}/backend" \
  --host 127.0.0.1 --port 8765 > "\${LOG_FILE}" 2>&1 &
echo \$! > "\${PID_FILE}"
sleep 2
echo "✅ LearnEasy 本地单机服务已启动：http://127.0.0.1:8765"
echo "   在 LearnEasy 安卓 App 中选择「📱 本机单机离线」或浏览器打开即可使用。"
echo "   提示：仅当所选模型包含 Ollama 时才会启动本地推理，切回云端自动关闭省内存。"
EOF
chmod +x "$HOME/bin/learneasy-start"

cat > "$HOME/bin/learneasy-stop" <<EOF
#!/data/data/com.termux/files/usr/bin/bash
set -euo pipefail
APP_DIR="${APP_DIR}"
for pf in "\${APP_DIR}/data/uvicorn.pid" "\${APP_DIR}/data/ollama_managed.pid"; do
  if [[ -f "\${pf}" ]]; then
    PID="\$(cat "\${pf}" 2>/dev/null || true)"
    if [[ -n "\${PID}" ]] && kill -0 "\${PID}" 2>/dev/null; then
      kill "\${PID}" 2>/dev/null || true
    fi
    rm -f "\${pf}"
  fi
done
command -v termux-wake-unlock >/dev/null 2>&1 && termux-wake-unlock || true
echo "🛑 LearnEasy 与托管 Ollama 已全部停止并释放内存。"
EOF
chmod +x "$HOME/bin/learneasy-stop"

cat > "$HOME/bin/learneasy-import-gguf" <<'EOF'
#!/data/data/com.termux/files/usr/bin/bash
# 一键将微调好的 .gguf 模型导入手机本地 Ollama
# 用法: learneasy-import-gguf /sdcard/Download/learneasy-k12-q4_k_m.gguf [learneasy-k12]
set -euo pipefail
GGUF_PATH="${1:-}"
MODEL_NAME="${2:-learneasy-k12}"
if [[ -z "${GGUF_PATH}" ]] || [[ ! -f "${GGUF_PATH}" ]]; then
  echo "用法: learneasy-import-gguf <gguf文件路径> [模型名称，默认 learneasy-k12]"
  exit 1
fi
TMP_DIR="$(mktemp -d)"
trap 'rm -rf "${TMP_DIR}"' EXIT
cat > "${TMP_DIR}/Modelfile" <<MODEL
FROM ${GGUF_PATH}
PARAMETER temperature 0.2
PARAMETER top_p 0.9
PARAMETER num_ctx 4096
SYSTEM "你是 LearnEasy K-12 教材教研与出题专家，严格输出合法 JSON 与精准学科内容。"
MODEL

TEMP_STARTED=0
if ! curl -sf http://127.0.0.1:11434/api/tags >/dev/null 2>&1; then
  OLLAMA_MAX_LOADED_MODELS=1 ollama serve >/dev/null 2>&1 &
  OLLAMA_PID=$!
  TEMP_STARTED=1
  sleep 2
fi
ollama create "${MODEL_NAME}" -f "${TMP_DIR}/Modelfile"
if [[ "${TEMP_STARTED}" == "1" ]]; then
  kill "${OLLAMA_PID}" 2>/dev/null || true
fi
echo "✅ 专属离线模型 ${MODEL_NAME} 已导入完成！在 LearnEasy 设置中选用 Ollama 即可自动拉起使用。"
EOF
chmod +x "$HOME/bin/learneasy-import-gguf"

# 桌面快捷方式（配合 Termux:Widget 一键点击）
cp "$HOME/bin/learneasy-start" "$HOME/.shortcuts/启动LearnEasy.sh"
cp "$HOME/bin/learneasy-stop" "$HOME/.shortcuts/停止LearnEasy.sh"
chmod +x "$HOME/.shortcuts/启动LearnEasy.sh" "$HOME/.shortcuts/停止LearnEasy.sh"

# 确保 ~/bin 在 PATH 中
if ! grep -q 'export PATH="$HOME/bin:$PATH"' "$HOME/.bashrc" 2>/dev/null; then
  echo 'export PATH="$HOME/bin:$PATH"' >> "$HOME/.bashrc"
fi

# 6. 可选：拉取默认轻量模型或导入用户指定的 GGUF（拉完自动关闭临时 Ollama 进程，不常驻占内存）
if command -v ollama >/dev/null 2>&1; then
  if [[ -n "${LEARNEASY_GGUF:-}" ]] && [[ -f "${LEARNEASY_GGUF}" ]]; then
    echo "▶ 导入自定义微调模型：${LEARNEASY_GGUF}"
    "$HOME/bin/learneasy-import-gguf" "${LEARNEASY_GGUF}" "learneasy-k12"
  elif [[ "${TARGET_MODEL}" != "skip" ]]; then
    echo "▶ 正在拉取适配本机内存的离线小模型 ${TARGET_MODEL}（完成后将自动关闭临时 Ollama）..."
    TEMP_STARTED=0
    if ! curl -sf http://127.0.0.1:11434/api/tags >/dev/null 2>&1; then
      OLLAMA_MAX_LOADED_MODELS=1 ollama serve >/dev/null 2>&1 &
      OLLAMA_PID=$!
      TEMP_STARTED=1
      sleep 2
    fi
    ollama pull "${TARGET_MODEL}" || echo "⚠️ 模型拉取失败，可稍后网络通畅时执行 ollama pull ${TARGET_MODEL}"
    if [[ "${TEMP_STARTED}" == "1" ]]; then
      kill "${OLLAMA_PID}" 2>/dev/null || true
    fi
  fi
fi

echo ""
echo "============================================================"
echo " 🎉 LearnEasy v2 安卓单机离线环境安装完成！"
echo "============================================================"
echo "启动服务：learneasy-start"
echo "停止服务：learneasy-stop"
echo "导入微调模型：learneasy-import-gguf /sdcard/Download/learneasy-k12-q4_k_m.gguf"
echo "打开 LearnEasy 安卓 App → 点顶部「🌐 服务器」→ 选择「📱 本机单机离线 (127.0.0.1:8765)」即可！"
