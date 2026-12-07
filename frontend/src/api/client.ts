/** LearnEasy v2 统一 REST API 客户端（自动适配普通 Web 浏览器与 Antigravity App Remote MCP App） */

import {
  isMcpAppMode,
  isNativeAppMode,
  mcpDownloadBinary,
  mcpRequestFromFetchInit,
  resolveMediaUrl as mcpResolveMediaUrl,
} from '@/api/mcpBridge';

export { isMcpAppMode, isNativeAppMode };

const SERVER_URL_KEY = 'le_v2_server_url';
const LAN_SERVER_URL_KEY = 'le_v2_lan_server_url';
export const LOCAL_TERMUX_SERVER_URL = 'http://127.0.0.1:8765';
let cachedServerUrl: string | null = null;

export function isLocalTermuxServerUrl(raw?: string | null): boolean {
  const s = normalizeServerUrl(raw).toLowerCase();
  return s.startsWith('http://127.0.0.1:') || s.startsWith('http://localhost:');
}

export function getLastLanServerUrl(): string {
  try {
    return normalizeServerUrl(window.localStorage.getItem(LAN_SERVER_URL_KEY));
  } catch {
    return '';
  }
}

export function normalizeServerUrl(raw?: string | null): string {
  let s = String(raw || '').trim();
  if (!s) return '';
  if (!/^https?:\/\//i.test(s)) {
    s = `http://${s}`;
  }
  return s.replace(/\/+$/, '');
}

export function getServerBaseUrl(): string {
  if (cachedServerUrl !== null) return cachedServerUrl;
  let val = '';
  try {
    if (typeof window !== 'undefined') {
      const qs = new URLSearchParams(window.location.search).get('server');
      if (qs) {
        val = normalizeServerUrl(qs);
        window.localStorage.setItem(SERVER_URL_KEY, val);
      } else {
        val = normalizeServerUrl(window.localStorage.getItem(SERVER_URL_KEY));
      }
    }
  } catch {
    val = '';
  }
  cachedServerUrl = val;
  return val;
}

export function setServerBaseUrl(raw: string): string {
  const clean = normalizeServerUrl(raw);
  cachedServerUrl = clean;
  try {
    if (clean) {
      window.localStorage.setItem(SERVER_URL_KEY, clean);
      if (!isLocalTermuxServerUrl(clean)) {
        window.localStorage.setItem(LAN_SERVER_URL_KEY, clean);
      }
    } else {
      window.localStorage.removeItem(SERVER_URL_KEY);
    }
  } catch {
    // ignore storage errors
  }
  return clean;
}

export function resolveApiUrl(url: string): string {
  if (/^https?:\/\//i.test(url)) return url;
  const base = getServerBaseUrl();
  if (!base) return url;
  return `${base}${url.startsWith('/') ? url : `/${url}`}`;
}

export async function resolveMediaUrl(url: string): Promise<string> {
  if (!url) return '';
  if (isMcpAppMode()) return mcpResolveMediaUrl(url);
  if (/^(data:|blob:|https?:\/\/)/i.test(url)) return url;
  return resolveApiUrl(url);
}

export async function testServerConnection(
  rawUrl: string,
  timeoutMs = 5000
): Promise<{ ok: boolean; version?: string; error?: string }> {
  const base = normalizeServerUrl(rawUrl);
  if (!base) return { ok: false, error: '请输入服务器地址（如 http://192.168.1.10:8765）' };
  const ctrl = new AbortController();
  const timer = window.setTimeout(() => ctrl.abort(), timeoutMs);
  try {
    const resp = await fetch(`${base}/api/health`, { signal: ctrl.signal });
    if (!resp.ok) return { ok: false, error: `服务器响应异常（HTTP ${resp.status}）` };
    const data = await resp.json().catch(() => ({}));
    return { ok: data?.status === 'ok', version: data?.version || '2.0.0' };
  } catch (e: any) {
    return { ok: false, error: e?.name === 'AbortError' ? '连接超时，请确认手机与电脑在同一局域网且端口已开放' : String(e?.message || '无法连接服务器') };
  } finally {
    window.clearTimeout(timer);
  }
}

async function request<T>(url: string, init?: RequestInit): Promise<T> {
  if (isMcpAppMode()) {
    return mcpRequestFromFetchInit<T>(url, init);
  }
  const resp = await fetch(resolveApiUrl(url), init);
  if (!resp.ok) {
    let msg = `请求失败（HTTP ${resp.status}）`;
    try {
      const errBody = await resp.json();
      if (typeof errBody?.detail === 'string') {
        msg = errBody.detail;
      } else if (errBody?.detail?.message) {
        msg = errBody.detail.message;
      }
    } catch {
      const txt = await resp.text().catch(() => '');
      if (txt) msg = txt.slice(0, 200);
    }
    throw new Error(msg);
  }
  return (await resp.json()) as T;
}

function jsonInit(method: string, body?: unknown): RequestInit {
  return {
    method,
    headers: { 'Content-Type': 'application/json' },
    body: body !== undefined ? JSON.stringify(body) : undefined,
  };
}

function extractFilenameFromDisposition(headerVal: string | null, fallbackName: string): string {
  if (!headerVal) return fallbackName;
  const utf8Match = /filename\*\s*=\s*UTF-8''([^;\r\n]+)/i.exec(headerVal);
  if (utf8Match?.[1]) {
    try {
      return decodeURIComponent(utf8Match[1].trim());
    } catch {
      // 回退解析普通 filename
    }
  }
  const plainMatch = /filename\s*=\s*"?([^";\r\n]+)"?/i.exec(headerVal);
  if (plainMatch?.[1]) {
    return plainMatch[1].trim();
  }
  return fallbackName;
}

function triggerBlobDownload(blob: Blob, filename: string): void {
  const objUrl = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = objUrl;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  window.setTimeout(() => URL.revokeObjectURL(objUrl), 1000);
}

export async function downloadPdfGet(url: string, fallbackName = 'learneasy.pdf'): Promise<void> {
  if (isMcpAppMode()) {
    return mcpDownloadBinary('GET', url, undefined, fallbackName);
  }
  const resp = await fetch(resolveApiUrl(url), { method: 'GET' });
  if (!resp.ok) {
    const err = await resp.json().catch(() => ({}));
    throw new Error(err?.detail || `导出文件失败（HTTP ${resp.status}）`);
  }
  const blob = await resp.blob();
  const filename = extractFilenameFromDisposition(resp.headers.get('content-disposition'), fallbackName);
  triggerBlobDownload(blob, filename);
}

export async function downloadPdfPost(url: string, body: unknown, fallbackName = 'learneasy.pdf'): Promise<void> {
  if (isMcpAppMode()) {
    return mcpDownloadBinary('POST', url, body, fallbackName);
  }
  const resp = await fetch(resolveApiUrl(url), jsonInit('POST', body));
  if (!resp.ok) {
    const err = await resp.json().catch(() => ({}));
    throw new Error(err?.detail || `导出 PDF 失败（HTTP ${resp.status}）`);
  }
  const blob = await resp.blob();
  const filename = extractFilenameFromDisposition(resp.headers.get('content-disposition'), fallbackName);
  triggerBlobDownload(blob, filename);
}

export const api = {
  // 系统设置 & AI & 学生
  getSettingsOverview: () => request<any>('/api/settings/overview'),
  saveAiSettings: (payload: any) => request<any>('/api/settings/ai', jsonInit('PUT', payload)),
  resetAiUsage: () => request<any>('/api/settings/ai/usage/reset', { method: 'POST' }),
  testAiProvider: (providerId: string, role = 'text') =>
    request<any>(`/api/settings/ai/test/${encodeURIComponent(providerId)}?role=${encodeURIComponent(role)}`, { method: 'POST' }),
  listAiProviderModels: (providerId: string, body?: { base_url?: string; protocol?: string; api_key?: string; persist?: boolean }) =>
    request<any>(`/api/settings/ai/models/${encodeURIComponent(providerId)}`, jsonInit('POST', body || { persist: true })),
  refreshAllAiModels: () => request<any>('/api/settings/ai/models/refresh-all', { method: 'POST' }),
  detectOllama: (baseUrl = 'http://127.0.0.1:11434') =>
    request<any>(`/api/settings/ai/ollama/detect?base_url=${encodeURIComponent(baseUrl)}`),
  getOfflineStatus: (grade?: string) =>
    request<any>(`/api/settings/offline/status${grade ? `?grade=${encodeURIComponent(grade)}` : ''}`),
  toggleOfflineMode: (payload: { enabled: boolean; base_url?: string; text_model?: string; vision_model?: string }) =>
    request<any>('/api/settings/offline/toggle', jsonInit('POST', payload)),
  exportOfflineTrainingKit: (payload?: { grade?: string; base_model?: string; model_name?: string }) =>
    request<any>('/api/settings/offline/export-training', jsonInit('POST', payload || {})),
  saveNetworkSettings: (payload: { public_base_url: string; default_qr_mode: string }) =>
    request<any>('/api/settings/network', jsonInit('PUT', payload)),
  saveZxxCredentials: (payload: any) => request<any>('/api/settings/zxx/credentials', jsonInit('PUT', payload)),
  startZxxBrowserLogin: () => request<any>('/api/settings/zxx/browser-login/start', { method: 'POST' }),
  getZxxBrowserLoginStatus: () => request<any>('/api/settings/zxx/browser-login/status'),
  cancelZxxBrowserLogin: () => request<any>('/api/settings/zxx/browser-login/cancel', { method: 'POST' }),

  listStudents: () => request<{ items: any[] }>('/api/students'),
  createStudent: (payload: any) => request<any>('/api/students', jsonInit('POST', payload)),
  updateStudent: (id: string, payload: any) => request<any>(`/api/students/${id}`, jsonInit('PUT', payload)),
  deleteStudent: (id: string) => request<any>(`/api/students/${id}`, { method: 'DELETE' }),

  // 教材书架与全自动流水线
  listTextbooks: (grade?: string) => {
    const qs = grade ? `?grade=${encodeURIComponent(grade)}` : '';
    return request<{ items: any[] }>(`/api/textbooks${qs}`);
  },
  getTextbook: (id: string) => request<any>(`/api/textbooks/${id}`),
  getTextbookPageInfo: (id: string, pageNo: number) =>
    request<{
      textbook_id: string;
      title: string;
      page_no: number;
      page_count: number;
      has_parsed: boolean;
      parser_type: string;
      parsed_markdown: string;
      raw_text: string;
    }>(`/api/textbooks/${id}/pages/${pageNo}`),
  deleteTextbook: (id: string) => request<any>(`/api/textbooks/${id}`, { method: 'DELETE' }),
  uploadTextbook: (formData: FormData) => request<any>('/api/textbooks/upload', { method: 'POST', body: formData }),
  updateTextbookPdf: (id: string, formData: FormData) =>
    request<any>(`/api/textbooks/${id}/update-pdf`, { method: 'POST', body: formData }),
  extractTocAi: (id: string, studentId?: string) => {
    const qs = studentId ? `?student_id=${encodeURIComponent(studentId)}` : '';
    return request<any>(`/api/textbooks/${id}/toc/ai${qs}`, { method: 'POST' });
  },
  saveManualChapters: (id: string, chapters: any[], studentId?: string) =>
    request<any>(`/api/textbooks/${id}/chapters`, jsonInit('PUT', { chapters, student_id: studentId || undefined })),
  parseChapter: (chapterId: string, force = false) =>
    request<any>(`/api/textbooks/chapters/${chapterId}/parse?force=${force ? 'true' : 'false'}`, { method: 'POST' }),
  parseAllUnits: (id: string) => request<any>(`/api/textbooks/${id}/parse-all`, { method: 'POST' }),
  getPipelineConfig: () => request<{ auto_pipeline_enabled: boolean; concurrency: number }>('/api/textbooks/pipeline/config'),
  setPipelineConfig: (payload: { auto_pipeline_enabled?: boolean; concurrency?: number }) =>
    request<{ auto_pipeline_enabled: boolean; concurrency: number }>('/api/textbooks/pipeline/config', jsonInit('PUT', payload)),
  listPipelineJobs: (params: { textbook_id?: string; student_id?: string; limit?: number } = {}) => {
    const qs = new URLSearchParams();
    if (params.textbook_id) qs.set('textbook_id', params.textbook_id);
    if (params.student_id) qs.set('student_id', params.student_id);
    if (params.limit !== undefined) qs.set('limit', String(params.limit));
    const query = qs.toString();
    return request<{
      auto_pipeline_enabled: boolean;
      concurrency: number;
      has_active: boolean;
      items: any[];
      latest_by_textbook: Record<string, any>;
      coverage_by_textbook: Record<
        string,
        {
          unit_count: number;
          top_unit_count?: number;
          section_count?: number;
          parsed_unit_count: number;
          knowledge_unit_count: number;
          breakthrough_unit_count: number;
          has_any_generated?: number;
          toc_ready: number;
          pending_diff_sync?: number;
        }
      >;
      runtime?: {
        active_slots: number;
        max_slots: number;
        running_books: number;
        running_count: number;
        queued_count: number;
        failed_count: number;
        completed_count: number;
        daily_zxx_checker_active: boolean;
      };
      zxx_auto_update?: {
        last_checked_ts?: number;
        checked?: number;
        updated_count?: number;
        updated_titles?: string[];
      };
    }>(`/api/textbooks/pipeline/jobs${query ? `?${query}` : ''}`);
  },
  runTextbookPipeline: (
    textbookId: string,
    body: { student_id?: string; mode?: 'incremental' | 'force' | 'retry_failed' | 'sync_diff'; force_toc?: boolean } = {}
  ) => request<{ job: any }>(`/api/textbooks/${textbookId}/pipeline/run`, jsonInit('POST', body)),
  runAllTextbooksPipeline: (
    body: {
      student_id?: string;
      mode?: 'incremental' | 'force' | 'retry_failed' | 'sync_diff';
      force_toc?: boolean;
      grade?: string;
      textbook_ids?: string[];
    } = {}
  ) =>
    request<{ total_books: number; enqueued_count: number; skipped_count: number; jobs: any[] }>(
      '/api/textbooks/pipeline/run-all',
      jsonInit('POST', body)
    ),
  cancelPipelineJob: (jobId: string) =>
    request<{ job: any }>(`/api/textbooks/pipeline/jobs/${encodeURIComponent(jobId)}/cancel`, { method: 'POST' }),
  cancelAllPipelineJobs: () =>
    request<{ cancelled_count: number }>('/api/textbooks/pipeline/jobs/cancel-all', { method: 'POST' }),
  clearFinishedPipelineJobs: () =>
    request<{ deleted_count: number }>('/api/textbooks/pipeline/jobs/clear', { method: 'POST' }),

  // 双维度统一后台任务中心（书本任务 / 试卷任务，含嵌入式插图修复与报告）
  getTasksOverview: (studentId?: string) => {
    const qs = studentId ? `?student_id=${encodeURIComponent(studentId)}` : '';
    return request<{
      runtime: any;
      bookshelf_groups: any[];
      exam_groups: any[];
    }>(`/api/tasks/overview${qs}`);
  },
  repairBookAllFigures: (textbookId: string, studentId?: string) =>
    request<{ ok: boolean; total_guides: number; repaired_count: number; errors: string[]; overview: any }>(
      `/api/tasks/books/${encodeURIComponent(textbookId)}/repair-figures`,
      jsonInit('POST', { student_id: studentId || undefined })
    ),
  retryTaskRun: (runId: string, studentId?: string) => {
    const qs = studentId ? `?student_id=${encodeURIComponent(studentId)}` : '';
    return request<any>(`/api/tasks/runs/${encodeURIComponent(runId)}/retry${qs}`, { method: 'POST' });
  },
  repairTaskFigures: (entityType: string, entityId: string, studentId?: string) =>
    request<any>(
      '/api/tasks/figures/repair',
      jsonInit('POST', { entity_type: entityType, entity_id: entityId, student_id: studentId || undefined })
    ),
  redrawTaskFigureItem: (payload: {
    entity_type: string;
    entity_id: string;
    item_id?: string;
    item_index?: number;
    section?: string;
    user_hint?: string;
    student_id?: string;
  }) => request<any>('/api/tasks/figures/redraw-item', jsonInit('POST', payload)),
  clearTaskHistory: (category: 'all' | 'books' | 'exams' = 'all', studentId?: string) =>
    request<{ deleted_count: number; overview: any }>(
      '/api/tasks/runs/clear',
      jsonInit('POST', { category, student_id: studentId || undefined })
    ),
  getAutoHealStatus: () => request<{ auto_heal: any }>('/api/tasks/auto-heal'),
  updateAutoHealConfig: (payload: {
    enabled?: boolean;
    interval_seconds?: number;
    max_retries?: number;
    student_id?: string;
  }) => request<{ auto_heal: any; overview: any }>('/api/tasks/auto-heal', jsonInit('PUT', payload)),
  runAutoHealNow: (payload?: { force?: boolean; reset_exhausted?: boolean; student_id?: string }) =>
    request<any>('/api/tasks/auto-heal/run-now', jsonInit('POST', payload || { force: true })),
  syncZxxCatalog: () => request<any>('/api/textbooks/zxx/sync', { method: 'POST' }),
  getZxxFilters: (params: { stage?: string; grade?: string; subject?: string; publisher?: string } = {}) => {
    const qs = new URLSearchParams();
    if (params.stage) qs.set('stage', params.stage);
    if (params.grade) qs.set('grade', params.grade);
    if (params.subject) qs.set('subject', params.subject);
    if (params.publisher) qs.set('publisher', params.publisher);
    const query = qs.toString();
    return request<{
      total_cached: number;
      stages: Array<{ value: string; label: string; count: number }>;
      grades: Array<{ value: string; label: string; count: number }>;
      subjects: Array<{ value: string; label: string; count: number }>;
      publishers: Array<{ value: string; label: string; count: number }>;
      terms: Array<{ value: string; label: string; count: number }>;
    }>(`/api/textbooks/zxx/filters${query ? `?${query}` : ''}`);
  },
  searchZxxCatalog: (params: {
    stage?: string;
    grade?: string;
    subject?: string;
    publisher?: string;
    term?: string;
    keyword?: string;
    limit?: number;
    offset?: number;
  }) => {
    const qs = new URLSearchParams();
    if (params.stage) qs.set('stage', params.stage);
    if (params.grade) qs.set('grade', params.grade);
    if (params.subject) qs.set('subject', params.subject);
    if (params.publisher) qs.set('publisher', params.publisher);
    if (params.term) qs.set('term', params.term);
    if (params.keyword) qs.set('keyword', params.keyword);
    if (params.limit !== undefined) qs.set('limit', String(params.limit));
    if (params.offset !== undefined) qs.set('offset', String(params.offset));
    return request<{ items: any[]; total: number; limit: number; offset: number }>(`/api/textbooks/zxx/search?${qs.toString()}`);
  },
  downloadZxxTextbook: (contentId: string, studentId?: string) =>
    request<any>('/api/textbooks/zxx/download', jsonInit('POST', { content_id: contentId, student_id: studentId || undefined })),

  // 模块 1：知识点梳理
  getKnowledge: (studentId: string, chapterId: string) =>
    request<{ guide: any | null }>(`/api/knowledge?student_id=${encodeURIComponent(studentId)}&chapter_id=${encodeURIComponent(chapterId)}`),
  generateKnowledge: (payload: { student_id: string; chapter_id: string; force?: boolean }) =>
    request<{ guide: any }>('/api/knowledge/generate', jsonInit('POST', payload)),
  updateConceptMastery: (guideId: string, conceptKey: string, status: string) =>
    request<{ guide: any }>(`/api/knowledge/${guideId}/mastery`, jsonInit('PUT', { concept_key: conceptKey, status })),
  repairKnowledgeFigures: (guideId: string) =>
    request<{ guide: any; repaired_count: number; report: any }>(`/api/knowledge/${guideId}/repair-figures`, { method: 'POST' }),
  redrawKnowledgeFigure: (guideId: string, section: 'concepts' | 'examples', itemIndex: number, userHint = '') =>
    request<{ guide: any; report: any }>(
      `/api/knowledge/${guideId}/redraw-figure`,
      jsonInit('POST', { section, item_index: itemIndex, user_hint: userHint })
    ),

  // 模块 2：难点提高
  getBreakthrough: (studentId: string, chapterId: string) =>
    request<{ guide: any | null }>(`/api/breakthrough?student_id=${encodeURIComponent(studentId)}&chapter_id=${encodeURIComponent(chapterId)}`),
  generateBreakthrough: (payload: { student_id: string; chapter_id: string; target_weak_points?: boolean; force?: boolean }) =>
    request<{ guide: any }>('/api/breakthrough/generate', jsonInit('POST', payload)),
  sendPracticeToMistake: (guideId: string, practiceId: string, payload: { student_answer_md?: string; error_reason?: string }) =>
    request<{ mistake: any }>(`/api/breakthrough/${guideId}/practices/${practiceId}/to-mistake`, jsonInit('POST', payload)),
  repairBreakthroughFigures: (guideId: string) =>
    request<{ guide: any; repaired_count: number; report: any }>(`/api/breakthrough/${guideId}/repair-figures`, { method: 'POST' }),
  redrawBreakthroughFigure: (
    guideId: string,
    section: 'models' | 'multi_solutions' | 'practices',
    itemIndex: number,
    userHint = ''
  ) =>
    request<{ guide: any; report: any }>(
      `/api/breakthrough/${guideId}/redraw-figure`,
      jsonInit('POST', { section, item_index: itemIndex, user_hint: userHint })
    ),

  // 模块 3：试卷组卷 & 手机扫码 H5
  listExams: (studentId: string, textbookId?: string) => {
    const qs = new URLSearchParams({ student_id: studentId });
    if (textbookId) qs.set('textbook_id', textbookId);
    return request<{ items: any[] }>(`/api/exams?${qs.toString()}`);
  },
  generateExam: (payload: any) => request<{ exam: any }>('/api/exams/generate', jsonInit('POST', payload)),
  backfillExams: (payload: any) => request<any>('/api/exams/backfill', jsonInit('POST', payload)),
  getExam: (examId: string) => request<{ exam: any }>(`/api/exams/${examId}`),
  deleteExam: (examId: string) => request<any>(`/api/exams/${examId}`, { method: 'DELETE' }),
  repairExamFigures: (examId: string) =>
    request<{ exam: any; repaired_count: number; report?: any }>(`/api/exams/${examId}/repair-figures`, { method: 'POST' }),
  redrawExamQuestionFigure: (examId: string, questionId: string, userHint = '') =>
    request<{ exam: any; question: any; report: any }>(
      `/api/exams/${examId}/questions/${questionId}/redraw-figure`,
      jsonInit('POST', { user_hint: userHint })
    ),
  updateExamQrMode: (examId: string, qrMode: string) =>
    request<{ exam: any }>(`/api/exams/${examId}/qr-mode`, jsonInit('PUT', { qr_mode: qrMode })),
  uploadExamFigure: (examId: string, questionId: string, file: File) => {
    const fd = new FormData();
    fd.append('file', file);
    return request<{ exam: any }>(`/api/exams/${examId}/questions/${questionId}/figure`, { method: 'POST', body: fd });
  },
  markExamWrong: (examId: string, questionId: string, payload: any) =>
    request<any>(`/api/exams/${examId}/questions/${questionId}/wrong`, jsonInit('POST', payload)),
  batchMarkExamWrong: (examId: string, items: any[]) =>
    request<{ exam: any; marked_count: number; marked_question_ids: string[] }>(
      `/api/exams/${examId}/batch-wrong`,
      jsonInit('POST', { items })
    ),
  photoCheckExam: (examId: string, file: File | Blob, filename = 'exam_check.jpg', autoMarkWrong = false) => {
    const fd = new FormData();
    fd.append('file', file, filename);
    fd.append('auto_mark_wrong', autoMarkWrong ? 'true' : 'false');
    return request<any>(`/api/exams/${examId}/photo-check`, { method: 'POST', body: fd });
  },

  mobileGetExam: (token: string) => request<{ exam: any }>(`/api/mobile/exams/${encodeURIComponent(token)}`),
  mobileMarkWrong: (token: string, questionId: string, payload: any) =>
    request<any>(`/api/mobile/exams/${encodeURIComponent(token)}/questions/${questionId}/wrong`, jsonInit('POST', payload)),
  mobileBatchMarkWrong: (token: string, items: any[]) =>
    request<{ exam: any; marked_count: number }>(
      `/api/mobile/exams/${encodeURIComponent(token)}/batch-wrong`,
      jsonInit('POST', { items })
    ),
  mobilePhotoCheckExam: (token: string, file: File | Blob, filename = 'mobile_check.jpg', autoMarkWrong = false) => {
    const fd = new FormData();
    fd.append('file', file, filename);
    fd.append('auto_mark_wrong', autoMarkWrong ? 'true' : 'false');
    return request<any>(`/api/mobile/exams/${encodeURIComponent(token)}/photo-check`, { method: 'POST', body: fd });
  },

  // 模块 4：错题收集 & FSRS 掌握算法
  listMistakes: (params: { student_id: string; textbook_id?: string; state?: string; due_only?: boolean; knowledge_point?: string }) => {
    const qs = new URLSearchParams({ student_id: params.student_id });
    if (params.textbook_id) qs.set('textbook_id', params.textbook_id);
    if (params.state) qs.set('state', params.state);
    if (params.due_only) qs.set('due_only', 'true');
    if (params.knowledge_point) qs.set('knowledge_point', params.knowledge_point);
    return request<{ items: any[] }>(`/api/mistakes?${qs.toString()}`);
  },
  getMistakesOverview: (studentId: string, textbookId?: string) => {
    const qs = new URLSearchParams({ student_id: studentId });
    if (textbookId) qs.set('textbook_id', textbookId);
    return request<any>(`/api/mistakes/overview?${qs.toString()}`);
  },
  createMistake: (payload: any) => request<{ mistake: any }>('/api/mistakes', jsonInit('POST', payload)),
  deleteMistake: (id: string) => request<any>(`/api/mistakes/${id}`, { method: 'DELETE' }),
  reviewMistake: (id: string, payload: { rating: number; review_mode?: string; student_response_md?: string }) =>
    request<any>(`/api/mistakes/${id}/review`, jsonInit('POST', payload)),
  generateMistakeVariant: (id: string, force = false) =>
    request<{ variant: any }>(`/api/mistakes/${id}/variant`, jsonInit('POST', { force })),

  // 全局：拍照讲解 & 手机扫码直传
  listPhotoSessions: (studentId: string) =>
    request<{ items: any[] }>(`/api/photo/sessions?student_id=${encodeURIComponent(studentId)}`),
  createPhotoSession: (payload: any) => request<{ session: any }>('/api/photo/sessions', jsonInit('POST', payload)),
  getPhotoSession: (id: string) => request<{ session: any }>(`/api/photo/sessions/${id}`),
  uploadPhotoImage: (id: string, file: File | Blob, filename = 'snap.jpg', mode?: string, explainStyle?: string) => {
    const fd = new FormData();
    fd.append('file', file, filename);
    if (mode) fd.append('mode', mode);
    if (explainStyle) fd.append('explain_style', explainStyle);
    return request<{ session: any }>(`/api/photo/sessions/${id}/upload`, { method: 'POST', body: fd });
  },
  analyzePhotoSession: (id: string, payload: { mode?: string; explain_style?: string }) =>
    request<{ session: any }>(`/api/photo/sessions/${id}/analyze`, jsonInit('POST', payload)),
  chatPhotoSession: (id: string, message: string) =>
    request<{ session: any }>(`/api/photo/sessions/${id}/chat`, jsonInit('POST', { message })),
  savePhotoToMistakes: (id: string, payload: any) =>
    request<any>(`/api/photo/sessions/${id}/to-mistakes`, jsonInit('POST', payload)),

  mobileGetSnap: (token: string) => request<{ session: any }>(`/api/mobile/snap/${encodeURIComponent(token)}`),
  mobileUploadSnap: (token: string, file: File, mode = 'single', autoAnalyze = true) => {
    const fd = new FormData();
    fd.append('file', file, file.name || 'mobile.jpg');
    fd.append('mode', mode);
    fd.append('auto_analyze', autoAnalyze ? 'true' : 'false');
    return request<{ session: any }>(`/api/mobile/snap/${encodeURIComponent(token)}/upload`, { method: 'POST', body: fd });
  },
};
