<template>
  <div class="page-wrap">
    <div v-if="!app.activeTextbookId" class="card empty-state">
      <h3>🚀 请先在「系统设置 · 教材书架」添加教材</h3>
      <RouterLink to="/settings" class="btn btn-primary">前往教材书架</RouterLink>
    </div>

    <div v-else class="split-layout">
      <div class="mobile-chapter-picker no-print">
        <button type="button" class="btn btn-sm" style="white-space:nowrap;" @click="drawerOpen = true">📑 目录</button>
        <select class="select" :value="app.activeChapterId" @change="(e) => chooseChapter((e.target as HTMLSelectElement).value)">
          <option v-for="ch in app.chapters" :key="ch.id" :value="ch.id">
            {{ ch.level === 'section' ? '　└ ' : '' }}{{ ch.title }} (P{{ ch.start_page }}-{{ ch.end_page }})
          </option>
        </select>
      </div>

      <div v-if="drawerOpen" class="drawer-backdrop no-print" @click.self="drawerOpen = false">
        <div class="drawer-panel">
          <div class="card-header" style="margin-bottom:10px;">
            <h3 class="card-title">选择突破单元（{{ app.chapters.length }}）</h3>
            <button type="button" class="btn btn-sm" @click="drawerOpen = false">关闭</button>
          </div>
          <div class="chapter-tree">
            <button
              v-for="ch in app.chapters"
              :key="ch.id"
              type="button"
              class="chapter-item"
              :class="{ section: ch.level === 'section', active: ch.id === app.activeChapterId }"
              @click="chooseChapter(ch.id); drawerOpen = false"
            >
              <span>{{ ch.title }}</span>
              <span class="badge badge-neutral">P{{ ch.start_page }}-{{ ch.end_page }}</span>
            </button>
          </div>
        </div>
      </div>

      <aside class="card sidebar-panel sidebar-desktop-only no-print">
        <div class="card-header">
          <h3 class="card-title">选择突破单元</h3>
        </div>
        <div class="chapter-tree">
          <button
            v-for="ch in app.chapters"
            :key="ch.id"
            type="button"
            class="chapter-item"
            :class="{ section: ch.level === 'section', active: ch.id === app.activeChapterId }"
            @click="chooseChapter(ch.id)"
          >
            <span>{{ ch.title }}</span>
            <span class="badge badge-neutral">P{{ ch.start_page }}-{{ ch.end_page }}</span>
          </button>
        </div>
      </aside>

      <section>
        <div class="card">
          <div class="card-header">
            <div>
              <h2 class="card-title">{{ guide?.title || currentChapter?.title || '难点提高' }}</h2>
              <div class="muted">
                聚焦高频重难点模型、解题通法、命题陷阱、一题多解与互动变式训练（做错一键入错题本）
              </div>
            </div>
            <div class="action-bar no-print">
              <label class="toggle-weak">
                <input type="checkbox" v-model="targetWeakPoints" />
                <span>结合我的薄弱错题定向强化</span>
              </label>
              <button
                type="button"
                class="btn btn-primary"
                :disabled="loading || !app.activeChapterId"
                @click="generate(Boolean(guide))"
              >
                {{ loading ? 'AI 深度拆解中...' : guide ? '重新生成' : '🔥 生成难点提高方案' }}
              </button>
              <button
                v-if="guide"
                type="button"
                class="btn"
                :disabled="repairingFigures"
                @click="doRepairFigures"
              >
                {{
                  repairingFigures
                    ? '视觉检测修复中...'
                    : `🔍 检测修复插图（${guideFigureCount}图）`
                }}
              </button>
              <button v-if="guide" type="button" class="btn" @click="printPage">🖨️ 打印</button>
              <button v-if="guide" type="button" class="btn" @click="exportPdf">📄 导出 PDF</button>
            </div>
          </div>

          <div v-if="errorMsg" class="alert alert-error no-print">{{ errorMsg }}</div>
          <div v-if="toastMsg" class="alert alert-success no-print">{{ toastMsg }}</div>
          <FigureAuditReport
            v-if="figureReport"
            :report="figureReport"
            :default-collapsed="figureReportCollapsed"
            :allow-item-redraw="true"
            :redrawing-key="reportRedrawingKey"
            @close="figureReport = null"
            @redraw-item="onRedrawFromReport"
          />
          <PipelineBanner :textbook-id="app.activeTextbookId" />

          <div v-if="loading" class="empty-state">
            <h3>AI 正在拆解高频重难点模型与变式训练...</h3>
          </div>

          <div v-else-if="!guide" class="empty-state">
            <h3>尚未生成本单元的难点提高方案</h3>
            <p>勾选「结合我的薄弱错题定向强化」，AI 会优先针对错题本中掌握度最低的知识点设计培优训练。</p>
          </div>

          <div v-else class="bt-body">
            <div v-if="guide.targeted_weak_points" class="alert alert-info">
              🎯 本方案已自动结合当前学生在「错题收集」中的薄弱知识点进行了定向强化！
            </div>

            <!-- 1. 高频重难点模型 -->
            <div v-if="guide.models?.length" class="block">
              <h3 class="sec-h">一、高频重难点模型拆解</h3>
              <div v-for="(m, i) in guide.models" :key="i" class="sub-card">
                <div class="sub-head">
                  <strong>{{ m.title }}</strong>
                  <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap;">
                    <span class="badge">{{ m.knowledge_point }}</span>
                    <span class="badge badge-warn">{{ m.difficulty === 'hard' ? '压轴拔高' : '高频重难' }}</span>
                    <button
                      v-if="m.svg_content"
                      type="button"
                      class="btn btn-sm no-print"
                      :disabled="redrawingKey === `models:${i}`"
                      @click="toggleRedrawBox(`models:${i}`)"
                    >
                      {{ redrawingKey === `models:${i}` ? '重绘中...' : '🎨 重绘此图' }}
                    </button>
                  </div>
                </div>
                <FigureRedrawInline
                  v-if="openRedrawKey === `models:${i}`"
                  :busy="redrawingKey === `models:${i}`"
                  @submit="(hint) => doRedrawFigure('models', i, hint)"
                  @cancel="openRedrawKey = ''"
                />
                <div><strong>题型识别：</strong><MarkdownMath :content="m.pattern_md" /></div>
                <div style="margin-top:6px;"><strong>破题核心：</strong><MarkdownMath :content="m.key_idea_md" /></div>
                <div v-if="m.svg_content" class="svg-fig" v-html="m.svg_content"></div>
              </div>
            </div>

            <!-- 2. 解题通法 -->
            <div v-if="guide.methods?.length" class="block">
              <h3 class="sec-h">二、通用解题通法</h3>
              <div class="grid-2">
                <div v-for="(m, i) in guide.methods" :key="i" class="sub-card">
                  <strong>{{ m.title }}</strong>
                  <div style="margin-top:6px;"><MarkdownMath :content="m.steps_md" /></div>
                  <div v-if="m.applicable_md" class="muted" style="margin-top:6px;">适用：{{ m.applicable_md }}</div>
                </div>
              </div>
            </div>

            <!-- 3. 陷阱清单 -->
            <div v-if="guide.traps?.length" class="block">
              <h3 class="sec-h">三、命题陷阱与防错清单</h3>
              <div v-for="(t, i) in guide.traps" :key="i" class="sub-card">
                <strong>{{ t.title }}</strong>
                <div class="grid-2" style="margin-top:8px;">
                  <div class="trap-box"><strong>⚠️ 常见挖坑：</strong><MarkdownMath :content="t.trap_md" /></div>
                  <div class="avoid-box"><strong>🛡️ 避坑策略：</strong><MarkdownMath :content="t.avoid_md" /></div>
                </div>
              </div>
            </div>

            <!-- 4. 一题多解 -->
            <div v-if="guide.multi_solutions?.length" class="block">
              <h3 class="sec-h">四、经典母题一题多解</h3>
              <div v-for="(ms, i) in guide.multi_solutions" :key="i" class="sub-card">
                <div class="sub-head">
                  <strong>{{ ms.title }}</strong>
                  <button
                    v-if="ms.svg_content"
                    type="button"
                    class="btn btn-sm no-print"
                    :disabled="redrawingKey === `multi_solutions:${i}`"
                    @click="toggleRedrawBox(`multi_solutions:${i}`)"
                  >
                    {{ redrawingKey === `multi_solutions:${i}` ? '重绘中...' : '🎨 重绘此图' }}
                  </button>
                </div>
                <FigureRedrawInline
                  v-if="openRedrawKey === `multi_solutions:${i}`"
                  :busy="redrawingKey === `multi_solutions:${i}`"
                  @submit="(hint) => doRedrawFigure('multi_solutions', i, hint)"
                  @cancel="openRedrawKey = ''"
                />
                <div style="margin:6px 0;"><MarkdownMath :content="ms.problem_md" /></div>
                <div v-if="ms.svg_content" class="svg-fig" v-html="ms.svg_content"></div>
                <div class="grid-2">
                  <div v-for="(s, j) in ms.solutions || []" :key="j" class="sol-card">
                    <span class="badge">{{ s.method_name }}</span>
                    <div style="margin-top:6px;"><MarkdownMath :content="s.solution_md" /></div>
                  </div>
                </div>
              </div>
            </div>

            <!-- 5. 互动式梯度变式练习 -->
            <div v-if="guide.practices?.length" class="block">
              <h3 class="sec-h">五、互动式梯度变式练习（先思考再看解析，做错一键入错题本）</h3>
              <div v-for="(p, idx) in guide.practices" :key="p.id" class="sub-card practice-card">
                <div class="sub-head">
                  <div>
                    <strong>变式题 {{ idx + 1 }}</strong>
                    <span class="badge" style="margin-left:8px;">{{ p.knowledge_point }}</span>
                    <span class="badge badge-warn" style="margin-left:6px;">{{ p.difficulty }}</span>
                  </div>
                  <div class="no-print" style="display:flex;gap:8px;flex-wrap:wrap;">
                    <button
                      v-if="p.svg_content"
                      type="button"
                      class="btn btn-sm"
                      :disabled="redrawingKey === `practices:${idx}`"
                      @click="toggleRedrawBox(`practices:${idx}`)"
                    >
                      {{ redrawingKey === `practices:${idx}` ? '重绘中...' : '🎨 重绘此图' }}
                    </button>
                    <button type="button" class="btn btn-sm" @click="toggleReveal(p.id)">
                      {{ revealedMap[p.id] ? '收起解析' : '查看答案与解析' }}
                    </button>
                    <button
                      type="button"
                      class="btn btn-danger btn-sm"
                      :disabled="sentMap[p.id]"
                      @click="sendToMistakes(p)"
                    >
                      {{ sentMap[p.id] ? '✓ 已收入错题本' : '做错了 → 收入错题本' }}
                    </button>
                  </div>
                </div>

                <FigureRedrawInline
                  v-if="openRedrawKey === `practices:${idx}`"
                  :busy="redrawingKey === `practices:${idx}`"
                  @submit="(hint) => doRedrawFigure('practices', idx, hint)"
                  @cancel="openRedrawKey = ''"
                />

                <MarkdownMath :content="p.stem_md" />
                <div v-if="p.svg_content" class="svg-fig" v-html="p.svg_content"></div>

                <div v-if="p.options?.length" class="opt-grid">
                  <button
                    v-for="(opt, oi) in p.options"
                    :key="oi"
                    type="button"
                    class="opt-btn"
                    :class="{ selected: userChoice[p.id] === opt }"
                    @click="userChoice[p.id] = opt"
                  >
                    <MarkdownMath :content="opt" />
                  </button>
                </div>

                <div v-if="revealedMap[p.id]" class="solution-box">
                  <div><strong>参考答案：</strong><MarkdownMath :content="p.answer_md" /></div>
                  <div style="margin-top:6px;"><strong>分步解析：</strong><MarkdownMath :content="p.analysis_md" /></div>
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
import { RouterLink } from 'vue-router';
import { api, downloadPdfGet } from '@/api/client';
import { useAppStore } from '@/stores/app';
import MarkdownMath from '@/components/MarkdownMath.vue';
import PipelineBanner from '@/components/PipelineBanner.vue';
import FigureAuditReport from '@/components/FigureAuditReport.vue';
import FigureRedrawInline from '@/components/FigureRedrawInline.vue';

const app = useAppStore();
const guide = ref<any | null>(null);
const loading = ref(false);
const errorMsg = ref('');
const toastMsg = ref('');
const targetWeakPoints = ref(true);
const repairingFigures = ref(false);
const figureReport = ref<any | null>(null);
const figureReportCollapsed = ref(true);
const reportRedrawingKey = ref('');
const openRedrawKey = ref('');
const redrawingKey = ref('');
const drawerOpen = ref(false);

const revealedMap = reactive<Record<string, boolean>>({});
const userChoice = reactive<Record<string, string>>({});
const sentMap = reactive<Record<string, boolean>>({});

const currentChapter = computed(() => app.chapters.find((c) => c.id === app.activeChapterId) || null);
const guideFigureCount = computed(() => {
  const g = guide.value;
  if (!g) return 0;
  const c1 = (g.models || []).filter((x: any) => String(x?.svg_content || '').trim().length > 0).length;
  const c2 = (g.multi_solutions || []).filter((x: any) => String(x?.svg_content || '').trim().length > 0).length;
  const c3 = (g.practices || []).filter((x: any) => String(x?.svg_content || '').trim().length > 0).length;
  return c1 + c2 + c3;
});

function toggleRedrawBox(key: string) {
  openRedrawKey.value = openRedrawKey.value === key ? '' : key;
}

async function doRepairFigures() {
  if (!guide.value?.id) return;
  repairingFigures.value = true;
  errorMsg.value = '';
  toastMsg.value = '';
  figureReport.value = null;
  try {
    const res = await api.repairBreakthroughFigures(guide.value.id);
    guide.value = res.guide;
    figureReport.value = res.report || res.guide?.latest_figure_report || null;
    figureReportCollapsed.value = true;
    const checked = figureReport.value?.checked_count ?? guideFigureCount.value;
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

async function doRedrawFigure(section: 'models' | 'multi_solutions' | 'practices', idx: number, userHint: string) {
  if (!guide.value?.id) return;
  const key = `${section}:${idx}`;
  redrawingKey.value = key;
  errorMsg.value = '';
  toastMsg.value = '';
  try {
    const res = await api.redrawBreakthroughFigure(guide.value.id, section, idx, userHint);
    guide.value = res.guide;
    figureReport.value = res.report || res.guide?.latest_figure_report || null;
    figureReportCollapsed.value = true;
    openRedrawKey.value = '';
    toastMsg.value = res.report?.issues || '已完成插图重绘并通过视觉复核！';
  } catch (e: any) {
    errorMsg.value = e.message;
  } finally {
    redrawingKey.value = '';
  }
}

async function onRedrawFromReport(item: any, hint: string) {
  const sec: 'models' | 'multi_solutions' | 'practices' =
    item?.section === 'models' ? 'models' : item?.section === 'multi_solutions' ? 'multi_solutions' : 'practices';
  const idx = Number(item?.index ?? 0);
  reportRedrawingKey.value = item._key || `${sec}:${idx}`;
  try {
    await doRedrawFigure(sec, idx, hint);
  } finally {
    reportRedrawingKey.value = '';
  }
}

async function loadExisting() {
  if (!app.activeStudentId || !app.activeChapterId) {
    guide.value = null;
    figureReport.value = null;
    return;
  }
  errorMsg.value = '';
  toastMsg.value = '';
  openRedrawKey.value = '';
  try {
    const res = await api.getBreakthrough(app.activeStudentId, app.activeChapterId);
    guide.value = res.guide;
    figureReport.value = res.guide?.latest_figure_report || null;
    figureReportCollapsed.value = true;
  } catch (e: any) {
    errorMsg.value = e.message;
  }
}

async function chooseChapter(chId: string) {
  app.selectChapter(chId);
  await loadExisting();
}

async function generate(force: boolean) {
  if (!app.activeStudentId || !app.activeChapterId) return;
  loading.value = true;
  errorMsg.value = '';
  toastMsg.value = '';
  try {
    const res = await api.generateBreakthrough({
      student_id: app.activeStudentId,
      chapter_id: app.activeChapterId,
      target_weak_points: targetWeakPoints.value,
      force,
    });
    guide.value = res.guide;
    figureReport.value = res.guide?.latest_figure_report || null;
    figureReportCollapsed.value = true;
    const ds = res.guide?.diff_summary;
    if (force && ds) {
      toastMsg.value =
        ds.added_count > 0 || ds.removed_count > 0
          ? `增量更新完成：新增 ${ds.added_count} 项、删减 ${ds.removed_count} 项，原有未改动内容与插图已保留。`
          : '已对照教材核验，当前难点提高方案已完整，无需增删。';
    }
  } catch (e: any) {
    errorMsg.value = e.message;
  } finally {
    loading.value = false;
  }
}

function toggleReveal(pid: string) {
  revealedMap[pid] = !revealedMap[pid];
}

async function sendToMistakes(p: any) {
  if (!guide.value) return;
  errorMsg.value = '';
  try {
    await api.sendPracticeToMistake(guide.value.id, p.id, {
      student_answer_md: userChoice[p.id] || '',
      error_reason: '思路卡壳',
    });
    sentMap[p.id] = true;
    toastMsg.value = `已将「${p.knowledge_point}」变式题收入错题本并纳入掌握算法！`;
    await app.refreshDueCount();
  } catch (e: any) {
    errorMsg.value = e.message;
  }
}

function printPage() {
  window.print();
}

async function exportPdf() {
  if (!guide.value) return;
  try {
    await downloadPdfGet(`/api/breakthrough/${guide.value.id}/pdf`, `${guide.value.title}.pdf`);
  } catch (e: any) {
    errorMsg.value = e.message;
  }
}

watch(
  () => [app.activeStudentId, app.activeChapterId],
  () => void loadExisting(),
  { immediate: true }
);

// 后台流水线推进或完成后，自动静默拉取已就绪的当前单元难点提高方案
watch(
  () => app.pipelineVersion,
  () => {
    if (app.activeStudentId && app.activeChapterId && !loading.value) {
      void loadExisting();
    }
  }
);
</script>

<style scoped>
.action-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}
.toggle-weak {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
  font-weight: 600;
  color: var(--primary);
  cursor: pointer;
}
.bt-body {
  display: flex;
  flex-direction: column;
  gap: 18px;
}
.sec-h {
  margin: 0 0 10px;
  font-size: 15.5px;
  padding-left: 10px;
  border-left: 4px solid #f59e0b;
}
.sub-card {
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 13px 15px;
  background: #ffffff;
  margin-bottom: 10px;
}
.sub-head {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  margin-bottom: 8px;
}
.trap-box {
  background: var(--warn-soft);
  padding: 10px 12px;
  border-radius: 8px;
}
.avoid-box {
  background: var(--success-soft);
  padding: 10px 12px;
  border-radius: 8px;
}
.sol-card {
  background: #f8fafc;
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 10px 12px;
}
.opt-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
  margin-top: 10px;
}
.opt-btn {
  text-align: left;
  padding: 8px 12px;
  border-radius: 8px;
  border: 1px solid var(--border-strong);
  background: #ffffff;
  cursor: pointer;
}
.opt-btn.selected {
  border-color: var(--primary);
  background: var(--primary-soft);
}
.svg-fig {
  margin: 10px 0;
  text-align: center;
}
.svg-fig :deep(svg) {
  max-width: 300px;
  height: auto;
}
.solution-box {
  margin-top: 10px;
  padding: 10px 12px;
  background: #f8fafc;
  border-left: 3px solid var(--success);
  border-radius: 6px;
}
</style>
