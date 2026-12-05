<template>
  <div class="le-page">
    <div class="le-page-header">
      <div>
        <div class="breadcrumb">
          <RouterLink to="/">← 返回教材书架</RouterLink>
        </div>
        <h1 class="le-page-title">
          {{ book?.title || '教材目录与解析工作台' }}
        </h1>
        <p v-if="book" class="le-page-subtitle">
          {{ formatStage(book.stage) }} · {{ book.grade }}年级{{ book.term }} · {{ book.subject }} ·
          {{ book.publisher_version || '未注明版本' }} · 共 {{ book.page_count }} 页 · 已划分
          {{ textbooksStore.currentUnits.length }} 个目录节点 · 已解析
          {{ textbooksStore.parsedPages.length }} 页
        </p>
      </div>
      <div v-if="book" class="header-actions">
        <RouterLink
          :to="{ path: '/exams', query: { textbookId: book.id } }"
          class="le-btn le-btn-primary"
        >
          基于本册智能组卷
        </RouterLink>
      </div>
    </div>

    <div v-if="noticeMsg" class="le-alert le-alert-success">{{ noticeMsg }}</div>
    <div v-if="errorMsg" class="le-alert le-alert-danger">{{ errorMsg }}</div>

    <div class="workspace-grid">
      <!-- 左侧栏：目录提取、手工编排与单元按需解析 -->
      <aside class="toc-panel le-card">
        <div class="panel-head">
          <h2 class="le-card-title">教材目录与按需解析</h2>
          <div class="toc-tools">
            <button
              type="button"
              class="le-btn le-btn-sm"
              :disabled="busyToc"
              @click="handleExtractBookmarks"
            >
              提取 PDF 书签
            </button>
            <button
              type="button"
              class="le-btn le-btn-sm"
              :disabled="busyToc"
              @click="openVlmModal"
            >
              扫描目录页识图
            </button>
            <button
              type="button"
              class="le-btn le-btn-sm"
              @click="toggleEditMode"
            >
              {{ editingToc ? '退出编辑' : '手工修订目录' }}
            </button>
          </div>
        </div>

        <!-- 手工编排目录节点模式 -->
        <div v-if="editingToc" class="toc-editor">
          <div class="le-alert le-alert-info">
            可新增或调整 unit（单元）与 lesson（课节），并设置物理起止页码（1 ~ {{ book?.page_count || 1 }}）。
          </div>

          <div v-for="(node, idx) in draftNodes" :key="idx" class="draft-node-row">
            <div class="draft-node-top">
              <select v-model="node.level" class="le-select level-select">
                <option value="unit">单元 (unit)</option>
                <option value="lesson">课节 (lesson)</option>
              </select>
              <input v-model="node.title" class="le-input" placeholder="节点标题" />
              <button type="button" class="le-btn le-btn-danger le-btn-sm" @click="removeDraftNode(idx)">
                删
              </button>
            </div>
            <div class="draft-node-bottom">
              <select
                v-if="node.level === 'lesson'"
                v-model="node.parent_id"
                class="le-select parent-select"
              >
                <option :value="null">选择所属父单元</option>
                <option v-for="u in draftUnitOptions" :key="u.id || u.title" :value="u.id">
                  {{ u.title }}
                </option>
              </select>
              <label class="page-input-lbl">
                起页
                <input v-model.number="node.start_page" type="number" min="1" class="le-input page-num" />
              </label>
              <label class="page-input-lbl">
                止页
                <input v-model.number="node.end_page" type="number" min="1" class="le-input page-num" />
              </label>
            </div>
          </div>

          <div class="editor-actions">
            <button type="button" class="le-btn le-btn-sm" @click="addDraftNode('unit')">
              + 新增单元
            </button>
            <button type="button" class="le-btn le-btn-sm" @click="addDraftNode('lesson')">
              + 新增课节
            </button>
            <button
              type="button"
              class="le-btn le-btn-primary le-btn-sm"
              :disabled="busyToc"
              @click="saveDraftNodes"
            >
              保存目录
            </button>
          </div>
        </div>

        <!-- 只读目录树与操作 -->
        <div v-else class="units-list">
          <div v-if="textbooksStore.currentUnits.length === 0" class="empty-hint">
            尚未划分教材目录。请点击上方「提取 PDF 书签」「扫描目录页识图」或「手工修订目录」。
          </div>

          <div
            v-for="unit in textbooksStore.currentUnits"
            :key="unit.id"
            class="unit-card"
            :class="{ 'is-lesson': unit.level === 'lesson', active: selectedUnitId === unit.id }"
          >
            <div class="unit-top">
              <div>
                <span class="unit-level-tag">{{ unit.level === 'unit' ? '单元' : '课节' }}</span>
                <strong class="unit-title">{{ unit.title }}</strong>
              </div>
              <span class="le-badge" :class="parseStatusClass(unit.parse_status)">
                {{ formatParseStatus(unit.parse_status) }}
              </span>
            </div>
            <div class="unit-meta">物理页码：第 {{ unit.start_page }} ~ {{ unit.end_page }} 页</div>
            <div class="unit-actions">
              <button
                type="button"
                class="le-btn le-btn-primary le-btn-sm"
                @click="triggerParseUnit(unit.id, false)"
              >
                按需解析
              </button>
              <button
                type="button"
                class="le-btn le-btn-sm"
                @click="selectUnitPages(unit)"
              >
                查看解析页
              </button>
              <RouterLink :to="`/knowledge/${unit.id}`" class="le-btn le-btn-sm">
                知识点讲义
              </RouterLink>
            </div>
          </div>
        </div>
      </aside>

      <!-- 右侧工作区：原页图像与解析 Markdown 对照校对 -->
      <section class="proofread-panel le-card">
        <div class="proof-header">
          <div>
            <h2 class="le-card-title">原页图像与逐页解析对照校对</h2>
            <span class="sub-note">
              标黄（low_confidence）或标红（needs_review）页面建议对照原图手工微调或触发单页 VLM 重解
            </span>
          </div>
          <div class="proof-filters">
            <label class="checkbox-label">
              <input v-model="onlyReviewPages" type="checkbox" />
              仅看需复核页
            </label>
            <button
              v-if="selectedUnitId"
              type="button"
              class="le-btn le-btn-sm"
              @click="clearUnitFilter"
            >
              显示整册已解析页
            </button>
          </div>
        </div>

        <div v-if="filteredPages.length === 0" class="empty-hint">
          暂无匹配的已解析页面。请在左侧选中单元并点击「按需解析」，或在无书签时先完成目录切分。
        </div>

        <div v-else>
          <!-- 页码导航条 -->
          <div class="page-pills">
            <button
              v-for="page in filteredPages"
              :key="page.page_no"
              type="button"
              class="page-pill"
              :class="[
                `qf-${page.quality_flag}`,
                { active: activePage?.page_no === page.page_no },
              ]"
              @click="selectPage(page)"
            >
              <span>P{{ page.page_no }}</span>
              <span class="pill-tag">{{ page.parser_type === 'vlm' ? 'VLM' : page.parser_type === 'ocr' ? 'OCR' : '文本' }}</span>
              <span v-if="page.has_figures" title="含插图">图</span>
            </button>
          </div>

          <div v-if="activePage" class="compare-area">
            <div class="compare-toolbar">
              <div class="page-status-info">
                <strong>第 {{ activePage.page_no }} 页</strong>
                <span class="le-badge" :class="qualityBadgeClass(activePage.quality_flag)">
                  {{ formatQualityFlag(activePage.quality_flag) }}
                </span>
                <span class="le-badge">{{ activePage.parser_type.toUpperCase() }} 解析</span>
                <span v-if="activePage.has_figures" class="le-badge le-badge-blue">含配图标记</span>
              </div>

              <div class="page-actions">
                <button
                  type="button"
                  class="le-btn le-btn-sm"
                  @click="editPageMode = !editPageMode"
                >
                  {{ editPageMode ? '切换排版预览' : '编辑 Markdown 源码' }}
                </button>
                <button
                  type="button"
                  class="le-btn le-btn-sm"
                  :disabled="busyPage"
                  @click="handleReparsePage('vlm')"
                >
                  VLM 视觉重解
                </button>
                <button
                  type="button"
                  class="le-btn le-btn-sm"
                  :disabled="busyPage"
                  @click="handleReparsePage('text')"
                >
                  纯文本重解
                </button>
                <button
                  type="button"
                  class="le-btn le-btn-primary le-btn-sm"
                  :disabled="busyPage"
                  @click="handleSavePageMarkdown"
                >
                  保存校对（标记为 OK）
                </button>
              </div>
            </div>

            <div class="compare-split">
              <div class="original-img-box">
                <div class="pane-label">原版教材扫描/渲染图</div>
                <img
                  :src="apiClient.getTextbookPageImageUrl(id, activePage.page_no)"
                  :alt="`教材第 ${activePage.page_no} 页原图`"
                  class="page-img"
                />
              </div>

              <div class="parsed-md-box">
                <div class="pane-label">
                  {{ editPageMode ? 'Markdown + LaTeX 源码编辑' : 'KaTeX 公式与排版预览' }}
                </div>
                <textarea
                  v-if="editPageMode"
                  v-model="draftPageMarkdown"
                  rows="24"
                  class="le-textarea md-editor"
                ></textarea>
                <div v-else class="preview-scroll">
                  <MarkdownLatexView :content="draftPageMarkdown" />
                </div>
              </div>
            </div>
          </div>
        </div>
      </section>
    </div>

    <!-- 扫描版目录页缩略图勾选 + 物理页偏移模态框 -->
    <div v-if="vlmModalOpen" class="le-modal-mask" @click.self="vlmModalOpen = false">
      <div class="le-modal vlm-modal">
        <h3>扫描版目录页视觉识别（VLM）</h3>
        <div v-if="vlmModalError" class="le-alert le-alert-danger">{{ vlmModalError }}</div>
        <p class="modal-desc">
          请勾选包含教材目录的扫描页缩略图，并填写物理页码偏移量（物理页码 = 书本印制页码 + 偏移量）。
        </p>

        <div class="offset-row">
          <label class="le-field-label">
            物理页码偏移量：
            <input v-model.number="pageOffset" type="number" class="le-input offset-input" />
          </label>
          <span class="hint-sm">已勾选 {{ selectedTocPages.length }} 页：{{ selectedTocPages.join(', ') || '无' }}</span>
        </div>

        <div v-if="loadingCandidates" class="empty-hint">正在渲染前几页缩略图...</div>
        <div v-else class="candidates-grid">
          <button
            v-for="cand in textbooksStore.tocCandidates"
            :key="cand.page_no"
            type="button"
            class="cand-card"
            :class="{ selected: selectedTocPages.includes(cand.page_no) }"
            @click="toggleTocCandidate(cand.page_no)"
          >
            <img :src="`data:image/png;base64,${cand.image_base64}`" :alt="`第 ${cand.page_no} 页`" />
            <span>第 {{ cand.page_no }} 页</span>
          </button>
        </div>

        <div class="modal-footer">
          <button type="button" class="le-btn" @click="vlmModalOpen = false">取消</button>
          <button
            type="button"
            class="le-btn le-btn-primary"
            :disabled="busyToc || selectedTocPages.length === 0"
            @click="submitVlmToc"
          >
            {{ busyToc ? 'VLM 识别中...' : '开始识别并切分目录' }}
          </button>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue';
import { RouterLink } from 'vue-router';
import { apiClient, type ParsedPage, type TextbookUnit, type TocNode } from '@/api/client';
import MarkdownLatexView from '@/components/MarkdownLatexView.vue';
import { useTaskStore } from '@/stores/tasks';
import { useTextbooksStore } from '@/stores/textbooks';

const props = defineProps<{
  id: string;
}>();

const textbooksStore = useTextbooksStore();
const taskStore = useTaskStore();

const book = computed(() => textbooksStore.currentTextbook);

const noticeMsg = ref('');
const errorMsg = ref('');
const busyToc = ref(false);
const busyPage = ref(false);

// 目录编辑状态
const editingToc = ref(false);
const draftNodes = ref<TocNode[]>([]);

// VLM 目录识图模态框
const vlmModalOpen = ref(false);
const loadingCandidates = ref(false);
const selectedTocPages = ref<number[]>([]);
const pageOffset = ref(0);
const vlmModalError = ref('');

// 逐页校对状态
const selectedUnitId = ref<string | null>(null);
const onlyReviewPages = ref(false);
const activePage = ref<ParsedPage | null>(null);
const draftPageMarkdown = ref('');
const editPageMode = ref(false);

const draftUnitOptions = computed(() =>
  draftNodes.value.filter((n) => n.level === 'unit'),
);

const filteredPages = computed(() => {
  const list = textbooksStore.parsedPages;
  if (!onlyReviewPages.value) return list;
  return list.filter((p) => p.quality_flag !== 'ok');
});

function formatStage(stage: string): string {
  if (stage === 'primary') return '小学';
  if (stage === 'junior') return '初中';
  if (stage === 'senior') return '高中';
  return stage;
}

function formatParseStatus(status: string): string {
  if (status === 'completed') return '已全页解析';
  if (status === 'partial') return '部分解析';
  return '待解析';
}

function parseStatusClass(status: string): string {
  if (status === 'completed') return 'le-badge-green';
  if (status === 'partial') return 'le-badge-blue';
  return '';
}

function formatQualityFlag(flag: string): string {
  if (flag === 'ok') return '解析可信';
  if (flag === 'low_confidence') return '低置信度（建议复核）';
  if (flag === 'needs_review') return '需人工复核';
  return flag;
}

function qualityBadgeClass(flag: string): string {
  if (flag === 'ok') return 'le-badge-green';
  if (flag === 'low_confidence') return 'le-badge-yellow';
  return 'le-badge-red';
}

function selectPage(page: ParsedPage) {
  activePage.value = page;
  draftPageMarkdown.value = page.markdown_content;
}

async function loadWorkspace() {
  errorMsg.value = '';
  try {
    await textbooksStore.loadTextbookWorkspace(props.id);
    if (textbooksStore.parsedPages.length > 0 && !activePage.value) {
      selectPage(textbooksStore.parsedPages[0]);
    } else if (activePage.value) {
      const refreshed = textbooksStore.parsedPages.find(
        (p) => p.page_no === activePage.value?.page_no,
      );
      if (refreshed) selectPage(refreshed);
    }
  } catch (err) {
    errorMsg.value = err instanceof Error ? err.message : '加载教材工作台失败';
  }
}

async function handleExtractBookmarks() {
  noticeMsg.value = '';
  errorMsg.value = '';
  busyToc.value = true;
  try {
    const res = await textbooksStore.extractBookmarks(props.id);
    if (res.has_bookmarks && res.items.length > 0) {
      noticeMsg.value = `已从 PDF 原生书签提取并保存 ${res.items.length} 个目录节点。`;
    } else {
      errorMsg.value = res.message || '该 PDF 未检测到可用书签，请改用「扫描目录页识图」或手工编辑。';
    }
  } catch (err) {
    errorMsg.value = err instanceof Error ? err.message : '书签目录提取失败';
  } finally {
    busyToc.value = false;
  }
}

async function openVlmModal() {
  vlmModalOpen.value = true;
  loadingCandidates.value = true;
  vlmModalError.value = '';
  selectedTocPages.value = [];
  try {
    await textbooksStore.loadTocCandidates(props.id);
  } catch (err) {
    vlmModalError.value = err instanceof Error ? err.message : '加载目录候选缩略图失败';
  } finally {
    loadingCandidates.value = false;
  }
}

function toggleTocCandidate(pageNo: number) {
  if (selectedTocPages.value.includes(pageNo)) {
    selectedTocPages.value = selectedTocPages.value.filter((p) => p !== pageNo);
  } else {
    selectedTocPages.value = [...selectedTocPages.value, pageNo].sort((a, b) => a - b);
  }
}

async function submitVlmToc() {
  busyToc.value = true;
  vlmModalError.value = '';
  errorMsg.value = '';
  noticeMsg.value = '';
  try {
    const nodes = await textbooksStore.extractTocWithVlm(
      props.id,
      selectedTocPages.value,
      pageOffset.value || 0,
    );
    vlmModalOpen.value = false;
    noticeMsg.value = `VLM 目录识图成功，已切分生成 ${nodes.length} 个目录节点。`;
  } catch (err) {
    vlmModalError.value = err instanceof Error ? err.message : 'VLM 目录识图失败';
  } finally {
    busyToc.value = false;
  }
}

function toggleEditMode() {
  if (!editingToc.value) {
    draftNodes.value = textbooksStore.currentUnits.map((u, idx) => ({
      id: u.id,
      parent_id: u.parent_id,
      level: u.level,
      title: u.title,
      sort_order: u.sort_order ?? idx,
      start_page: u.start_page,
      end_page: u.end_page,
    }));
  }
  editingToc.value = !editingToc.value;
}

function addDraftNode(level: 'unit' | 'lesson') {
  const newId = `node_${Date.now()}_${draftNodes.value.length}`;
  const defaultParent = level === 'lesson' ? (draftUnitOptions.value[0]?.id ?? null) : null;
  draftNodes.value.push({
    id: newId,
    parent_id: defaultParent,
    level,
    title: level === 'unit' ? '新单元' : '新课节',
    sort_order: draftNodes.value.length,
    start_page: 1,
    end_page: Math.min(book.value?.page_count || 1, 10),
  });
}

function removeDraftNode(idx: number) {
  draftNodes.value.splice(idx, 1);
}

async function saveDraftNodes() {
  busyToc.value = true;
  errorMsg.value = '';
  noticeMsg.value = '';
  try {
    const payload = draftNodes.value.map((n, idx) => ({
      ...n,
      parent_id: n.level === 'unit' ? null : n.parent_id,
      sort_order: idx,
    }));
    await textbooksStore.saveUnits(props.id, payload);
    editingToc.value = false;
    noticeMsg.value = '教材目录节点已校验并保存。';
  } catch (err) {
    errorMsg.value = err instanceof Error ? err.message : '保存目录节点失败';
  } finally {
    busyToc.value = false;
  }
}

async function triggerParseUnit(unitId: string, forceReparse: boolean) {
  noticeMsg.value = '';
  errorMsg.value = '';
  try {
    const res = await apiClient.parseUnit(unitId, { sync: false, force_reparse: forceReparse });
    if ('task_id' in res && typeof res.task_id === 'string') {
      noticeMsg.value = '已提交单元按需混合解析任务，请在任务进度中心查看实时进度。';
      await taskStore.trackNewTask(res.task_id, true);
    }
  } catch (err) {
    errorMsg.value = err instanceof Error ? err.message : '发起单元解析失败';
  }
}

async function selectUnitPages(unit: TextbookUnit) {
  selectedUnitId.value = unit.id;
  errorMsg.value = '';
  try {
    await textbooksStore.refreshParsedPages(props.id, unit.id);
    if (textbooksStore.parsedPages.length > 0) {
      selectPage(textbooksStore.parsedPages[0]);
    } else {
      activePage.value = null;
    }
  } catch (err) {
    errorMsg.value = err instanceof Error ? err.message : '加载单元解析页面失败';
  }
}

async function clearUnitFilter() {
  selectedUnitId.value = null;
  errorMsg.value = '';
  try {
    await textbooksStore.refreshParsedPages(props.id);
    if (textbooksStore.parsedPages.length > 0) {
      selectPage(textbooksStore.parsedPages[0]);
    }
  } catch (err) {
    errorMsg.value = err instanceof Error ? err.message : '加载整册解析页面失败';
  }
}

async function handleSavePageMarkdown() {
  if (!activePage.value) return;
  busyPage.value = true;
  errorMsg.value = '';
  noticeMsg.value = '';
  try {
    const updated = await textbooksStore.saveParsedPageMarkdown(
      props.id,
      activePage.value.page_no,
      draftPageMarkdown.value,
    );
    selectPage(updated);
    editPageMode.value = false;
    noticeMsg.value = `第 ${updated.page_no} 页校对内容已保存，状态更新为可信（ok）。`;
  } catch (err) {
    errorMsg.value = err instanceof Error ? err.message : '保存校对内容失败';
  } finally {
    busyPage.value = false;
  }
}

async function handleReparsePage(mode: 'auto' | 'text' | 'vlm') {
  if (!activePage.value) return;
  busyPage.value = true;
  errorMsg.value = '';
  noticeMsg.value = '';
  try {
    const updated = await textbooksStore.reparsePage(props.id, activePage.value.page_no, mode);
    selectPage(updated);
    noticeMsg.value = `第 ${updated.page_no} 页已使用 ${mode.toUpperCase()} 模式重新解析完成。`;
  } catch (err) {
    errorMsg.value = err instanceof Error ? err.message : '单页重解失败';
  } finally {
    busyPage.value = false;
  }
}

let stopTaskListener: (() => void) | null = null;

onMounted(() => {
  void loadWorkspace();
  stopTaskListener = taskStore.onTaskSettled((task) => {
    if (task.task_type === 'unit_parse' && task.status === 'completed') {
      void loadWorkspace();
    }
  });
});

onUnmounted(() => {
  stopTaskListener?.();
});

watch(
  () => props.id,
  () => {
    activePage.value = null;
    selectedUnitId.value = null;
    void loadWorkspace();
  },
);
</script>

<style scoped>
.breadcrumb {
  margin-bottom: 6px;
  font-size: 13px;
}
.workspace-grid {
  display: grid;
  grid-template-columns: 380px minmax(0, 1fr);
  gap: 16px;
  align-items: start;
}
@media (max-width: 1080px) {
  .workspace-grid {
    grid-template-columns: 1fr;
  }
}
.panel-head {
  margin-bottom: 12px;
}
.toc-tools {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.units-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
  max-height: 75vh;
  overflow-y: auto;
}
.unit-card {
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  padding: 10px 12px;
  background: #f8fafc;
}
.unit-card.is-lesson {
  margin-left: 14px;
  background: #ffffff;
}
.unit-card.active {
  border-color: #2563eb;
  background: #eff6ff;
}
.unit-top {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 8px;
}
.unit-level-tag {
  display: inline-block;
  padding: 1px 5px;
  margin-right: 5px;
  border-radius: 4px;
  background: #e2e8f0;
  font-size: 11px;
  color: #334155;
}
.unit-title {
  font-size: 14px;
  color: #0f172a;
}
.unit-meta {
  font-size: 12px;
  color: #64748b;
  margin: 4px 0 8px;
}
.unit-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.toc-editor {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.draft-node-row {
  border: 1px solid #cbd5e1;
  border-radius: 8px;
  padding: 8px;
  background: #f8fafc;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.draft-node-top,
.draft-node-bottom {
  display: flex;
  gap: 6px;
  align-items: center;
}
.level-select {
  width: 110px;
}
.parent-select {
  flex: 1;
}
.page-input-lbl {
  display: flex;
  align-items: center;
  gap: 4px;
  font-size: 12px;
  color: #475569;
}
.page-num {
  width: 68px;
}
.editor-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
.proof-header {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: flex-start;
  gap: 10px;
  margin-bottom: 12px;
}
.sub-note {
  font-size: 12px;
  color: #64748b;
}
.proof-filters {
  display: flex;
  gap: 10px;
  align-items: center;
}
.checkbox-label {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 13px;
}
.page-pills {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-bottom: 14px;
}
.page-pill {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 4px 10px;
  border-radius: 6px;
  border: 1px solid #cbd5e1;
  background: #ffffff;
  font-size: 12px;
  cursor: pointer;
}
.page-pill.qf-low_confidence {
  border-color: #f59e0b;
  background: #fef3c7;
  color: #92400e;
}
.page-pill.qf-needs_review {
  border-color: #ef4444;
  background: #fee2e2;
  color: #991b1b;
}
.page-pill.active {
  box-shadow: 0 0 0 2px #2563eb;
  font-weight: 700;
}
.pill-tag {
  font-size: 10px;
  opacity: 0.8;
}
.compare-toolbar {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  padding-bottom: 10px;
  margin-bottom: 12px;
  border-bottom: 1px solid #e2e8f0;
}
.page-status-info,
.page-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  align-items: center;
}
.compare-split {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 14px;
}
@media (max-width: 900px) {
  .compare-split {
    grid-template-columns: 1fr;
  }
}
.original-img-box,
.parsed-md-box {
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  background: #fbfdff;
  padding: 10px;
}
.pane-label {
  font-size: 12px;
  font-weight: 600;
  color: #475569;
  margin-bottom: 8px;
}
.page-img {
  width: 100%;
  height: auto;
  border-radius: 4px;
  border: 1px solid #e2e8f0;
}
.preview-scroll {
  max-height: 75vh;
  overflow-y: auto;
  padding: 4px 6px;
}
.md-editor {
  font-family: ui-monospace, monospace;
  font-size: 13px;
  line-height: 1.55;
}
.empty-hint {
  padding: 28px 14px;
  text-align: center;
  color: #64748b;
  font-size: 13px;
}
.vlm-modal {
  width: min(860px, 96vw);
}
.modal-desc {
  margin: 4px 0 12px;
  font-size: 13px;
  color: #475569;
}
.offset-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 16px;
  margin-bottom: 12px;
}
.offset-input {
  width: 90px;
}
.hint-sm {
  font-size: 12px;
  color: #64748b;
}
.candidates-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(150px, 1fr));
  gap: 10px;
  max-height: 55vh;
  overflow-y: auto;
  padding: 4px;
}
.cand-card {
  border: 2px solid #e2e8f0;
  border-radius: 8px;
  padding: 6px;
  background: #ffffff;
  cursor: pointer;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 4px;
  font-size: 12px;
}
.cand-card.selected {
  border-color: #2563eb;
  background: #eff6ff;
  font-weight: 700;
}
.cand-card img {
  width: 100%;
  height: auto;
  border-radius: 4px;
}
.modal-footer {
  margin-top: 14px;
  display: flex;
  justify-content: flex-end;
  gap: 8px;
}
</style>
