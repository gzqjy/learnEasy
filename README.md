# LearnEasy — 天津全学段教材知识点梳理与智能组卷系统

LearnEasy 是一款面向**天津小学、初中、高中全学段**的本地 Web 教研辅助工具，支持教材多通道获取、文本/视觉混合解析、六大板块知识点精编与思维导图生成、基于天津试卷蓝图的智能组卷与独立理科二次验算，以及 Markdown / Word（原生 OMML 公式）/ A4 离线 KaTeX PDF 三格式高保真导出（严格区分学生空白卷防泄题与教师解析卷）。

---

## 环境依赖

| 组件 | 版本 / 说明 | 用途 |
| :--- | :--- | :--- |
| **Python** | `>= 3.12`（项目虚拟环境位于 `.venv/`） | FastAPI 后端、异步任务调度、SQLite 持久化、PyMuPDF 混合解析与导出引擎 |
| **Matplotlib / Pillow** | `matplotlib >= 3.x`、`Pillow`（位于 `.venv/`） | 二期受限沙箱学科精准绘图（函数/统计/几何及受控脚本）与原页裁图渲染 |
| **Node.js / npm** | 建议 Node 18+ / npm | 构建与测试 `frontend/`（Vue 3 + TypeScript + Vite + KaTeX + Mermaid） |
| **Pandoc** | 系统 `pandoc` 可执行文件 | 将题目/讲义渲染为含原生 OMML 公式与嵌入位图的 Word（`.docx`），并支持 `.docx` 真题导入解析 |
| **Google Chrome / Chromium** | 系统 `google-chrome` / `chromium` | 无头打印 100% 离线 KaTeX A4 / A3 横向双栏 / 标准化答题卡印刷级 PDF（零外网 CDN 依赖） |

---

## 第二阶段（Phase 2）新增核心能力

在一期 MVP 基础上，第二阶段新增以下 6 大深度教研与排印能力（全部经过离线端到端验收）：

1. **本地题库与天津历年真题多格式导入/沉淀/防重混排**：
   - 支持 `.json` / `.md` / `.docx`（Pandoc）/ `.pdf`（PyMuPDF）批量导入天津历年真题与机构题库，自动按题干/选项/答案归一化 SHA-256 哈希去重（前端路由 `/bank`）；
   - 支持从已审校试卷一键沉淀独立单题至本地题库，并在组卷时按比例（`bank_mix_ratio`）优先抽选真题、注入真题风格参考样本且跨历史试卷自动避重。
2. **教材 PDF 原页框选归一化裁图**：
   - 支持按页浏览已导入教材原页 PNG 高清预览，通过归一化矩形选区（`x0, y0, x1, y1`）安全裁剪图表并绑定至试题、材料题组或讲义（`source_type: "pdf_crop"`）。
3. **Matplotlib 受限沙箱学科精准绘图**：
   - 支持函数图像（`x**2 - 2*x - 3` 等）、统计图表与平面几何三种声明式规范绘图，以及受控 Python 绘图脚本；
   - 通过主进程 AST 白名单静态审查 + 独立无头子进程（清零敏感环境变量、`resource` 内存/CPU 限额与运行时审计钩子）执行，输出 SVG 经二次 XML DOM 消毒并附带 `X-Content-Type-Options: nosniff`。
4. **A3 横向双栏试卷与 A4 标准化答题卡 PDF 导出**：
   - 支持通过无头 Chrome + 离线 KaTeX 导出带左侧装订密封线与双向细目表（仅教师卷）的 **A3 横向双栏试卷**（`layout=a3_double`）；
   - 支持按题型流式自动生成含准考证号填涂矩阵、选择题 5 题一组填涂区、填空横线与主观题方框的 **A4 配套答题卡**（`variant=answer_sheet`），对学生卷与答题卡实施严格物理零泄题隔离。
5. **跨单元 / 跨册期中期末总复习专题讲义**：
   - 支持勾选同段同科多册教材的多个单元，横向提炼跨单元知识网络思维导图、核心专题、知识关联、高频易错点、冲刺策略与天津考情提示六大板块；
   - 支持在线编辑、单步快照精准回滚以及 Markdown / Word（OMML）/ 离线 KaTeX PDF 三格式导出。
6. **本地离线 OCR 插件在线热切换与缓存隔离**：
   - 支持在系统设置页将扫描页图像解析通道从 `vlm` 实时切换为 `ocr`（支持 MinerU / PaddleOCR / 通用 HTTP 协议）；
   - OCR 认证令牌仅保存在 `0600` 权限的 `secrets.json`，对报错与配置接口实施严格掩码脱敏，且插件异常绝不覆盖或损坏既有的 VLM 解析缓存。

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
