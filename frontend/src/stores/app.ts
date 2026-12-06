import { defineStore } from 'pinia';
import { ref, computed } from 'vue';
import { api } from '@/api/client';

const memStorage = new Map<string, string>();

function safeGet(key: string): string {
  try {
    return window.localStorage.getItem(key) || '';
  } catch {
    return memStorage.get(key) || '';
  }
}

function safeSet(key: string, val: string): void {
  memStorage.set(key, val);
  try {
    window.localStorage.setItem(key, val);
  } catch {
    // MCP App 隔离 iframe 中 localStorage 不可用，自动降级内存存储
  }
}

const GRADE_PATTERNS: Array<[RegExp, string]> = [
  // 先匹配高中/初中，避免「高一年级」「初中一年级」被「一年级」误命中
  [/(?:高中一年级|高一年级|高一|十年级|10年级)/, '高一'],
  [/(?:高中二年级|高二年级|高二|十一年级|11年级)/, '高二'],
  [/(?:高中三年级|高三年级|高三|十二年级|12年级)/, '高三'],
  [/(?:初中一年级|七年级|7年级|初一)/, '七年级'],
  [/(?:初中二年级|八年级|8年级|初二)/, '八年级'],
  [/(?:初中三年级|九年级|9年级|初三)/, '九年级'],
  [/(?:小学)?(?:一年级|1年级|小一)/, '一年级'],
  [/(?:小学)?(?:二年级|2年级|小二)/, '二年级'],
  [/(?:小学)?(?:三年级|3年级|小三)/, '三年级'],
  [/(?:小学)?(?:四年级|4年级|小四)/, '四年级'],
  [/(?:小学)?(?:五年级|5年级|小五)/, '五年级'],
  [/(?:小学)?(?:六年级|6年级|小六)/, '六年级'],
];

export function normalizeGrade(raw?: string | null): string {
  const s = String(raw || '').replace(/\s+/g, '');
  if (!s) return '';
  for (const [pat, canonical] of GRADE_PATTERNS) {
    if (pat.test(s)) return canonical;
  }
  return s.replace(/(?:上册|下册|全一册|必修.*|选修.*|[（(].*?[）)])$/, '').trim();
}

export const useAppStore = defineStore('app', () => {
  const students = ref<any[]>([]);
  const activeStudentId = ref<string>(safeGet('le_v2_student_id'));
  const textbooks = ref<any[]>([]);
  const activeTextbookId = ref<string>(safeGet('le_v2_textbook_id'));
  const activeTextbookDetail = ref<any | null>(null);
  const activeChapterId = ref<string>(safeGet('le_v2_chapter_id'));
  const dueMistakeCount = ref<number>(0);
  const photoModalOpen = ref<boolean>(false);
  const previewTextbookId = ref<string>('');
  const previewInitialPage = ref<number>(1);
  const bootstrapped = ref<boolean>(false);

  function openTextbookPreview(textbookId: string, initialPage = 1) {
    if (!textbookId) return;
    previewTextbookId.value = textbookId;
    previewInitialPage.value = Math.max(1, Math.floor(initialPage || 1));
  }

  function closeTextbookPreview() {
    previewTextbookId.value = '';
  }

  // 教材全自动后台流水线状态
  const autoPipelineEnabled = ref<boolean>(true);
  const pipelineConcurrency = ref<number>(4);
  const pipelineJobs = ref<any[]>([]);
  const pipelineJobsByBook = ref<Record<string, any>>({});
  const pipelineRuntime = ref<any>(null);
  const zxxAutoUpdate = ref<any>(null);
  const activePipelineCount = computed<number>(() => {
    const rt = pipelineRuntime.value;
    if (rt && typeof rt.running_count === 'number') {
      return (rt.running_count || 0) + (rt.queued_count || 0);
    }
    return Object.values(pipelineJobsByBook.value).filter((j: any) => j?.status === 'running' || j?.status === 'queued').length;
  });
  const pipelineCoverageByBook = ref<
    Record<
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
    >
  >({});
  const pipelineVersion = ref<number>(0);
  let pipelinePollTimer: number | null = null;
  let lastSnapshotSig = '';

  const activeStudent = computed(
    () => students.value.find((s) => s.id === activeStudentId.value) || students.value[0] || null
  );
  const activeStudentGrade = computed<string>(() => normalizeGrade(activeStudent.value?.grade));
  const visibleTextbooks = computed<any[]>(() => {
    const g = activeStudentGrade.value;
    if (!g) return textbooks.value;
    return textbooks.value.filter((b) => (normalizeGrade(b.grade) || normalizeGrade(b.title)) === g);
  });
  const chapters = computed<any[]>(() => activeTextbookDetail.value?.chapters || []);

  function stopPipelinePolling() {
    if (pipelinePollTimer !== null) {
      window.clearInterval(pipelinePollTimer);
      pipelinePollTimer = null;
    }
  }

  function startPipelinePolling() {
    if (pipelinePollTimer !== null || typeof window === 'undefined') return;
    pipelinePollTimer = window.setInterval(() => {
      void refreshPipelineOverview();
    }, 2500);
  }

  async function refreshPipelineOverview() {
    try {
      const ov = await api.listPipelineJobs({ student_id: activeStudentId.value || undefined, limit: 12 });
      autoPipelineEnabled.value = Boolean(ov.auto_pipeline_enabled);
      if (typeof ov.concurrency === 'number' && ov.concurrency >= 1) {
        pipelineConcurrency.value = ov.concurrency;
      }
      const prevActiveJob = activeTextbookId.value ? pipelineJobsByBook.value[activeTextbookId.value] : null;
      const nextJobs = ov.latest_by_textbook || {};
      pipelineJobs.value = ov.items || [];
      pipelineJobsByBook.value = nextJobs;
      pipelineCoverageByBook.value = ov.coverage_by_textbook || {};
      pipelineRuntime.value = ov.runtime || null;
      zxxAutoUpdate.value = ov.zxx_auto_update || null;

      const nextActiveJob = activeTextbookId.value ? nextJobs[activeTextbookId.value] : null;
      const sig = JSON.stringify(
        Object.entries(nextJobs).map(([k, j]: [string, any]) => [
          k,
          j?.id,
          j?.status,
          j?.stage,
          j?.completed_units,
          j?.failed_units,
        ])
      );
      if (sig !== lastSnapshotSig) {
        lastSnapshotSig = sig;
        pipelineVersion.value += 1;
        // 当活跃教材刚识别完目录或完成单元时，自动刷新章节树状态
        if (
          activeTextbookId.value &&
          nextActiveJob &&
          (prevActiveJob?.stage !== nextActiveJob.stage ||
            prevActiveJob?.completed_units !== nextActiveJob.completed_units ||
            prevActiveJob?.status !== nextActiveJob.status)
        ) {
          try {
            const [tbList, detail] = await Promise.all([
              api.listTextbooks(),
              api.getTextbook(activeTextbookId.value),
            ]);
            textbooks.value = tbList.items || [];
            activeTextbookDetail.value = detail;
            const chs = detail.chapters || [];
            if (!chs.some((c: any) => c.id === activeChapterId.value)) {
              activeChapterId.value = chs[0]?.id || '';
              safeSet('le_v2_chapter_id', activeChapterId.value);
            }
          } catch {
            // ignore transient refresh error
          }
        }
      }

      if (ov.has_active) {
        startPipelinePolling();
      } else {
        stopPipelinePolling();
      }
    } catch {
      // ignore
    }
  }

  async function toggleAutoPipeline(enabled: boolean) {
    const res = await api.setPipelineConfig({ auto_pipeline_enabled: enabled });
    autoPipelineEnabled.value = Boolean(res.auto_pipeline_enabled);
    if (typeof res.concurrency === 'number') pipelineConcurrency.value = res.concurrency;
  }

  async function setPipelineConcurrency(concurrency: number) {
    const res = await api.setPipelineConfig({ concurrency });
    if (typeof res.concurrency === 'number') pipelineConcurrency.value = res.concurrency;
  }

  async function triggerTextbookPipeline(
    textbookId: string,
    opts: { mode?: 'incremental' | 'force' | 'retry_failed' | 'sync_diff'; force_toc?: boolean } = {}
  ) {
    const res = await api.runTextbookPipeline(textbookId, {
      student_id: activeStudentId.value || undefined,
      mode: opts.mode || 'incremental',
      force_toc: opts.force_toc,
    });
    await refreshPipelineOverview();
    startPipelinePolling();
    return res.job;
  }

  async function triggerAllTextbooksPipeline(
    opts: {
      mode?: 'incremental' | 'force' | 'retry_failed' | 'sync_diff';
      force_toc?: boolean;
      grade?: string;
      textbook_ids?: string[];
    } = {}
  ) {
    const res = await api.runAllTextbooksPipeline({
      student_id: activeStudentId.value || undefined,
      mode: opts.mode || 'incremental',
      force_toc: opts.force_toc,
      grade: opts.grade,
      textbook_ids: opts.textbook_ids,
    });
    await refreshPipelineOverview();
    if (res.enqueued_count > 0) {
      startPipelinePolling();
    }
    return res;
  }

  async function cancelTextbookPipeline(jobId: string) {
    const res = await api.cancelPipelineJob(jobId);
    await refreshPipelineOverview();
    return res.job;
  }

  async function refreshDueCount() {
    if (!activeStudentId.value) return;
    try {
      const ov = await api.getMistakesOverview(activeStudentId.value, activeTextbookId.value || undefined);
      dueMistakeCount.value = ov.due_count || 0;
    } catch {
      dueMistakeCount.value = 0;
    }
  }

  async function selectTextbook(textbookId: string) {
    activeTextbookId.value = textbookId;
    safeSet('le_v2_textbook_id', textbookId);
    if (!textbookId) {
      activeTextbookDetail.value = null;
      activeChapterId.value = '';
      await refreshDueCount();
      return;
    }
    try {
      const detail = await api.getTextbook(textbookId);
      activeTextbookDetail.value = detail;
      const chs = detail.chapters || [];
      if (!chs.some((c: any) => c.id === activeChapterId.value)) {
        activeChapterId.value = chs[0]?.id || '';
        safeSet('le_v2_chapter_id', activeChapterId.value);
      }
    } catch {
      activeTextbookDetail.value = null;
    }
    await refreshDueCount();
  }

  function selectChapter(chapterId: string) {
    activeChapterId.value = chapterId;
    safeSet('le_v2_chapter_id', chapterId);
  }

  async function selectStudent(studentId: string) {
    activeStudentId.value = studentId;
    safeSet('le_v2_student_id', studentId);
    const stu = students.value.find((s) => s.id === studentId);
    const pool = visibleTextbooks.value;
    if (stu?.default_textbook_id && pool.some((t) => t.id === stu.default_textbook_id)) {
      await selectTextbook(stu.default_textbook_id);
    } else if (pool.some((t) => t.id === activeTextbookId.value)) {
      await refreshDueCount();
    } else if (pool.length > 0) {
      await selectTextbook(pool[0].id);
    } else {
      await selectTextbook('');
    }
  }

  async function refreshAll() {
    const [stuRes, tbRes] = await Promise.all([api.listStudents(), api.listTextbooks()]);
    students.value = stuRes.items || [];
    textbooks.value = tbRes.items || [];

    if (!students.value.some((s) => s.id === activeStudentId.value)) {
      activeStudentId.value = students.value[0]?.id || '';
      safeSet('le_v2_student_id', activeStudentId.value);
    }

    const pool = visibleTextbooks.value;
    if (pool.length > 0) {
      const validBook = pool.some((t) => t.id === activeTextbookId.value)
        ? activeTextbookId.value
        : activeStudent.value?.default_textbook_id && pool.some((t) => t.id === activeStudent.value.default_textbook_id)
          ? activeStudent.value.default_textbook_id
          : pool[0].id;
      await selectTextbook(validBook);
    } else {
      activeTextbookId.value = '';
      activeTextbookDetail.value = null;
      activeChapterId.value = '';
      await refreshDueCount();
    }
    await refreshPipelineOverview();
    bootstrapped.value = true;
  }

  return {
    students,
    activeStudentId,
    activeStudent,
    activeStudentGrade,
    textbooks,
    visibleTextbooks,
    activeTextbookId,
    activeTextbookDetail,
    chapters,
    activeChapterId,
    dueMistakeCount,
    photoModalOpen,
    previewTextbookId,
    previewInitialPage,
    bootstrapped,
    autoPipelineEnabled,
    pipelineConcurrency,
    pipelineJobs,
    pipelineJobsByBook,
    pipelineCoverageByBook,
    pipelineRuntime,
    zxxAutoUpdate,
    activePipelineCount,
    pipelineVersion,
    openTextbookPreview,
    closeTextbookPreview,
    refreshAll,
    refreshDueCount,
    refreshPipelineOverview,
    toggleAutoPipeline,
    setPipelineConcurrency,
    triggerTextbookPipeline,
    triggerAllTextbooksPipeline,
    cancelTextbookPipeline,
    selectStudent,
    selectTextbook,
    selectChapter,
  };
});
