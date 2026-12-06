<template>
  <div class="page-wrap">
    <!-- 顶部掌握度总览 KPI -->
    <div class="grid-4 no-print" style="margin-bottom:16px;">
      <div class="card kpi-card">
        <div class="muted">今日到期复习</div>
        <div class="kpi-val" style="color:var(--danger);">{{ overview.due_count }}</div>
        <div class="muted">按 FSRS 动态遗忘曲线推送</div>
      </div>
      <div class="card kpi-card">
        <div class="muted">待变式过关验证</div>
        <div class="kpi-val" style="color:var(--warn);">{{ overview.variant_check_count }}</div>
        <div class="muted">AI 同类变式防“背答案”</div>
      </div>
      <div class="card kpi-card">
        <div class="muted">已真正掌握</div>
        <div class="kpi-val" style="color:var(--success);">{{ overview.mastered_count }} / {{ overview.total_mistakes }}</div>
        <div class="muted">通过变式验证晋升已掌握</div>
      </div>
      <div class="card kpi-card">
        <div class="muted">知识点综合掌握度</div>
        <div class="kpi-val" style="color:var(--primary);">{{ overview.average_mastery }}%</div>
        <div class="muted">自动反哺难点提高与组卷</div>
      </div>
    </div>

    <div v-if="errorMsg" class="alert alert-error no-print">{{ errorMsg }}</div>
    <div v-if="toastMsg" class="alert alert-success no-print">{{ toastMsg }}</div>

    <!-- 知识点 0-100% 掌握度热力分布 -->
    <div v-if="overview.knowledge_points?.length" class="card no-print" style="margin-bottom:16px;">
      <div class="card-header">
        <div>
          <h3 class="card-title">📊 知识点掌握度分布（点击可按知识点筛选错题）</h3>
          <div class="muted">低于 60% 将自动标记为薄弱点，在「难点提高」与「试卷组卷」中自动加权强化</div>
        </div>
        <button v-if="filterKp" type="button" class="btn btn-sm" @click="filterKp = ''; loadData()">清除筛选</button>
      </div>
      <div class="kp-grid">
        <button
          v-for="kp in overview.knowledge_points"
          :key="kp.id"
          type="button"
          class="kp-tile"
          :class="{ active: filterKp === kp.knowledge_point }"
          @click="toggleKpFilter(kp.knowledge_point)"
        >
          <div class="kp-top">
            <strong>{{ kp.knowledge_point }}</strong>
            <span class="kp-score" :style="{ color: scoreColor(kp.mastery_score) }">{{ kp.mastery_score }}%</span>
          </div>
          <div class="progress-track">
            <div class="progress-fill" :style="{ width: `${kp.mastery_score}%`, background: scoreColor(kp.mastery_score) }"></div>
          </div>
          <div class="muted" style="font-size:11.5px;">
            错题 {{ kp.mistake_count }} · 已掌握 {{ kp.mastered_count }}
          </div>
        </button>
      </div>
    </div>

    <!-- 操作栏 + Tab 切换 -->
    <div class="card">
      <div class="card-header no-print">
        <div class="tab-bar">
          <button type="button" class="btn btn-sm" :class="{ 'btn-primary': activeTab === 'review' }" @click="activeTab = 'review'">
            🧠 智能复习闯关（{{ dueItems.length }}）
          </button>
          <button type="button" class="btn btn-sm" :class="{ 'btn-primary': activeTab === 'all' }" @click="activeTab = 'all'">
            📋 全部错题库（{{ mistakes.length }}）
          </button>
          <button type="button" class="btn btn-sm" :class="{ 'btn-primary': activeTab === 'manual' }" @click="activeTab = 'manual'">
            ➕ 手动录错题
          </button>
        </div>

        <div style="display:flex;flex-wrap:wrap;gap:8px;">
          <button type="button" class="btn btn-sm" @click="app.photoModalOpen = true">📷 拍错题 · 多方法精讲</button>
          <button type="button" class="btn btn-sm" @click="printPage">🖨️ 打印错题巩固卷</button>
          <button type="button" class="btn btn-primary btn-sm" :disabled="exporting || mistakes.length === 0" @click="exportSheet(false)">
            {{ exporting ? '生成 PDF 中...' : '📄 导出错题巩固卷 PDF（含二维码）' }}
          </button>
          <button type="button" class="btn btn-sm" :disabled="exporting || mistakes.length === 0" @click="exportSheet(true)">
            📄 导出含解析 PDF
          </button>
        </div>
      </div>

      <!-- Tab 1: FSRS 复习队列 + AI 变式验证门禁 -->
      <div v-if="activeTab === 'review'" class="no-print">
        <div v-if="dueItems.length === 0" class="empty-state">
          <h3>🎉 今日到期错题已全部清零！</h3>
          <p>可以在「试卷组卷」标错或通过「拍照讲解」收录新错题，系统会按 FSRS 遗忘曲线自动排期复习。</p>
        </div>

        <div v-else-if="currentReviewItem" class="review-stage">
          <div class="review-meta">
            <span class="badge">{{ currentReviewItem.knowledge_point }}</span>
            <span class="badge" :class="stateBadgeClass(currentReviewItem.state)">
              {{ stateLabel(currentReviewItem.state) }}
            </span>
            <span class="muted">
              记忆保持率 {{ Math.round((currentReviewItem.retrievability || 0) * 100) }}% · 稳定性 {{ currentReviewItem.fsrs_stability }}天 · 难度 {{ currentReviewItem.fsrs_difficulty }}
            </span>
            <span class="muted" style="margin-left:auto;">
              第 {{ reviewIndex + 1 }} / {{ dueItems.length }} 题
            </span>
          </div>

          <!-- 如果处于变式验证门禁，优先引导 AI 同类变式题验证 -->
          <div v-if="currentReviewItem.state === 'variant_check'" class="variant-banner">
            <div>
              <strong>🎯 已进入「防背答案」变式过关验证阶段！</strong>
              <div class="muted">原题你已经很熟了，做对一道同知识点不同条件的新变式题即可正式晋升「已掌握」。</div>
            </div>
            <button
              type="button"
              class="btn btn-primary btn-sm"
              :disabled="loadingVariant"
              @click="ensureVariant(currentReviewItem.id, Boolean(currentReviewItem.pending_variant))"
            >
              {{ loadingVariant ? 'AI 出变式题中...' : currentReviewItem.pending_variant ? '换一道新变式题' : '✨ 生成 AI 同类变式题' }}
            </button>
          </div>

          <!-- 变式检验卡片 -->
          <div v-if="currentReviewItem.state === 'variant_check' && currentReviewItem.pending_variant" class="review-card variant-card">
            <div class="muted" style="margin-bottom:6px;">
              变式说明：{{ currentReviewItem.pending_variant.variation_note }}
            </div>
            <MarkdownMath :content="currentReviewItem.pending_variant.stem_md" />
            <div v-if="currentReviewItem.pending_variant.svg_content" class="svg-fig" v-html="currentReviewItem.pending_variant.svg_content"></div>
            <div v-if="currentReviewItem.pending_variant.options?.length" class="opt-grid">
              <div v-for="(opt, i) in currentReviewItem.pending_variant.options" :key="i" class="opt-box">
                <MarkdownMath :content="opt" />
              </div>
            </div>

            <div style="margin-top:14px;">
              <button v-if="!revealAnswer" type="button" class="btn btn-primary" @click="revealAnswer = true">
                我做完了，核对变式题答案与解析
              </button>
              <template v-else>
                <div class="ans-box">
                  <div><strong>变式题答案：</strong><MarkdownMath :content="currentReviewItem.pending_variant.answer_md" /></div>
                  <div style="margin-top:6px;"><strong>解析：</strong><MarkdownMath :content="currentReviewItem.pending_variant.analysis_md" /></div>
                </div>
                <div class="rating-row">
                  <button type="button" class="btn btn-danger" @click="submitRating(1, 'variant')">1. 变式没做对（退回巩固）</button>
                  <button type="button" class="btn btn-warn" @click="submitRating(2, 'variant')">2. 勉强做对（保留复习）</button>
                  <button type="button" class="btn btn-success" @click="submitRating(3, 'variant')">3. 顺利通过 → 晋升已掌握！</button>
                  <button type="button" class="btn btn-primary" @click="submitRating(4, 'variant')">4. 举一反三秒杀 → 已掌握！</button>
                </div>
              </template>
            </div>
          </div>

          <!-- 原题复习卡片 -->
          <div v-else class="review-card">
            <div class="muted" style="margin-bottom:6px;">
              原错因：{{ currentReviewItem.error_reason }}
              <span v-if="currentReviewItem.student_answer_md"> · 当时误答：{{ currentReviewItem.student_answer_md }}</span>
            </div>
            <MarkdownMath :content="currentReviewItem.stem_md" />
            <div v-if="currentReviewItem.svg_content" class="svg-fig" v-html="currentReviewItem.svg_content"></div>
            <div v-if="currentReviewItem.image_path" class="svg-fig">
              <RemoteImage :src="currentReviewItem.image_path" alt="错题原图" img-class="mistake-img" />
            </div>
            <div v-if="currentReviewItem.options?.length" class="opt-grid">
              <div v-for="(opt, i) in currentReviewItem.options" :key="i" class="opt-box">
                <MarkdownMath :content="opt" />
              </div>
            </div>

            <div style="margin-top:14px;">
              <button v-if="!revealAnswer" type="button" class="btn btn-primary" @click="revealAnswer = true">
                展开参考答案与解析
              </button>
              <template v-else>
                <div class="ans-box">
                  <div><strong>标准答案：</strong><MarkdownMath :content="currentReviewItem.correct_answer_md" /></div>
                  <div style="margin-top:6px;"><strong>详细解析：</strong><MarkdownMath :content="currentReviewItem.analysis_md" /></div>
                </div>
                <div class="rating-row">
                  <button type="button" class="btn btn-danger" @click="submitRating(1, 'original')">1. 还是不会/做错</button>
                  <button type="button" class="btn btn-warn" @click="submitRating(2, 'original')">2. 有点模糊</button>
                  <button type="button" class="btn btn-success" @click="submitRating(3, 'original')">3. 顺利做对</button>
                  <button type="button" class="btn btn-primary" @click="submitRating(4, 'original')">4. 非常轻松</button>
                </div>
              </template>
            </div>
          </div>
        </div>
      </div>

      <!-- Tab 2: 全部错题列表（也是打印巩固卷区域） -->
      <div v-if="activeTab === 'all'">
        <div v-if="mistakes.length === 0" class="empty-state">
          <h3>暂无错题记录</h3>
        </div>
        <div v-else class="mistake-list">
          <div v-for="(m, idx) in mistakes" :key="m.id" class="m-item">
            <div class="m-head">
              <div>
                <strong>{{ idx + 1 }}.</strong>
                <span class="badge" style="margin-left:6px;">{{ m.knowledge_point }}</span>
                <span class="badge" :class="stateBadgeClass(m.state)" style="margin-left:6px;">{{ stateLabel(m.state) }}</span>
                <span class="muted" style="margin-left:8px;">错因：{{ m.error_reason }} · 下次复习：{{ m.next_review_at?.slice(0, 16) }}</span>
              </div>
              <div class="no-print" style="display:flex;gap:6px;">
                <button type="button" class="btn btn-sm" @click="jumpToReview(m)">立即复习</button>
                <button type="button" class="btn btn-danger btn-sm" @click="removeMistake(m.id)">删除</button>
              </div>
            </div>
            <MarkdownMath :content="m.stem_md" />
            <div v-if="m.image_path" style="margin-top:6px;">
              <RemoteImage :src="m.image_path" alt="错题原图" img-class="mistake-img" />
            </div>
            <div v-if="m.correct_answer_md" class="muted" style="margin-top:6px;">
              <strong>参考答案：</strong>{{ m.correct_answer_md }}
            </div>
          </div>
        </div>
      </div>

      <!-- Tab 3: 手动录入错题 -->
      <div v-if="activeTab === 'manual'" class="no-print">
        <div class="manual-form">
          <div class="grid-2">
            <div>
              <label class="f-label">所属知识点标签</label>
              <input v-model="manualForm.knowledge_point" class="input" placeholder="例如：一元二次方程求根公式" />
            </div>
            <div>
              <label class="f-label">错误原因</label>
              <select v-model="manualForm.error_reason" class="select">
                <option value="概念不清">概念不清</option>
                <option value="计算失误">计算失误</option>
                <option value="审题偏差">审题偏差</option>
                <option value="思路卡壳">思路卡壳</option>
                <option value="步骤遗漏">步骤遗漏</option>
              </select>
            </div>
          </div>
          <div>
            <label class="f-label">错题题干（支持 LaTeX 如 $x^2 - 4 = 0$）</label>
            <textarea v-model="manualForm.stem_md" class="textarea" rows="3"></textarea>
          </div>
          <div class="grid-2">
            <div>
              <label class="f-label">正确答案</label>
              <input v-model="manualForm.correct_answer_md" class="input" />
            </div>
            <div>
              <label class="f-label">我的错误答案</label>
              <input v-model="manualForm.student_answer_md" class="input" />
            </div>
          </div>
          <div>
            <label class="f-label">解析与反思</label>
            <textarea v-model="manualForm.analysis_md" class="textarea" rows="2"></textarea>
          </div>
          <div>
            <button type="button" class="btn btn-primary" @click="submitManual">保存至错题本</button>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue';
import { api, downloadPdfPost } from '@/api/client';
import { useAppStore } from '@/stores/app';
import MarkdownMath from '@/components/MarkdownMath.vue';
import RemoteImage from '@/components/RemoteImage.vue';

const app = useAppStore();
const activeTab = ref<'review' | 'all' | 'manual'>('review');
const mistakes = ref<any[]>([]);
const overview = ref<any>({
  total_mistakes: 0,
  due_count: 0,
  variant_check_count: 0,
  mastered_count: 0,
  average_mastery: 100,
  knowledge_points: [],
});
const filterKp = ref('');
const reviewIndex = ref(0);
const revealAnswer = ref(false);
const loadingVariant = ref(false);
const exporting = ref(false);
const errorMsg = ref('');
const toastMsg = ref('');

const manualForm = reactive({
  knowledge_point: '',
  error_reason: '概念不清',
  stem_md: '',
  correct_answer_md: '',
  student_answer_md: '',
  analysis_md: '',
});

const dueItems = computed(() => mistakes.value.filter((m) => m.is_due));
const currentReviewItem = computed(() => dueItems.value[reviewIndex.value] || dueItems.value[0] || null);

function scoreColor(score: number) {
  if (score < 55) return '#dc2626';
  if (score < 80) return '#d97706';
  return '#059669';
}

function stateLabel(st: string) {
  return (
    {
      new: '新错题',
      learning: '强化巩固中',
      review: '间隔复习中',
      variant_check: '待变式检验',
      mastered: '已掌握',
    }[st] || st
  );
}

function stateBadgeClass(st: string) {
  if (st === 'mastered') return 'badge-success';
  if (st === 'variant_check') return 'badge-warn';
  if (st === 'new' || st === 'learning') return 'badge-danger';
  return '';
}

async function loadData() {
  if (!app.activeStudentId) return;
  errorMsg.value = '';
  try {
    const [ov, list] = await Promise.all([
      api.getMistakesOverview(app.activeStudentId, app.activeTextbookId || undefined),
      api.listMistakes({
        student_id: app.activeStudentId,
        textbook_id: app.activeTextbookId || undefined,
        knowledge_point: filterKp.value || undefined,
      }),
    ]);
    overview.value = ov;
    mistakes.value = list.items || [];
    if (reviewIndex.value >= dueItems.value.length) reviewIndex.value = 0;
    await app.refreshDueCount();
  } catch (e: any) {
    errorMsg.value = e.message;
  }
}

function toggleKpFilter(kp: string) {
  filterKp.value = filterKp.value === kp ? '' : kp;
  void loadData();
}

async function ensureVariant(mistakeId: string, force: boolean) {
  loadingVariant.value = true;
  errorMsg.value = '';
  try {
    await api.generateMistakeVariant(mistakeId, force);
    revealAnswer.value = false;
    await loadData();
  } catch (e: any) {
    errorMsg.value = e.message;
  } finally {
    loadingVariant.value = false;
  }
}

async function submitRating(rating: number, reviewMode: 'original' | 'variant') {
  const item = currentReviewItem.value;
  if (!item) return;
  errorMsg.value = '';
  toastMsg.value = '';
  try {
    const res = await api.reviewMistake(item.id, { rating, review_mode: reviewMode });
    revealAnswer.value = false;
    const sch = res.schedule;
    if (sch.requires_variant_check) {
      toastMsg.value = '原题表现优秀！已进入「AI 同类变式题过关验证」阶段，验证通过即正式掌握！';
      await loadData();
      // 自动尝试拉起变式题生成
      await ensureVariant(item.id, false);
    } else if (sch.state === 'mastered') {
      toastMsg.value = `🎉 恭喜通过变式检验！「${item.knowledge_point}」已晋升为已掌握（掌握度更新为 ${res.knowledge_mastery.mastery_score}%）`;
      await loadData();
    } else {
      toastMsg.value = `已按 FSRS 算法更新复习排期：下次复习间隔约 ${sch.interval_days} 天（掌握度 ${res.knowledge_mastery.mastery_score}%）`;
      await loadData();
    }
  } catch (e: any) {
    errorMsg.value = e.message;
  }
}

function jumpToReview(m: any) {
  const idx = dueItems.value.findIndex((x) => x.id === m.id);
  if (idx >= 0) {
    reviewIndex.value = idx;
    activeTab.value = 'review';
    revealAnswer.value = false;
  } else {
    toastMsg.value = '该错题当前尚未到期，若需检验可在下次复习日期重练或导出巩固卷。';
  }
}

async function removeMistake(id: string) {
  await api.deleteMistake(id);
  await loadData();
}

async function submitManual() {
  if (!manualForm.stem_md.trim()) {
    errorMsg.value = '请输入错题题干';
    return;
  }
  errorMsg.value = '';
  try {
    await api.createMistake({
      student_id: app.activeStudentId,
      textbook_id: app.activeTextbookId || null,
      chapter_id: app.activeChapterId || null,
      ...manualForm,
    });
    manualForm.stem_md = '';
    manualForm.correct_answer_md = '';
    manualForm.student_answer_md = '';
    manualForm.analysis_md = '';
    toastMsg.value = '错题已收录并纳入 FSRS 复习队列！';
    activeTab.value = 'review';
    await loadData();
  } catch (e: any) {
    errorMsg.value = e.message;
  }
}

async function exportSheet(includeAnswers: boolean) {
  exporting.value = true;
  errorMsg.value = '';
  try {
    const ids = mistakes.value.map((m) => m.id);
    await downloadPdfPost(
      '/api/mistakes/export-pdf',
      {
        student_id: app.activeStudentId,
        mistake_ids: ids,
        title: filterKp.value ? `${filterKp.value}_错题巩固卷` : '个人错题巩固重做卷',
        include_answers: includeAnswers,
      },
      includeAnswers ? '错题巩固卷_含解析.pdf' : '错题巩固卷.pdf'
    );
  } catch (e: any) {
    errorMsg.value = e.message;
  } finally {
    exporting.value = false;
  }
}

function printPage() {
  activeTab.value = 'all';
  setTimeout(() => window.print(), 100);
}

watch(
  () => [app.activeStudentId, app.activeTextbookId],
  () => void loadData(),
  { immediate: true }
);
</script>

<style scoped>
.kpi-card {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.kpi-val {
  font-size: 26px;
  font-weight: 800;
  line-height: 1.2;
}
.kp-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(210px, 1fr));
  gap: 10px;
}
.kp-tile {
  text-align: left;
  padding: 10px 12px;
  border-radius: 10px;
  border: 1px solid var(--border);
  background: #ffffff;
  cursor: pointer;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.kp-tile.active {
  border-color: var(--primary);
  background: var(--primary-soft);
}
.kp-top {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  font-size: 13px;
}
.kp-score {
  font-weight: 800;
}
.progress-track {
  height: 6px;
  background: #e2e8f0;
  border-radius: 999px;
  overflow: hidden;
}
.progress-fill {
  height: 100%;
  border-radius: 999px;
}
.tab-bar {
  display: flex;
  gap: 6px;
}
.review-stage {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.review-meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}
.variant-banner {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  padding: 12px 14px;
  background: var(--warn-soft);
  border: 1px solid #fcd34d;
  border-radius: 10px;
}
.review-card {
  border: 1px solid var(--border);
  border-radius: 12px;
  padding: 18px;
  background: #ffffff;
}
.variant-card {
  border-color: #818cf8;
  background: #fafaff;
}
.opt-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 8px;
  margin-top: 10px;
}
.opt-box {
  padding: 8px 10px;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: #f8fafc;
}
.ans-box {
  padding: 12px 14px;
  background: var(--success-soft);
  border-left: 3.5px solid var(--success);
  border-radius: 8px;
  margin-bottom: 12px;
}
.rating-row {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
.svg-fig {
  margin: 10px 0;
  text-align: center;
}
.svg-fig :deep(svg) {
  max-width: 300px;
  height: auto;
}
.mistake-img {
  max-width: 320px;
  max-height: 220px;
  border-radius: 8px;
  border: 1px solid var(--border);
}
.mistake-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.m-item {
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 12px 14px;
}
.m-head {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  margin-bottom: 8px;
}
.manual-form {
  display: flex;
  flex-direction: column;
  gap: 12px;
  max-width: 780px;
}
.f-label {
  display: block;
  font-size: 12.5px;
  font-weight: 700;
  margin-bottom: 4px;
}
</style>
