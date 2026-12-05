/**
 * LearnEasy 前端统一 REST API 与 SSE 客户端（100% 对齐 Task 11 后端接口契约）
 * 所有请求一律走同源相对路径 /api，绝不硬编码任何后端 host 或端口。
 */

export type Stage = 'primary' | 'junior' | 'senior';
export type ExamType = 'unit' | 'monthly' | 'midterm' | 'final';
export type Difficulty = 'easy' | 'medium' | 'hard';
export type LLMRole = 'vision' | 'generation' | 'verification';
export type AllLLMRole = 'default' | LLMRole;
export type GranularityType = 'unit' | 'lesson';
export type QualityFlag = 'ok' | 'low_confidence' | 'needs_review';
export type AuditStatus = 'pending' | 'passed' | 'warning' | 'failed';
export type FigureOwnerType = 'question' | 'question_group' | 'knowledge';
export type TaskStatus = 'pending' | 'running' | 'paused' | 'completed' | 'failed' | 'cancelled';

export interface ListResponse<T> {
  items: T[];
  total: number;
}

export interface LLMRoleConfig {
  base_url: string;
  api_key: string;
  model: string;
  timeout_seconds: number | null;
  max_retries: number | null;
  temperature: number | null;
  max_concurrency: number | null;
}

export interface OcrPluginConfig {
  engine_type: 'mineru' | 'paddleocr' | 'generic';
  endpoint_url: string;
  timeout_seconds: number | null;
  api_token: string;
}

export interface PlotSandboxConfig {
  timeout_seconds: number | null;
  max_memory_mb: number | null;
  dpi: number | null;
  font_families: string[];
}

export interface DiagramConfig {
  crop_dpi: number | null;
  plot: PlotSandboxConfig;
}

export interface BankConfig {
  max_import_batch: number;
}

export interface ZxxBrowserLoginStatusData {
  session_id: string;
  status: 'idle' | 'waiting_for_login' | 'succeeded' | 'cancelled' | 'timeout' | 'failed';
  login_url: string;
  started_at: string | null;
  updated_at: string | null;
  expires_at: string | null;
  remaining_seconds: number;
  message: string;
  has_credentials: boolean;
  access_token_masked: string;
  mac_key_masked: string;
}

export interface AppSettingsData {
  server: {
    host: string;
    port: number;
  };
  paths: {
    data_dir: string;
    db_path: string;
    secrets_path: string;
    tianjin_config_dir: string;
    local_import_dir: string;
    export_dir: string;
  };
  tools: {
    pandoc_bin: string;
    chrome_bin: string;
  };
  zxx_platform: {
    version_url: string;
    catalog_base_url: string;
    detail_url_template: string;
    pdf_url_template: string;
    preview_url_template: string;
    login_url?: string;
    browser_profile_dir?: string;
    browser_login_timeout_seconds?: number | null;
    browser_login_poll_interval_seconds?: number | null;
    timeout_seconds: number | null;
    user_agent: string;
    cookie: string;
    x_nd_auth: string;
    access_token: string;
    mac_key: string;
  };
  parser: {
    toc_scan_pages: number | null;
    render_dpi: number | null;
    min_text_chars_per_page: number | null;
    max_image_coverage_ratio: number | null;
    provider?: 'vlm' | 'ocr';
    ocr?: OcrPluginConfig;
  };
  llm: {
    default: LLMRoleConfig;
    vision: LLMRoleConfig;
    generation: LLMRoleConfig;
    verification: LLMRoleConfig;
  };
  export: {
    blank_lines_short_answer: number | null;
    blank_lines_essay: number | null;
    chrome_timeout_seconds: number | null;
    katex_asset_dir: string;
    reference_docx_path: string;
  };
  diagram?: DiagramConfig;
  bank?: BankConfig;
  locked_fields: string[];
  locked_by_env?: Record<string, boolean>;
}

export interface LLMTestResult {
  ok: boolean;
  role: LLMRole;
  model: string;
  base_url: string;
  latency_ms: number;
  message: string;
}

export interface ToolchainStatus {
  pandoc: {
    available: boolean;
    path: string | null;
    version: string | null;
  };
  chrome: {
    available: boolean;
    path: string | null;
    version: string | null;
  };
  katex: {
    available: boolean;
    path: string | null;
  };
}

export interface TextbookVersionEntry {
  stage: Stage;
  grade: string;
  term: string;
  subject: string;
  publisher_version: string;
  edition_year: string;
  zxx_tag_keywords: string[];
  district: string;
  notes: string;
}

export interface BlueprintSection {
  title: string;
  question_type: string;
  count: number;
  score_per_question?: number | null;
  section_total_score?: number | null;
  is_grouped: boolean;
  is_listening: boolean;
  sub_question_count_per_group: number;
  instructions: string;
}

export interface ExamBlueprint {
  id: string;
  name: string;
  stage: Stage;
  subject: string;
  exam_type: ExamType;
  total_score: number;
  duration_minutes: number;
  difficulty_ratio: {
    easy: number;
    medium: number;
    hard: number;
  };
  sections: BlueprintSection[];
  is_custom?: boolean;
  base_blueprint_key?: string | null;
}

export interface TianjinBundle {
  schema_version?: number;
  exported_at?: string;
  version_overrides: TextbookVersionEntry[];
  custom_blueprints: ExamBlueprint[];
  merged_versions?: Record<string, TextbookVersionEntry[]> | TextbookVersionEntry[];
  merged_blueprints?: ExamBlueprint[];
}

export interface PlatformCatalogItem {
  content_id: string;
  title: string;
  stage: string;
  grade: string;
  term: string;
  subject: string;
  publisher_version: string;
  tag_paths: string[];
  preview_url: string;
  download_meta: Record<string, unknown>;
  synced_at: string;
  tianjin_recommended: boolean;
  match_score: number;
  matched_tianjin_version?: string | null;
  edition_badge?: string;
  is_latest_curriculum?: boolean;
}

export interface Textbook {
  id: string;
  title: string;
  stage: string;
  grade: string;
  term: string;
  subject: string;
  publisher_version: string;
  edition_year: string;
  source_type: string;
  zxx_content_id: string | null;
  file_path: string;
  sha256: string;
  page_count: number;
  toc_status: string;
  created_at: string;
  deduplicated?: boolean;
  unit_count?: number;
  parsed_page_count?: number;
}

export interface ScanLocalResult {
  directory: string;
  imported: Textbook[];
  skipped_duplicates: Array<{
    filename: string;
    path: string;
    textbook_id: string;
    sha256: string;
  }>;
  failed: Array<{
    filename: string;
    path: string;
    code: string;
    error: string;
  }>;
  imported_count: number;
  skipped_count: number;
  failed_count: number;
  total_scanned: number;
}

export interface TocNode {
  id?: string | null;
  parent_id?: string | null;
  level: 'unit' | 'lesson';
  title: string;
  sort_order: number;
  start_page: number;
  end_page: number;
}

export interface TextbookUnit {
  id: string;
  unit_id?: string;
  textbook_id: string;
  parent_id: string | null;
  level: 'unit' | 'lesson';
  title: string;
  sort_order: number;
  start_page: number;
  end_page: number;
  parse_status: string;
  textbook_title?: string;
  stage?: string;
  grade?: string;
  term?: string;
  subject?: string;
  publisher_version?: string;
}

export interface TocCandidate {
  page_no: number;
  width: number;
  height: number;
  image_base64: string;
}

export interface ParsedPage {
  id: string;
  textbook_id: string;
  page_no: number;
  parser_type: 'text' | 'vlm' | 'ocr';
  markdown_content: string;
  has_figures: boolean;
  quality_flag: QualityFlag;
  updated_at: string;
}

export interface KnowledgePointItem {
  title: string;
  summary: string;
  detail_md: string;
  page_refs: number[];
}

export interface WorkedExampleItem {
  title: string;
  problem_md: string;
  hint_md: string;
  solution_md: string;
  variation_md: string;
}

export interface KnowledgeSections {
  mindmap_mermaid: string;
  core_points: KnowledgePointItem[];
  key_difficulties: Array<Record<string, unknown>>;
  common_pitfalls: Array<Record<string, unknown>>;
  worked_examples: WorkedExampleItem[];
  tianjin_exam_tips: string[];
}

export interface KnowledgeGuide {
  id: string;
  textbook_id: string;
  unit_id: string;
  granularity: GranularityType;
  sections: KnowledgeSections;
  is_user_edited: boolean;
  version: number;
  has_previous_snapshot: boolean;
  updated_at: string;
}

export interface FigureAsset {
  id: string;
  owner_type: FigureOwnerType;
  owner_id: string;
  source_type: 'upload' | 'svg' | 'pdf_crop' | 'script' | string;
  file_path: string;
  svg_content: string;
  caption: string;
  width_percent: number;
  crop_meta: Record<string, unknown>;
  created_at: string;
}

export type BankSourceOrigin = 'tj_real_exam' | 'ai_verified' | 'manual';

export interface BankQuestion {
  id: string;
  stage: string;
  grade: string;
  subject: string;
  publisher_version: string;
  unit_tag: string;
  source_origin: BankSourceOrigin | string;
  exam_year: string;
  district: string;
  question_type: string;
  difficulty: Difficulty | string;
  stem_md: string;
  options: string[];
  answer_md: string;
  analysis_md: string;
  scoring_rubric_md: string;
  knowledge_tags: string[];
  content_hash: string;
  used_count: number;
  created_at: string;
}

export interface BankQuestionCreate {
  stage: string;
  grade?: string;
  subject: string;
  publisher_version?: string;
  unit_tag?: string;
  source_origin?: BankSourceOrigin | string;
  exam_year?: string;
  district?: string;
  question_type: string;
  difficulty?: Difficulty | string;
  stem_md: string;
  options?: string[];
  answer_md?: string;
  analysis_md?: string;
  scoring_rubric_md?: string;
  knowledge_tags?: string[];
}

export interface BankQuestionCreateResponse extends BankQuestion {
  duplicate?: boolean;
  deduplicated?: boolean;
}

export interface BankImportResult {
  total_parsed: number;
  imported_count: number;
  duplicate_count: number;
  skipped_duplicate_count: number;
  failed_count: number;
  errors: string[];
  imported_ids: string[];
}

export interface BankDepositResult {
  exam_id: string;
  deposited: number;
  duplicates: number;
  skipped: number;
}

export interface BankMixOptions {
  bank_mix_ratio: number;
  prefer_real_exam: boolean;
  avoid_history_duplicates: boolean;
  inject_style_samples: boolean;
  max_style_samples: number;
  exclude_bank_ids?: string[];
}

export interface PdfCropRequest {
  textbook_id: string;
  page_no: number;
  x0: number;
  y0: number;
  x1: number;
  y1: number;
  owner_type: FigureOwnerType;
  owner_id: string;
  caption?: string;
  width_percent?: number;
  dpi?: number | null;
}

export interface PlotFunctionCurve {
  expr: string;
  label?: string;
  color?: string;
}

export interface PlotFunctionPoint {
  x: number;
  y: number;
  label?: string;
  color?: string;
}

export interface FunctionPlotSpec {
  kind: 'function';
  title?: string;
  x_min: number;
  x_max: number;
  y_min?: number | null;
  y_max?: number | null;
  curves: PlotFunctionCurve[];
  points?: PlotFunctionPoint[];
  grid?: boolean;
}

export interface StatChartSpec {
  kind: 'stat';
  chart_type: 'bar' | 'line' | 'pie' | 'hist';
  title?: string;
  labels: string[];
  values: number[];
  x_label?: string;
  y_label?: string;
}

export interface GeometryCircleSpec {
  center?: string | [number, number];
  cx?: number;
  cy?: number;
  radius?: number;
  r?: number;
}

export interface GeometryPlotSpec {
  kind: 'geometry';
  title?: string;
  points: Record<string, [number, number]>;
  segments: Array<[string, string]>;
  polygons: string[][];
  circles: GeometryCircleSpec[];
  show_axes?: boolean;
}

export type PlotSpec = FunctionPlotSpec | StatChartSpec | GeometryPlotSpec;

export interface PlotSpecRequest {
  owner_type: FigureOwnerType;
  owner_id: string;
  output_format?: 'svg' | 'png';
  caption?: string;
  width_percent?: number;
  spec: PlotSpec;
}

export interface PlotScriptRequest {
  owner_type: FigureOwnerType;
  owner_id: string;
  output_format?: 'svg' | 'png';
  caption?: string;
  width_percent?: number;
  script: string;
}

export interface TopicReviewSections {
  mindmap_mermaid: string;
  cross_unit_themes: Array<Record<string, unknown>>;
  key_connections: Array<Record<string, unknown>>;
  high_freq_pitfalls: Array<Record<string, unknown>>;
  exam_sprint_strategy: Array<Record<string, unknown>>;
  tianjin_exam_tips: string[];
}

export interface TopicReview {
  id: string;
  title: string;
  stage: string;
  grade: string;
  subject: string;
  unit_ids: string[];
  sections: TopicReviewSections;
  is_user_edited: boolean;
  version: number;
  has_previous_snapshot: boolean;
  created_at: string;
  updated_at: string;
  token_usage?: Record<string, number>;
}

export interface ScopePreflightReport {
  valid: boolean;
  stage: string;
  subject: string;
  selected_units: TextbookUnit[];
  source_textbook_ids: string[];
  forbidden_future_topics: string[];
  missing_text_pages: number;
  missing_vlm_pages: number;
  missing_knowledge_unit_ids: string[];
  estimated_steps: number;
  needs_preparation: boolean;
}

export interface SpecTableItem {
  item_no: string;
  section_index: number;
  section_title: string;
  question_type: string;
  is_grouped: boolean;
  is_listening: boolean;
  sub_question_count: number;
  score: number;
  difficulty: Difficulty;
  textbook_id: string;
  unit_id: string;
  knowledge_point: string;
  ability_level: string;
  allow_figure: boolean;
}

export interface ExamSummary {
  id: string;
  title: string;
  stage: string;
  grade: string;
  subject: string;
  exam_type: ExamType;
  primary_textbook_id: string | null;
  total_score: number;
  duration_minutes: number;
  audit_enabled: boolean;
  status: string;
  created_at: string;
  unit_count?: number;
  question_count?: number;
}

export interface ExamQuestion {
  id: string;
  exam_id: string;
  group_id: string | null;
  section_index: number;
  section_title: string;
  question_no: number;
  question_type: string;
  score: number;
  difficulty: Difficulty;
  knowledge_tags: string[];
  stem_md: string;
  options: string[];
  answer_md: string;
  analysis_md: string;
  scoring_rubric_md: string;
  figure_status: string;
  figure_hint: string;
  audit_status: AuditStatus;
  audit_notes: string;
  source_bank_id: string | null;
  sort_order: number;
  figure_assets: FigureAsset[];
  exam_total_score?: number;
}

export interface ExamQuestionGroup {
  id: string;
  exam_id: string;
  section_index: number;
  section_title: string;
  group_type: 'reading' | 'cloze' | 'listening' | 'material' | string;
  title: string;
  material_md: string;
  listening_script_md: string;
  sort_order: number;
  figure_assets: FigureAsset[];
  questions?: ExamQuestion[];
}

export interface ExamSectionTopItem {
  kind: 'question' | 'group';
  id: string;
  sort_order: number;
  question?: ExamQuestion;
  group?: ExamQuestionGroup;
  questions?: ExamQuestion[];
}

export interface ExamSectionPayload {
  section_index: number;
  section_title: string;
  items: ExamSectionTopItem[];
}

export interface ExamDetail {
  id: string;
  title: string;
  stage: string;
  grade: string;
  subject: string;
  exam_type: ExamType;
  primary_textbook_id: string | null;
  blueprint: ExamBlueprint;
  spec_table: SpecTableItem[];
  total_score: number;
  duration_minutes: number;
  audit_enabled: boolean;
  status: string;
  created_at: string;
  unit_ids: string[];
  source_units: TextbookUnit[];
  source_textbook_ids: string[];
  forbidden_future_topics: string[];
  sections: ExamSectionPayload[];
  groups: ExamQuestionGroup[];
  questions: ExamQuestion[];
}

export interface ReorderEntry {
  kind: 'question' | 'group';
  id: string;
}

export interface TaskRecord {
  id: string;
  parent_task_id: string | null;
  task_type: string;
  target_id: string;
  status: TaskStatus;
  stage_name: string;
  total_steps: number;
  completed_steps: number;
  progress_percent: number;
  current_message: string;
  checkpoint: Record<string, unknown>;
  token_usage: Record<string, number>;
  error_message: string;
  created_at: string;
  updated_at: string;
  result?: Record<string, unknown>;
  children?: TaskRecord[];
}

export interface TaskEventPayload {
  task_id: string;
  status: TaskStatus;
  stage_name: string;
  completed_steps: number;
  total_steps: number;
  progress_percent: number;
  current_message: string;
  token_usage: Record<string, number>;
  error_message: string | null;
}

export interface AsyncTaskSubmitted {
  task_id: string;
  status: TaskStatus;
  unit_id?: string;
  exam_id?: string;
}

export class ApiError extends Error {
  status: number;
  code: string;
  detail: unknown;
  previewUrl?: string | null;
  fallbackHint?: string | null;

  constructor(
    status: number,
    code: string,
    message: string,
    options?: {
      detail?: unknown;
      previewUrl?: string | null;
      fallbackHint?: string | null;
    },
  ) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.code = code;
    this.detail = options?.detail;
    this.previewUrl = options?.previewUrl ?? null;
    this.fallbackHint = options?.fallbackHint ?? null;
  }
}

function buildQuery(params?: Record<string, string | number | boolean | null | undefined>): string {
  if (!params) return '';
  const sp = new URLSearchParams();
  for (const [key, val] of Object.entries(params)) {
    if (val === undefined || val === null || val === '') continue;
    sp.set(key, String(val));
  }
  const qs = sp.toString();
  return qs ? `?${qs}` : '';
}

async function requestJson<T>(path: string, init?: RequestInit): Promise<T> {
  const headers = new Headers(init?.headers || {});
  if (init?.body && !(init.body instanceof FormData) && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json');
  }

  const resp = await fetch(`/api${path}`, {
    ...init,
    headers,
  });

  let text = '';
  let parsed: Record<string, unknown> | null = null;
  if (typeof resp.text === 'function') {
    text = await resp.text();
    if (text) {
      try {
        parsed = JSON.parse(text) as Record<string, unknown>;
      } catch {
        parsed = null;
      }
    }
  } else if (typeof resp.json === 'function') {
    parsed = (await resp.json()) as Record<string, unknown>;
  }

  if (!resp.ok) {
    const code = typeof parsed?.code === 'string' ? parsed.code : `HTTP_${resp.status}`;
    const message =
      (typeof parsed?.message === 'string' && parsed.message) ||
      (typeof parsed?.detail === 'string' && parsed.detail) ||
      text ||
      `请求失败（HTTP ${resp.status}）`;
    throw new ApiError(resp.status, code, message, {
      detail: parsed?.detail,
      previewUrl: typeof parsed?.preview_url === 'string' ? parsed.preview_url : null,
      fallbackHint: typeof parsed?.fallback_hint === 'string' ? parsed.fallback_hint : null,
    });
  }

  return (parsed ?? {}) as T;
}

export const apiClient = {
  // ==================== 系统健康与设置 ====================
  getHealth: () => requestJson<{ status: string }>('/health'),

  getSettings: () => requestJson<AppSettingsData>('/settings'),

  updateSettings: (payload: Record<string, unknown>) =>
    requestJson<AppSettingsData>('/settings', {
      method: 'PUT',
      body: JSON.stringify(payload),
    }),

  updateSecrets: (secrets: Record<string, string>) =>
    requestJson<AppSettingsData>('/settings/secrets', {
      method: 'PUT',
      body: JSON.stringify({ secrets }),
    }),

  deleteSecret: (key: string) =>
    requestJson<AppSettingsData>(`/settings/secrets/${key}`, {
      method: 'DELETE',
    }),

  startZxxBrowserLogin: () =>
    requestJson<ZxxBrowserLoginStatusData>('/settings/zxx/browser-login/start', {
      method: 'POST',
    }),

  getZxxBrowserLoginStatus: () =>
    requestJson<ZxxBrowserLoginStatusData>('/settings/zxx/browser-login/status'),

  cancelZxxBrowserLogin: () =>
    requestJson<ZxxBrowserLoginStatusData>('/settings/zxx/browser-login/cancel', {
      method: 'POST',
    }),

  testLlmConnection: (role: LLMRole) =>
    requestJson<LLMTestResult>(`/settings/llm/test/${encodeURIComponent(role)}`, {
      method: 'POST',
    }),

  getToolchainStatus: () => requestJson<ToolchainStatus>('/settings/toolchain'),

  // ==================== 天津版本与蓝图管理 ====================
  listTianjinVersions: (params?: { stage?: string; subject?: string; district?: string }) =>
    requestJson<ListResponse<TextbookVersionEntry>>(
      `/tianjin/versions${buildQuery(params)}`,
    ),

  upsertTianjinVersionOverride: (entry: TextbookVersionEntry) =>
    requestJson<TextbookVersionEntry>('/tianjin/versions/override', {
      method: 'PUT',
      body: JSON.stringify(entry),
    }),

  resetTianjinVersions: () =>
    requestJson<{ reset_count: number; message: string }>('/tianjin/versions/reset', {
      method: 'POST',
    }),

  listTianjinBlueprints: (params?: { stage?: string; subject?: string; exam_type?: string }) =>
    requestJson<ListResponse<ExamBlueprint>>(
      `/tianjin/blueprints${buildQuery(params)}`,
    ),

  saveTianjinBlueprint: (blueprint: ExamBlueprint) =>
    requestJson<ExamBlueprint>('/tianjin/blueprints', {
      method: 'POST',
      body: JSON.stringify(blueprint),
    }),

  resetTianjinBlueprints: () =>
    requestJson<{ reset_count: number; message: string }>('/tianjin/blueprints/reset', {
      method: 'POST',
    }),

  exportTianjinBundle: () => requestJson<TianjinBundle>('/tianjin/export'),

  importTianjinBundle: (payload: Record<string, unknown>) =>
    requestJson<Record<string, number>>('/tianjin/import', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  // ==================== 平台目录与本地教材 ====================
  syncPlatformCatalog: () =>
    requestJson<{ synced_count: number; part_count: number }>('/platform/sync', {
      method: 'POST',
    }),

  queryPlatformCatalog: (params?: {
    stage?: string;
    grade?: string;
    term?: string;
    subject?: string;
    keyword?: string;
    district?: string;
    only_tianjin_matched?: boolean;
    only_latest_curriculum?: boolean;
    limit?: number;
  }) =>
    requestJson<ListResponse<PlatformCatalogItem>>(
      `/platform/catalog${buildQuery(params)}`,
    ),

  downloadPlatformTextbook: (contentId: string, metadataOverride?: Record<string, unknown>) =>
    requestJson<Textbook>('/platform/download', {
      method: 'POST',
      body: JSON.stringify({
        content_id: contentId,
        metadata_override: metadataOverride ?? null,
      }),
    }),

  listTextbooks: (params?: { stage?: string; grade?: string; subject?: string }) =>
    requestJson<ListResponse<Textbook>>(`/textbooks${buildQuery(params)}`),

  uploadTextbookPdf: (formData: FormData) =>
    requestJson<Textbook>('/textbooks/upload', {
      method: 'POST',
      body: formData,
    }),

  scanLocalTextbooks: (directory?: string, defaultMetadata?: Record<string, unknown>) =>
    requestJson<ScanLocalResult>('/textbooks/scan-local', {
      method: 'POST',
      body: JSON.stringify({
        directory: directory?.trim() ? directory.trim() : null,
        default_metadata: defaultMetadata ?? null,
      }),
    }),

  getTextbookDetail: (textbookId: string) =>
    requestJson<Textbook>(`/textbooks/${encodeURIComponent(textbookId)}`),

  deleteTextbook: (textbookId: string) =>
    requestJson<{ deleted: boolean; id: string }>(
      `/textbooks/${encodeURIComponent(textbookId)}`,
      { method: 'DELETE' },
    ),

  // ==================== 目录划分与逐页解析 ====================
  listTextbookUnits: (textbookId: string) =>
    requestJson<ListResponse<TextbookUnit>>(
      `/textbooks/${encodeURIComponent(textbookId)}/units`,
    ),

  extractTocFromBookmarks: (textbookId: string) =>
    requestJson<ListResponse<TocNode> & { has_bookmarks: boolean; message?: string }>(
      `/textbooks/${encodeURIComponent(textbookId)}/toc/bookmarks`,
      { method: 'POST' },
    ),

  getTocCandidates: (textbookId: string, dpi?: number) =>
    requestJson<ListResponse<TocCandidate>>(
      `/textbooks/${encodeURIComponent(textbookId)}/toc/candidates${buildQuery({ dpi })}`,
    ),

  extractTocFromVlm: (textbookId: string, pageNos: number[], pageOffset = 0) =>
    requestJson<ListResponse<TocNode>>(
      `/textbooks/${encodeURIComponent(textbookId)}/toc/vlm`,
      {
        method: 'POST',
        body: JSON.stringify({ page_nos: pageNos, page_offset: pageOffset }),
      },
    ),

  saveTextbookUnits: (textbookId: string, nodes: TocNode[]) =>
    requestJson<ListResponse<TextbookUnit>>(
      `/textbooks/${encodeURIComponent(textbookId)}/units`,
      {
        method: 'PUT',
        body: JSON.stringify({ nodes }),
      },
    ),

  getTextbookPageImageUrl: (textbookId: string, pageNo: number, dpi?: number) =>
    `/api/textbooks/${encodeURIComponent(textbookId)}/pages/${pageNo}/image${buildQuery({ dpi })}`,

  listParsedPages: (textbookId: string, unitId?: string) =>
    requestJson<ListResponse<ParsedPage>>(
      `/textbooks/${encodeURIComponent(textbookId)}/pages${buildQuery({ unit_id: unitId })}`,
    ),

  updateParsedPage: (textbookId: string, pageNo: number, markdownContent: string) =>
    requestJson<ParsedPage>(
      `/textbooks/${encodeURIComponent(textbookId)}/pages/${pageNo}`,
      {
        method: 'PUT',
        body: JSON.stringify({ markdown_content: markdownContent }),
      },
    ),

  parseUnit: (unitId: string, options?: { sync?: boolean; force_reparse?: boolean }) =>
    requestJson<AsyncTaskSubmitted | Record<string, unknown>>(
      `/units/${encodeURIComponent(unitId)}/parse${buildQuery({
        sync: options?.sync,
        force_reparse: options?.force_reparse,
      })}`,
      {
        method: 'POST',
        body: JSON.stringify({ force_reparse: Boolean(options?.force_reparse) }),
      },
    ),

  reparseSinglePage: (textbookId: string, pageNo: number, mode: 'auto' | 'text' | 'vlm' = 'vlm') =>
    requestJson<ParsedPage>(
      `/textbooks/${encodeURIComponent(textbookId)}/pages/${pageNo}/reparse`,
      {
        method: 'POST',
        body: JSON.stringify({ mode }),
      },
    ),

  // ==================== 知识点讲义与配图资产 ====================
  generateUnitKnowledge: (
    unitId: string,
    options?: { sync?: boolean; granularity?: GranularityType },
  ) =>
    requestJson<AsyncTaskSubmitted | KnowledgeGuide>(
      `/units/${encodeURIComponent(unitId)}/knowledge/generate${buildQuery({
        sync: options?.sync,
        granularity: options?.granularity,
      })}`,
      {
        method: 'POST',
        body: JSON.stringify({ granularity: options?.granularity ?? 'unit' }),
      },
    ),

  getUnitKnowledge: (unitId: string, granularity?: GranularityType) =>
    requestJson<KnowledgeGuide>(
      `/units/${encodeURIComponent(unitId)}/knowledge${buildQuery({ granularity })}`,
    ),

  getKnowledgeById: (guideId: string) =>
    requestJson<KnowledgeGuide>(`/knowledge/${encodeURIComponent(guideId)}`),

  updateKnowledgeGuide: (guideId: string, sections: KnowledgeSections) =>
    requestJson<KnowledgeGuide>(`/knowledge/${encodeURIComponent(guideId)}`, {
      method: 'PUT',
      body: JSON.stringify({ sections }),
    }),

  rollbackKnowledgeGuide: (guideId: string) =>
    requestJson<KnowledgeGuide>(`/knowledge/${encodeURIComponent(guideId)}/rollback`, {
      method: 'POST',
    }),

  getKnowledgeExportUrl: (guideId: string, format: 'pdf' | 'docx' | 'md') =>
    `/api/knowledge/${encodeURIComponent(guideId)}/export${buildQuery({ format })}`,

  uploadFigureImage: (formData: FormData) =>
    requestJson<FigureAsset>('/figures/upload', {
      method: 'POST',
      body: formData,
    }),

  attachSvgFigure: (payload: {
    owner_type: FigureOwnerType;
    owner_id: string;
    svg_content: string;
    caption?: string;
    width_percent?: number;
  }) =>
    requestJson<FigureAsset>('/figures/svg', {
      method: 'POST',
      body: JSON.stringify({
        owner_type: payload.owner_type,
        owner_id: payload.owner_id,
        svg_content: payload.svg_content,
        caption: payload.caption ?? '',
        width_percent: payload.width_percent ?? 60,
      }),
    }),

  listFigures: (ownerType: FigureOwnerType, ownerId: string) =>
    requestJson<ListResponse<FigureAsset>>(
      `/figures${buildQuery({ owner_type: ownerType, owner_id: ownerId })}`,
    ),

  deleteFigure: (assetId: string) =>
    requestJson<{ deleted: boolean; id: string }>(
      `/figures/${encodeURIComponent(assetId)}`,
      { method: 'DELETE' },
    ),

  getFigureFileUrl: (assetId: string) => `/api/figures/${encodeURIComponent(assetId)}/file`,

  cropPdfFigure: (payload: PdfCropRequest) =>
    requestJson<FigureAsset>('/figures/pdf-crop', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  plotFigureFromSpec: (payload: PlotSpecRequest) =>
    requestJson<FigureAsset>('/figures/plot-spec', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  plotFigureFromScript: (payload: PlotScriptRequest) =>
    requestJson<FigureAsset>('/figures/plot-script', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  // ==================== 跨单元 / 跨册总复习专题 ====================
  listTopicReviews: (params?: { stage?: string; subject?: string }) =>
    requestJson<ListResponse<TopicReview>>(`/topic-reviews${buildQuery(params)}`),

  generateTopicReview: (payload: {
    title: string;
    stage: string;
    grade?: string;
    subject: string;
    unit_ids: string[];
  }) =>
    requestJson<TopicReview>('/topic-reviews', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  getTopicReview: (reviewId: string) =>
    requestJson<TopicReview>(`/topic-reviews/${encodeURIComponent(reviewId)}`),

  updateTopicReview: (
    reviewId: string,
    payload: { title?: string; sections: TopicReviewSections },
  ) =>
    requestJson<TopicReview>(`/topic-reviews/${encodeURIComponent(reviewId)}`, {
      method: 'PUT',
      body: JSON.stringify(payload),
    }),

  rollbackTopicReview: (reviewId: string) =>
    requestJson<TopicReview>(`/topic-reviews/${encodeURIComponent(reviewId)}/rollback`, {
      method: 'POST',
    }),

  deleteTopicReview: (reviewId: string) =>
    requestJson<{ deleted: boolean; id: string }>(
      `/topic-reviews/${encodeURIComponent(reviewId)}`,
      { method: 'DELETE' },
    ),

  getTopicReviewExportUrl: (reviewId: string, format: 'pdf' | 'docx' | 'md') =>
    `/api/topic-reviews/${encodeURIComponent(reviewId)}/export${buildQuery({ format })}`,

  // ==================== 本地题库与天津历年真题 ====================
  listBankQuestions: (params?: {
    stage?: string;
    grade?: string;
    subject?: string;
    publisher_version?: string;
    unit_tag?: string;
    source_origin?: string;
    source_tag?: string;
    exam_year?: string;
    district?: string;
    question_type?: string;
    difficulty?: string;
    keyword?: string;
    limit?: number;
    offset?: number;
  }) => requestJson<ListResponse<BankQuestion>>(`/bank/questions${buildQuery(params)}`),

  createBankQuestion: (payload: BankQuestionCreate) =>
    requestJson<BankQuestionCreateResponse>('/bank/questions', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  getBankQuestionDetail: (questionId: string) =>
    requestJson<BankQuestion>(`/bank/questions/${encodeURIComponent(questionId)}`),

  updateBankQuestion: (questionId: string, patch: Partial<BankQuestionCreate>) =>
    requestJson<BankQuestion>(`/bank/questions/${encodeURIComponent(questionId)}`, {
      method: 'PUT',
      body: JSON.stringify(patch),
    }),

  deleteBankQuestion: (questionId: string) =>
    requestJson<{ deleted: boolean; id: string }>(
      `/bank/questions/${encodeURIComponent(questionId)}`,
      { method: 'DELETE' },
    ),

  importBankRealExam: (formData: FormData) =>
    requestJson<BankImportResult>('/bank/import', {
      method: 'POST',
      body: formData,
    }),

  depositExamToBank: (
    examId: string,
    options?: { only_passed?: boolean; include_unpassed?: boolean },
  ) =>
    requestJson<BankDepositResult>(
      `/exams/${encodeURIComponent(examId)}/deposit-bank`,
      options
        ? {
            method: 'POST',
            body: JSON.stringify(options),
          }
        : { method: 'POST' },
    ),

  // ==================== 智能组卷、审校与导出 ====================
  suggestDefaultUnits: (textbookId: string, examType: ExamType) =>
    requestJson<{
      textbook_id: string;
      exam_type: ExamType;
      unit_ids: string[];
      units: TextbookUnit[];
    }>(`/textbooks/${encodeURIComponent(textbookId)}/suggest-units${buildQuery({ exam_type: examType })}`),

  preflightExamScope: (payload: { stage: string; subject: string; unit_ids: string[] }) =>
    requestJson<ScopePreflightReport>('/exams/preflight', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  createExam: (payload: {
    title: string;
    stage: string;
    grade: string;
    subject: string;
    exam_type: ExamType;
    unit_ids: string[];
    blueprint_id?: string | null;
    blueprint?: ExamBlueprint | null;
    audit_enabled: boolean;
  }) =>
    requestJson<ExamDetail>('/exams', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  listExams: (params?: {
    stage?: string;
    subject?: string;
    exam_type?: string;
    status?: string;
  }) => requestJson<ListResponse<ExamSummary>>(`/exams${buildQuery(params)}`),

  getExamDetail: (examId: string) =>
    requestJson<ExamDetail>(`/exams/${encodeURIComponent(examId)}`),

  deleteExam: (examId: string) =>
    requestJson<{ deleted: boolean; id: string }>(
      `/exams/${encodeURIComponent(examId)}`,
      { method: 'DELETE' },
    ),

  startPrepareAndSpec: (examId: string) =>
    requestJson<AsyncTaskSubmitted>(
      `/exams/${encodeURIComponent(examId)}/prepare-and-spec`,
      { method: 'POST' },
    ),

  saveExamSpec: (examId: string, items: SpecTableItem[]) =>
    requestJson<{ exam_id: string; items: SpecTableItem[]; total: number }>(
      `/exams/${encodeURIComponent(examId)}/spec`,
      {
        method: 'PUT',
        body: JSON.stringify({ items }),
      },
    ),

  startExamGeneration: (examId: string, options?: { bank_mix?: BankMixOptions }) =>
    requestJson<AsyncTaskSubmitted>(
      `/exams/${encodeURIComponent(examId)}/generate`,
      options?.bank_mix
        ? {
            method: 'POST',
            body: JSON.stringify({ bank_mix: options.bank_mix }),
          }
        : { method: 'POST' },
    ),

  startExamAudit: (examId: string) =>
    requestJson<AsyncTaskSubmitted>(
      `/exams/${encodeURIComponent(examId)}/audit`,
      { method: 'POST' },
    ),

  updateQuestion: (questionId: string, patch: Record<string, unknown>) =>
    requestJson<ExamQuestion>(`/questions/${encodeURIComponent(questionId)}`, {
      method: 'PUT',
      body: JSON.stringify(patch),
    }),

  regenerateQuestion: (questionId: string, instruction = '') =>
    requestJson<ExamQuestion>(
      `/questions/${encodeURIComponent(questionId)}/regenerate`,
      {
        method: 'POST',
        body: JSON.stringify({ instruction }),
      },
    ),

  updateQuestionGroup: (groupId: string, patch: Record<string, unknown>) =>
    requestJson<ExamQuestionGroup>(`/question-groups/${encodeURIComponent(groupId)}`, {
      method: 'PUT',
      body: JSON.stringify(patch),
    }),

  regenerateQuestionGroup: (groupId: string, instruction = '') =>
    requestJson<ExamQuestionGroup>(
      `/question-groups/${encodeURIComponent(groupId)}/regenerate`,
      {
        method: 'POST',
        body: JSON.stringify({ instruction }),
      },
    ),

  reorderSectionItems: (examId: string, sectionIndex: number, orderedEntries: ReorderEntry[]) =>
    requestJson<{
      exam_id: string;
      section_index: number;
      items: ExamSectionTopItem[];
    }>(
      `/exams/${encodeURIComponent(examId)}/sections/${sectionIndex}/reorder`,
      {
        method: 'PUT',
        body: JSON.stringify({ ordered_entries: orderedEntries }),
      },
    ),

  getExamExportUrl: (
    examId: string,
    format: 'pdf' | 'docx' | 'md',
    variant: 'student' | 'teacher' | 'answer_sheet',
    layout?: 'a4' | 'a3_double',
  ) =>
    `/api/exams/${encodeURIComponent(examId)}/export${buildQuery({
      format,
      variant,
      layout,
    })}`,

  // ==================== 异步任务与 SSE 实时推送 ====================
  listTasks: (params?: { limit?: number; parent_task_id?: string }) =>
    requestJson<ListResponse<TaskRecord>>(`/tasks${buildQuery(params)}`),

  getTaskDetail: (taskId: string) =>
    requestJson<TaskRecord>(`/tasks/${encodeURIComponent(taskId)}`),

  resumeTask: (taskId: string) =>
    requestJson<{ task_id: string; status: TaskStatus; message: string }>(
      `/tasks/${encodeURIComponent(taskId)}/resume`,
      { method: 'POST' },
    ),

  cancelTask: (taskId: string) =>
    requestJson<{ task_id: string; cancelled: boolean; status: TaskStatus }>(
      `/tasks/${encodeURIComponent(taskId)}/cancel`,
      { method: 'POST' },
    ),

  /**
   * 订阅指定任务的 SSE 实时事件流（后端推送 event: task_update）
   */
  subscribeTaskEvents: (
    taskId: string,
    handlers: {
      onUpdate: (event: TaskEventPayload) => void;
      onError?: (err: Event) => void;
    },
  ): (() => void) => {
    if (typeof EventSource === 'undefined') {
      return () => undefined;
    }
    const source = new EventSource(`/api/tasks/${encodeURIComponent(taskId)}/events`);
    const handleTaskUpdate = (rawEvent: Event) => {
      const msgEvent = rawEvent as MessageEvent<string>;
      if (!msgEvent.data) return;
      try {
        const payload = JSON.parse(msgEvent.data) as TaskEventPayload;
        handlers.onUpdate(payload);
      } catch {
        // 忽略非法心跳或格式异常片段
      }
    };
    source.addEventListener('task_update', handleTaskUpdate);
    source.onmessage = handleTaskUpdate;
    source.onerror = (err) => {
      handlers.onError?.(err);
    };
    return () => {
      source.removeEventListener('task_update', handleTaskUpdate);
      source.close();
    };
  },
};
