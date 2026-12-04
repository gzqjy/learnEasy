# LearnEasy — 天津全学段教材知识点梳理与智能组卷系统

LearnEasy 是一款面向**天津小学、初中、高中全学段**的本地 Web 教研辅助工具，支持教材多通道获取、文本/视觉混合解析、六大板块知识点精编与思维导图生成、基于天津试卷蓝图的智能组卷与独立理科二次验算，以及 Markdown / Word（原生 OMML 公式）/ A4 离线 KaTeX PDF 三格式高保真导出（严格区分学生空白卷防泄题与教师解析卷）。

---

## 环境依赖

| 组件 | 版本 / 说明 | 用途 |
| :--- | :--- | :--- |
| **Python** | `>= 3.12`（项目虚拟环境位于 `.venv/`） | FastAPI 后端、异步任务调度、SQLite 持久化、PyMuPDF 混合解析与导出引擎 |
| **Node.js / npm** | 建议 Node 18+ / npm | 构建与测试 `frontend/`（Vue 3 + TypeScript + Vite + KaTeX + Mermaid） |
| **Pandoc** | 系统 `pandoc` 可执行文件 | 将题目/讲义渲染为含原生 OMML 公式与嵌入位图的 Word（`.docx`） |
| **Google Chrome / Chromium** | 系统 `google-chrome` / `chromium` | 无头打印 100% 离线 KaTeX A4 印刷级 PDF（零外网 CDN 依赖） |

---

## 四级配置体系与零硬编码规范

系统严格禁止在源码中硬编码任何平台域名、密钥凭据、端口或绝对路径。所有配置按以下 **四级优先级（高 → 低）** 合并生效：

1. **Tier 1 — `LEARNEASY_*` 环境变量（最高优先级并锁定只读）**
   - 使用双下划线 `__` 映射配置层级，例如：
     - `LEARNEASY_SERVER__HOST`、`LEARNEASY_SERVER__PORT`
     - `LEARNEASY_PATHS__DATA_DIR`、`LEARNEASY_PATHS__DB_PATH`、`LEARNEASY_PATHS__SECRETS_PATH`
     - `LEARNEASY_LLM__DEFAULT__BASE_URL`、`LEARNEASY_LLM__DEFAULT__API_KEY`、`LEARNEASY_LLM__DEFAULT__MODEL`
     - `LEARNEASY_ZXX_PLATFORM__COOKIE` / `LEARNEASY_ZXX_PLATFORM__X_ND_AUTH` / `LEARNEASY_ZXX_PLATFORM__ACCESS_TOKEN` / `LEARNEASY_ZXX_PLATFORM__MAC_KEY`
   - 启动与路径覆写辅助环境变量：`LEARNEASY_CONFIG_PATH`（配置文件路径）、`LEARNEASY_FRONTEND_DIST`（前端静态产物目录）、`LEARNEASY_CORS_ORIGINS`（逗号分隔的允许跨域来源）。
   - 凡由环境变量覆写的字段会在 Web 设置页锁定为只读保护。
2. **Tier 2 — Web 持久化层**
   - 非敏感配置保存于 SQLite `app_settings` 表；
   - 敏感凭据（LLM API Key、智慧教育平台 Cookie / MAC 凭据等）仅保存于 `0600` 权限的 `secrets.json`，绝不写入明文 SQLite。
3. **Tier 3 — `configs/settings.yaml`**
   - 维护服务默认监听地址（`127.0.0.1:8765`）、数据目录路径、平台端点模板、PDF 混合解析阈值、四槽位大模型路由（`default` / `vision` / `generation` / `verification`）及离线 KaTeX 与导出参数。
4. **Tier 4 — Pydantic 安全回退默认值**
   - 定义于 `backend/app/config/models.py`，仅提供基础兜底结构与安全边界。

### 天津全学段出厂只读基线

- `configs/tianjin/textbook_versions.yaml`：小学、初中、高中全学科天津推荐教材版本映射只读基线；
- `configs/tianjin/exam_blueprints.yaml`：各学段学科试卷题型、分值与听力/材料题组结构只读基线；
- Web 端所有区县定制与个人修改均写入 SQLite 覆写表，绝不改动上述基线文件。

---

## 一键沙箱验收

执行仓库根目录的一键全链路验收脚本（自动校验工具链与离线 KaTeX 资源，运行前端 Vitest 与 Vite 生产构建、后端全量单元测试 `-W error` 及小/初/高离线端到端 E2E 测试 `-W error`，默认跳过需真实在线大模型的 `manual_live` 用例）：

```bash
bash scripts/verify_sandbox.sh
```

---

## 本地启动命令

### 1. 生产模式（单命令托管前后端）

后端 FastAPI 应用会自动探测并托管 `frontend/dist` 静态产物，单进程即可提供完整 Web UI 与 `/api/*` 服务（默认监听 `configs/settings.yaml` 中的 `http://127.0.0.1:8765`）：

```bash
# 如首次启动或修改过前端源码，先构建生产静态产物
npm --prefix frontend run build

# 单命令启动服务（也可使用 uvicorn --app-dir backend app.main:app --host 127.0.0.1 --port 8765）
PYTHONPATH=backend .venv/bin/python -m app.main
```

### 2. 开发模式（前后端热重载联调）

```bash
# 终端 1：启动后端 API 服务（支持热重载）
.venv/bin/uvicorn app.main:app --app-dir backend --reload --host 127.0.0.1 --port 8765

# 终端 2：启动前端 Vite 开发服务器并通过 VITE_API_PROXY_TARGET 代理 /api 请求
VITE_API_PROXY_TARGET=http://127.0.0.1:8765 npm --prefix frontend run dev
```
