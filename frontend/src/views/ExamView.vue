<template>
  <div class="page-wrap">
    <div v-if="!app.activeTextbookId" class="card empty-state">
      <h3>📝 请先在「系统设置 · 教材书架」添加教材后再智能组卷</h3>
      <RouterLink to="/settings" class="btn btn-primary">前往教材书架</RouterLink>
    </div>

    <div v-else class="split-layout">
      <!-- 左侧：新建组卷配置 + 历史试卷列表 -->
      <aside class="sidebar-col no-print">
        <div class="card" style="margin-bottom:14px;">
          <h3 class="card-title" style="margin-bottom:12px;">✨ AI 智能组卷</h3>
          <div class="form-stack">
            <div style="display:flex;justify-content:space-between;align-items:center;">
              <label class="f-label">考查单元范围（单选或多选大单元）</label>
              <span class="badge">{{ form.chapterIds.length }}/{{ unitChapters.length }} 单元</span>
            </div>
            <div class="quick-range-row">
              <button type="button" class="btn btn-sm" @click="pickRange('first')">首单元</button>
              <button type="button" class="btn btn-sm" @click="pickRange('first_half')">前半册</button>
              <button type="button" class="btn btn-sm" @click="pickRange('second_half')">后半册</button>
              <button type="button" class="btn btn-sm" @click="pickRange('all')">全册</button>
              <button type="button" class="btn btn-sm" @click="pickRange('clear')">清空</button>
            </div>
            <div class="ch-check-list">
              <label v-for="ch in unitChapters" :key="ch.id" class="ch-check">
                <input type="checkbox" :value="ch.id" v-model="form.chapterIds" />
                <span style="flex:1;min-width:0;">{{ ch.title }}</span>
                <span v-if="coveredUnitIdSet.has(ch.id)" class="badge badge-success" style="font-size:10.5px;">已出卷</span>
              </label>
            </div>

            <div class="grid-2">
              <div>
                <label class="f-label">难度梯度</label>
                <select v-model="form.difficulty" class="select">
                  <option value="easy">基础巩固</option>
                  <option value="balanced">标准均衡</option>
                  <option value="hard">培优拔高</option>
                </select>
              </div>
              <div>
                <label class="f-label">目标题量</label>
                <input type="number" min="4" max="30" v-model.number="form.questionCount" class="input" />
              </div>
            </div>

            <label class="f-label">二维码出答案模式</label>
            <select v-model="form.qrMode" class="select">
              <option value="lan_web">局域网手机解析页（支持扫码标错）</option>
              <option value="offline_text">无网离线简明答案码</option>
              <option value="both">双码并行</option>
            </select>

            <label class="ch-check" style="color:var(--primary);font-weight:600;">
              <input type="checkbox" v-model="form.weakPointWeighted" />
              <span>融入错题本薄弱知识点变式题</span>
            </label>

            <input v-model="form.title" class="input" placeholder="自定义试卷标题（留空自动生成）" />

            <button type="button" class="btn btn-primary" :disabled="generating || backfilling || form.chapterIds.length === 0" @click="doGenerate">
              {{ generating ? 'AI 正在按所选单元出卷...' : '生成新试卷' }}
            </button>
            <button
              v-if="unitChapters.length > 0"
              type="button"
              class="btn"
              :disabled="generating || backfilling || missingUnitCount === 0"
              @click="doBackfillUnits"
            >
              {{
                backfilling
                  ? `正在并发补跑未出卷单元（剩 ${missingUnitCount} 个）...`
                  : missingUnitCount > 0
                    ? `🚀 一键补跑未出卷单元（缺 ${missingUnitCount}/${unitChapters.length}）`
                    : `✓ 全书 ${unitChapters.length} 个单元均已出卷`
              }}
            </button>
          </div>
        </div>

        <div class="card">
          <div class="card-header">
            <h3 class="card-title">历史试卷（{{ exams.length }}）</h3>
            <button
              v-if="exams.length > 1"
              type="button"
              class="btn btn-sm"
              style="padding:2px 8px;font-size:11.5px;"
              @click="examSortOrder = examSortOrder === 'desc' ? 'asc' : 'desc'"
            >
              {{ examSortOrder === 'desc' ? '最新优先 ↓' : '最早优先 ↑' }}
            </button>
          </div>
          <div v-if="exams.length === 0" class="muted">暂无试卷，点击上方即可 AI 组卷。</div>
          <div class="exam-list">
            <button
              v-for="ex in sortedExams"
              :key="ex.id"
              type="button"
              class="chapter-item"
              :class="{ active: activeExam?.id === ex.id }"
              @click="openExam(ex.id)"
            >
              <div style="min-width:0;width:100%;">
                <div style="font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">{{ ex.title }}</div>
                <div class="muted" style="font-size:11.5px;display:flex;flex-wrap:wrap;justify-content:space-between;gap:4px;">
                  <span>
                    {{ scopeLabel(ex) }} · {{ ex.question_count }}题
                    <span v-if="ex.wrong_count > 0" style="color:var(--danger);"> · 错{{ ex.wrong_count }}</span>
                  </span>
                  <span v-if="ex.created_at" :title="'组卷完成时间：' + fmtExamTime(ex.created_at, true)">
                    🕒 {{ fmtExamTime(ex.created_at, false) }}
                  </span>
                </div>
              </div>
            </button>
          </div>
        </div>
      </aside>

      <!-- 右侧：试卷预览、二维码、标错同步、打印与 A4 PDF 导出 -->
      <section>
        <div v-if="errorMsg" class="alert alert-error no-print">{{ errorMsg }}</div>
        <div v-if="toastMsg" class="alert alert-success no-print">{{ toastMsg }}</div>

        <div v-if="!activeExam" class="card empty-state">
          <h3>选择一份试卷或从左侧勾选单元新建 AI 智能组卷</h3>
          <p>支持任选单个单元或多个大单元自由组合出卷，做完后可拍照对照答案自动判错并同步至错题掌握算法。</p>
        </div>

        <div v-else class="card">
          <div class="card-header">
            <div>
              <h2 class="card-title">{{ activeExam.title }}</h2>
              <div class="muted">
                {{ scopeLabel(activeExam) }} · 满分 {{ fmtScore(activeExam.total_score) }} 分 · 建议 {{ activeExam.duration_minutes }} 分钟
                <span v-if="activeExam.created_at"> · 完成于 {{ fmtExamTime(activeExam.created_at, true) }}</span>
                <span v-if="activeExam.weak_point_weighted" class="badge" style="margin-left:6px;">已融入薄弱点变式</span>
              </div>
            </div>
            <div class="action-bar no-print">
              <label class="btn btn-success btn-sm" style="cursor:pointer;">
                {{ photoChecking ? 'AI 核对答案中...' : '📸 拍照对照答案' }}
                <input
                  type="file"
                  accept="image/*"
                  capture="environment"
                  style="display:none;"
                  :disabled="photoChecking"
                  @change="onPhotoCheckFile"
                />
              </label>
              <button
                v-if="examFigureCount > 0"
                type="button"
                class="btn btn-sm"
                :class="activeExam.missing_figure_count > 0 ? 'btn-primary' : ''"
                :disabled="repairingFigures"
                @click="doRepairFigures"
              >
                {{
                  repairingFigures
                    ? '视觉检测修复中...'
                    : `🔍 检测修复插图（${examFigureCount}图）`
                }}
              </button>
              <button type="button" class="btn btn-sm" @click="showAnswers = !showAnswers">
                {{ showAnswers ? '切换为学生空白卷视图' : '展开答案与解析' }}
              </button>
              <button type="button" class="btn btn-sm" @click="printPage">🖨️ 一键打印</button>
              <button
                type="button"
                class="btn btn-primary btn-sm"
                @click="exportExamPdf('student')"
              >
                📄 导出学生卷 PDF（含二维码）
              </button>
              <button
                type="button"
                class="btn btn-sm"
                @click="exportExamPdf('answer')"
              >
                📄 导出答案解析 PDF
              </button>
              <button type="button" class="btn btn-danger btn-sm" @click="removeExam(activeExam.id)">删除</button>
            </div>
          </div>

          <!-- 插图视觉检测与修复报告卡片（自动回显最近一次持久化报告，支持单题直连重绘） -->
          <FigureAuditReport
            v-if="figureReport"
            :report="figureReport"
            :default-collapsed="figureReportCollapsed"
            :allow-item-redraw="true"
            :redrawing-key="reportRedrawingKey"
            @close="figureReport = null"
            @redraw-item="onRedrawFromReport"
          />

          <!-- 拍照对照本卷答案核对结果 -->
          <div v-if="photoCheckResult" class="photo-check-box no-print">
            <div class="card-header" style="margin-bottom:8px;">
              <div>
                <strong>📸 拍照对照答案结果</strong>
                <span class="badge badge-success" style="margin-left:6px;">对 {{ photoCheckResult.correct_count }}</span>
                <span class="badge badge-danger" style="margin-left:4px;">错 {{ photoCheckResult.wrong_count }}</span>
              </div>
              <div style="display:flex;gap:6px;flex-wrap:wrap;">
                <button
                  v-if="selectedCheckWrongIds.length > 0"
                  type="button"
                  class="btn btn-primary btn-sm"
                  :disabled="batchMarking"
                  @click="syncCheckedWrongs"
                >
                  {{ batchMarking ? '同步中...' : `⭐ 一键标错并入错题本（${selectedCheckWrongIds.length}题）` }}
                </button>
                <button type="button" class="btn btn-sm" @click="photoCheckResult = null">收起</button>
              </div>
            </div>
            <div class="muted" style="margin-bottom:8px;">{{ photoCheckResult.summary }}</div>
            <div class="check-grid">
              <div v-if="photoCheckResult.photo_url" class="check-thumb">
                <RemoteImage :src="photoCheckResult.photo_url" alt="作答照片" img-class="q-img" />
              </div>
              <div class="check-items">
                <div
                  v-for="it in photoCheckResult.items"
                  :key="it.question_id"
                  class="check-row"
                  :class="{ wrong: !it.is_correct }"
                >
                  <label style="display:flex;align-items:center;gap:6px;cursor:pointer;">
                    <input type="checkbox" :value="it.question_id" v-model="selectedCheckWrongIds" />
                    <strong>第 {{ it.question_no }} 题</strong>
                    <span class="badge" :class="it.is_correct ? 'badge-success' : 'badge-danger'">
                      {{ it.is_correct ? '✓ 正确' : `✗ 错误 · ${it.error_reason}` }}
                    </span>
                  </label>
                  <div class="muted" style="font-size:12px;margin-top:4px;">
                    作答：{{ it.student_answer_md || '未识别' }} ｜ 标答：{{ it.correct_answer_md }}
                  </div>
                  <div v-if="it.comment_md" style="font-size:12.5px;margin-top:3px;">{{ it.comment_md }}</div>
                </div>
              </div>
            </div>
          </div>

          <!-- 双模式答案二维码卡片 -->
          <QrCodeCard
            v-if="activeExam.qr"
            :qr="activeExam.qr"
            :editable="true"
            style="margin-bottom:16px;"
            @change-mode="changeQrMode"
          />

          <!-- 按大题分类分组展示，每类带小计分值并按题号严格递增排序 -->
          <div class="sections-wrap">
            <div v-for="sec in examSections" :key="sec.index + '_' + sec.short_title" class="exam-section-block">
              <div class="exam-section-head">
                <h3 class="exam-section-title">{{ sec.short_title }}</h3>
                <span class="exam-section-meta">{{ sec.summary }}</span>
              </div>

              <div class="questions-wrap">
                <div v-for="q in sec.questions" :key="q.id" class="q-card" :class="{ wrong: q.is_marked_wrong }">
                  <div class="q-head">
                    <div class="q-head-left">
                      <strong class="q-num">{{ q.question_no }}.</strong>
                      <span class="q-score-pill">{{ fmtScore(q.score) }} 分</span>
                      <span class="badge">{{ q.knowledge_point }}</span>
                    </div>
                    <div class="no-print" style="display:flex;gap:6px;align-items:center;flex-wrap:wrap;">
                      <button
                        v-if="q.svg_content"
                        type="button"
                        class="btn btn-sm"
                        :disabled="redrawingKey === q.id"
                        @click="toggleRedrawBox(q.id)"
                      >
                        {{ redrawingKey === q.id ? '重绘中...' : '🎨 重绘此图' }}
                      </button>
                      <label class="btn btn-sm" style="cursor:pointer;">
                        上传配图
                        <input type="file" accept="image/*" style="display:none;" @change="(e) => onUploadFigure(q.id, e)" />
                      </label>
                      <button
                        type="button"
                        class="btn btn-sm"
                        :class="q.is_marked_wrong ? 'btn-danger' : 'btn-warn'"
                        @click="toggleWrong(q)"
                      >
                        {{ q.is_marked_wrong ? '✗ 已标错（已同步错题本）' : '标记错题 → 入错题本' }}
                      </button>
                    </div>
                  </div>

                  <FigureRedrawInline
                    v-if="openRedrawKey === q.id"
                    :busy="redrawingKey === q.id"
                    @submit="(hint) => doRedrawQuestion(q.id, hint)"
                    @cancel="openRedrawKey = ''"
                  />

                  <MarkdownMath :content="q.stem_md" />
                  <div v-if="q.svg_content" class="q-fig" v-html="q.svg_content"></div>
                  <div v-if="q.image_path" class="q-fig">
                    <RemoteImage :src="q.image_path" alt="题目配图" img-class="q-img" />
                  </div>
                  <div v-if="q.missing_figure && !q.image_path" class="muted no-print" style="font-size:12px;color:#b45309;margin:6px 0;">
                    ⚠️ {{ q.figure_issues?.length ? `检测到旧图存在问题（${q.figure_issues.join('；')}）` : '检测到插图存在瑕疵' }}，可点上方「🔍 检测修复插图」或右侧「🎨 重绘此图」自动修复。
                  </div>

                  <div v-if="q.options?.length" class="opt-grid">
                    <div v-for="(opt, oi) in q.options" :key="oi" class="opt-cell">
                      <MarkdownMath :content="opt" />
                    </div>
                  </div>

                  <div v-if="showAnswers" class="answer-panel">
                    <div><strong>参考答案：</strong><MarkdownMath :content="q.answer_md" /></div>
                    <div style="margin-top:4px;"><strong>解析：</strong><MarkdownMath :content="q.analysis_md" /></div>
                  </div>
                </div>
              </div>
            </div>
          </div>
        </div>
      </section>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue';
import { RouterLink, useRoute } from 'vue-router';
import { api, downloadPdfGet } from '@/api/client';
import { useAppStore } from '@/stores/app';
import MarkdownMath from '@/components/MarkdownMath.vue';
import QrCodeCard from '@/components/QrCodeCard.vue';
import RemoteImage from '@/components/RemoteImage.vue';
import FigureAuditReport from '@/components/FigureAuditReport.vue';
import FigureRedrawInline from '@/components/FigureRedrawInline.vue';

const route = useRoute();
const app = useAppStore();
const exams = ref<any[]>([]);
const examSortOrder = ref<'desc' | 'asc'>('desc');
const activeExam = ref<any | null>(null);
const generating = ref(false);
const backfilling = ref(false);
const repairingFigures = ref(false);
const figureReport = ref<any | null>(null);
const figureReportCollapsed = ref(true);
const reportRedrawingKey = ref('');
const openRedrawKey = ref('');
const redrawingKey = ref('');
const showAnswers = ref(false);
const errorMsg = ref('');
const toastMsg = ref('');
const photoChecking = ref(false);
const batchMarking = ref(false);
const photoCheckResult = ref<any | null>(null);
const selectedCheckWrongIds = ref<string[]>([]);

const form = reactive({
  chapterIds: [] as string[],
  difficulty: 'balanced',
  questionCount: 10,
  weakPointWeighted: true,
  qrMode: 'lan_web',
  title: '',
});

const unitChapters = computed(() => {
  const units = app.chapters.filter((c) => c.level === 'unit');
  return units.length ? units : app.chapters;
});
const coveredUnitIdSet = computed(() => {
  const s = new Set<string>();
  for (const ex of exams.value) {
    if (Array.isArray(ex?.chapter_ids) && ex.chapter_ids.length === 1) {
      s.add(ex.chapter_ids[0]);
    }
  }
  return s;
});
const missingUnitCount = computed(
  () => unitChapters.value.filter((u) => !coveredUnitIdSet.value.has(u.id)).length
);

function fmtScore(val: any): string {
  const n = Number(val || 0);
  return Number.isInteger(n) ? String(n) : n.toFixed(1).replace(/\.0$/, '');
}

function parseUtcTs(raw?: string | null): number {
  if (!raw) return 0;
  const iso = raw.includes('T') ? raw : `${raw.replace(' ', 'T')}Z`;
  const t = new Date(iso).getTime();
  return Number.isNaN(t) ? 0 : t;
}

function fmtExamTime(raw?: string | null, full = false): string {
  if (!raw) return '';
  const ts = parseUtcTs(raw);
  if (!ts) return raw;
  const d = new Date(ts);
  const p = (n: number) => String(n).padStart(2, '0');
  const mdhm = `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
  return full ? `${d.getFullYear()}-${mdhm}` : mdhm;
}

const sortedExams = computed(() => {
  const list = [...exams.value];
  const dir = examSortOrder.value === 'desc' ? -1 : 1;
  list.sort((a, b) => (parseUtcTs(a.created_at) - parseUtcTs(b.created_at)) * dir);
  return list;
});

const examSections = computed(() => {
  const ex = activeExam.value;
  if (!ex) return [];
  if (Array.isArray(ex.sections) && ex.sections.length > 0) {
    return ex.sections;
  }
  const qs = Array.isArray(ex.questions) ? ex.questions : [];
  const groups: Array<{ index: number; short_title: string; title: string; summary: string; questions: any[] }> = [];
  for (const q of qs) {
    const raw = String(q.section_title || '一、综合题');
    if (!groups.length || groups[groups.length - 1].title !== raw) {
      groups.push({ index: groups.length + 1, short_title: raw, title: raw, summary: '', questions: [q] });
    } else {
      groups[groups.length - 1].questions.push(q);
    }
  }
  for (const g of groups) {
    g.questions.sort((a, b) => Number(a.question_no || 0) - Number(b.question_no || 0));
    const sub = g.questions.reduce((acc, q) => acc + Number(q.score || 0), 0);
    g.summary = `共 ${g.questions.length} 题，共 ${fmtScore(sub)} 分`;
  }
  return groups;
});

const examFigureCount = computed(() => {
  const qs = activeExam.value?.questions || [];
  return qs.filter((q: any) => String(q?.svg_content || '').trim().length > 0).length;
});

function toggleRedrawBox(qid: string) {
  openRedrawKey.value = openRedrawKey.value === qid ? '' : qid;
}

async function doRepairFigures() {
  if (!activeExam.value?.id) return;
  repairingFigures.value = true;
  errorMsg.value = '';
  toastMsg.value = '';
  figureReport.value = null;
  try {
    const res = await api.repairExamFigures(activeExam.value.id);
    activeExam.value = res.exam;
    figureReport.value = res.report || res.exam?.latest_figure_report || null;
    figureReportCollapsed.value = true;
    const checked = figureReport.value?.checked_count ?? examFigureCount.value;
    toastMsg.value =
      res.repaired_count > 0
        ? `视觉检测完成：共核验 ${checked} 张插图，已自动修复 ${res.repaired_count} 张！`
        : `视觉检测完成：共核验 ${checked} 张插图，全部图文一致无需修改。`;
  } catch (e: any) {
    errorMsg.value = e.message;
  } finally {
    repairingFigures.value = false;
  }
}

async function doRedrawQuestion(questionId: string, userHint: string) {
  if (!activeExam.value?.id) return;
  redrawingKey.value = questionId;
  errorMsg.value = '';
  toastMsg.value = '';
  try {
    const res = await api.redrawExamQuestionFigure(activeExam.value.id, questionId, userHint);
    activeExam.value = res.exam;
    figureReport.value = res.report || res.exam?.latest_figure_report || null;
    figureReportCollapsed.value = true;
    openRedrawKey.value = '';
    toastMsg.value = res.report?.issues || '已完成该题插图定向重绘并通过视觉复核！';
  } catch (e: any) {
    errorMsg.value = e.message;
  } finally {
    redrawingKey.value = '';
  }
}

async function onRedrawFromReport(item: any, hint: string) {
  if (!item?.id) return;
  reportRedrawingKey.value = item._key || item.id;
  try {
    await doRedrawQuestion(item.id, hint);
  } finally {
    reportRedrawingKey.value = '';
  }
}

function scopeLabel(ex: any) {
  const cnt = Array.isArray(ex?.chapter_ids) ? ex.chapter_ids.length : 0;
  if (cnt === 1) return '单单元专项卷';
  if (cnt > 1 && unitChapters.value.length > 1 && cnt >= unitChapters.value.length) return `全册综合卷（${cnt}单元）`;
  if (cnt > 1) return `多单元综合卷（${cnt}单元）`;
  return ex?.exam_type === 'final' ? '全册综合卷' : ex?.exam_type === 'unit' ? '单单元专项卷' : '多单元综合卷';
}

function pickRange(kind: 'first' | 'first_half' | 'second_half' | 'all' | 'clear') {
  const units = unitChapters.value;
  const half = Math.max(1, Math.ceil(units.length / 2));
  if (kind === 'first') {
    form.chapterIds = units.slice(0, 1).map((u) => u.id);
    form.questionCount = 10;
  } else if (kind === 'first_half') {
    form.chapterIds = units.slice(0, half).map((u) => u.id);
    form.questionCount = Math.min(18, Math.max(10, 8 + form.chapterIds.length * 2));
  } else if (kind === 'second_half') {
    form.chapterIds = units.slice(half).map((u) => u.id);
    if (form.chapterIds.length === 0) form.chapterIds = units.map((u) => u.id);
    form.questionCount = Math.min(18, Math.max(10, 8 + form.chapterIds.length * 2));
  } else if (kind === 'all') {
    form.chapterIds = units.map((u) => u.id);
    form.questionCount = 16;
  } else {
    form.chapterIds = [];
  }
}

async function loadExams() {
  if (!app.activeStudentId) return;
  try {
    const qExamId = typeof route.query.exam_id === 'string' ? route.query.exam_id : '';
    const res = await api.listExams(app.activeStudentId, app.activeTextbookId || undefined);
    exams.value = res.items || [];
    if (qExamId && exams.value.some((e) => e.id === qExamId)) {
      await openExam(qExamId);
    } else if (qExamId) {
      await openExam(qExamId);
    } else if (exams.value.length > 0 && (!activeExam.value || !exams.value.some((e) => e.id === activeExam.value.id))) {
      await openExam(exams.value[0].id);
    } else if (exams.value.length === 0) {
      activeExam.value = null;
    }
  } catch (e: any) {
    errorMsg.value = e.message;
  }
}

async function openExam(examId: string) {
  errorMsg.value = '';
  photoCheckResult.value = null;
  openRedrawKey.value = '';
  try {
    const res = await api.getExam(examId);
    activeExam.value = res.exam;
    figureReport.value = res.exam?.latest_figure_report || null;
    figureReportCollapsed.value = true;
  } catch (e: any) {
    errorMsg.value = e.message;
  }
}

async function doGenerate() {
  if (!app.activeStudentId || !app.activeTextbookId || form.chapterIds.length === 0) return;
  generating.value = true;
  errorMsg.value = '';
  toastMsg.value = '';
  photoCheckResult.value = null;
  try {
    const inferredType =
      form.chapterIds.length <= 1
        ? 'unit'
        : form.chapterIds.length >= unitChapters.value.length && unitChapters.value.length > 1
          ? 'final'
          : 'monthly';
    const res = await api.generateExam({
      student_id: app.activeStudentId,
      textbook_id: app.activeTextbookId,
      exam_type: inferredType,
      chapter_ids: form.chapterIds,
      title: form.title,
      difficulty: form.difficulty,
      question_count: form.questionCount,
      weak_point_weighted: form.weakPointWeighted,
      qr_mode: form.qrMode,
    });
    activeExam.value = res.exam;
    form.title = '';
    toastMsg.value = '新试卷已生成，可直接打印或拍照对照答案！';
    await loadExams();
  } catch (e: any) {
    errorMsg.value = e.message;
  } finally {
    generating.value = false;
  }
}

async function doBackfillUnits() {
  if (!app.activeStudentId || !app.activeTextbookId || missingUnitCount.value === 0) return;
  backfilling.value = true;
  errorMsg.value = '';
  toastMsg.value = '';
  try {
    const res = await api.backfillExams({
      student_id: app.activeStudentId,
      textbook_id: app.activeTextbookId,
      difficulty: form.difficulty,
      question_count: form.questionCount || 10,
      weak_point_weighted: form.weakPointWeighted,
      qr_mode: form.qrMode,
      concurrency: Math.min(3, Math.max(1, app.pipelineConcurrency || 3)),
    });
    await loadExams();
    if (res.exams?.length) {
      activeExam.value = res.exams[0];
    }
    if (res.failed_count > 0) {
      errorMsg.value = `已补跑 ${res.created_count} 份单元卷，另有 ${res.failed_count} 个单元失败：${(res.errors || []).join('；')}`;
    } else if (res.created_count > 0) {
      toastMsg.value = `一键补跑完成：新增 ${res.created_count} 份单元测验（跳过已有 ${res.existing_count} 单元）！`;
    } else {
      toastMsg.value = '全书各单元均已有测验卷，无需补跑！';
    }
  } catch (e: any) {
    errorMsg.value = e.message;
  } finally {
    backfilling.value = false;
  }
}

async function onPhotoCheckFile(e: Event) {
  if (!activeExam.value) return;
  const input = e.target as HTMLInputElement;
  const file = input.files?.[0];
  input.value = '';
  if (!file) return;
  photoChecking.value = true;
  errorMsg.value = '';
  toastMsg.value = '';
  try {
    const res = await api.photoCheckExam(activeExam.value.id, file, file.name, false);
    photoCheckResult.value = res;
    selectedCheckWrongIds.value = (res.items || []).filter((x: any) => !x.is_correct).map((x: any) => x.question_id);
    toastMsg.value = `拍照核对完成：共核对 ${res.checked_count} 题，对 ${res.correct_count} 题，错 ${res.wrong_count} 题！`;
  } catch (err: any) {
    errorMsg.value = err.message;
  } finally {
    photoChecking.value = false;
  }
}

async function syncCheckedWrongs() {
  if (!activeExam.value || !photoCheckResult.value || selectedCheckWrongIds.value.length === 0) return;
  batchMarking.value = true;
  errorMsg.value = '';
  try {
    const items = (photoCheckResult.value.items || [])
      .filter((it: any) => selectedCheckWrongIds.value.includes(it.question_id))
      .map((it: any) => ({
        question_id: it.question_id,
        student_answer_md: it.student_answer_md || '',
        error_reason: it.error_reason || '概念不清',
      }));
    const res = await api.batchMarkExamWrong(activeExam.value.id, items);
    activeExam.value = res.exam;
    toastMsg.value = `已将 ${res.marked_count} 道错题同步标记到本试卷并纳入 FSRS 错题掌握算法！`;
    await app.refreshDueCount();
    await loadExams();
  } catch (err: any) {
    errorMsg.value = err.message;
  } finally {
    batchMarking.value = false;
  }
}

async function changeQrMode(mode: string) {
  if (!activeExam.value) return;
  try {
    const res = await api.updateExamQrMode(activeExam.value.id, mode);
    activeExam.value = res.exam;
  } catch (e: any) {
    errorMsg.value = e.message;
  }
}

async function onUploadFigure(questionId: string, e: Event) {
  if (!activeExam.value) return;
  const file = (e.target as HTMLInputElement).files?.[0];
  if (!file) return;
  try {
    const res = await api.uploadExamFigure(activeExam.value.id, questionId, file);
    activeExam.value = res.exam;
  } catch (err: any) {
    errorMsg.value = err.message;
  }
}

async function toggleWrong(q: any) {
  if (!activeExam.value) return;
  errorMsg.value = '';
  try {
    const res = await api.markExamWrong(activeExam.value.id, q.id, {
      is_wrong: !q.is_marked_wrong,
      error_reason: '概念不清',
    });
    activeExam.value = res.exam;
    toastMsg.value = !q.is_marked_wrong
      ? `第 ${q.question_no} 题已同步收入错题本，FSRS 掌握算法已更新！`
      : `已取消第 ${q.question_no} 题的试卷标错标记`;
    await app.refreshDueCount();
    await loadExams();
  } catch (e: any) {
    errorMsg.value = e.message;
  }
}

async function removeExam(examId: string) {
  await api.deleteExam(examId);
  activeExam.value = null;
  await loadExams();
}

function printPage() {
  window.print();
}

async function exportExamPdf(variant: 'student' | 'answer') {
  if (!activeExam.value) return;
  errorMsg.value = '';
  try {
    const url =
      variant === 'student'
        ? `/api/exams/${activeExam.value.id}/pdf?variant=student&qr_mode=${activeExam.value.qr_mode}`
        : `/api/exams/${activeExam.value.id}/pdf?variant=answer`;
    const suffix = variant === 'student' ? '学生测试卷' : '答案解析卷';
    await downloadPdfGet(url, `${activeExam.value.title}_${suffix}.pdf`);
  } catch (e: any) {
    errorMsg.value = e.message;
  }
}

watch(
  () => [app.activeStudentId, app.activeTextbookId, app.chapters.length],
  () => {
    if (!form.chapterIds.some((id) => unitChapters.value.some((u) => u.id === id))) {
      pickRange('first');
    }
    void loadExams();
  },
  { immediate: true }
);
</script>

<style scoped>
.form-stack {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.f-label {
  font-size: 12.5px;
  font-weight: 700;
  color: #334155;
}
.quick-range-row {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
}
.photo-check-box {
  background: #f0fdf4;
  border: 1px solid #86efac;
  border-radius: 10px;
  padding: 12px 14px;
  margin-bottom: 14px;
}
.check-grid {
  display: grid;
  grid-template-columns: 180px 1fr;
  gap: 12px;
  align-items: start;
}
.check-items {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.check-row {
  background: #ffffff;
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 7px 10px;
}
.check-row.wrong {
  border-color: #fca5a5;
  background: #fff5f5;
}
.ch-check-list {
  max-height: 150px;
  overflow-y: auto;
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 8px;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.ch-check {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12.5px;
  cursor: pointer;
}
.exam-list {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.action-bar {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
.sections-wrap {
  display: flex;
  flex-direction: column;
  gap: 18px;
}
.exam-section-block {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.exam-section-head {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  padding: 8px 12px;
  background: #f1f5f9;
  border-left: 4px solid var(--primary);
  border-radius: 6px;
}
.exam-section-title {
  margin: 0;
  font-size: 15px;
  font-weight: 700;
  color: #0f172a;
}
.exam-section-meta {
  font-size: 12.5px;
  font-weight: 600;
  color: #1d4ed8;
}
.questions-wrap {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.q-head-left {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}
.q-num {
  font-size: 15px;
  color: #0f172a;
}
.q-score-pill {
  display: inline-block;
  font-size: 12px;
  font-weight: 700;
  padding: 1px 8px;
  border-radius: 999px;
  background: #eff6ff;
  color: #1d4ed8;
  border: 1px solid #bfdbfe;
}
.q-card {
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 14px 16px;
  background: #ffffff;
}
.q-card.wrong {
  border-color: #fca5a5;
  background: #fffafb;
}
.q-head {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  margin-bottom: 8px;
}
.opt-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 6px 16px;
  margin-top: 8px;
  padding-left: 8px;
}
.q-fig {
  margin: 10px 0;
  padding: 8px;
  text-align: center;
  background: #f8fafc;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
}
.q-fig :deep(svg) {
  max-width: 440px;
  width: 100%;
  height: auto;
  display: inline-block;
}
.q-img {
  max-width: 320px;
  max-height: 220px;
  border-radius: 6px;
  border: 1px solid var(--border);
}
.answer-panel {
  margin-top: 10px;
  padding: 10px 12px;
  background: var(--success-soft);
  border-left: 3px solid var(--success);
  border-radius: 6px;
}
</style>
