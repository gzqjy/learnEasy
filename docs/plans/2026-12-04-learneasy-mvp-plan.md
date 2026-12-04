# LearnEasy 第一阶段（MVP 完整闭环）实施计划

> **For agentic workers:** 实施阶段请使用 `superpowers:subagent-driven-development`（推荐）或 `superpowers:executing-plans` 按 Task 逐项落地；所有步骤使用 `- [ ]` 复选框跟踪。**严格遵守人工确认红线：严禁任何步骤自动执行 `git commit`。**

**Goal:** 在本地交付可运行的天津小/初/高全学段教材知识点梳理与智能组卷 Web 应用（MVP 完整闭环），覆盖双通道教材导入、按单元按需解析、六大板块知识点编辑、四类试卷（含同科跨册、共享材料题组与英语听力脚本）命题与二次验算，以及 PDF / Word (原生 OMML 公式) / Markdown 三格式导出。

**Architecture:** 采用模块化单体架构：单进程 FastAPI 后端同时承载 REST API、SSE 任务进度流与 Vite 构建前端静态产物；所有长耗时流程由内置 SQLite 持久化复合异步任务引擎（WAL 模式、父子阶段依赖、断点续跑）编排；核心能力拆分为 `TextbookSource`、`PageParser`、`KnowledgeEngine`、`ExamEngine`、`DocumentExporter` 五大解耦模块与统一 OpenAI 兼容三角色 `LLMRouter`。

**Tech Stack:** Python 3.12 (`FastAPI`, `Uvicorn`, `Pydantic v2`, `httpx`, `PyMuPDF/fitz`, `PyYAML`, `Jinja2`, `pytest`, `pytest-asyncio`) · SQLite (WAL) · Vue 3 + TypeScript + Vite + Pinia + Vue Router + KaTeX + Mermaid.js + Vitest · 本机 `Pandoc 3.1.3` + `Google Chrome`。

**Spec:** `docs/specs/2026-12-04-tianjin-learneasy-design.md`

---

## Global Constraints

1. **严禁硬编码**：所有 API Base URL、API Key、模型名、超时/重试/并发阈值、智慧平台端点与凭据、监听地址端口、本地数据与配置路径、Pandoc/Chrome 可执行路径、天津教材版本清单及卷型分值均不得写死在源码中，必须通过配置文件/环境变量加载。
2. **四级系统配置优先级**：`环境变量 (LEARNEASY_*) > Web 持久化层 (SQLite app_settings / 本地 0600 凭据文件) > configs/settings.yaml > 基础安全回退值`。被环境变量覆写的字段在配置视图中标注 `locked_by_env = True`。
3. **凭据安全与脱敏**：敏感凭据（AI API Key、`Cookie`、`X-ND-AUTH`、`access_token`、`mac_key`）不写入明文 SQLite 表，Web 录入时仅写入权限为 `0600` 的本地 `secrets.json`；所有 API 响应与日志必须脱敏（仅留首尾掩码）。
4. **天津配置只读基线**：`configs/tianjin/textbook_versions.yaml` 与 `configs/tianjin/exam_blueprints.yaml` 为只读出厂基线，Web 端修改统一持久化至 SQLite 覆写表，支持一键恢复默认与导入导出。
5. **合规边界与成本保护**：严禁绕过 `zxx.edu.cn` 鉴权或验证码；严禁导入 PDF 时自动全本调用 VLM 解析；整册/跨册补齐解析前必须返回待解析扫描页数由用户确认。
6. **双层强制测试与中文规范**：每个 Task 均须在本地隔离虚拟环境（`.venv`）内通过单元测试，并最终通过离线小/初/高全链路 E2E 集成测试（真实调用本机 `pandoc` 与 `google-chrome`）；所有新增代码注释、错误提示与文档使用简体中文。
7. **严禁自动提交**：所有 Task 末尾仅执行沙箱验收检查点，**严禁执行 `git commit`**，等待用户人工审查后确认。
8. **一期/二期边界**：一期建立 `question_bank` 表、`BasePageImageParser` 抽象协议与 `figure_assets` 资产槽位，但不在一期实现二期功能（题库抽题混排、PDF 鼠标框选裁图、Matplotlib 绘图执行器、A3 双栏/答题卡、本地 OCR 接入）。

---

## Review Focus

以下 5 类高风险输入或失效场景最容易在真实使用中引发严重故障，每项均已钉死到对应 Task 的自动化测试中：

1. **扫描教材印刷页码与 PDF 物理页码偏移/越界**（如 `start_page > end_page`、`end_page > page_count` 或目录页未叠加封面偏移）→ 必须校验拒绝非法区间并正确换算物理页码（钉死于 **Task 6** `test_toc_page_offset_and_bounds_validation`）。
2. **大模型返回截断/带围栏非法 JSON、未闭合 LaTeX 公式定界符或含 XSS 载荷 SVG** → 必须稳定剥离修复或返回结构化错误，严禁注入 `<script>`/`onload`/外链脚本（钉死于 **Task 3** `test_json_repair_malformed_and_fenced`、**Task 7** `test_svg_sanitizer_strips_xss_payloads`、**Task 10** `test_latex_delimiter_validation_and_normalization`）。
3. **学生空白卷意外泄露答案、解析或英语听力原文脚本**（尤其在共享材料题组与普通单题混排时）→ 学生卷三格式导出必须严格剥离 `answer_md`、`analysis_md`、`scoring_rubric_md`、`listening_script_md`（钉死于 **Task 10** `test_student_export_strips_answers_and_listening_script` 与 **Task 13** E2E 断言）。
4. **跨册合卷混选不同学科/学段单元，或拖拽调序把子题拖离所属共享材料题组** → 服务端必须强制校验同段同科并锁定材料组原子移动（钉死于 **Task 8** `test_cross_book_rejects_mismatched_subject_or_stage` 与 **Task 9** `test_reorder_prevents_detaching_child_from_group`）。
5. **长耗时异步任务中途遇 API 429 限流、超时或服务异常重启** → 必须指数退避重试，重启时自动将残留 `running` 任务置为 `paused` 并可从上一已落库检查点续跑不重复烧 Token（钉死于 **Task 3** `test_llm_router_retries_on_429_with_backoff` 与 **Task 4** `test_task_manager_recovers_running_tasks_and_resumes_from_checkpoint`）。

---

## File Structure

```text
learnEasy/
├── configs/
│   ├── settings.yaml                         # 运行时默认配置模板
│   └── tianjin/
│       ├── textbook_versions.yaml            # 只读出厂基线：天津小初高教材版本映射
│       └── exam_blueprints.yaml              # 只读出厂基线：天津小初高各科试卷蓝图（含英语听力脚本大题）
├── backend/
│   ├── pyproject.toml                        # Python 依赖与 pytest 配置
│   ├── app/
│   │   ├── main.py                           # FastAPI 应用入口、lifespan 启动恢复与静态前端托管
│   │   ├── config/                           # models.py, secrets_store.py, loader.py
│   │   ├── db/                               # connection.py, migrations.py (15表)
│   │   ├── tianjin/                          # models.py, registry.py
│   │   ├── llm/                              # models.py, json_repair.py, router.py
│   │   ├── tasks/                            # models.py, manager.py
│   │   ├── sources/                          # base.py, zxx_auth.py, zxx_platform.py, local_pdf.py
│   │   ├── parser/                           # base.py, toc_extractor.py, hybrid_parser.py
│   │   ├── knowledge/                        # models.py, engine.py
│   │   ├── diagram/                          # sanitizer.py, manager.py
│   │   ├── exam/                             # models.py, scope_planner.py, spec_generator.py, question_generator.py, auditor.py, editor.py
│   │   ├── exporter/                         # latex_utils.py, markdown_exporter.py, docx_exporter.py, pdf_exporter.py, reference_generator.py, templates/
│   │   └── api/                              # deps.py, routes_settings.py, routes_textbooks.py, routes_knowledge.py, routes_exams.py, routes_tasks.py
│   └── tests/
│       ├── conftest.py                       # 临时 SQLite/配置/PDF夹具/本地 Mock HTTP 桩
│       ├── unit/                             # 各模块单元测试（test_*.py）
│       └── e2e/                              # test_full_pipeline_e2e.py + test_manual_live.py
├── frontend/
│   ├── package.json, tsconfig.json, vite.config.ts, index.html
│   └── src/
│       ├── main.ts, App.vue, router/index.ts, api/client.ts
│       ├── stores/                           # settings.ts, textbooks.ts, tasks.ts, exams.ts
│       ├── components/                       # MarkdownLatexView.vue, MermaidDiagram.vue, TaskDrawer.vue, FigureUploader.vue
│       └── views/                            # BookshelfView.vue, TextbookWorkspaceView.vue, KnowledgeEditorView.vue, ExamStudioView.vue, SettingsView.vue
└── scripts/
    └── verify_sandbox.sh                     # 沙箱一键双层验收脚本
```

---

## Task 1: 工程骨架、四级配置体系、0600 凭据存储与 SQLite 15 表迁移器

**Files:**
- Create: `backend/pyproject.toml`
- Create: `configs/settings.yaml`
- Create: `backend/app/__init__.py`
- Create: `backend/app/config/__init__.py`
- Create: `backend/app/config/models.py`
- Create: `backend/app/config/secrets_store.py`
- Create: `backend/app/config/loader.py`
- Create: `backend/app/db/__init__.py`
- Create: `backend/app/db/connection.py`
- Create: `backend/app/db/migrations.py`
- Create: `backend/tests/conftest.py`
- Test: `backend/tests/unit/test_config_and_db.py`

**Interfaces:**
- Consumes: 标准库与 `PyYAML`、`Pydantic v2`、`sqlite3`。
- Produces:
  - `AppSettings`（含 `server`, `paths`, `tools`, `zxx_platform`, `parser`, `llm`, `export` 及 `locked_fields: set[str]`）
  - `SecretsStore(secrets_path: Path)`：`load() -> dict[str, str]`、`save(updates: dict[str, str]) -> None`、`delete_key(key: str) -> None`、`mask_secret(value: str) -> str`
  - `ConfigLoader(config_path: Path, db_manager: DatabaseManager, secrets_store: SecretsStore)`：`load() -> AppSettings`、`update_web_settings(patch: dict[str, Any]) -> AppSettings`、`to_masked_dict(settings: AppSettings) -> dict[str, Any]`
  - `DatabaseManager(db_path: Path)`：`connect() -> ContextManager[sqlite3.Connection]`、`run_migrations() -> int`

- [ ] **Step 1: 创建 `backend/pyproject.toml` 与基础测试夹具骨架并初始化 `.venv`**

在 `backend/pyproject.toml` 声明 Python `>=3.12` 及运行时依赖（`fastapi`, `uvicorn[standard]`, `pydantic>=2.7`, `httpx`, `pymupdf`, `pyyaml`, `jinja2`, `python-multipart`）与测试依赖（`pytest`, `pytest-asyncio`, `pytest-httpx`）；创建 `configs/settings.yaml` 完整声明 `server`、`paths`、`tools`（`pandoc_bin`, `chrome_bin` 支持 `"auto"` 探测）、`zxx_platform`（目录/下载端点模板与超时）、`parser`（`toc_scan_pages`, `render_dpi`, `min_text_chars_per_page`, `max_image_coverage_ratio`）、`llm`（`default`, `vision`, `generation`, `verification` 槽位）、`export`（留白行数、Chrome 超时）。创建隔离虚拟环境并安装可编辑依赖。

Run: `python3 -m venv .venv && .venv/bin/pip install -e "./backend[dev]"`
Expected: 退出码 0，`.venv/bin/pytest --version` 可执行。

- [ ] **Step 2: 编写配置优先级、凭据安全与 15 表迁移失败测试**

在 `backend/tests/unit/test_config_and_db.py` 编写：
- `test_four_tier_config_priority_and_env_lock`：验证 `LEARNEASY_SERVER__PORT` 覆盖 Web 持久化项，Web 持久化项覆盖 `settings.yaml`，`settings.yaml` 覆盖回退默认值，且被环境变量覆盖的键出现在 `settings.locked_fields`。
- `test_secrets_store_enforces_0600_and_masks_values`：保存 `llm.default.api_key` 与 `zxx.cookie` 后，断言文件权限位 `stat.S_IMODE(st.st_mode) == 0o600`，`app_settings` SQLite 表中不含敏感明文，`to_masked_dict()` 中任意密文值不以明文出现。
- `test_migrations_create_all_15_tables_with_wal_and_fk`：调用 `db.run_migrations()` 两次验证幂等性，断言 `PRAGMA journal_mode == "wal"`、`PRAGMA foreign_keys == 1`，且精确存在设计文档第 7 节的全部 15 张表（`platform_catalog_cache`, `textbooks`, `textbook_units`, `parsed_pages`, `knowledge_guides`, `exams`, `exam_source_units`, `exam_question_groups`, `exam_questions`, `figure_assets`, `question_bank`, `background_tasks`, `app_settings`, `tianjin_version_overrides`, `custom_exam_blueprints`）。

- [ ] **Step 3: 运行测试确认初始失败**

Run: `.venv/bin/pytest backend/tests/unit/test_config_and_db.py -v`
Expected: FAIL (`ModuleNotFoundError`)。

- [ ] **Step 4: 实现 `config/` 与 `db/` 模块**

1. `backend/app/db/connection.py` 与 `migrations.py`：实现 `DatabaseManager`，每次连接开启 `PRAGMA journal_mode=WAL` 与 `PRAGMA foreign_keys=ON`；顺序 SQL 迁移脚本记录于内部 `_schema_migrations` 表，按设计文档第 7 节完整建表与联合唯一索引。
2. `backend/app/config/secrets_store.py`：原子写入 `secrets.json` 并强制 `os.chmod(path, 0o600)`；提供 `mask_secret()` 与日志脱敏过滤器 `SecretMaskingFilter`。
3. `backend/app/config/models.py` 与 `loader.py`：实现嵌套 `LEARNEASY_SECTION__KEY` 环境变量解析、四级合并（`ENV > SQLite app_settings & secrets.json > settings.yaml > 基础回退`）、`shutil.which` 工具路径探测及脱敏序列化。

- [ ] **Step 5: 运行单元测试验证全部通过**

Run: `.venv/bin/pytest backend/tests/unit/test_config_and_db.py -v`
Expected: 3 passed。

- [ ] **Step 6: 沙箱验收检查点（严禁自动 commit）**

确认 `configs/settings.yaml` 无任何真实密钥占位泄露，记录 Task 1 完成。

---

## Task 2: 天津教材版本映射与试卷蓝图体系（只读基线 + SQLite 覆写层）

**Files:**
- Create: `configs/tianjin/textbook_versions.yaml`
- Create: `configs/tianjin/exam_blueprints.yaml`
- Create: `backend/app/tianjin/__init__.py`
- Create: `backend/app/tianjin/models.py`
- Create: `backend/app/tianjin/registry.py`
- Test: `backend/tests/unit/test_tianjin_registry.py`

**Interfaces:**
- Consumes: Task 1 `DatabaseManager`。
- Produces:
  - `TextbookVersionEntry`、`ExamBlueprint`、`BlueprintSection`（含 `is_grouped: bool`, `is_listening: bool`）
  - `TianjinRegistry(versions_yaml: Path, blueprints_yaml: Path, db: DatabaseManager)`：
    - `list_versions(stage: str | None = None, subject: str | None = None, district: str | None = None) -> list[TextbookVersionEntry]`
    - `upsert_version_override(entry: TextbookVersionEntry, district: str = "default") -> TextbookVersionEntry`
    - `reset_version_overrides() -> int`
    - `list_blueprints(stage: str | None = None, subject: str | None = None, exam_type: str | None = None) -> list[ExamBlueprint]`
    - `get_blueprint(blueprint_id: str) -> ExamBlueprint`
    - `save_custom_blueprint(blueprint: ExamBlueprint) -> ExamBlueprint`
    - `reset_custom_blueprints() -> int`
    - `export_bundle() -> dict[str, Any]`、`import_bundle(payload: dict[str, Any]) -> dict[str, int]`

- [ ] **Step 1: 编写天津版本映射、区县覆盖、蓝图分值校验与恢复默认失败测试**

在 `backend/tests/unit/test_tianjin_registry.py` 编写：
- `test_baseline_covers_primary_junior_senior_tianjin_standards`：断言只读基线加载成功，覆盖小学（含人教精通英语、人教数学、统编语文）、初中（含外研英语 120 分含 `is_listening=True` 听力大题、人教数学 120 分、人教物理/化学 100 分）、高中（含人教 A 数学 150 分、外研英语 150 分含听力脚本大题、选考理化生政史地 100 分）；且所有基线蓝图的大题分值之和严格等于 `total_score`。
- `test_district_override_and_web_override_do_not_modify_yaml_file`：写入滨海新区科学教材覆盖与自定义蓝图后，断言查询返回覆写值，且磁盘 YAML 文件 `mtime` 与内容哈希完全未变；调用 `reset_*()` 后恢复出厂基线。
- `test_invalid_blueprint_total_score_or_negative_count_rejected`：传入大题小计与 `total_score` 不符或 `count <= 0` 的蓝图，断言抛出 `ValueError`。
- `test_export_and_import_merged_bundle_roundtrip`：导出合并配置并在全新 SQLite 实例导入，断言自定义覆写完整还原。

- [ ] **Step 2: 运行测试确认失败**

Run: `.venv/bin/pytest backend/tests/unit/test_tianjin_registry.py -v`
Expected: FAIL。

- [ ] **Step 3: 编写天津小初高均衡预置 YAML 基线与 `TianjinRegistry`**

1. `configs/tianjin/textbook_versions.yaml`：按设计文档 6.1 节均衡预置小学（1–6 年级）、初中（7–9 年级）、高中（必修/选择性必修）天津主流教材版本、学科关键词、`zxx_tag_keywords` 及 `district_overrides` 示例结构。
2. `configs/tianjin/exam_blueprints.yaml`：按 `stage × subject × exam_type (unit/monthly/midterm/final)` 预置天津标准蓝图，重点精准配置小学 100 分、天津初中数学 120 分（12 选×3 + 6 填×3 + 7 解共 66 分）、初中英语 120 分（含 `is_listening: true, is_grouped: true` 听力大题）、初中物理/化学 100 分、高中数学 150 分（9 选×5 + 6 填×5 + 5 解共 75 分）、高中英语 150 分（含听力大题）、高中语数外与选考 100 分模板。
3. `backend/app/tianjin/models.py` 与 `registry.py`：实现 Pydantic 刚性分值校验（`sum(s.count * s.score_per_question) == total_score`，允许不定分值主观题组使用 `section_total_score` 精确核算）、SQLite 覆写表合并查询、恢复默认与导入导出。

- [ ] **Step 4: 运行测试验证全部通过**

Run: `.venv/bin/pytest backend/tests/unit/test_tianjin_registry.py -v`
Expected: 4 passed。

- [ ] **Step 5: 沙箱验收检查点（严禁自动 commit）**

确认两份 YAML 文件均可被 `yaml.safe_load` 无错误解析且无硬编码密钥。

---

## Task 3: 统一 OpenAI 兼容三角色 `LLMRouter` 与 JSON 容错解析器

**Files:**
- Create: `backend/app/llm/__init__.py`
- Create: `backend/app/llm/models.py`
- Create: `backend/app/llm/json_repair.py`
- Create: `backend/app/llm/router.py`
- Test: `backend/tests/unit/test_llm_router.py`

**Interfaces:**
- Consumes: Task 1 `AppSettings`, `ConfigLoader`。
- Produces:
  - `LLMRole = Literal["vision", "generation", "verification"]`
  - `TokenUsage(prompt_tokens: int, completion_tokens: int, total_tokens: int)`
  - `LLMResponse(content: str, model: str, role: LLMRole, usage: TokenUsage)`
  - `parse_structured_json(raw_text: str) -> dict[str, Any] | list[Any]`（抛出 `JSONRepairError` 当无法修复）
  - `LLMRouter(config_loader: ConfigLoader, http_client: httpx.AsyncClient | None = None)`：
    - `resolve_role_config(role: LLMRole) -> LLMRoleConfig`（子角色缺省字段自动回退到 `llm.default`）
    - `async chat(role: LLMRole, messages: list[dict[str, Any]], *, json_mode: bool = False, temperature: float | None = None) -> LLMResponse`
    - `async chat_json(role: LLMRole, messages: list[dict[str, Any]], *, temperature: float | None = None) -> tuple[dict[str, Any] | list[Any], TokenUsage]`
    - `async vision_extract(image_bytes: bytes, mime_type: str, prompt: str) -> LLMResponse`
    - `async test_connection(role: LLMRole) -> dict[str, Any]`

- [ ] **Step 1: 编写三角色回退、429 退避重试、JSON 容错修复与脱敏失败测试**

在 `backend/tests/unit/test_llm_router.py` 编写：
- `test_role_fallback_to_default_and_independent_override`：仅配 `default` 时 `vision`/`verification` 自动继承；单独配置 `verification.model` 后路由至独立 URL 与模型。
- `test_llm_router_retries_on_429_with_backoff`（钉死 **Review Focus #5**）：Mock HTTP 前两次返回 `429 Too Many Requests`、第三次返回 `200`，断言自动退避重试成功并准确累计 `TokenUsage`；超过 `max_retries` 时抛出 `LLMRequestError` 且错误信息不含 API Key。
- `test_json_repair_malformed_and_fenced`（钉死 **Review Focus #2**）：覆盖 ```json ... ``` 代码围栏、前后多余中文解释、尾随逗号、含 LaTeX 单反斜杠（如 `\frac`）字符串修复，以及完全不可解析文本抛出 `JSONRepairError`。
- `test_vision_extract_builds_openai_image_url_payload`：断言 `vision_extract` 发送标准 `image_url` base64 Data URI 请求体至 `vision` 角色端点。

- [ ] **Step 2: 运行测试确认失败**

Run: `.venv/bin/pytest backend/tests/unit/test_llm_router.py -v`
Expected: FAIL。

- [ ] **Step 3: 实现 `llm/models.py`、`json_repair.py` 与 `router.py`**

按 OpenAI `/chat/completions` 规范使用 `httpx.AsyncClient` 异步请求；实现可配置 `max_concurrency`（按角色 `asyncio.Semaphore` 限流）、`429/502/503/504/Timeout` 指数退避重试；在 `json_repair.py` 中安全剥离围栏、定位最外层 `{...}`/`[...]` 并修复未转义 LaTeX 反斜杠与尾逗号。

- [ ] **Step 4: 运行测试验证全部通过**

Run: `.venv/bin/pytest backend/tests/unit/test_llm_router.py -v`
Expected: 4 passed。

- [ ] **Step 5: 沙箱验收检查点（严禁自动 commit）**

确认所有 HTTP 请求均读取动态配置且日志无密钥泄露。

---

## Task 4: 内置 SQLite 持久化复合异步任务引擎（`TaskManager`）

**Files:**
- Create: `backend/app/tasks/__init__.py`
- Create: `backend/app/tasks/models.py`
- Create: `backend/app/tasks/manager.py`
- Test: `backend/tests/unit/test_task_manager.py`

**Interfaces:**
- Consumes: Task 1 `DatabaseManager`。
- Produces:
  - `TaskStatus = Literal["pending", "running", "paused", "completed", "failed", "cancelled"]`
  - `TaskRecord`、`TaskEvent`
  - `TaskContext`：`update_progress(completed: int, total: int, message: str, checkpoint: dict[str, Any] | None = None, token_delta: dict[str, int] | None = None) -> None`、`get_checkpoint() -> dict[str, Any]`、`is_cancelled() -> bool`
  - `TaskManager(db: DatabaseManager)`：
    - `register_handler(task_type: str, handler: Callable[[TaskContext, dict[str, Any]], Awaitable[dict[str, Any]]]) -> None`
    - `recover_interrupted_tasks() -> int`（启动时将 `running` 置为 `paused`）
    - `submit_task(task_type: str, target_id: str, payload: dict[str, Any], *, parent_task_id: str | None = None, stage_name: str = "") -> str`
    - `resume_task(task_id: str) -> str`
    - `cancel_task(task_id: str) -> bool`
    - `get_task(task_id: str) -> TaskRecord | None`、`list_tasks(limit: int = 50) -> list[TaskRecord]`
    - `subscribe(task_id: str) -> AsyncIterator[TaskEvent]`（供 SSE 推送）

- [ ] **Step 1: 编写断点续跑、服务重启恢复、父子复合任务与 SSE 事件流失败测试**

在 `backend/tests/unit/test_task_manager.py` 编写：
- `test_task_manager_recovers_running_tasks_and_resumes_from_checkpoint`（钉死 **Review Focus #5**）：模拟任务处理 5 步在第 3 步抛出异常（检查点 `{"last_step": 2}` 已落库）；调用 `recover_interrupted_tasks()` 将模拟残留 `running` 任务转为 `paused`；调用 `resume_task()` 后断言仅执行第 3–5 步（不重复跑 1–2 步）并最终 `completed`。
- `test_parent_child_pipeline_propagates_progress_and_token_usage`：注册两阶段复合父任务，断言子任务创建关联 `parent_task_id`，父任务累计子任务 `token_usage_json` 并推送 SSE 进度事件直至结束。
- `test_cancel_task_stops_gracefully`：在步骤循环中取消任务，断言状态落库为 `cancelled`。

- [ ] **Step 2: 运行测试确认失败**

Run: `.venv/bin/pytest backend/tests/unit/test_task_manager.py -v`
Expected: FAIL。

- [ ] **Step 3: 实现 `tasks/models.py` 与 `tasks/manager.py`**

使用进程内 `asyncio.create_task` 与每个 `task_id` 对应的 `asyncio.Queue` 广播列表实现无外部依赖的 SSE 推送；每步进度更新原子写入 `background_tasks`，同时保留原始 `payload` 于 `checkpoint_json` 中供无损 `resume_task()`。

- [ ] **Step 4: 运行测试验证全部通过**

Run: `.venv/bin/pytest backend/tests/unit/test_task_manager.py -v`
Expected: 3 passed。

- [ ] **Step 5: 沙箱验收检查点（严禁自动 commit）**

确认无未清理的后台 `asyncio.Task` 告警。

---

## Task 5: 双通道教材获取（`zxx.edu.cn` 现行目录/双模式合规凭据拉取 + 本地 PDF 导入）

**Files:**
- Create: `backend/app/sources/__init__.py`
- Create: `backend/app/sources/base.py`
- Create: `backend/app/sources/zxx_auth.py`
- Create: `backend/app/sources/zxx_platform.py`
- Create: `backend/app/sources/local_pdf.py`
- Test: `backend/tests/unit/test_sources.py`

**Interfaces:**
- Consumes: Task 1 `ConfigLoader`, `DatabaseManager`；Task 2 `TianjinRegistry`。
- Produces:
  - `SourceAccessError(code: str, message: str, preview_url: str | None = None, fallback_hint: str = "")`（错误码含 `AUTH_MISSING` / `AUTH_EXPIRED` / `CAPTCHA_OR_FORBIDDEN` / `PROTOCOL_CHANGED`）
  - `build_zxx_auth_headers(url: str, method: str, secrets: dict[str, str]) -> dict[str, str]`
  - `ZxxPlatformSource(config_loader: ConfigLoader, db: DatabaseManager, tianjin_registry: TianjinRegistry, http_client: httpx.AsyncClient | None = None)`：
    - `async sync_catalog() -> dict[str, int]`（同步 `data_version.json` 与分片 `part_*.json` 至 `platform_catalog_cache`）
    - `search_catalog(stage: str | None = None, grade: str | None = None, subject: str | None = None, keyword: str | None = None, district: str = "default", only_tianjin_matched: bool = False) -> list[dict[str, Any]]`
    - `async download_textbook(content_id: str, metadata_override: dict[str, Any] | None = None) -> dict[str, Any]`
  - `LocalPdfSource(config_loader: ConfigLoader, db: DatabaseManager)`：
    - `import_uploaded_pdf(filename: str, content: bytes, metadata: dict[str, Any]) -> dict[str, Any]`
    - `scan_local_directory(directory: Path | None = None) -> dict[str, Any]`

- [ ] **Step 1: 编写平台目录同步、天津高亮匹配、静态/MAC 凭据构造、合规降级与本地去重失败测试**

在 `backend/tests/unit/test_sources.py` 编写：
- `test_zxx_sync_catalog_and_tianjin_matching`：Mock 配置化 `data_version.json` 指向 2 个分片 `part_100.json`、`part_101.json`，调用 `sync_catalog()` 后断言写入 `platform_catalog_cache`，`search_catalog(stage="primary", subject="英语")` 自动为“人教精通版”标出 `tianjin_recommended=True` 与官方 `preview_url`。
- `test_zxx_auth_static_passthrough_and_mac_header_generation`：分别验证静态 `Cookie`/`X-ND-AUTH` 直接透传，以及提供 `access_token` + `mac_key` 时生成格式合法的 `MAC id="...",nonce="...",mac="..."` HMAC-SHA256 签名头。
- `test_zxx_download_graceful_degradation_on_401_403_and_missing_auth`：验证凭据缺失返回 `AUTH_MISSING`、401 返回 `AUTH_EXPIRED`、403/验证码页返回 `CAPTCHA_OR_FORBIDDEN`，均附带官方 `preview_url` 与本地导入降级引导，且不尝试任何绕过请求。
- `test_local_pdf_import_and_sha256_deduplication`：构造有效 3 页测试 PDF 连续导入两次，断言首次入库记录 `page_count == 3`、二次返回已存在记录且磁盘不重复存文件；传入损坏非 PDF 字节抛出明确校验错误。

- [ ] **Step 2: 运行测试确认失败**

Run: `.venv/bin/pytest backend/tests/unit/test_sources.py -v`
Expected: FAIL。

- [ ] **Step 3: 实现 `sources/` 模块**

1. `zxx_auth.py`：实现双模式合规请求头构造（优先级：显式 `x_nd_auth` / `cookie` 或 `access_token`+`mac_key` HMAC-SHA256）。
2. `zxx_platform.py`：端点 URL 全部读取自 `settings.zxx_platform`；解析现行 `data_version.json`（含逗号分隔 `urls`）与分片列表；使用 `TianjinRegistry` 规则匹配打分；拉取 PDF 时校验响应 `Content-Type` 或 PDF 魔数 `%PDF-`，非 PDF 或鉴权失败明确抛出 `SourceAccessError`。
3. `local_pdf.py`：计算 SHA-256 查重，使用 PyMuPDF 校验 PDF 合法性与总页数，落盘到 `paths.data_dir / "textbooks"` 并写入 `textbooks` 表。

- [ ] **Step 4: 运行测试验证全部通过**

Run: `.venv/bin/pytest backend/tests/unit/test_sources.py -v`
Expected: 4 passed。

- [ ] **Step 5: 沙箱验收检查点（严禁自动 commit）**

确认 `sources/` 中零硬编码 `zxx.edu.cn` 域名，全部源自 `configs/settings.yaml`。

---

## Task 6: PDF 目录切分与按单元按需混合解析管线（`PageParser`）

**Files:**
- Create: `backend/app/parser/__init__.py`
- Create: `backend/app/parser/base.py`
- Create: `backend/app/parser/toc_extractor.py`
- Create: `backend/app/parser/hybrid_parser.py`
- Test: `backend/tests/unit/test_parser.py`

**Interfaces:**
- Consumes: Task 1 `ConfigLoader`, `DatabaseManager`；Task 3 `LLMRouter`；Task 4 `TaskContext`。
- Produces:
  - `BasePageImageParser`（抽象基类：`async parse_page_image(image_bytes: bytes, page_no: int, context: dict[str, Any]) -> ParsedPageResult`，默认实现 `VlmPageImageParser`，预留二期本地 OCR 插件注册口）
  - `TocNode(id: str | None, parent_id: str | None, level: Literal["unit", "lesson"], title: str, sort_order: int, start_page: int, end_page: int)`
  - `TocExtractor(config_loader: ConfigLoader, db: DatabaseManager, llm_router: LLMRouter)`：
    - `extract_from_bookmarks(textbook_id: str) -> list[TocNode]`
    - `render_toc_candidates(textbook_id: str) -> list[dict[str, Any]]`（仅渲染前 `toc_scan_pages` 缩略图）
    - `async extract_from_toc_pages(textbook_id: str, page_nos: list[int], page_offset: int = 0) -> list[TocNode]`
    - `save_units(textbook_id: str, nodes: list[TocNode]) -> list[dict[str, Any]]`（含物理页码越界与交叉校验）
  - `HybridUnitParser(config_loader: ConfigLoader, db: DatabaseManager, image_parser: BasePageImageParser)`：
    - `inspect_page_mode(pdf_path: Path, page_no: int) -> Literal["text", "vlm"]`
    - `estimate_units_parse_work(unit_ids: list[str]) -> dict[str, Any]`（统计缺失文本页数、缺失扫描 VLM 页数与缓存命中页数）
    - `async parse_unit(unit_id: str, *, force_reparse: bool = False, task_ctx: TaskContext | None = None) -> dict[str, Any]`
    - `async reparse_single_page(textbook_id: str, page_no: int, mode: Literal["auto", "text", "vlm"] = "vlm") -> dict[str, Any]`
    - `update_parsed_page(textbook_id: str, page_no: int, markdown_content: str) -> dict[str, Any]`（供前端对照人工校对修订单页解析文本）

- [ ] **Step 1: 编写目录书签/VLM 提取、页码偏移越界校验、文本/扫描分流与按需缓存失败测试**

在 `backend/tests/unit/test_parser.py` 编写：
- `test_toc_bookmark_extraction_and_page_range_calculation`：用 PyMuPDF 构造带两级书签（2 单元 × 2 课节）的 12 页 PDF，验证准确切出每单元/课节起止物理页码。
- `test_toc_page_offset_and_bounds_validation`（钉死 **Review Focus #1**）：① Mock VLM 返回印刷页码 `1..5` + `page_offset=4`，断言物理页码换算为 `5..9`；② 调用 `save_units()` 传入 `start_page > end_page`、`start_page < 1` 或 `end_page > page_count`，均断言抛出 `ValueError` 拒绝落库。
- `test_hybrid_parser_splits_text_vs_vlm_and_uses_cache`：构造 4 页 PDF（第 1–2 页纯文本、第 3–4 页整页嵌入光栅图模拟扫描版），首次调用 `parse_unit()` 断言仅对第 3–4 页调用 `image_parser`（调用次数 `== 2`），4 页均写入 `parsed_pages`；第二次调用 `parse_unit()` 断言调用次数仍为 `2`（100% 命中缓存）；调用 `reparse_single_page(page_no=3)` 仅更新第 3 页。
- `test_estimate_units_parse_work_counts_missing_scan_pages`：解析前统计待解析文本页与 VLM 扫描页数量精确匹配，解析后归零。

- [ ] **Step 2: 运行测试确认失败**

Run: `.venv/bin/pytest backend/tests/unit/test_parser.py -v`
Expected: FAIL。

- [ ] **Step 3: 实现 `parser/base.py`、`toc_extractor.py` 与 `hybrid_parser.py`**

1. `inspect_page_mode` 读取配置的 `min_text_chars_per_page` 与 `max_image_coverage_ratio`，并检测常见乱码私用区字符（`\uf000`–`\uf8ff`）或数学公式符号残缺特征，自动回落至 `"vlm"` 模式。
2. `parse_unit` 按页循环：先查 `parsed_pages` 缓存，未命中时按分流策略提取并**逐页提交 SQLite + 更新 `task_ctx` 检查点**，确保中途失败不丢已完成页面。

- [ ] **Step 4: 运行测试验证全部通过**

Run: `.venv/bin/pytest backend/tests/unit/test_parser.py -v`
Expected: 4 passed。

- [ ] **Step 5: 沙箱验收检查点（严禁自动 commit）**

确认 `BasePageImageParser` 抽象协议清晰，可被单元测试中的自定义 Mock Parser 直接替换验证。

---

## Task 7: 知识点与重难点六大板块引擎（`KnowledgeEngine`）+ 配图管理与 SVG 消毒（`DiagramManager`）

**Files:**
- Create: `backend/app/knowledge/__init__.py`
- Create: `backend/app/knowledge/models.py`
- Create: `backend/app/knowledge/engine.py`
- Create: `backend/app/diagram/__init__.py`
- Create: `backend/app/diagram/sanitizer.py`
- Create: `backend/app/diagram/manager.py`
- Test: `backend/tests/unit/test_knowledge_and_diagram.py`

**Interfaces:**
- Consumes: Task 1 `ConfigLoader`, `DatabaseManager`；Task 3 `LLMRouter`。
- Produces:
  - `KnowledgeSections`（精确包含 6 个必填板块：`mindmap_mermaid`, `core_points`, `key_difficulties`, `common_pitfalls`, `worked_examples`, `tianjin_exam_tips`）
  - `KnowledgeEngine(db: DatabaseManager, llm_router: LLMRouter)`：
    - `async generate_guide(unit_id: str, *, granularity: Literal["unit", "lesson"] = "unit") -> dict[str, Any]`
    - `get_guide(unit_id: str) -> dict[str, Any] | None`
    - `update_guide(guide_id: str, sections: KnowledgeSections) -> dict[str, Any]`（置 `is_user_edited=1`、递增 `version` 并写入 `previous_snapshot_json`）
    - `rollback_guide(guide_id: str) -> dict[str, Any]`
    - `build_compressed_exam_context(unit_ids: list[str], max_chars_per_unit: int = 4000) -> list[dict[str, Any]]`（优先取已修订 `knowledge_guides` + 关键页码锚点）
  - `sanitize_svg(raw_svg: str) -> str`
  - `DiagramManager(config_loader: ConfigLoader, db: DatabaseManager)`：
    - `attach_uploaded_image(owner_type: Literal["question", "question_group", "knowledge"], owner_id: str, filename: str, content: bytes, caption: str = "", width_percent: int = 60) -> dict[str, Any]`
    - `attach_svg_figure(owner_type: Literal["question", "question_group", "knowledge"], owner_id: str, raw_svg: str, caption: str = "", width_percent: int = 60) -> dict[str, Any]`
    - `list_figures(owner_type: str, owner_id: str) -> list[dict[str, Any]]`、`delete_figure(asset_id: str) -> bool`

- [ ] **Step 1: 编写六大板块生成/修订/回滚、压缩上下文反哺与 SVG XSS 消毒失败测试**

在 `backend/tests/unit/test_knowledge_and_diagram.py` 编写：
- `test_generate_edit_and_rollback_knowledge_guide`：Mock `LLMRouter` 返回完整六大板块 JSON，验证生成入库（`version == 1, is_user_edited == False`）；调用 `update_guide()` 修改重难点后断言 `version == 2, is_user_edited == True` 且 `build_compressed_exam_context()` 返回修改后的新版内容；调用 `rollback_guide()` 后内容还原为第 1 版。
- `test_mermaid_syntax_guard_fallback`：AI 返回非法 Mermaid 头部时自动规范化或回退安全文本节点，不导致崩溃。
- `test_svg_sanitizer_strips_xss_payloads`（钉死 **Review Focus #2**）：输入含 `<script>alert(1)</script>`、`onload="evil()"`、`<foreignObject>`、`xlink:href="javascript:..."` 的恶意 SVG，断言消毒后完全移除危险标签与属性，仅保留白名单几何元素（`svg`, `g`, `path`, `line`, `rect`, `circle`, `ellipse`, `polygon`, `polyline`, `text`, `tspan`, `defs`, `marker`）。
- `test_diagram_manager_upload_and_delete_asset`：上传 PNG 绑定到题目，断言文件落盘、列表可查、删除后记录与磁盘文件清理干净。

- [ ] **Step 2: 运行测试确认失败**

Run: `.venv/bin/pytest backend/tests/unit/test_knowledge_and_diagram.py -v`
Expected: FAIL。

- [ ] **Step 3: 实现 `knowledge/` 与 `diagram/` 模块**

1. `knowledge/engine.py`：若单元尚无 `parsed_pages` 抛出明确 `UnitNotParsedError`；按单元收集解析正文并注入教材学段/年级/学科与天津考情提示词；使用 `xml.etree.ElementTree` 或安全解析器实现 `diagram/sanitizer.py` 白名单 DOM 重建（绝不用脆弱正则做安全消毒）。

- [ ] **Step 4: 运行测试验证全部通过**

Run: `.venv/bin/pytest backend/tests/unit/test_knowledge_and_diagram.py -v`
Expected: 4 passed。

- [ ] **Step 5: 沙箱验收检查点（严禁自动 commit）**

确认六大板块字段名与设计文档 6.4 节完全一致。

---

## Task 8: 四类试卷范围规划、跨册防超纲、前置缺页补齐编排与双向细目表引擎

**Files:**
- Create: `backend/app/exam/__init__.py`
- Create: `backend/app/exam/models.py`
- Create: `backend/app/exam/scope_planner.py`
- Create: `backend/app/exam/spec_generator.py`
- Test: `backend/tests/unit/test_exam_planning.py`

**Interfaces:**
- Consumes: Task 1 `DatabaseManager`；Task 2 `TianjinRegistry`, `ExamBlueprint`；Task 3 `LLMRouter`；Task 4 `TaskManager`；Task 6 `HybridUnitParser`；Task 7 `KnowledgeEngine`。
- Produces:
  - `ScopePreflightReport(valid: bool, selected_units: list[dict], forbidden_future_topics: list[str], missing_text_pages: int, missing_vlm_pages: int, missing_knowledge_unit_ids: list[str], estimated_steps: int, needs_preparation: bool)`
  - `SpecTableItem(item_no: str, section_index: int, section_title: str, question_type: str, is_grouped: bool, is_listening: bool, sub_question_count: int, score: float, difficulty: Literal["easy", "medium", "hard"], textbook_id: str, unit_id: str, knowledge_point: str, ability_level: str, allow_figure: bool)`
  - `ScopePlanner(db: DatabaseManager, parser: HybridUnitParser, knowledge_engine: KnowledgeEngine, task_manager: TaskManager)`：
    - `suggest_default_units(textbook_id: str, exam_type: Literal["unit", "monthly", "midterm", "final"]) -> list[str]`
    - `preflight_scope(stage: str, subject: str, unit_ids: list[str]) -> ScopePreflightReport`（校验同段同科跨册合法性、汇总跨册未学禁区、盘点缺失扫描页与知识点）
    - `submit_prepare_and_spec_pipeline(exam_id: str) -> str`（注册并启动复合父任务：补齐解析 → 补齐知识点 → 生成细目表）
  - `SpecGenerator(db: DatabaseManager, llm_router: LLMRouter, knowledge_engine: KnowledgeEngine)`：
    - `async generate_spec_table(exam_id: str, blueprint: ExamBlueprint, unit_ids: list[str]) -> list[SpecTableItem]`
    - `validate_spec_table(items: list[SpecTableItem], blueprint: ExamBlueprint, unit_ids: list[str]) -> None`（校验总分一致、大题数量一致、每个选中单元有覆盖）

- [ ] **Step 1: 编写四类默认范围、跨册同科校验、跨册禁区汇总、前置缺页补齐与细目表校验失败测试**

在 `backend/tests/unit/test_exam_planning.py` 编写：
- `test_default_unit_suggestions_for_four_exam_types`：6 个单元的教材上，`unit` 推荐 1 个、`monthly` 推荐前 2 个、`midterm` 推荐前 `ceil(6/2)=3` 个、`final` 推荐全 6 个。
- `test_cross_book_rejects_mismatched_subject_or_stage`（钉死 **Review Focus #4 前半**）：同科跨册（高中数学必修一 + 必修二）通过校验并正确汇总两册各自排在最后已选单元之后的“未学禁区”；混选“高中数学 + 高中物理”或“初中数学 + 高中数学”抛出 `ValueError`。
- `test_preflight_detects_missing_pages_and_runs_compound_prepare_pipeline`：选中含 2 个未解析扫描页和 1 个缺失知识点的单元，断言 `preflight_scope()` 返回 `needs_preparation == True, missing_vlm_pages == 2, len(missing_knowledge_unit_ids) == 1`；触发复合任务执行后断言解析缓存、知识点讲义与细目表全部落库。
- `test_spec_table_validator_enforces_total_score_and_unit_coverage`：细目表分值总和偏离蓝图总分或漏掉某个已选单元时抛出 `SpecValidationError`。

- [ ] **Step 2: 运行测试确认失败**

Run: `.venv/bin/pytest backend/tests/unit/test_exam_planning.py -v`
Expected: FAIL。

- [ ] **Step 3: 实现 `exam/models.py`、`scope_planner.py` 与 `spec_generator.py`**

`preflight_scope()` 严控同 `stage` 同 `subject`；跨册未学禁区按每本源教材的 `sort_order` 找出最后选中单元之后的所有未选单元标题；`SpecGenerator` 在 AI 输出细目表后执行刚性校验与最多 1 次自动纠偏重试，仍不合规则明确报错。

- [ ] **Step 4: 运行测试验证全部通过**

Run: `.venv/bin/pytest backend/tests/unit/test_exam_planning.py -v`
Expected: 4 passed。

- [ ] **Step 5: 沙箱验收检查点（严禁自动 commit）**

确认一期 `exams` 与 `exam_source_units` 联表查询无单册写死限制。

---

## Task 9: 分大题命题（单题 + 共享材料/英语听力）、独立二次验算与试卷精编引擎

**Files:**
- Create: `backend/app/exam/question_generator.py`
- Create: `backend/app/exam/auditor.py`
- Create: `backend/app/exam/editor.py`
- Test: `backend/tests/unit/test_exam_generation_audit_edit.py`

**Interfaces:**
- Consumes: Task 1 `DatabaseManager`；Task 3 `LLMRouter`；Task 4 `TaskContext`；Task 7 `KnowledgeEngine`, `DiagramManager`；Task 8 `ScopePlanner`, `SpecTableItem`。
- Produces:
  - `QuestionGenerator(db: DatabaseManager, llm_router: LLMRouter, knowledge_engine: KnowledgeEngine, diagram_manager: DiagramManager)`：
    - `async generate_exam_questions(exam_id: str, *, task_ctx: TaskContext | None = None) -> dict[str, Any]`（按大题分组调用 `generation`，支持普通单题 + `exam_question_groups` 含英语 `listening_script_md`，复杂配图标 `needs_manual_image`，简单 SVG 自动经消毒后存 `figure_assets`）
  - `ExamAuditor(db: DatabaseManager, llm_router: LLMRouter)`：
    - `async audit_exam(exam_id: str, *, task_ctx: TaskContext | None = None) -> dict[str, Any]`（先跑程序刚性校验：总分、题号、选项完整性、LaTeX 定界符；再独立上下文调用 `verification` 重解比对答案 + 查矛盾/超纲，写回 `audit_status`/`audit_notes`）
  - `ExamEditor(db: DatabaseManager, llm_router: LLMRouter, knowledge_engine: KnowledgeEngine, diagram_manager: DiagramManager)`：
    - `update_question(question_id: str, patch: dict[str, Any]) -> dict[str, Any]`（自动重算卷面总分）
    - `update_group(group_id: str, patch: dict[str, Any]) -> dict[str, Any]`
    - `async regenerate_question(question_id: str, instruction: str = "") -> dict[str, Any]`（支持按审校意见原地重修单题）
    - `async regenerate_group(group_id: str, instruction: str = "") -> dict[str, Any]`（连同共享材料/听力原文整组重出）
    - `reorder_section_items(exam_id: str, section_index: int, ordered_entries: list[dict[str, str]]) -> list[dict[str, Any]]`（条目为 `{"kind": "question"|"group", "id": ...}`，防止子题脱离材料组，重排连续题号）

- [ ] **Step 1: 编写单题+材料题组命题、英语听力脚本落库、独立二次验算拦截与安全拖拽调序失败测试**

在 `backend/tests/unit/test_exam_generation_audit_edit.py` 编写：
- `test_generate_single_and_grouped_listening_questions`：构造含普通选择题大题 + 英语听力材料题组（1 段听力材料带 3 小题）+ 1 道需人工配图几何题的细目表，断言普通题 `group_id is None`、听力组写入 `exam_question_groups.listening_script_md` 且 3 小题共享 `group_id`、复杂几何题 `figure_status == "needs_manual_image"` 且附 `figure_hint`。
- `test_independent_auditor_flags_wrong_answer_and_out_of_scope`：Mock `verification` 角色对第 1 题独立重算与原答案一致（标 `passed`）、第 2 题独立重算发现答案不一致（标 `failed` 并记录差异）、第 3 题发现引用未学禁区定理（标 `warning`）；同时断言独立验算发给模型的首轮 Prompt 中不含原 `answer_md`。
- `test_regenerate_question_with_audit_feedback_and_recalc_score`：对标红题调用 `regenerate_question()` 后内容更新、`audit_status` 重置为待核/通过；修改某题分值后 `exams.total_score` 同步重算。
- `test_reorder_prevents_detaching_child_from_group`（钉死 **Review Focus #4 后半**）：① 按材料组整体与单题重排成功且全卷题号保持严格连续（`1, 2, 3...`）；② 传入将属于 `group_id` 的子题作为独立 `question` 项拆散重排的非法请求，断言抛出 `ValueError` 拒绝修改。

- [ ] **Step 2: 运行测试确认失败**

Run: `.venv/bin/pytest backend/tests/unit/test_exam_generation_audit_edit.py -v`
Expected: FAIL。

- [ ] **Step 3: 实现 `question_generator.py`、`auditor.py` 与 `editor.py`**

1. `auditor.py` 强制采取“两段式独立核验”或在结构化提示中先要求模型仅凭题干给出独立推导与最终答案，再与标答比对；同时运行纯 Python 规则校验器检查大题分值合计、选择题选项非空去重、LaTeX `$` / `$$` 配对。
2. `editor.py` 对 `reorder_section_items()` 校验所有输入条目覆盖且仅覆盖该大题的全部顶层项（`group_id is None` 的单题 + 该大题下的 `exam_question_groups`），拒绝拆散子题。

- [ ] **Step 4: 运行测试验证全部通过**

Run: `.venv/bin/pytest backend/tests/unit/test_exam_generation_audit_edit.py -v`
Expected: 4 passed。

- [ ] **Step 5: 沙箱验收检查点（严禁自动 commit）**

确认每大题生成后即落库检查点，可配合 `TaskManager` 断点续跑。

---

## Task 10: 三格式高保真导出引擎（Markdown / Pandoc 原生 Word / Chrome 离线 KaTeX A4 PDF）

**Files:**
- Create: `backend/app/exporter/__init__.py`
- Create: `backend/app/exporter/latex_utils.py`
- Create: `backend/app/exporter/markdown_exporter.py`
- Create: `backend/app/exporter/reference_generator.py`
- Create: `backend/app/exporter/docx_exporter.py`
- Create: `backend/app/exporter/pdf_exporter.py`
- Create: `backend/app/exporter/templates/exam_a4.html`
- Create: `backend/app/exporter/templates/knowledge_a4.html`
- Create: `backend/app/exporter/templates/print_base.css`
- Test: `backend/tests/unit/test_exporter.py`

**Interfaces:**
- Consumes: Task 1 `ConfigLoader`, `DatabaseManager`；Task 7 `DiagramManager`；本机 `pandoc` 与 `google-chrome`（通过配置路径获取）以及本地离线 KaTeX 静态资源包。
- Produces:
  - `ExportFormat = Literal["pdf", "docx", "md"]`、`ExamVariant = Literal["student", "teacher"]`
  - `ExportArtifact(file_path: Path, media_type: str, download_name: str)`
  - `normalize_and_validate_latex(text: str) -> tuple[str, list[str]]`
  - `DocumentExporter(config_loader: ConfigLoader, db: DatabaseManager)`：
    - `export_exam(exam_id: str, fmt: ExportFormat, variant: ExamVariant) -> ExportArtifact`
    - `export_knowledge(guide_id: str, fmt: ExportFormat) -> ExportArtifact`
    - `check_toolchain() -> dict[str, Any]`（检测 `pandoc` 与 `google-chrome` 路径、版本与本地 KaTeX 资源可用性）

- [ ] **Step 1: 就位离线 KaTeX 静态资源并编写导出与内容隔离失败测试**

首先准备本地离线 KaTeX 静态资源（不依赖后置 Task 12，也不依赖外网 CDN）：将 `katex` 离线构建文件（`katex.min.css`, `katex.min.js`, `contrib/auto-render.min.js`, `fonts/`）同步至配置项 `export.katex_asset_dir` 指向的本地目录（如 `backend/app/exporter/static/katex/`），并在 `configs/settings.yaml` 中配置该目录路径。

在 `backend/tests/unit/test_exporter.py` 编写：
- `test_latex_delimiter_validation_and_normalization`（钉死 **Review Focus #2**）：验证 `\(...\)` / `\[...\]` 统一规范化为 `$...$` / `$$...$$`，检测未闭合 `$` 返回明确告警列表且不崩溃。
- `test_student_export_strips_answers_and_listening_script`（钉死 **Review Focus #3**）：构造含数学公式 `$\frac{-b \pm \sqrt{b^2-4ac}}{2a}$`、共享材料英语听力题组（含 `listening_script_md = "SECRET_LISTENING_TEXT"`）、`answer_md = "SECRET_ANSWER"`、`analysis_md = "SECRET_ANALYSIS"` 及安全 SVG 配图的测试试卷，分别导出 `student` 与 `teacher` 的 `.md` / `.docx` / `.pdf`：
  - 断言学生卷 `.md`、解压后的 `.docx` `word/document.xml`、以及 PyMuPDF 提取的 `.pdf` 文本中均**绝不包含** `SECRET_LISTENING_TEXT`、`SECRET_ANSWER`、`SECRET_ANALYSIS`；
  - 断言教师卷完整包含上述答案、解析与听力原文脚本；
  - 断言真实 `pandoc` 生成的 `.docx` 的 `word/document.xml` 中包含 `<m:oMath>` 原生 Word 公式节点；
  - 断言真实 `google-chrome` 生成的 `.pdf` 合法可读且页数 `>= 1`、包含试卷标题与题干文字。
- `test_markdown_export_with_images_packs_zip`：含本地上传配图时输出 `.zip` 并包含 `assets/` 相对路径引用；无图时输出单 `.md`。
- `test_knowledge_guide_exports_all_three_formats`：验证六大板块讲义成功导出 `.md` / `.docx` / `.pdf`。

- [ ] **Step 2: 运行测试确认失败**

Run: `.venv/bin/pytest backend/tests/unit/test_exporter.py -v`
Expected: FAIL。

- [ ] **Step 3: 实现 `exporter/` 模块与离线 A4 试卷打印模板**

1. **离线 KaTeX 资产**：将前端 `node_modules/katex/dist/` 或打包到 `backend/app/exporter/static/katex/` 的本地 KaTeX JS/CSS/fonts 路径通过配置注入 `pdf_exporter.py`（HTML 内直接 `file://` 本地引用，离线沙箱 0 外网依赖即可完美渲染数学公式！）。
2. **`exam_a4.html` + `print_base.css`**：使用本机已探测中文字体回退链（`"AR PL UMing CN", "Noto Sans CJK SC", "WenQuanYi Zen Hei", serif`），提供标准中文卷头（考试名称、学科/满分/时长、姓名/班级/考号填写栏）、左侧装订密封线、大题得分框、解答题留白区、`.question-group-header { break-after: avoid; }` 与 `.question-item { break-inside: avoid; }` 防跨页撕裂样式。
3. **`docx_exporter.py`**：通过 `reference_generator.py` 用 `pandoc --print-default-data-file reference.docx` 或轻量化修改生成含规范中文字体/页边距的基线 `reference.docx`（可被用户配置路径替换），调用本机 `pandoc -f markdown+tex_math_dollars+tex_math_single_backslash -t docx --reference-doc=...` 生成原生 OMML 公式 `.docx`（SVG 配图自动转为高清 PNG 嵌入 Word 以保证 WPS/Office 全兼容）。
4. **`pdf_exporter.py`**：调用本机 `google-chrome --headless=new --disable-gpu --no-sandbox --print-to-pdf-no-header --virtual-time-budget=... --print-to-pdf=...` 渲染并检查退出码与非空文件大小。

- [ ] **Step 4: 运行测试验证真实 Pandoc 与 Chrome 导出全部通过**

Run: `.venv/bin/pytest backend/tests/unit/test_exporter.py -v`
Expected: 4 passed（真实本机 `pandoc` + `google-chrome` 均通过校验）。

- [ ] **Step 5: 沙箱验收检查点（严禁自动 commit）**

手工检查临时生成的测试 `.docx` 与 `.pdf` 确认公式节点与字体渲染正常。

---

## Task 11: FastAPI 完整 REST + SSE 路由层与依赖装配

**Files:**
- Create: `backend/app/api/__init__.py`
- Create: `backend/app/api/deps.py`
- Create: `backend/app/api/routes_settings.py`
- Create: `backend/app/api/routes_textbooks.py`
- Create: `backend/app/api/routes_knowledge.py`
- Create: `backend/app/api/routes_exams.py`
- Create: `backend/app/api/routes_tasks.py`
- Create: `backend/app/main.py`
- Test: `backend/tests/unit/test_api_routes.py`

**Interfaces:**
- Consumes: Task 1–10 全部核心模块。
- Produces（全部 API 统一挂载在 `/api` 前缀下）:
  - **设置与天津配置**：
    - `GET /api/settings`（脱敏 + `locked_fields`）、`PUT /api/settings`、`PUT /api/settings/secrets`、`DELETE /api/settings/secrets/{key}`
    - `POST /api/settings/llm/test/{role}`、`GET /api/settings/toolchain`
    - `GET /api/tianjin/versions`、`PUT /api/tianjin/versions/override`、`POST /api/tianjin/versions/reset`
    - `GET /api/tianjin/blueprints`、`POST /api/tianjin/blueprints`、`POST /api/tianjin/blueprints/reset`
    - `GET /api/tianjin/export`、`POST /api/tianjin/import`
  - **教材与解析**：
    - `POST /api/platform/sync`、`GET /api/platform/catalog`、`POST /api/platform/download`
    - `GET /api/textbooks`、`POST /api/textbooks/upload`、`POST /api/textbooks/scan-local`、`DELETE /api/textbooks/{id}`
    - `GET /api/textbooks/{id}/units`、`POST /api/textbooks/{id}/toc/bookmarks`、`GET /api/textbooks/{id}/toc/candidates`、`POST /api/textbooks/{id}/toc/vlm`、`PUT /api/textbooks/{id}/units`
    - `GET /api/textbooks/{id}/pages/{page_no}/image`、`GET /api/textbooks/{id}/pages`、`PUT /api/textbooks/{id}/pages/{page_no}`、`POST /api/units/{unit_id}/parse`、`POST /api/textbooks/{id}/pages/{page_no}/reparse`
  - **知识点与配图**：
    - `POST /api/units/{unit_id}/knowledge/generate`、`GET /api/units/{unit_id}/knowledge`、`PUT /api/knowledge/{guide_id}`、`POST /api/knowledge/{guide_id}/rollback`、`GET /api/knowledge/{guide_id}/export`
    - `POST /api/figures/upload`、`POST /api/figures/svg`、`GET /api/figures`、`DELETE /api/figures/{asset_id}`、`GET /api/figures/{asset_id}/file`
  - **试卷与导出**：
    - `POST /api/exams/preflight`、`POST /api/exams`、`GET /api/exams`、`GET /api/exams/{exam_id}`、`DELETE /api/exams/{exam_id}`
    - `POST /api/exams/{exam_id}/prepare-and-spec`、`PUT /api/exams/{exam_id}/spec`
    - `POST /api/exams/{exam_id}/generate`、`POST /api/exams/{exam_id}/audit`
    - `PUT /api/questions/{question_id}`、`POST /api/questions/{question_id}/regenerate`
    - `PUT /api/question-groups/{group_id}`、`POST /api/question-groups/{group_id}/regenerate`
    - `PUT /api/exams/{exam_id}/sections/{section_index}/reorder`
    - `GET /api/exams/{exam_id}/export`（`?format=pdf|docx|md&variant=student|teacher`）
  - **任务与 SSE**：
    - `GET /api/tasks`、`GET /api/tasks/{task_id}`、`POST /api/tasks/{task_id}/resume`、`POST /api/tasks/{task_id}/cancel`、`GET /api/tasks/{task_id}/events`（`text/event-stream`）

- [ ] **Step 1: 编写 API 契约、脱敏响应、错误码映射与 SSE 流测试**

在 `backend/tests/unit/test_api_routes.py` 使用 FastAPI `TestClient`（注入临时 `AppContainer`）覆盖：
- `test_settings_endpoints_mask_secrets_and_report_toolchain`
- `test_textbook_upload_toc_and_preflight_endpoints`
- `test_exam_lifecycle_endpoints_and_export_headers`（验证 `Content-Disposition` 文件名、MIME 类型及跨科非法请求返回 `422/400` 中文可读错误）
- `test_tasks_sse_stream_and_resume_endpoint`

- [ ] **Step 2: 运行测试确认失败**

Run: `.venv/bin/pytest backend/tests/unit/test_api_routes.py -v`
Expected: FAIL。

- [ ] **Step 3: 实现 `api/` 全部路由与 `app/main.py`**

`create_app(config_path: Path | None = None) -> FastAPI` 工厂函数，在 FastAPI `lifespan` 中自动运行 `db.run_migrations()`、`task_manager.recover_interrupted_tasks()` 并注册全部异步任务处理器；若存在构建好的 `frontend/dist` 目录则自动托管前端静态文件并配置 SPA History 回退。

- [ ] **Step 4: 运行单元测试验证全部通过**

Run: `.venv/bin/pytest backend/tests/unit/test_api_routes.py -v`
Expected: 4 passed。

- [ ] **Step 5: 沙箱验收检查点（严禁自动 commit）**

验证 `GET /api/settings/toolchain` 在本地沙箱正确探测到 `pandoc 3.1.3` 与 `google-chrome`。

---

## Task 12: Vue 3 + TypeScript 前端完整工作台与 Vitest 单元测试

**Files:**
- Create: `frontend/package.json`, `frontend/tsconfig.json`, `frontend/vite.config.ts`, `frontend/index.html`
- Create: `frontend/src/main.ts`, `frontend/src/App.vue`, `frontend/src/style.css`
- Create: `frontend/src/router/index.ts`, `frontend/src/api/client.ts`
- Create: `frontend/src/stores/settings.ts`, `frontend/src/stores/textbooks.ts`, `frontend/src/stores/tasks.ts`, `frontend/src/stores/exams.ts`
- Create: `frontend/src/components/MarkdownLatexView.vue`, `frontend/src/components/MermaidDiagram.vue`, `frontend/src/components/TaskDrawer.vue`, `frontend/src/components/FigureUploader.vue`
- Create: `frontend/src/views/BookshelfView.vue`, `frontend/src/views/TextbookWorkspaceView.vue`, `frontend/src/views/KnowledgeEditorView.vue`, `frontend/src/views/ExamStudioView.vue`, `frontend/src/views/SettingsView.vue`
- Test: `frontend/src/__tests__/markdown_mermaid.spec.ts`, `frontend/src/__tests__/exam_store.spec.ts`

**Interfaces:**
- Consumes: Task 11 全部 `/api/*` REST 与 SSE 端点（Vite 代理目标从 `VITE_API_PROXY_TARGET` 环境变量读取，默认同源相对路径 `/api`，无硬编码地址）。
- Produces:
  - 5 大核心中文教育工作台页面：
    1. `BookshelfView.vue`：学段/年级/学期/学科筛选、天津推荐版本标识、双通道入口（`zxx.edu.cn` 目录同步搜索与凭据拉取 + 本地 PDF 拖拽上传/文件夹扫描）。
    2. `TextbookWorkspaceView.vue`：左侧单元/课节目录树校正（含书签导入、目录页勾选识别与起止物理页码校验）、右侧原页缩略图与 Markdown+LaTeX 解析对照（支持按单元触发解析与单页重解析）。
    3. `KnowledgeEditorView.vue`：六大板块切换浏览与分栏实时编辑（KaTeX 公式 + Mermaid 思维导图渲染与容错降级）、修订标记与一键回滚、三格式讲义导出。
    4. `ExamStudioView.vue`：四步智能组卷向导（① 选单元/月考/期中/期末 + 支持同科跨册追加单元 → ② 缺失扫描页/知识点前置弹窗确认并一键串联补齐 → ③ 微调天津蓝图与双向细目表 → ④ 实时命题与可开关独立二次验算）+ 精编视图（存疑题筛选与标黄提示、单题/材料组编辑与一键换题、大题内防拆散安全调序、配图上传与安全 SVG 预览、学生空白卷/教师解析卷三格式导出）。
    5. `SettingsView.vue`：三角色 AI 配置与连通测试、脱敏凭据管理（环境变量锁定项只读提示）、天津教材映射与试卷蓝图覆写/恢复默认/导入导出、Pandoc/Chrome 工具链自检状态。
  - 同时把 `frontend/node_modules/katex/dist` 同步拷贝或软链至 `backend/app/exporter/static/katex` 供 PDF 离线导出复用（写进构建脚本中）。

- [ ] **Step 1: 初始化前端项目并安装依赖，编写 Vitest 失败测试**

安装 `vue`, `vue-router`, `pinia`, `katex`, `mermaid` 及开发依赖 `vite`, `@vitejs/plugin-vue`, `typescript`, `vitest`, `@vue/test-utils`, `jsdom`。
编写前端测试：
- `frontend/src/__tests__/markdown_mermaid.spec.ts`：测试 `MarkdownLatexView` 正确渲染 `$x^2+1$` 与 `$$\frac{a}{b}$$`，且 `MermaidDiagram` 遇到非法 Mermaid 源码时优雅降级显示源码告警框而不抛出未捕获异常。
- `frontend/src/__tests__/exam_store.spec.ts`：测试 `useExamStore` 跨册单元列表管理、细目表修改单题分值实时联动总分校验、以及材料题组作为原子项调序且禁止子题拖出材料组。

- [ ] **Step 2: 运行 Vitest 确认失败**

Run: `npm --prefix frontend test -- --run`
Expected: FAIL。

- [ ] **Step 3: 实现前端 API 客户端、Pinia Stores、通用组件与 5 大视图**

坚持清晰高可读的浅色教育文档工作台视觉风格（清晰层级、宽敞公式阅读区、中文友好字体栈、明确审校预警配色与实时进度条）；所有文案全简体中文。

- [ ] **Step 4: 运行 Vitest 单元测试与生产构建验证**

Run: `npm --prefix frontend test -- --run && npm --prefix frontend run build`
Expected: 全部 Vitest 用例 PASS，`frontend/dist/` 零 TypeScript/Vite 错误生成。

- [ ] **Step 5: 沙箱验收检查点（严禁自动 commit）**

确认构建产物无硬编码 `localhost` API 端口，并同步本地 KaTeX 离线静态资源供后端 PDF 导出使用。

---

## Task 13: 小/初/高全链路端到端功能测试（E2E）与一键沙箱验证脚本

**Files:**
- Create: `backend/tests/e2e/__init__.py`
- Create: `backend/tests/e2e/mock_servers.py`
- Create: `backend/tests/e2e/pdf_fixtures.py`
- Create: `backend/tests/e2e/test_full_pipeline_e2e.py`
- Create: `backend/tests/e2e/test_manual_live.py`
- Create: `scripts/verify_sandbox.sh`

**Interfaces:**
- Consumes: 全部后端模块、真实本机 `pandoc 3.1.3`、真实本机 `google-chrome`、前端 `dist` 静态产物。
- Produces:
  - 4 份程序化生成的高仿真 PDF 夹具：
    1. `primary_math.pdf`（小学数学：带书签、纯文本与基础算式）
    2. `junior_english.pdf`（初中英语：带听力/阅读单元结构）
    3. `junior_physics_scan.pdf`（初中物理：无书签 + 嵌入光栅图片模拟扫描页与公式）
    4. `senior_math_b1.pdf` + `senior_math_b2.pdf`（高中数学必修一 + 必修二：用于验证同科跨册期末合卷与复杂 LaTeX）
  - 本地临时端口 HTTP 桩服务（模拟 `zxx.edu.cn` 分片目录与鉴权 PDF 下载 + 分角色 OpenAI 兼容接口，内含 1 道刻意制造的错误答案题和 1 道超纲题用于验证二次验算拦截）
  - `scripts/verify_sandbox.sh`：一键运行全部后端单元测试 + 全链路 E2E 集成测试 + 前端 Vitest 与构建验证。

- [ ] **Step 1: 编写四份 PDF 夹具生成器、本地 Mock HTTP 桩与全链路 E2E 测试**

在 `backend/tests/e2e/test_full_pipeline_e2e.py` 覆盖三大真实场景闭环：
1. **小学数学单元卷闭环（含平台同步与凭据下载）**：
   - `POST /api/platform/sync` → `GET /api/platform/catalog`（验证天津人教版高亮）→ 配置凭据 `POST /api/platform/download` → 书签切分目录 → 按单元解析 → 生成知识点并人工编辑修订 → 创建单元卷 → 细目表确认 → 命题 → 导出 `.md` / `.docx` / `.pdf`。
2. **初中物理扫描版 + 初中英语含听力月考卷闭环**：
   - 本地上传无书签扫描版物理 PDF → 目录页 VLM 切分 → 按需解析验证走 VLM 分支且缓存命中；
   - 本地上传初中英语 PDF → 创建天津 120 分英语月考卷（含听力题组 + 阅读题组）→ 真实导出学生卷与教师卷 `.docx` / `.pdf` / `.md` → **断言学生卷三格式均严格不含听力原文脚本与答案解析，教师卷完整包含听力原文脚本**。
3. **高中数学同科跨册（必修一 + 必修二）期末卷 + 自动补齐 + 二次验算拦截闭环**：
   - 同时勾选必修一与必修二尚未解析的单元 → 调用 `POST /api/exams/preflight` 验证盘出待解析页数与缺失知识点 → 触发 `POST /api/exams/{id}/prepare-and-spec` 自动串联补齐并生成细目表 → 触发命题与 `audit_enabled=True` 二次验算 → **断言刻意构造的错答/超纲题分别被标为 `failed` / `warning`** → 调用单题换题修复 → 真实调用本机 `pandoc` 与 `google-chrome` 导出 `.docx` 与 `.pdf`：
     - 解包 `.docx` 断言 `word/document.xml` 存在 `<m:oMath>` 原生 Word 公式节点；
     - 用 PyMuPDF 打开 `.pdf` 断言文件合法、页数 `>= 1`、包含试卷卷头与题干且学生卷不含解析文本。

同时编写 `backend/tests/e2e/test_manual_live.py`（带 `@pytest.mark.manual_live`，默认跳过，仅在用户配置 `LEARNEASY_LIVE_TEST=1` 与真实 API Key 时运行冒烟验证）。

- [ ] **Step 2: 编写 `scripts/verify_sandbox.sh` 并执行全套本地沙箱验证**

Run: `bash scripts/verify_sandbox.sh`
Expected: 后端单元测试全部 PASS + E2E 三学段全链路测试（真实 Pandoc + 真实 Chrome）全部 PASS + 前端 Vitest 与构建全部 PASS，退出码 0。

- [ ] **Step 3: 最终沙箱验收检查点（严禁自动 commit）**

汇总全部测试通过记录、零硬编码核查清单与本地启动说明，呈交用户人工审查，待用户明确指示后再决定是否执行 Git 初始化与提交。
