# LearnEasy 第二阶段（深度增强）实施计划

> **For agentic workers:** 使用 `superpowers:subagent-driven-development` 按 Task 逐项落地；所有步骤使用 `- [ ]` 复选框跟踪。**严格遵守人工确认红线：严禁任何步骤自动执行 `git commit` 或 `git push`。**

**Goal:** 在一期 MVP 稳定闭环基础上，无破坏地补齐设计规格说明书第 8 节规划的全部二期增强能力：本地题库沉淀与天津真题导入混排防重、教材 PDF 原图可视化框选裁剪、受限沙箱 Matplotlib 精准绘图、A3 横向双栏试卷与配套答题卡 PDF 导出、跨单元/跨册期中期末总复习专题讲义，以及本地离线 OCR 插件（MinerU / PaddleOCR 适配器）。

**Architecture:** 复用一期已预留的数据表与插件扩展点（`question_bank`、`exam_questions.source_bank_id`、`figure_assets.source_type IN ('pdf_crop','script')`、`BasePageImageParser`），仅通过 `V002` 增量迁移新增 `topic_review_guides` 表与题库哈希索引；新增 `backend/app/bank/`、`backend/app/diagram/pdf_cropper.py`、`backend/app/diagram/plot_engine.py`、`backend/app/parser/ocr_plugins.py`、`backend/app/api/routes_bank.py` 与前端 `QuestionBankView.vue` / 框选裁图与绘图弹窗，保持一期全部 86 项后端单元测试、15 项前端测试与 3 项 E2E 测试 100% 向后兼容。

**Tech Stack:** 一期全部技术栈 + `matplotlib`（用于受限沙箱精准函数/统计/几何绘图）+ 本机 `Pandoc 3.1.3`（导入 `.docx` 真题 + 导出 Word）+ 本机 `Google Chrome`（A3 横向双栏与答题卡 PDF 渲染）。

**Spec:** `docs/specs/2026-12-04-tianjin-learneasy-design.md`（第 6.3 / 6.6 / 6.7 / 7 / 8 节）

---

## Global Constraints

1. **严禁破坏一期契约**：所有新增参数均须提供向后兼容默认值（如 `layout="a4"`、`bank_mix_ratio=0.0`、`parser_provider="vlm"`），确保一期 86 后端单测 + 15 前端单测 + 3 E2E 全程零回归。
2. **严禁硬编码**：本地 OCR 服务端点/超时/命令路径、Matplotlib 沙箱超时/内存上限/DPI、真题导入单批上限均通过 `configs/settings.yaml` 与 `LEARNEASY_*` 环境变量配置。
3. **沙箱安全边界**：绘图脚本执行器绝不允许在主进程调用裸 `eval`/`exec`，必须结合 AST 白名单校验 + 独立受限无网子进程（`resource.setrlimit` 内存与 CPU 限制 + 硬超时）+ 输出 SVG 二次 `sanitize_svg()` 消毒。
4. **答题卡与 A3 学生卷防泄题**：`variant="student"` 与 `variant="answer_sheet"` 必须物理剥离全部答案、解析、评分点与英语听力原文脚本。
5. **双层强制测试、简体中文规范与严禁自动提交**：每个 Task 须通过独立 TDD 单元测试与独立审查，最终通过二期全链路 E2E 测试与 `bash scripts/verify_sandbox.sh` 全绿验收；严禁自动 `git commit` 或 `git push`。

---

## Review Focus

以下 5 类二期特有高风险失效模式，每条均钉死在对应 Task 的自动化测试中：

1. **沙箱绘图代码注入、无限循环与 OOM 攻击**（如 `__import__('os').system(...)`、`while True:`、超长数学表达式）→ 必须经 AST 静态拒绝、独立子进程硬超时/内存限制终止、且 SVG 经过 `sanitize_svg()` 二次消毒（钉死于 **Task P2-4** `test_plot_engine_blocks_malicious_ast_and_timeout`）。
2. **PDF 框选裁剪坐标越界、反序、零面积或非法教材/页码**（如 `x0 >= x1`、`y1 > 1.0`、选区宽高 `< 0.01`）→ 必须拒绝落盘且防路径穿越（钉死于 **Task P2-3** `test_pdf_crop_rejects_invalid_bbox_and_out_of_bounds_page`）。
3. **题库重复沉淀/导入污染与混排抽题跨科/重复抽到历史原题** → `content_hash` 规范化去重 + 严格同段同科过滤 + `exclude_used_bank_ids` / 历史考卷防重题校验（钉死于 **Task P2-1** `test_bank_deduplication_and_multi_format_import` 与 **Task P2-2** `test_bank_mix_respects_subject_stage_and_history_dedup`）。
4. **A3 横向双栏 PDF 页面尺寸退化为 A4，或 A3 学生卷/答题卡意外泄露答案或听力原文** → PyMuPDF 实测验证 A3 横向物理尺寸（`width > height` 且约 `1190×842 pt`）及学生卷/答题卡零敏感文本断言（钉死于 **Task P2-5** `test_a3_double_column_and_answer_sheet_pdf_dimensions_and_isolation` 与 **Task P2-8**）。
5. **本地 OCR 服务不可达/畸形响应或引擎切换破坏已有 `parsed_pages` 缓存** → 抛清晰中文错误、支持回退 VLM 且不覆盖/损坏已缓存页面（钉死于 **Task P2-6** `test_local_ocr_http_plugin_switch_and_error_isolation`）。

---

## File Structure（二期增量清单）

```text
learnEasy/
├── configs/settings.yaml                       # 增量：新增 parser.provider / parser.ocr / diagram.plot 配置段
├── backend/
│   ├── pyproject.toml                          # 增量：增加 matplotlib>=3.9.0
│   ├── app/
│   │   ├── config/models.py                    # 增量：OcrPluginConfig, PlotSandboxConfig
│   │   ├── db/migrations.py                    # 增量 V002：topic_review_guides 表 + question_bank 索引
│   │   ├── bank/
│   │   │   ├── __init__.py
│   │   │   ├── models.py                       # 题库条目、筛选查询与真题导入结果模型
│   │   │   ├── importers.py                    # 天津真题批量解析器（JSON / Markdown / Pandoc DOCX / PyMuPDF PDF）
│   │   │   └── service.py                      # 题库增删改查、规范化哈希去重、从试卷沉淀优质题、防重抽题
│   │   ├── diagram/
│   │   │   ├── pdf_cropper.py                  # PyMuPDF 归一化坐标高清裁剪并落库 figure_assets(pdf_crop)
│   │   │   ├── plot_worker.py                  # 独立受限子进程 Matplotlib 渲染执行器（rlimit + AST 守卫）
│   │   │   └── plot_engine.py                  # 声明式函数/统计/几何绘图 + 受控脚本沙箱入口并落库 figure_assets(script)
│   │   ├── exam/question_generator.py          # 增量：题库混排抽题、历史防重题与天津真题风格样本注入
│   │   ├── knowledge/engine.py                 # 增量：跨单元/跨册期中期末总复习专题讲义生成、编辑、回滚与导出
│   │   ├── parser/ocr_plugins.py               # BasePageImageParser 实现：LocalOcrHttpParser（适配 MinerU / PaddleOCR）
│   │   ├── exporter/
│   │   │   ├── pdf_exporter.py & __init__.py   # 增量：支持 layout="a3_double" 与 variant="answer_sheet"
│   │   │   └── templates/
│   │   │       ├── exam_a3_double.html         # A3 横向双栏试卷模板
│   │   │       ├── answer_sheet_a4.html        # A4 标准/简易答题卡模板
│   │   │       └── print_a3_and_sheet.css      # A3 双栏与答题卡专用印刷样式
│   │   └── api/
│   │       ├── routes_bank.py                  # 题库管理、试卷沉淀与天津真题批量导入路由
│   │       └── deps.py, routes_*.py            # 增量挂载新路由、裁图/绘图/专题/A3与答题卡导出/OCR 配置
│   └── tests/
│       ├── unit/
│       │   ├── test_question_bank.py           # Task P2-1
│       │   ├── test_exam_bank_mix.py           # Task P2-2
│       │   ├── test_pdf_cropper.py             # Task P2-3
│       │   ├── test_plot_engine.py             # Task P2-4
│       │   ├── test_exporter_a3_sheet.py       # Task P2-5
│       │   └── test_topic_review_and_ocr.py    # Task P2-6
│       └── e2e/test_phase2_e2e.py              # Task P2-8
└── frontend/src/
    ├── views/QuestionBankView.vue              # 本地题库与天津真题导入管理中心
    ├── components/PdfCropModal.vue             # 教材原页鼠标拖拽框选裁图弹窗
    ├── components/PlotGeneratorModal.vue       # 函数图像/统计图表/平面几何一键精准绘图弹窗
    └── __tests__/phase2_components.spec.ts     # 前端二期组件与 Store 单元测试
```

---

## Task P2-1: 数据库 V002 迁移、配置扩展与本地题库/天津真题批量导入引擎

**Files:**
- Modify: `backend/pyproject.toml`, `configs/settings.yaml`, `backend/app/config/models.py`, `backend/app/db/migrations.py`
- Create: `backend/app/bank/__init__.py`, `backend/app/bank/models.py`, `backend/app/bank/importers.py`, `backend/app/bank/service.py`
- Test: `backend/tests/unit/test_question_bank.py`

**Interfaces:**
- Consumes: Task 1 `DatabaseManager`, `ConfigLoader`；本机 `pandoc`（解析 `.docx` 真题）与 `pymupdf`（提取文本 PDF 真题）。
- Produces:
  - 数据库迁移 `V002`：`topic_review_guides` 表（`id, title, stage, grade, subject, unit_ids_json, sections_json, is_user_edited, version, previous_snapshot_json, updated_at`）+ `idx_question_bank_hash` 索引与检索索引。
  - `BankQuestionInput`、`BankQuestionRecord`、`BankSearchFilter`、`ImportBatchResult`
  - `compute_question_content_hash(stem_md: str, options: list[str], answer_md: str) -> str`（归一化去空白/标点 SHA-256）
  - `QuestionBankService(db: DatabaseManager, config_loader: ConfigLoader)`:
    - `add_question(item: BankQuestionInput) -> tuple[BankQuestionRecord, bool]`（返回 `(record, is_duplicate)`，哈希命中不重复插入）
    - `deposit_from_exam(exam_id: str, *, only_passed: bool = True) -> dict[str, int]`（将审校通过的普通单题沉淀入库并回写 `exam_questions.source_bank_id`）
    - `import_real_exam_payload(fmt: Literal["json", "md", "docx", "pdf"], raw_bytes: bytes, *, stage: str, grade: str, subject: str, exam_year: str = "", district: str = "天津", publisher_version: str = "") -> ImportBatchResult`
    - `search_questions(flt: BankSearchFilter) -> list[BankQuestionRecord]`
    - `update_question(bank_id: str, patch: dict[str, Any]) -> BankQuestionRecord`、`delete_question(bank_id: str) -> bool`
    - `select_for_slot(*, stage: str, subject: str, question_type: str, difficulty: str | None = None, unit_tags: list[str] | None = None, exclude_ids: set[str] | None = None, prefer_real_exam: bool = False, limit: int = 1) -> list[BankQuestionRecord]`
    - `increment_used_count(bank_ids: list[str]) -> None`

- [ ] **Step 1: 编写失败测试 `test_question_bank.py`（钉死 Review Focus #3 前半）**
  - `test_v002_migration_idempotent_and_creates_topic_review_table`
  - `test_bank_deduplication_and_multi_format_import`（分别验证 JSON、Markdown、真实 `pandoc` 构造的 `.docx`、PyMuPDF 构造的文本 `.pdf` 天津真题导入及二次导入 100% 哈希去重）
  - `test_deposit_from_exam_filters_failed_questions_and_links_source_bank_id`
  - `test_search_and_select_for_slot_respects_filters_and_exclude_ids`
- [ ] **Step 2: 运行测试确认 RED**（`.venv/bin/pytest backend/tests/unit/test_question_bank.py -v`）
- [ ] **Step 3: 实现 `V002` 迁移、配置模型扩展与 `backend/app/bank/`**
- [ ] **Step 4: 运行测试确认 GREEN 与全套一期无回归**（`.venv/bin/pytest backend/tests/unit/test_question_bank.py backend/tests/unit/test_config_and_db.py -v -W error`）
- [ ] **Step 5: 沙箱验收检查点（严禁自动 commit）**

---

## Task P2-2: 题库混排抽题、历史防重题与天津真题风格样本注入命题

**Files:**
- Modify: `backend/app/exam/question_generator.py`, `backend/app/exam/models.py`
- Test: `backend/tests/unit/test_exam_bank_mix.py`

**Interfaces:**
- Consumes: Task P2-1 `QuestionBankService`；一期 `QuestionGenerator`。
- Produces:
  - `BankMixOptions(bank_mix_ratio: float = 0.0, prefer_real_exam: bool = True, avoid_history_duplicates: bool = True, inject_style_samples: bool = True, max_style_samples: int = 3)`
  - `QuestionGenerator.generate_exam_questions(exam_id: str, *, task_ctx: TaskContext | None = None, bank_mix: BankMixOptions | None = None) -> dict[str, Any]`（向后完全兼容默认 `bank_mix=None`；当 `bank_mix_ratio > 0` 时对非分组单题槽位按比例优先调用 `QuestionBankService.select_for_slot()` 抽取未用题写入 `exam_questions` 并标 `source_bank_id` + `audit_status="passed"` + 递增 `used_count`，剩余槽位由 AI 命题；当 `inject_style_samples=True` 时从题库抽取最多 `max_style_samples` 道同段同科 `tj_real_exam` 真题作为风格范例注入 Prompt）

- [ ] **Step 1: 编写失败测试 `test_exam_bank_mix.py`（钉死 Review Focus #3 后半）**
  - `test_bank_mix_respects_subject_stage_and_history_dedup`（验证 `bank_mix_ratio=0.5` 精确抽取半数同科题库题并递增 `used_count`、绝不跨学科误抽；第二份同科试卷开启 `avoid_history_duplicates=True` 时绝不重复抽到第一份试卷已使用的 `source_bank_id`）
  - `test_real_exam_style_samples_injected_into_ai_prompt`（断言送往 `LLMRouter(role="generation")` 的 Prompt 包含同科天津真题风格样本）
  - `test_default_none_bank_mix_keeps_phase1_behavior_identical`
- [ ] **Step 2: 运行测试确认 RED**
- [ ] **Step 3: 增量扩展 `QuestionGenerator` 支持混排与历史防重**
- [ ] **Step 4: 运行测试确认 GREEN（含回归 `test_exam_generation_audit_edit.py`）**
- [ ] **Step 5: 沙箱验收检查点（严禁自动 commit）**

---

## Task P2-3: 教材 PDF 原图高清框选裁剪引擎（`PdfCropManager`）

**Files:**
- Create: `backend/app/diagram/pdf_cropper.py`
- Modify: `backend/app/diagram/__init__.py`
- Test: `backend/tests/unit/test_pdf_cropper.py`

**Interfaces:**
- Consumes: Task 1 `ConfigLoader`, `DatabaseManager`；Task 7 `DiagramManager`。
- Produces:
  - `CropBox(x0: float, y0: float, x1: float, y1: float)`（强校验：`0.0 <= x0 < x1 <= 1.0`、`0.0 <= y0 < y1 <= 1.0`、`x1 - x0 >= 0.01`、`y1 - y0 >= 0.01`）
  - `PdfCropManager(config_loader: ConfigLoader, db: DatabaseManager)`:
    - `crop_page_region(textbook_id: str, page_no: int, bbox: CropBox, *, owner_type: Literal["question", "question_group", "knowledge"], owner_id: str, caption: str = "", width_percent: int = 60, dpi: int | None = None) -> dict[str, Any]`（PyMuPDF 按 `fitz.Rect` 精准裁剪高清 PNG，UUID 安全落盘 `data/figures/`，写入 `figure_assets(source_type="pdf_crop", crop_meta_json=...)`；若 `owner_type == "question"` 同步维护 `figure_status = "uploaded"`）

- [ ] **Step 1: 编写失败测试 `test_pdf_cropper.py`（钉死 Review Focus #2）**
  - `test_pdf_crop_extracts_exact_region_and_persists_crop_meta`（在真实测试 PDF 上绘制已知位置彩色矩形，裁剪对应归一化框后用 PyMuPDF 校验输出 PNG 非空、宽高比与 `bbox` 匹配、`source_type == "pdf_crop"`、`crop_meta_json` 完整且磁盘文件可读写）
  - `test_pdf_crop_rejects_invalid_bbox_and_out_of_bounds_page`（验证 `x0 >= x1`、`y1 > 1.0`、零面积微框、越界页码、不存在教材 ID 均抛出明确中文 `ValueError` 且无残余磁盘文件）
- [ ] **Step 2: 运行测试确认 RED**
- [ ] **Step 3: 实现 `backend/app/diagram/pdf_cropper.py`**
- [ ] **Step 4: 运行测试确认 GREEN（`-W error`）**
- [ ] **Step 5: 沙箱验收检查点（严禁自动 commit）**

---

## Task P2-4: 受限沙箱 Matplotlib / 声明式学科精准绘图引擎（`PlotEngine`）

**Files:**
- Create: `backend/app/diagram/plot_worker.py`
- Create: `backend/app/diagram/plot_engine.py`
- Modify: `backend/app/diagram/__init__.py`
- Test: `backend/tests/unit/test_plot_engine.py`

**Interfaces:**
- Consumes: Task 1 `ConfigLoader`, `DatabaseManager`；Task 7 `sanitize_svg`；本机 `.venv` 中安装的 `matplotlib`（需在执行前安装进 `.venv`）。
- Produces:
  - `PlotSpec`（声明式联合模型：`FunctionPlotSpec` 支持安全数学表达式列表与定义域、坐标轴与交点标注；`StatChartSpec` 支持 `bar`/`line`/`pie`/`hist`；`GeometryPlotSpec` 支持点/线段/多边形/圆/标注）
  - `PlotSandboxError(ValueError)`
  - `validate_safe_plot_script(code: str) -> None`（AST 白名单校验：仅允许安全 `math`/`numpy`/`matplotlib` 绘图语句，严禁 `os`/`sys`/`subprocess`/`socket`/`pathlib`/`shutil`/`builtins`、`open`/`exec`/`eval`/`__import__` 及双下划线属性访问 `__class__`/`__subclasses__`）
  - `PlotEngine(config_loader: ConfigLoader, db: DatabaseManager)`:
    - `render_spec_to_asset(spec: PlotSpec, *, owner_type: Literal["question", "question_group", "knowledge"], owner_id: str, output_format: Literal["svg", "png"] = "svg", caption: str = "", width_percent: int = 65) -> dict[str, Any]`
    - `render_controlled_script_to_asset(script: str, *, owner_type: Literal["question", "question_group", "knowledge"], owner_id: str, output_format: Literal["svg", "png"] = "svg", caption: str = "", width_percent: int = 65) -> dict[str, Any]`（经 `validate_safe_plot_script` 后在独立无网子进程 + `resource.setrlimit` 内存/CPU 限额 + 配置化硬超时执行；若输出 SVG 必须经 `sanitize_svg()` 二次白名单消毒后再写 `figure_assets(source_type="script")`）

- [ ] **Step 1: 安装 `matplotlib` 到 `.venv` 并编写失败测试 `test_plot_engine.py`（钉死 Review Focus #1）**
  - `test_declarative_function_stat_and_geometry_plots_render_clean_assets`（验证二次函数 `x**2 - 2*x - 3`、条形统计图、平面几何三角形均真实渲染出合法非空 SVG/PNG 并入库 `source_type == "script"`）
  - `test_plot_engine_blocks_malicious_ast_and_timeout`（验证 `__import__('os').system('id')`、`open('/etc/passwd')`、`().__class__.__base__.__subclasses__()` 均在 AST 层被 `PlotSandboxError` 拦截；验证死循环 `while True: pass` 在配置超时内被子进程硬杀并抛出 `PlotSandboxError`）
- [ ] **Step 2: 运行测试确认 RED**
- [ ] **Step 3: 实现 `plot_worker.py` 与 `plot_engine.py`**（使用系统已安装中文字体 `Noto Sans CJK SC` / `WenQuanYi Zen Hei` 避免 Matplotlib 中文乱码方框）
- [ ] **Step 4: 运行测试确认 GREEN（`-W error`）**
- [ ] **Step 5: 沙箱验收检查点（严禁自动 commit）**

---

## Task P2-5: A3 横向双栏试卷排版 + 配套标准化/简易答题卡 PDF 导出

**Files:**
- Create: `backend/app/exporter/templates/print_a3_and_sheet.css`
- Create: `backend/app/exporter/templates/exam_a3_double.html`
- Create: `backend/app/exporter/templates/answer_sheet_a4.html`
- Modify: `backend/app/exporter/pdf_exporter.py`, `backend/app/exporter/__init__.py`
- Test: `backend/tests/unit/test_exporter_a3_sheet.py`

**Interfaces:**
- Consumes: Task 10 `DocumentExporter`, `PdfExporter`, `build_exam_export_data`。
- Produces:
  - `ExamLayout = Literal["a4", "a3_double"]`、`ExamVariant = Literal["student", "teacher", "answer_sheet"]`
  - `DocumentExporter.export_exam(exam_id: str, fmt: ExportFormat, variant: ExamVariant, *, layout: ExamLayout = "a4") -> ExportArtifact`
    - `layout="a3_double"`：仅用于 `fmt="pdf"`（其他格式明确抛 `ExporterError` 提示 A3 双栏仅支持 PDF），`@page { size: A3 landscape; }`、左侧密封线、标准双栏中缝线、离线 KaTeX 与防撕裂样式；
    - `variant="answer_sheet"`：自动根据试卷大题结构生成准考证号填涂区、客观选择题 `[A][B][C][D]` 矩阵、填空题横线区、解答题带边框答题区，**严格物理剥离一切答案/解析/评分点/听力原文**。

- [ ] **Step 1: 编写失败测试 `test_exporter_a3_sheet.py`（钉死 Review Focus #4）**
  - `test_a3_double_column_and_answer_sheet_pdf_dimensions_and_isolation`（真实调用本机 `Google Chrome` 导出 A3 双栏学生卷、A3 双栏教师卷及 A4 配套答题卡；用 `pymupdf` 断言：① A3 PDF 首页面物理宽高约为 `1190×842 pt` 且 `width > height`；② 学生 A3 卷与答题卡 100% 不含答案/解析/听力原文哨兵；③ 答题卡包含准考证号区、选择题填涂区与各解答题题号边框）
- [ ] **Step 2: 运行测试确认 RED**
- [ ] **Step 3: 实现 A3 双栏与答题卡模板及导出逻辑**
- [ ] **Step 4: 运行测试确认 GREEN（含回归 `test_exporter.py` 全绿）**
- [ ] **Step 5: 沙箱验收检查点（严禁自动 commit）**

---

## Task P2-6: 跨单元/跨册期中期末总复习专题讲义 + 本地离线 OCR 插件适配器（MinerU / PaddleOCR）

**Files:**
- Create: `backend/app/parser/ocr_plugins.py`
- Modify: `backend/app/parser/__init__.py`, `backend/app/parser/base.py`, `backend/app/knowledge/models.py`, `backend/app/knowledge/engine.py`, `backend/app/exporter/markdown_exporter.py`, `backend/app/exporter/docx_exporter.py`, `backend/app/exporter/pdf_exporter.py`, `backend/app/exporter/__init__.py`
- Test: `backend/tests/unit/test_topic_review_and_ocr.py`

**Interfaces:**
- Consumes: Task 1 `ConfigLoader`, `DatabaseManager`；Task 6 `BasePageImageParser`, `HybridUnitParser`；Task 7 `KnowledgeEngine`；Task 10 `DocumentExporter`。
- Produces:
  - `LocalOcrHttpParser(config_loader: ConfigLoader, http_client: httpx.AsyncClient | None = None)`（实现 `BasePageImageParser`，`parser_type = "ocr"`，从 `settings.parser.ocr` 读取 `endpoint_url`/`engine_type (mineru|paddleocr|generic)`/`timeout_seconds`/`api_token`，对回环地址自动 `trust_env=False`，规范解析本地 OCR 返回的 Markdown + LaTeX 并明确报错不损坏缓存）
  - `create_configured_image_parser(config_loader: ConfigLoader, llm_router: LLMRouter) -> BasePageImageParser`（按 `settings.parser.provider` 在 `vlm` 与 `ocr` 间动态路由）
  - `KnowledgeEngine`:
    - `async generate_topic_review(title: str, stage: str, grade: str, subject: str, unit_ids: list[str]) -> dict[str, Any]`（校验同段同科跨单元/跨册，聚合各单元已修订讲义压缩上下文，生成含跨单元知识脉络图、核心专题串联、高频易错对比与期中/期末备考策略的结构化专题讲义并落库 `topic_review_guides`）
    - `list_topic_reviews(stage: str | None = None, subject: str | None = None) -> list[dict[str, Any]]`、`get_topic_review(review_id: str) -> dict[str, Any] | None`、`update_topic_review(review_id: str, sections: dict[str, Any]) -> dict[str, Any]`、`rollback_topic_review(review_id: str) -> dict[str, Any]`、`delete_topic_review(review_id: str) -> bool`
  - `DocumentExporter.export_topic_review(review_id: str, fmt: ExportFormat) -> ExportArtifact`

- [ ] **Step 1: 编写失败测试 `test_topic_review_and_ocr.py`（钉死 Review Focus #5）**
  - `test_local_ocr_http_plugin_switch_and_error_isolation`（Mock 本地 MinerU/PaddleOCR HTTP 响应，切换 `parser.provider="ocr"` 后 `HybridUnitParser` 自动走 `ocr` 并记录 `parser_type="ocr"`；OCR 服务 503/断连时抛明确中文错误且不破坏既有 VLM 缓存）
  - `test_topic_review_cross_unit_generate_edit_rollback_and_export`（验证跨册两单元生成专题汇总、修订回滚、跨科拒绝、以及 `.md`/`.docx`/`.pdf` 三格式导出）
- [ ] **Step 2: 运行测试确认 RED**
- [ ] **Step 3: 实现 `ocr_plugins.py`、跨单元专题汇总与导出支持**
- [ ] **Step 4: 运行测试确认 GREEN（含回归 `test_parser.py` 与 `test_knowledge_and_diagram.py`）**
- [ ] **Step 5: 沙箱验收检查点（严禁自动 commit）**

---

## Task P2-7: 二期 REST API 路由装配 + Vue 3 前端工作台全量集成与 Vitest 单测

**Files:**
- Create: `backend/app/api/routes_bank.py`
- Modify: `backend/app/api/deps.py`, `backend/app/api/routes_knowledge.py`, `backend/app/api/routes_exams.py`, `backend/app/api/routes_settings.py`, `backend/app/main.py`
- Create: `frontend/src/views/QuestionBankView.vue`, `frontend/src/components/PdfCropModal.vue`, `frontend/src/components/PlotGeneratorModal.vue`, `frontend/src/__tests__/phase2_components.spec.ts`
- Modify: `frontend/src/router/index.ts`, `frontend/src/App.vue`, `frontend/src/api/client.ts`, `frontend/src/components/FigureUploader.vue`, `frontend/src/views/ExamStudioView.vue`, `frontend/src/views/KnowledgeEditorView.vue`, `frontend/src/views/SettingsView.vue`
- Test: `backend/tests/unit/test_phase2_api_routes.py`, `frontend/src/__tests__/phase2_components.spec.ts`

**Interfaces:**
- Produces 新增 API 路由：
  - 题库与真题：`GET/POST /api/bank/questions`, `PUT/DELETE /api/bank/questions/{id}`, `POST /api/bank/import` (`multipart/form-data`), `POST /api/exams/{exam_id}/deposit-bank`
  - 裁图与精准绘图：`POST /api/figures/pdf-crop`, `POST /api/figures/plot-spec`, `POST /api/figures/plot-script`
  - 跨单元总复习专题：`GET/POST /api/topic-reviews`, `GET/PUT/DELETE /api/topic-reviews/{id}`, `POST /api/topic-reviews/{id}/rollback`, `GET /api/topic-reviews/{id}/export`
  - 扩展已有导出路由：`GET /api/exams/{exam_id}/export?format=pdf&variant=student|teacher|answer_sheet&layout=a4|a3_double`
  - 扩展命题触发：`POST /api/exams/{exam_id}/generate` 支持可选 `bank_mix` JSON 体
- 前端 5 大二期集成：导航栏新增「本地题库与真题」入口；配图组件增加「从教材裁图」与「精准绘图」弹窗；组卷向导增加「题库混排比例/防重题」选项与「A3 双栏试卷 / 配套答题卡」下载按钮；讲义页支持跨单元总复习专题；设置页支持 VLM / 本地 OCR 插件配置与切换。

- [ ] **Step 1: 编写前后端失败测试（`test_phase2_api_routes.py` + `phase2_components.spec.ts`）**
- [ ] **Step 2: 运行测试确认 RED**
- [ ] **Step 3: 实现二期 API 路由与 Vue 3 前端全量界面集成**
- [ ] **Step 4: 运行后端 API 单测 + 前端 Vitest + `vue-tsc --noEmit && vite build` 全部通过**
- [ ] **Step 5: 沙箱验收检查点（严禁自动 commit）**

---

## Task P2-8: 二期全链路离线 E2E 集成测试与全套一键回归验收

**Files:**
- Create: `backend/tests/e2e/test_phase2_e2e.py`
- Modify: `scripts/verify_sandbox.sh`（确保自动覆盖一期 + 二期全部单元与 E2E 测试）

**Interfaces:**
- Consumes: 全部一二期后端模块、`frontend/dist/`、本机真实 `pandoc`、`google-chrome` 与 `matplotlib`。
- Produces:
  - 完整二期离线 E2E 闭环断言：
    1. 天津真题批量导入（JSON + 真实 DOCX）+ 审校通过试卷一键沉淀题库（验证哈希去重）→ 开启 `bank_mix_ratio=0.5` + `avoid_history_duplicates=True` 生成两套连续月考/期中卷，断言零重题且 `used_count` 递增；
    2. 教材 PDF 原页归一化坐标框选裁剪绑定到题目 + 声明式二次函数 Matplotlib 沙箱绘图绑定到题目（同步断言恶意脚本注入被 400 拦截）；
    3. 跨两册单元生成期中总复习专题讲义并导出真实 `.docx` / `.pdf`；
    4. 切换 `parser.provider="ocr"` 对接本地 Mock OCR HTTP 服务完成扫描页解析并验证切换回 `vlm` 不损缓存；
    5. 真实调用 `Google Chrome` 导出 A3 横向双栏 PDF（PyMuPDF 断言物理尺寸为 A3 横向）与 A4 配套答题卡 PDF（断言 100% 不含答案/解析/听力原文）。

- [ ] **Step 1: 编写 `backend/tests/e2e/test_phase2_e2e.py`**
- [ ] **Step 2: 运行 `bash scripts/verify_sandbox.sh` 验证一期 + 二期全部前后端单测、构建与 E2E 100% 绿灯零告警**
- [ ] **Step 3: 最终沙箱验收检查点（严禁自动 commit）**
