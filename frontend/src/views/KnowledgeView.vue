<template>
  <div class="page-wrap">
    <div v-if="!app.activeTextbookId" class="card empty-state">
      <h3>📚 请先在「系统设置 · 教材书架」添加一本教材</h3>
      <p>支持直接上传本地 PDF 教材，或从国家中小学智慧教育平台同步教材。</p>
      <RouterLink to="/settings" class="btn btn-primary">前往教材书架</RouterLink>
    </div>

    <div v-else class="split-layout">
      <!-- 平板竖屏与手机端紧凑章节条 + 抽屉按钮 -->
      <div class="mobile-chapter-picker no-print">
        <button type="button" class="btn btn-sm" style="white-space:nowrap;" @click="drawerOpen = true">📑 目录</button>
        <select class="select" :value="app.activeChapterId" @change="(e) => chooseChapter((e.target as HTMLSelectElement).value)">
          <option v-for="ch in app.chapters" :key="ch.id" :value="ch.id">
            {{ ch.level === 'section' ? '　└ ' : '' }}{{ ch.title }} (P{{ ch.start_page }}-{{ ch.end_page }})
          </option>
        </select>
      </div>

      <!-- 平板竖屏 / 手机可滑出目录抽屉 -->
      <div v-if="drawerOpen" class="drawer-backdrop no-print" @click.self="drawerOpen = false">
        <div class="drawer-panel">
          <div class="card-header" style="margin-bottom:10px;">
            <h3 class="card-title">单元与章节（{{ app.chapters.length }}）</h3>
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
              <span class="badge" :class="ch.parse_status === 'parsed' ? 'badge-success' : 'badge-neutral'">
                {{ ch.parse_status === 'parsed' ? '已析' : `P${ch.start_page}-${ch.end_page}` }}
              </span>
            </button>
          </div>
        </div>
      </div>

      <!-- 左侧单元/章节目录树（桌面端） -->
      <aside class="card sidebar-panel sidebar-desktop-only no-print">
        <div class="card-header">
          <h3 class="card-title">单元与章节</h3>
          <span class="muted">{{ app.chapters.length }} 项</span>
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
            <span class="badge" :class="ch.parse_status === 'parsed' ? 'badge-success' : 'badge-neutral'">
              {{ ch.parse_status === 'parsed' ? '已析' : `P${ch.start_page}-${ch.end_page}` }}
            </span>
          </button>
        </div>
      </aside>

      <!-- 右侧知识点梳理主区 -->
      <section class="content-col">
        <div class="card">
          <div class="card-header">
            <div>
              <h2 class="card-title">{{ guide?.title || currentChapter?.title || '知识点梳理' }}</h2>
              <div class="muted">
                基于教材单元原文生成核心概念、公式定理、知识思维导图、易混淆辨析与教材例题
              </div>
            </div>
            <div class="action-bar no-print">
              <button
                type="button"
                class="btn btn-primary"
                :disabled="loading || !app.activeChapterId"
                @click="generate(Boolean(guide))"
              >
                {{ loading ? 'AI 分析生成中...' : guide ? '重新生成' : '✨ AI 分析章节并生成知识点' }}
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
              <button v-if="guide" type="button" class="btn" @click="printPage">🖨️ 一键打印</button>
              <button v-if="guide" type="button" class="btn" @click="exportPdf">📄 导出 A4 PDF</button>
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
            <h3>正在按需解析教材原文并梳理知识点...</h3>
            <p>首次解析该单元时会自动提取文本/公式并持久化缓存，后续再次访问秒开。</p>
          </div>

          <div v-else-if="!guide" class="empty-state">
            <h3>当前章节尚未生成知识点梳理</h3>
            <p>点击右上角「AI 分析章节并生成知识点」，系统将自动分析本单元教材内容并生成讲义。</p>
          </div>

          <div v-else class="guide-body">
            <div v-if="guide.summary_md" class="summary-banner">
              <strong>🎯 学习目标与单元总览</strong>
              <MarkdownMath :content="guide.summary_md" />
            </div>

            <!-- 一、核心概念清单（支持逐条标注掌握状态） -->
            <div v-if="guide.concepts?.length" class="block">
              <h3 class="sec-h">一、核心知识清单</h3>
              <div class="concept-list">
                <div v-for="(c, idx) in guide.concepts" :key="c.key || idx" class="sub-card">
                  <div class="sub-head">
                    <div class="sub-title">
                      <span class="badge">{{ idx + 1 }}</span>
                      <strong>{{ c.title }}</strong>
                    </div>
                    <div class="mastery-pills no-print" style="align-items:center;">
                      <button
                        v-if="c.svg_content"
                        type="button"
                        class="btn btn-sm"
                        :disabled="redrawingKey === `concepts:${idx}`"
                        @click="toggleRedrawBox(`concepts:${idx}`)"
                      >
                        {{ redrawingKey === `concepts:${idx}` ? '重绘中...' : '🎨 重绘此图' }}
                      </button>
                      <button
                        v-for="st in masteryOptions"
                        :key="st.value"
                        type="button"
                        class="pill"
                        :class="{ active: (guide.mastery_map?.[c.key] || 'unfamiliar') === st.value, [st.value]: true }"
                        @click="setMastery(c.key, st.value)"
                      >
                        {{ st.label }}
                      </button>
                    </div>
                  </div>
                  <FigureRedrawInline
                    v-if="openRedrawKey === `concepts:${idx}`"
                    :busy="redrawingKey === `concepts:${idx}`"
                    @submit="(hint) => doRedrawFigure('concepts', idx, hint)"
                    @cancel="openRedrawKey = ''"
                  />
                  <MarkdownMath :content="c.detail_md" />
                  <div v-if="c.svg_content" class="svg-fig" v-html="c.svg_content"></div>
                </div>
              </div>
            </div>

            <!-- 二、公式定理 -->
            <div v-if="guide.formulas?.length" class="block">
              <h3 class="sec-h">二、核心公式与定理</h3>
              <div class="grid-2">
                <div v-for="(f, idx) in guide.formulas" :key="idx" class="sub-card formula-card">
                  <strong>{{ f.name }}</strong>
                  <MarkdownMath :content="f.formula_md" />
                  <div v-if="f.usage_md" class="muted" style="margin-top:6px;">
                    <MarkdownMath :content="f.usage_md" />
                  </div>
                </div>
              </div>
            </div>

            <!-- 三、思维导图 -->
            <div v-if="guide.mindmap_mermaid" class="block">
              <h3 class="sec-h">三、单元知识思维导图</h3>
              <MermaidView :code="guide.mindmap_mermaid" />
            </div>

            <!-- 四、易混淆辨析 -->
            <div v-if="guide.pitfalls?.length" class="block">
              <h3 class="sec-h">四、易混淆概念辨析</h3>
              <div v-for="(p, idx) in guide.pitfalls" :key="idx" class="sub-card">
                <strong>{{ p.title }}</strong>
                <div class="grid-2" style="margin-top:8px;">
                  <div class="pit-wrong">
                    <div class="pit-tag">❌ 常见误区</div>
                    <MarkdownMath :content="p.wrong_md" />
                  </div>
                  <div class="pit-right">
                    <div class="pit-tag">✅ 正确辨析</div>
                    <MarkdownMath :content="p.right_md" />
                  </div>
                </div>
              </div>
            </div>

            <!-- 五、教材例题 -->
            <div v-if="guide.examples?.length" class="block">
              <h3 class="sec-h">五、教材典型例题精讲</h3>
              <div v-for="(e, idx) in guide.examples" :key="idx" class="sub-card">
                <div class="sub-head">
                  <strong>{{ e.title }}</strong>
                  <button
                    v-if="e.svg_content"
                    type="button"
                    class="btn btn-sm no-print"
                    :disabled="redrawingKey === `examples:${idx}`"
                    @click="toggleRedrawBox(`examples:${idx}`)"
                  >
                    {{ redrawingKey === `examples:${idx}` ? '重绘中...' : '🎨 重绘此图' }}
                  </button>
                </div>
                <FigureRedrawInline
                  v-if="openRedrawKey === `examples:${idx}`"
                  :busy="redrawingKey === `examples:${idx}`"
                  @submit="(hint) => doRedrawFigure('examples', idx, hint)"
                  @cancel="openRedrawKey = ''"
                />
                <div style="margin-top:6px;"><MarkdownMath :content="e.problem_md" /></div>
                <div v-if="e.svg_content" class="svg-fig" v-html="e.svg_content"></div>
                <div class="solution-box">
                  <strong>规范解答：</strong>
                  <MarkdownMath :content="e.solution_md" />
                  <div v-if="e.takeaway_md" style="margin-top:6px;color:#1d4ed8;">
                    <strong>方法总结：</strong><MarkdownMath :content="e.takeaway_md" />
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
import { computed, ref, watch } from 'vue';
import { RouterLink } from 'vue-router';
import { api, downloadPdfGet } from '@/api/client';
import { useAppStore } from '@/stores/app';
import MarkdownMath from '@/components/MarkdownMath.vue';
import MermaidView from '@/components/MermaidView.vue';
import PipelineBanner from '@/components/PipelineBanner.vue';
import FigureAuditReport from '@/components/FigureAuditReport.vue';
import FigureRedrawInline from '@/components/FigureRedrawInline.vue';

const app = useAppStore();
const guide = ref<any | null>(null);
const loading = ref(false);
const errorMsg = ref('');
const toastMsg = ref('');
const repairingFigures = ref(false);
const figureReport = ref<any | null>(null);
const figureReportCollapsed = ref(true);
const reportRedrawingKey = ref('');
const openRedrawKey = ref('');
const redrawingKey = ref('');
const drawerOpen = ref(false);

const masteryOptions = [
  { value: 'unfamiliar', label: '待巩固' },
  { value: 'familiar', label: '熟悉' },
  { value: 'mastered', label: '已掌握' },
];

const currentChapter = computed(() => app.chapters.find((c) => c.id === app.activeChapterId) || null);
const guideFigureCount = computed(() => {
  const g = guide.value;
  if (!g) return 0;
  const c1 = (g.concepts || []).filter((x: any) => String(x?.svg_content || '').trim().length > 0).length;
  const c2 = (g.examples || []).filter((x: any) => String(x?.svg_content || '').trim().length > 0).length;
  return c1 + c2;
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
    const res = await api.repairKnowledgeFigures(guide.value.id);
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

async function doRedrawFigure(section: 'concepts' | 'examples', idx: number, userHint: string) {
  if (!guide.value?.id) return;
  const key = `${section}:${idx}`;
  redrawingKey.value = key;
  errorMsg.value = '';
  toastMsg.value = '';
  try {
    const res = await api.redrawKnowledgeFigure(guide.value.id, section, idx, userHint);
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
  const sec = item?.section === 'examples' ? 'examples' : 'concepts';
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
    const res = await api.getKnowledge(app.activeStudentId, app.activeChapterId);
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
    const res = await api.generateKnowledge({
      student_id: app.activeStudentId,
      chapter_id: app.activeChapterId,
      force,
    });
    guide.value = res.guide;
    figureReport.value = res.guide?.latest_figure_report || null;
    figureReportCollapsed.value = true;
    const ds = res.guide?.diff_summary;
    if (force && ds) {
      toastMsg.value =
        ds.added_count > 0 || ds.removed_count > 0
          ? `增量更新完成：新增 ${ds.added_count} 项、删减 ${ds.removed_count} 项，未改动内容与掌握进度已保留。`
          : '已对照教材核验，当前知识点梳理已完整，无需增删。';
    }
    if (app.activeTextbookId) await app.selectTextbook(app.activeTextbookId);
  } catch (e: any) {
    errorMsg.value = e.message;
  } finally {
    loading.value = false;
  }
}

async function setMastery(conceptKey: string, status: string) {
  if (!guide.value) return;
  try {
    const res = await api.updateConceptMastery(guide.value.id, conceptKey, status);
    guide.value = res.guide;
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
    await downloadPdfGet(`/api/knowledge/${guide.value.id}/pdf`, `${guide.value.title}.pdf`);
  } catch (e: any) {
    errorMsg.value = e.message;
  }
}

watch(
  () => [app.activeStudentId, app.activeChapterId],
  () => void loadExisting(),
  { immediate: true }
);

// 后台流水线推进或完成后，自动静默拉取已就绪的当前单元知识点讲义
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
  gap: 8px;
}
.guide-body {
  display: flex;
  flex-direction: column;
  gap: 18px;
}
.summary-banner {
  background: var(--primary-soft);
  border: 1px solid #c7d2fe;
  border-radius: 10px;
  padding: 12px 15px;
}
.sec-h {
  margin: 0 0 10px;
  font-size: 15.5px;
  padding-left: 10px;
  border-left: 4px solid var(--primary);
}
.concept-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.sub-card {
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 13px 15px;
  background: #ffffff;
  margin-bottom: 10px;
}
.formula-card {
  background: #fafcff;
}
.sub-head {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  margin-bottom: 8px;
}
.sub-title {
  display: flex;
  align-items: center;
  gap: 8px;
}
.mastery-pills {
  display: flex;
  gap: 4px;
}
.pill {
  border: 1px solid var(--border-strong);
  background: #fff;
  border-radius: 999px;
  padding: 2px 9px;
  font-size: 11.5px;
  cursor: pointer;
  color: var(--text-muted);
}
.pill.active.unfamiliar {
  background: var(--warn-soft);
  border-color: #fbbf24;
  color: #92400e;
  font-weight: 700;
}
.pill.active.familiar {
  background: var(--primary-soft);
  border-color: #818cf8;
  color: var(--primary);
  font-weight: 700;
}
.pill.active.mastered {
  background: var(--success-soft);
  border-color: #34d399;
  color: var(--success);
  font-weight: 700;
}
.pit-wrong {
  background: var(--danger-soft);
  padding: 10px 12px;
  border-radius: 8px;
}
.pit-right {
  background: var(--success-soft);
  padding: 10px 12px;
  border-radius: 8px;
}
.pit-tag {
  font-size: 12px;
  font-weight: 700;
  margin-bottom: 4px;
}
.solution-box {
  margin-top: 10px;
  padding: 10px 12px;
  background: #f8fafc;
  border-left: 3px solid var(--success);
  border-radius: 6px;
}
.svg-fig {
  margin: 10px 0;
  padding: 8px;
  text-align: center;
  background: #f8fafc;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
}
.svg-fig :deep(svg) {
  max-width: 420px;
  width: 100%;
  height: auto;
  display: inline-block;
}
</style>
