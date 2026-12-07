# LearnEasy v2 — 个人与家庭 AI 智能学习闭环系统

LearnEasy v2 是一款本地运行的个人与家庭全学段 AI 学习工具，采用 **FastAPI + SQLite + Vue 3** 架构，围绕五大核心学习模块构建完整闭环：

1. **知识点梳理**：AI 按需分析教材单元/章节原文并缓存，生成核心知识清单、LaTeX 公式定理、Mermaid 思维导图、易混淆辨析与教材例题精讲，支持掌握度标记、一键打印与离线 A4 PDF 导出。
2. **难点提高**：聚焦高频重难点模型拆解、解题通法、命题陷阱与一题多解，内置互动式梯度变式练习（做错一键收入错题本），支持结合错题本薄弱项定向强化。
3. **试卷组卷**：支持**每单元、每月、期中、期末**四类 AI 防超纲组卷（可选融入薄弱知识点变式题），提供浏览器一键打印、高清离线 A4 PDF 导出，以及**双模式答案二维码**（局域网手机解析与一键标错同步页 `/m/exam/:token` + 无网离线简明答案码）。
4. **错题收集与掌握算法**：汇集试卷标错、手机扫码标错、拍照批改与难点变式错题；内置 **FSRS 动态遗忘曲线 + AI 同类变式题防“背答案”验证 + 知识点 0–100% 掌握度聚合算法**，并支持一键打印/导出「错题巩固卷」A4 PDF。
5. **系统设置**：收纳**AI 引擎**（内置智谱免费档、Google Gemini AI Studio 免费层、硅基流动/Groq 免费模型与本机免 Key Ollama 自动探测，原生支持 Gemini 协议及 DeepSeek/OpenAI/通义/Kimi 等付费模型）、**教材书架**（本地 PDF 上传 + 国家智慧教育平台同步）、**多学生档案切换**与**局域网二维码访问配置**。
- **全局拍照讲解**：支持本地上传、剪贴板 `Ctrl+V` 粘贴、电脑摄像头以及**手机扫码即拍直传**（`/m/snap/:token`），覆盖单题启发式精讲追问与整页试卷拍照批改判错。

---

## 本地启动

### 方式一：Electron 桌面一体客户端（推荐，开即启、关即停，内置浏览与离线 PDF 引擎）

```bash
# 1. 构建前端生产产物
npm --prefix frontend run build

# 2. 安装并启动 Electron 桌面客户端（自动拉起自管本地后端，关闭应用自动停止服务）
npm --prefix electron install
npm --prefix electron start
```

### 方式二：浏览器 + 本地服务模式

```bash
# 1. 构建前端生产产物
npm --prefix frontend run build

# 2. 启动 LearnEasy v2 服务（默认监听 0.0.0.0:8765，支持同局域网手机扫码访问）
.venv/bin/uvicorn app.main:app --app-dir backend --host 0.0.0.0 --port 8765
```

访问：http://127.0.0.1:8765 （同局域网手机可通过「系统设置 → 局域网与二维码」显示的局域网地址扫码访问）。

## 自动化测试

```bash
# 后端单元测试与全链路集成测试
.venv/bin/pytest -W error backend/tests -v

# Electron 桌面端核心模块与安全测试
npm --prefix electron test

# 前端组件单元测试与 TypeScript + Vite 生产构建
npm --prefix frontend test -- --run
npm --prefix frontend run build
```
