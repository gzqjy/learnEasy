# 天津全学段教材知识点梳理与智能组卷系统（LearnEasy）系统设计规格说明书

> **文档状态**：已批准（完成独立实现视角复核与用户最终确认）  
> **目标工作区**：`/home/zkjs-test/works/work/learnEasy`  
> **落盘路径**：`docs/specs/2026-12-04-tianjin-learneasy-design.md`  
> **创建日期**：2026-12-04  

---

## 1. 项目定位与目标意图（Intent & Why）

本项目旨在构建一套面向**天津市小学（1–6 年级）、初中（7–9 年级）、高中（高一–高三）**全学段全学科的**本地 Web 教育辅导与智能组卷系统（LearnEasy）**，服务于家庭辅导、学生复习备考及教师备课组卷场景。

核心解决三大痛点：
1. **教材结构化难**：国家中小学智慧教育平台等渠道获取的电子教材多为扫描版 PDF，含大量数学/物理/化学公式与图表，普通文本提取失效且整本解析成本高昂。
2. **天津本地化缺失**：不同省市教材版本及考试题型分值差异大（如天津小学英语多为人教精通版、初中英语多为外研版、天津初中数学 120 分制、高中数学 150 分制及新高考“3+3”结构），通用 AI 直接生成内容极易脱节。
3. **命题质量与排版交付难**：直接向大模型提问出卷容易超纲、计算出错或条件矛盾，且无法直接交付符合打印规范的 Word（原生可编辑公式）与印刷级 A4/A3 PDF 试卷（学生卷与解析卷分离）。

---

## 2. 目标、非目标与反目标

### 2.1 目标（Goals）
- **本地 Web 一站式工作台**：浏览器即开即用，免多账号权限体系，涵盖教材管理、目录解析、知识点/重难点编辑、四类试卷组卷审校与多格式导出。
- **天津全学段可配置适配**：全学段全学科通用引擎，通过外部只读基线配置 + SQLite 自定义覆写层预置天津主流教材版本映射表与各科试卷蓝图，支持按区/年级自定义覆盖及适配新修订版教材；小初高均衡预置。
- **双通道合规教材接入**：一期即开箱适配国家中小学智慧教育平台（`https://www.zxx.edu.cn/`）现行公开目录协议（所有端点放配置表、索引缓存至 SQLite），并在用户填入自有登录凭据时合规拉取 PDF；同时完整支持本地上传/目录扫描导入 PDF 兜底。
- **按单元按需解析与智能编排**：导入时构建“教材 → 单元 → 课/节 → 页码区间”目录树，用到哪个单元才解析对应页码（文本层优先 + 多模态 VLM 转 Markdown/LaTeX 并逐页缓存），预留本地 OCR 插件口；组卷勾选含未解析页或缺失知识点的单元时，弹窗提示待解析页数，经用户确认后自动串联补齐。
- **深度知识点讲义并反哺出卷**：按“单元 / 课节”两级生成六大板块（思维导图、核心知识点、重难点剖析、易错点辨析、典型例题及解析、天津考情提示），支持在线修订并作为后续命题的权威上下文（同时充当跨单元/整册出卷的长上下文压缩中间层）。
- **四类试卷专业命题与防错闭环**：支持单元、月考、期中、期末四类试卷，**一期即支持同科跨册勾选单元**（覆盖高中必修一 + 必修二等跨册考试）；英语保留天津完整满分结构并在教师解析卷中附完整听力原文脚本；遵循“**天津蓝图配置 → 双向细目表确认 → AI 依据教材与知识点命题 → 可开关独立二次验算审校 → Web 端逐题微调/换题**”闭环。
- **三格式高保真导出**：支持 **PDF + Word (`.docx`) + Markdown** 导出，一键拆分【学生空白卷】与【教师答案解析卷】。
- **AI 角色路由与零硬编码**：统一 OpenAI 兼容协议，支持“视觉解析 / 知识点与命题 / 理科验算”分角色独立配置（兼容云端 API 与本地 Ollama/vLLM）。

### 2.2 非目标（Non-Goals）
- 不做面向互联网的多租户 SaaS、用户注册登录鉴权或云端同步系统。
- 不做学生在线刷题考试、自动批改阅卷、学情画像与错题本学习社区。
- 不做 TTS 英语听力音频合成与音频打包（英语听力仅输出规范题目与教师卷听力原文脚本）。
- 不实施任何绕过国家中小学智慧教育平台登录鉴权、反爬限制或人机验证码的手段。
- 不引入 Redis、RabbitMQ、MySQL、Docker 等重型外部运维中间件。

### 2.3 反目标（Anti-Goals — 即使技术上能运行也视为失败）
- **严禁超纲与错题无预警直出**：例如初一上册试卷误用初三相似三角形定理，或理科解答题计算错误却无独立验算提醒。
- **严禁任何配置硬编码**：API 地址、密钥、平台域名/端点/凭据、监听端口、本地目录路径、超时重试参数、天津教材清单与卷型分值均不得写死在源代码中。
- **严禁导入即整本烧 Token**：绝不在导入 200 页 PDF 时自动全量发起 VLM 解析；即使触发期末整册自动补齐，也必须先向用户展示待解析扫描页数并获确认。
- **严禁劣质配图乱塞试卷**：对于 AI 无法保证精度的复杂几何/实验图，必须标注“需人工补图”而非强行生成畸形插图。
- **严禁导出公式乱码**：Word 文档中必须呈现原生可编辑公式（OMML），PDF 必须呈现正确渲染的排版公式，绝不允许直接暴露未渲染的 `$...$` 源码。

---

## 3. 工程约束与配置优先级（Constraints）

- **已确认技术栈**：
  - 后端：`Python 3.12` + `FastAPI` + `SQLite`（WAL 模式）+ `PyMuPDF (fitz)` + `httpx` + `Jinja2` + `Pydantic v2`
  - 前端：`Vue 3` + `TypeScript` + `Vite` + `Pinia` + `KaTeX`（本地离线静态资源）+ `Mermaid.js`
  - 本机导出工具链：`Pandoc 3.1.3`（LaTeX → Word 原生 OMML 公式）、`Google Chrome`（无头印刷级 PDF 渲染），工具路径均通过配置加载并默认自动从 `PATH` 探测。
- **四级系统配置优先级（设计者默认决策）**：
  > `环境变量 (LEARNEASY_*)` > `Web 持久化层 (SQLite app_settings / 本地 0600 凭据文件)` > `配置文件 (configs/settings.yaml)` > `内置基础安全回退值（仅限端口/目录等非业务非凭据默认值）`
  - Web 设置页上，凡当前被环境变量锁定的配置项须显式展示“由环境变量覆写”标识并置为只读，避免用户误修改无效。
  - 敏感凭据（AI API Key、智慧教育平台 Cookie / `X-ND-AUTH` / `access_token`+`mac_key`）优先从环境变量读取，Web 界面录入时写入权限严格受限（`0600`）的本地凭据文件 `data/secrets.json`（不入 SQLite 明文表）；一切接口响应、前端回显与系统日志均严格脱敏（仅展示前后少量字符掩码）。
- **代码与测试纪律**：
  - 全中文代码注释与技术文档；强制同步编写单元测试与端到端功能测试；严禁自动执行 Git Commit，所有关键变更在本地沙箱验证后交由人工确认。

---

## 4. 架构备选方案与最终选型（Approaches）

在架构设计阶段共评估了三种方案，最终经用户确认采纳 **方案 A**：

| 方案 | 核心形态 | 优势 | 权衡与取舍 |
| :--- | :--- | :--- | :--- |
| **方案 A（已选定）** | **模块化单体 + 内置 SQLite 持久化异步任务引擎** | 零 Redis/Docker 等外部运维依赖，单命令启停；调试与双层测试闭环极快；内部五大核心引擎通过抽象接口解耦，二期可无缝挂载题库、裁图与本地 OCR 插件 | 单进程并发受限于本机进程，但完全满足个人/家庭/教研本地使用场景 |
| 方案 B | FastAPI + Celery + Redis 独立 Worker | 重任务与 Web 进程物理隔离，适合未来局域网/学校多人高并发场景 | 需本机额外安装维护 Redis 与多进程守护，对本地工具场景过重 |
| 方案 C | 纯文件系统目录树 + 轻量 Web 壳 | 文件结构直观透明，便于手工编辑 | 二期实现题库多维筛选、历史组卷防重复、任务断点状态管理时极易失控返工 |

---

## 5. 系统总体架构与核心流程

### 5.1 分层架构图

```mermaid
flowchart TB
    subgraph FE["前端工作台 (Vue 3 + TypeScript + KaTeX + Mermaid)"]
        UI1["教材书架与导入中心"]
        UI2["目录切分与单元解析工作台"]
        UI3["知识点/重难点讲义编辑器"]
        UI4["智能组卷与试卷审校精编台"]
        UI5["系统设置与天津蓝图管理"]
    end

    subgraph API["FastAPI 单体服务层 (REST + SSE 实时进度)"]
        Router["API 路由与请求校验"]
        TaskMgr["SQLite 持久化复合任务引擎 (分阶段依赖 + 断点续跑)"]
    end

    subgraph Core["五大解耦核心引擎"]
        Source["TextbookSource\n(zxx.edu.cn 现行目录/凭据拉取 | 本地PDF导入)"]
        Parser["PageParser\n(书签/VLM目录切分 | 文本+VLM按需解析 | OCR插件口)"]
        Knowledge["KnowledgeEngine\n(两级六大板块生成 | 在线修订反哺)"]
        Exam["ExamEngine\n(跨册选单元 | 天津蓝图 | 细目表 | 题组与子题命题 | 二次验算)"]
        Export["DocumentExporter\n(Chrome→PDF | Pandoc→DOCX | Markdown)"]
    end

    subgraph Infra["基础设施与外部资源"]
        LLM["LLMRouter\n(OpenAI 兼容: Vision / Generation / Verification)"]
        DB[("SQLite 数据库\n(WAL 模式)")]
        FS[("本地文件库\n(PDF / 缓存图 / 配图 / 导出 / 0600凭据)")]
        CFG[("外部配置中心\n(settings.yaml + 只读 tianjin/*.yaml + ENV)")]
    end

    FE <--> API
    Router --> TaskMgr
    TaskMgr --> Core
    Router --> Core
    Core --> LLM
    Core --> DB
    Core --> FS
    Core --> CFG
```

### 5.2 核心端到端业务流（含缺失解析/知识点前置自动补齐）

```mermaid
flowchart LR
    A["获取教材 PDF\n(zxx目录/凭据拉取 或 本地导入)"] --> B["提取/校正目录树\n(单元 → 课/节 → 页码)"]
    B --> C["按单元按需解析\n(文本检测 + VLM 转 MD/LaTeX 并缓存)"]
    C --> D["整理知识点与重难点\n(六大板块 + 在线编辑保存)"]
    D --> E["配置试卷与范围\n(四类卷型 + 支持同科跨册选单元)"]
    E --> P{"所选单元存在\n未解析页或缺失知识点?"}
    P -->|是| Q["弹窗提示待解析页数与步数\n用户确认后自动串联补齐"]
    Q --> F["生成并确认双向细目表"]
    P -->|否| F
    F --> G["AI 基于修订知识点与教材摘要命题\n(支持普通单题 + 共享材料题组)"]
    G --> H{"开启二次验算?"}
    H -->|是| I["独立推理验算\n(查超纲/重算答案/核分值)"]
    H -->|否| J["Web 端逐题/整组微调、换题、配图"]
    I --> J
    J --> K["一键导出\n(PDF / Word / MD; 学生卷 + 解析卷含听力原文)"]
```

---

## 6. 核心模块详细设计

### 6.1 配置化天津教材与考情体系（只读基线 + SQLite 覆写层）

> **设计者默认决策**：磁盘上的 `configs/tianjin/*.yaml` 保持**只读出厂基线**（避免 Web 并发回写破坏 YAML 格式/注释及更新冲突）；用户在 Web 界面中对天津版本映射的修改及“另存自定义蓝图”统一持久化到 SQLite 覆写表，支持“一键恢复出厂基线”以及合并视图的 YAML/JSON 导入导出。

1. **天津教材版本映射表（`configs/tianjin/textbook_versions.yaml`）**
   - 维度：`stage`（`primary`/`junior`/`senior`）× `grade`（1–12）× `term`（上册/下册/必修一/选择性必修一等）× `subject`。
   - 预置天津主流版本（小初高均衡覆盖，并附带用于匹配 `zxx.edu.cn` 目录的学科/版本关键词与可选官方 `tag_keywords`）：
     - 小学：语文/道德与法治（统编版）、数学（人教版）、英语（人教精通版）、科学（教科版/人教鄂教版可配）；
     - 初中：语文/历史/道德与法治（统编版）、数学/物理/化学/生物/地理（人教版）、英语（外研版）；
     - 高中：语文/历史/思想政治（统编版）、数学（人教 A 版）、英语（外研版）、物理/化学/生物/地理（人教版，必修 + 选择性必修）。
   - 支持 `district_overrides`（滨海新区/郊区等差异覆盖）与 `edition_year`（平滑适配 2024+ 新课标修订版）。

2. **天津各科试卷蓝图（`configs/tianjin/exam_blueprints.yaml`）**
   - 按 `stage` × `subject` × `exam_type`（`unit`/`monthly`/`midterm`/`final`）预置标准模板，含 `total_score`、`duration_minutes`、`difficulty_ratio` 与 `sections` 大题列表（每道大题可声明是否为共享材料题组 `is_grouped` 及是否为听力大题 `is_listening`）。
   - 典型天津考情模板：
     - 小学主科：100 分制（60–90 分钟），涵盖字词/计算、选择判断、填空、阅读/应用与习作；
     - 天津初中：数学 120 分（12 选×3 + 6 填×3 + 7 解共 66 分）、物理/化学 100 分、语文 120 分、**英语 120 分（保留完整听力大题题号与选项，教师解析卷附完整听力原文脚本，不生成音频）**；
     - 天津高中：数学 150 分（9 选×5 + 6 填×5 + 5 解共 75 分）、语文 150 分、**英语 150 分（保留完整满分结构并附听力原文脚本）**、物理/化学/生物/政治/历史/地理 100 分等级考结构。

### 6.2 双通道教材获取（`TextbookSource`）

1. **通道一：国家中小学智慧教育平台开箱适配（`ZxxPlatformSource`）**
   - **全部协议端点配置化**：平台公开版本索引 URL（`data_version.json`）、分片目录模板 URL、资源详情/PDF 下载地址模板及默认请求头均存放在 `configs/settings.yaml`，绝不写死在 Python 源码中。
   - **公开目录同步与 SQLite 缓存**：同步现行 `zxx.edu.cn` 分片公开教材目录 JSON，解析每本教材的 `content_id`、标题、学段/学科/版本/年级/册次 `tag_paths` 与官方预览 URL，写入 SQLite `platform_catalog_cache` 表，支持前端毫秒级本地条件检索；结合天津教材版本映射表（按学段/学科/版本关键词 + 官方分类标签规则）自动高亮推荐天津对应版本教材。
   - **双模式合规凭据拉取 PDF**：
     - 模式 1（静态透传）：用户在设置页粘贴从浏览器登录态复制的 `Cookie` 或 `X-ND-AUTH` 请求头，后端合规透传拉取 PDF；
     - 模式 2（登录凭据头生成）：若用户配置了自身登录取得的 `access_token` 与 `mac_key`，后端按标准 HMAC-SHA256 MAC Auth 规范实时构造请求头拉取 PDF。
     - 下载文件按 SHA-256 校验落盘至本地教材库。
   - **合规降级边界**：遇到凭据未配、401/403 过期、限流、人机验证码或平台协议变更，立即返回明确诊断提示与该教材的官方浏览器直达链接，引导用户更新凭据或改用通道二本地导入，绝不绕过任何认证或验证码。

2. **通道二：本地 PDF 导入适配器（`LocalPdfSource`）**
   - 支持 Web 端拖拽/多选上传 PDF，以及基于配置路径的“本地教材文件夹”一键扫描入库；通过 SHA-256 自动去重。

### 6.3 目录切分与按需解析管线（`PageParser`）

1. **两阶段目录构建（`TocExtractor`）**
   - **原生书签优先**：导入时用 PyMuPDF 读取 PDF Outline 书签，自动生成“单元 → 课/节 → 起止页码”。
   - **无书签目录页识别**：扫描版无书签时，渲染前 `toc_scan_pages`（默认可配 12 页）缩略图供用户勾选目录页（或自动初筛），仅将勾选的 1–3 页目录图片交由 `LLMRouter(role="vision")` 提取目录树与印刷页码偏移量。
   - **可视化人工校正**：前端提供目录树与页码缩略图对照编辑，支持调整层级与精确起止物理页码。

2. **按单元按需混合解析（`HybridUnitParser`）**
   - 仅解析用户显式请求的单元页码区间，已解析页直接命中 `parsed_pages` 缓存，零重复消耗。
   - 逐页检测有效字符数与图像/公式特征（阈值配置化）：纯文本高置信页直提文本层；扫描页、复杂公式或图表页按配置 DPI（默认 180）渲染 PNG，交 `LLMRouter(role="vision")` 转为规范 Markdown + LaTeX（`$...$` / `$$...$$`）并逐页持久化。
   - 抽象 `BasePageImageParser` 插件协议，二期无缝对接本地离线 `MinerU` / `PaddleOCR`。

### 6.4 知识点与重难点引擎（`KnowledgeEngine`）

- **粒度**：支持按“课/节”与“单元”两级生成；整单元讲义可聚合下属课节已修订内容或直接基于单元解析正文生成。
- **六大标准板块**：
  1. **思维导图 / 知识脉络**（规范 Mermaid 源码，前端校验语法渲染并可导出为嵌入图）；
  2. **核心知识点**（概念、定理、公式、要点，标注教材页码锚点）；
  3. **重难点剖析**（剖析难点本质与突破方法）；
  4. **易错点辨析**（高频错因对比与避坑清单）；
  5. **典型例题及解析**（贴合进度的例题、思路点拨、分步解答与变式思考）；
  6. **天津考情提示**（对接天津学段期末与中考/高考考查定位）。
- **在线修订与上下文压缩反哺**：
  - 支持分板块 Markdown + LaTeX 编辑与单步快照回滚（`is_user_edited = true`）；
  - 后续命题时默认以**已修订的 `knowledge_guides` 作为核心压缩上下文**（配合少量关键原教材片段），既保证修订内容生效，又彻底避免期中/期末整册或跨册百余页原文撑爆大模型上下文窗口。

### 6.5 四类试卷命题、跨册选单元与防错审校引擎（`ExamEngine`）

1. **四类试卷范围与一期跨册合卷支持**
   - **支持同科跨册选单元**：一张试卷通过关联表 `exam_source_units` 绑定一个或多个来自**同一学段同一学科**的教材单元（默认优先勾选当前打开教材，允许点击“追加同科其他册次单元”，天然覆盖高中必修一 + 必修二或必修 + 选择性必修跨册期中/期末考试）。
   - 四类默认范围建议：`unit`（单单元）、`monthly`（阶段自由多选 1–2 单元）、`midterm`（默认主选教材前半册 `ceil(N/2)`，可增减或跨册追加）、`final`（默认主选教材全册，可增减或跨册追加）。
   - **跨册防超纲禁区**：对试卷关联的每一本源教材，仅将该教材中排在最晚已选单元之后的未勾选单元汇总为“未学教学进度禁区”，明确告知命题模型禁止使用其中定理/词汇。

2. **前置依赖检测与一键自动串联补齐**
   - 用户选定单元点击进入细目表前，系统先秒级盘点所有选中单元：
     - 若存在尚未解析的页面（区分为预计文本页 vs 预计扫描需 VLM 页）或尚未生成 `knowledge_guides` 的单元，前端弹出**前置确认面板**，清晰展示：“待补解析扫描页共 X 页、待补生成单元知识点共 Y 个、预估步骤 Z 步”；
     - 用户点击确认后，由 `TaskManager` 执行**分阶段复合流水线**（阶段 1：按页补齐缺失解析并缓存 → 阶段 2：按单元补齐缺失知识点讲义 → 阶段 3：生成双向细目表），每阶段独立记录检查点支持断点续跑；
     - 若用户不愿一次性消耗较多视觉 Token，也可随时取消并回到目录工作台调整或减少单元。

3. **共享材料复合题两层建模（设计者默认决策）**
   - 为全面支持语文现代文/古诗文阅读、英语完形填空/阅读理解/听力对话、政史地材料综合题，采用**“材料题组（`exam_question_groups`，可选）+ 独立子题（`exam_questions`）”两层模型**：
     - 普通单题：`exam_questions.group_id = NULL`；
     - 共享材料题组：一条 `exam_question_groups` 记录存共享阅读文章/材料正文、听力材料标题、**听力原文脚本（`listening_script_md`，仅在教师解析卷输出）**及材料配图；下辖多道独立编号子题通过 `group_id` 关联；
     - 精编操作边界：同大题拖拽调序以“单题或整材料组”为整体移动，严防子题被拖离所属材料；换题支持“仅重修/更换某道小题”或“连同共享材料整组重出”。

4. **两步命题 + 可开关独立二次验算**
   - **步骤 1（双向细目表）**：先生成逐题/逐材料组细目表（含所属教材与单元、考点、题型、分值、难度、是否听力/材料组），代码级强校验总分一致与单元覆盖后交由用户确认/调整。
   - **步骤 2（分大题持久化命题）**：按大题分批调用 `LLMRouter(role="generation")` 生成结构化 JSON，立即逐组落库。
   - **步骤 3（AI 独立二次验算，可开关，理科/期中期末默认开启）**：独立上下文调用 `LLMRouter(role="verification")` 执行：① 仅看题干独立重算答案并比对；② 排查条件矛盾与选择题多解/无解；③ 核查是否触及未学禁区超纲；④ 程序校验总分、题号连续性与 LaTeX 定界符配对。每题写入 `audit_status`（`passed`/`warning`/`failed`）与 `audit_notes`，前端高亮预警并支持一键按意见重修。

### 6.6 混合配图管理（`DiagramManager`）

- **一期（MVP）**：统一 `figure_assets` 资产表，支持关联到知识点、材料题组或单道题目；支持手工上传/粘贴本地图片调整缩放与图注；支持渲染经过严格 XSS 白名单消毒的基础几何/坐标系/统计图 AI SVG 并允许人工预览删除；复杂图形明确标 `figure_status = "needs_manual_image"` 与文字配图说明，绝不乱画。
- **二期（增强）**：PDF 预览器可视化鼠标框选裁剪教材原图入库；沙箱化 Python/Matplotlib 绘图引擎按受控脚本生成精准函数/统计/几何矢量图。

### 6.7 三格式排版与打印导出（`DocumentExporter`）

| 导出格式 | 实现机制 | 核心排版特性 |
| :--- | :--- | :--- |
| **PDF (`.pdf`)** | Jinja2 组装离线打印 HTML（本地 KaTeX 字体/CSS + Mermaid SVG + 配图）→ 本机 `Google Chrome` 无头打印 | 印刷级公式排版；标准卷头、装订密封线、大题得分框、解答题可配留白区；材料题组头与首小题绑定防撕裂（`break-after: avoid`），单题防跨页折断（`break-inside: avoid`）。**一期支持 A4 单栏；二期扩展 A3 双栏 + 答题卡** |
| **Word (`.docx`)** | 语义模型输出规范 Pandoc Markdown → 本机 `Pandoc 3.1.3` + 定制 `reference.docx` 样式模板 | 数学公式转为 **Word 原生可编辑 OMML 公式对象**；规范题号与材料缩进、高清图内嵌，Word/WPS 直接二次编辑 |
| **Markdown (`.md`)** | 规范 Markdown + LaTeX + Mermaid 源码；含本地配图时自动打包 `.zip`（含 `assets/`），纯文直接单 `.md` | 便于归档与导入 Obsidian / Notion |

- **双版本一键拆分**：
  - **【学生空白卷】**：隐藏标准答案、分步解析、评分标准与英语听力原文脚本，按题型预留作答空间；
  - **【教师答案解析卷】**：完整输出双向细目表汇总、标准答案、分步解析、得分点、考点标签以及**英语听力完整原文脚本**。

### 6.8 AI 统一路由与复合任务引擎（`LLMRouter` & `TaskManager`）

- **三角色 OpenAI 兼容路由**：`vision`、`generation`、`verification` 独立配置（`base_url`、`api_key`、`model`、`timeout_seconds`、`max_retries`、`temperature`、`max_concurrency`），兼容云端 API 与本地 Ollama/vLLM，支持“仅配默认模型自动回退复用”。
- **SQLite 持久化复合任务引擎**：支持单任务与**多阶段串联父子任务**（如自动补齐解析 → 补齐知识点 → 生成细目表），逐页/逐题落库检查点；服务重启后将未完成任务标为 `paused` 支持一键从断点续跑；前端通过 SSE (`/api/tasks/{id}/events`) + 轮询兜底实时跟踪进度与 Token 消耗。

---

## 7. SQLite 核心数据模型设计

启动时由版本化迁移器自动初始化，开启 `PRAGMA journal_mode=WAL` 与外键约束。

| 表名 | 用途 | 关键字段 |
| :--- | :--- | :--- |
| `platform_catalog_cache` | `zxx.edu.cn` 公开目录缓存 | `content_id` (PK), `title`, `stage`, `grade`, `term`, `subject`, `publisher_version`, `tag_paths_json`, `preview_url`, `download_meta_json`, `synced_at` |
| `textbooks` | 本地入库教材主表 | `id`, `title`, `stage`, `grade`, `term`, `subject`, `publisher_version`, `edition_year`, `source_type` (`zxx`/`local`), `zxx_content_id`, `file_path`, `sha256` (唯一), `page_count`, `toc_status`, `created_at` |
| `textbook_units` | 目录树（单元/课节） | `id`, `textbook_id`, `parent_id`, `level` (`unit`/`lesson`), `title`, `sort_order`, `start_page`, `end_page`, `parse_status` |
| `parsed_pages` | 逐页解析缓存 | `id`, `textbook_id`, `page_no` (联合唯一), `parser_type` (`text`/`vlm`/`ocr`), `markdown_content`, `has_figures`, `quality_flag`, `updated_at` |
| `knowledge_guides` | 知识点与重难点讲义 | `id`, `textbook_id`, `unit_id`, `granularity` (`unit`/`lesson`), `sections_json` (六大板块), `is_user_edited`, `version`, `previous_snapshot_json`, `updated_at` |
| `exams` | 试卷主表 | `id`, `title`, `stage`, `grade`, `subject`, `exam_type` (`unit`/`monthly`/`midterm`/`final`), `primary_textbook_id` (可空), `blueprint_json`, `spec_table_json`, `total_score`, `duration_minutes`, `audit_enabled`, `status`, `created_at` |
| `exam_source_units` | 试卷跨册单元关联表 | `id`, `exam_id`, `textbook_id`, `unit_id`, `sort_order` (联合唯一 `exam_id + unit_id`) |
| `exam_question_groups` | 共享材料题组表 | `id`, `exam_id`, `section_index`, `section_title`, `group_type` (`reading`/`cloze`/`listening`/`material`), `title`, `material_md`, `listening_script_md`, `sort_order` |
| `exam_questions` | 试卷题目/子题表 | `id`, `exam_id`, `group_id` (可空，关联题组), `section_index`, `section_title`, `question_no`, `question_type`, `score`, `difficulty`, `knowledge_tags_json`, `stem_md`, `options_json`, `answer_md`, `analysis_md`, `scoring_rubric_md`, `figure_status`, `figure_hint`, `audit_status`, `audit_notes`, `source_bank_id` (二期), `sort_order` |
| `figure_assets` | 配图资产库 | `id`, `owner_type` (`question`/`question_group`/`knowledge`), `owner_id`, `source_type` (`upload`/`svg`/`pdf_crop`/`script`), `file_path`, `svg_content`, `caption`, `width_percent`, `crop_meta_json`, `created_at` |
| `question_bank` | 本地题库（一期建表预留，二期启用） | `id`, `stage`, `grade`, `subject`, `publisher_version`, `unit_tag`, `source_origin` (`ai_verified`/`tj_real_exam`/`manual`), `exam_year`, `district`, `question_type`, `difficulty`, `content_json`, `content_hash`, `used_count`, `created_at` |
| `background_tasks` | 复合异步任务与断点状态 | `id`, `parent_task_id` (可空), `task_type`, `target_id`, `status`, `stage_name`, `total_steps`, `completed_steps`, `current_message`, `checkpoint_json`, `token_usage_json`, `error_message`, `created_at`, `updated_at` |
| `app_settings` | 运行时非敏感配置覆写 | `key`, `value_json`, `updated_at` |
| `tianjin_version_overrides` | 天津教材映射用户覆写表 | `id`, `stage`, `grade`, `term`, `subject`, `district`, `publisher_version`, `edition_year`, `override_json`, `updated_at` |
| `custom_exam_blueprints` | 用户自定义/覆写试卷蓝图表 | `id`, `base_blueprint_key` (可空), `name`, `stage`, `subject`, `exam_type`, `blueprint_json`, `is_active`, `updated_at` |

---

## 8. 两阶段交付里程碑边界

| 模块能力 | 第一阶段（MVP 完整闭环） | 第二阶段（深度增强） |
| :--- | :--- | :--- |
| **天津配置体系** | 小初高均衡预置只读基线 YAML + SQLite 覆写层 + Web 界面编辑/另存/恢复默认/导入导出 | 扩充天津各区选修与地方特色考情模板库 |
| **教材获取** | `zxx.edu.cn` 现行公开目录同步入库 + 天津版本高亮匹配 + 静态/MAC 双模式合规凭据拉取 + 本地上传/目录扫描导入 | 目录定时增量刷新与批量队列下载 |
| **教材解析** | PDF 书签提取 + 目录页 VLM 辅助识别 + 可视化页码校正 + 按单元文本/VLM 混合解析与缓存 | 接入本地离线 OCR 插件（MinerU / PaddleOCR）无缝切换 |
| **知识点梳理** | 单元/课节两级六大板块生成（含 Mermaid 思维导图）+ 在线编辑修订/回滚 + 压缩上下文反哺出卷 | 跨单元/跨册期中期末总复习专题讲义自动汇总 |
| **智能组卷** | 四类试卷 + **同科跨册选单元** + 缺失解析/知识点前置确认一键补齐 + 双向细目表 + 单题与共享材料题组（含英语听力脚本）+ 可开关二次验算 + 逐题/整组微调与换题 | 优质题目沉淀 `question_bank` + 天津历年真题批量导入（PDF/DOCX/JSON）+ 题库混排抽题与历史去重 |
| **配图处理** | 手工上传/粘贴配图 + XSS 消毒基础 SVG 渲染确认 + 复杂图自动标“需人工补图”提示 | PDF 预览器可视化框选裁图入库 + 沙箱化 Matplotlib 自动精准绘图 |
| **排版导出** | PDF（A4 标准卷头/密封线/KaTeX/材料组防撕裂）、Word（Pandoc 原生 OMML 公式）、Markdown；学生空白卷 + 教师答案解析卷（含英语听力脚本） | A3 双栏试卷排版模板 + 配套简易/标准答题卡生成 |

---

## 9. 双层测试与验证策略（强制要求）

所有自动化测试均可在本地沙箱**离线稳定执行**，不依赖真实付费 API 或公网波动。

### 9.1 单元测试（后端 `pytest` + 前端 `vitest`）
1. **配置与安全层**：四级配置优先级（`ENV > Web 持久化 > YAML > 基础回退`）、环境变量锁定只读标记、本地 `0600` 凭据文件读写权限校验、日志与 API 脱敏断言。
2. **天津配置层**：只读 YAML 基线加载 + SQLite 覆写合并 + 一键恢复默认；天津版本映射与区县覆盖查询；蓝图总分与大题结构合法性校验。
3. **教材接入与解析层**：Mock `zxx.edu.cn` 公开分片目录同步入库、天津版本匹配打分、静态头透传与 MAC 签名头构造、401/403/验证码/超时降级；本地 PDF SHA-256 去重；书签树解析、页码边界校验与文本/扫描分流阈值。
4. **知识与命题引擎**：六大板块 Schema 校验与快照回滚；同科跨册选单元校验与跨册防超纲禁区汇总；复合任务引擎前置缺页盘点与阶段断点续跑；共享材料题组（含英语听力脚本）+ 子题结构校验、拖拽约束与整组/单小题替换重算总分；二次验算状态机与超纲拦截。
5. **配图与导出层**：SVG XSS 白名单消毒；LaTeX 定界符校验；学生卷严格剥离答案/解析/听力原文脚本断言；Pandoc 与 Chrome 命令组装与异常退出码处理。
6. **前端组件与状态层**：Pinia Store 状态流转、细目表分值联动、材料题组拖拽边界、KaTeX/Mermaid 语法容错降级与 SSE 进度恢复测试。

### 9.2 端到端功能测试（E2E 集成验证）
1. **离线三学段测试夹具与本地桩服务**：
   - 使用 PyMuPDF 程序化构造四份真实测试 PDF 夹具：**小学数学样章**（文本层+书签）、**初中英语样章**（含听力与阅读材料）、**初中物理样章**（无书签扫描图片模拟页+公式）、**高中数学必修一 + 必修二两册样章**（用于验证同科跨册期中/期末合卷与复杂 LaTeX 公式）。
   - 启动本地 Mock HTTP 桩服务模拟 `zxx.edu.cn` 分片目录/鉴权下载接口，以及分角色 OpenAI 兼容接口（刻意构造 1 道错答/超纲题用于验证二次验算标黄拦截）。
2. **全链路真实执行与产物断言**：
   - 真实启动 FastAPI 与临时 SQLite，完整走通：平台目录同步/检索/凭据拉取 + 本地导入 → 目录切分 → 前置确认自动补齐缺失单元解析与知识点 → 修订知识点 → 创建小学单元卷、初中英语含听力月考卷、高中跨册期末卷 → 细目表确认 → AI 命题与二次验算（断言存疑题预警）→ 单题换题修复 → 三格式导出。
   - **真实本机工具链产物验证**：
     - 对真实 `Pandoc` 产出的 `.docx` 解包 `word/document.xml`，断言存在 `<m:oMath>` 原生公式节点，且学生卷不含答案/解析/听力原文、教师卷完整包含；
     - 对真实 `Google Chrome` 产出的 `.pdf` 用 PyMuPDF 断言文件有效、页数 ≥ 1、卷头与内容完整、学生卷与解析卷严格隔离；
     - 验证 `.md` / `.zip` 导出目录结构与资源链接完整性。
3. **可选真实 API 冒烟测试**：提供独立 `manual_live` 标记脚本，仅在用户手动配置真实模型环境变量时运行，验证真实大模型在天津样卷上的输出质量。

---

## 10. 留给实现者自行决定的细节（What's Left to the Builder）

以下工程细节交由实施计划与编码阶段按最佳实践决定：
- 前端具体 UI 组件库选型（如 Element Plus / Naive UI / 轻量 Tailwind CSS 自研组件，以高可读文档编辑与公式预览为准）；
- SQLite 迁移工具选型（Alembic 或轻量化顺序 SQL 脚本迁移器）；
- Prompt 内部具体的少样本范例措辞与结构化 JSON 容错修复细节；
- 无头 Chrome 调用超时回收与导出临时文件清理周期（阈值写入配置文件）；
- Word `reference.docx` 的具体页边距毫米值与系统已安装中文字体回退链（支持用户替换模板）。
