<template>
  <div class="le-page">
    <div class="le-page-header">
      <div>
        <div class="breadcrumb">
          <RouterLink v-if="guide?.textbook_id" :to="`/textbooks/${guide.textbook_id}`">
            ← 返回教材工作台
          </RouterLink>
          <RouterLink v-else to="/">← 返回教材书架</RouterLink>
        </div>
        <h1 class="le-page-title">六大板块知识点讲义工作台</h1>
        <p class="le-page-subtitle">
          含知识脉络思维导图、核心知识点、重难点剖析、易错点辨析、典型例题精讲与天津考情提示
        </p>
      </div>

      <div class="header-controls">
        <select v-model="granularity" class="le-select gran-select" @change="loadGuide">
          <option value="unit">整单元整合 (unit)</option>
          <option value="lesson">单课节精细 (lesson)</option>
        </select>

        <button
          type="button"
          class="le-btn le-btn-primary"
          :disabled="generating"
          @click="handleGenerate"
        >
          {{ generating ? '已提交生成任务...' : guide ? '重新生成讲义' : 'AI 生成讲义' }}
        </button>

        <template v-if="guide">
          <button type="button" class="le-btn" @click="editMode = !editMode">
            {{ editMode ? '预览阅读模式' : '在线编辑六大板块' }}
          </button>
          <button
            v-if="editMode"
            type="button"
            class="le-btn le-btn-success"
            :disabled="saving"
            @click="handleSave"
          >
            {{ saving ? '保存中...' : '保存修订' }}
          </button>
          <button
            type="button"
            class="le-btn le-btn-warning"
            :disabled="!guide.has_previous_snapshot || saving"
            @click="handleRollback"
          >
            单步回滚
          </button>
          <div class="export-group">
            <a :href="apiClient.getKnowledgeExportUrl(guide.id, 'pdf')" class="le-btn le-btn-sm">
              导出 PDF
            </a>
            <a :href="apiClient.getKnowledgeExportUrl(guide.id, 'docx')" class="le-btn le-btn-sm">
              导出 Word
            </a>
            <a :href="apiClient.getKnowledgeExportUrl(guide.id, 'md')" class="le-btn le-btn-sm">
              导出 MD
            </a>
          </div>
        </template>
      </div>
    </div>

    <div v-if="noticeMsg" class="le-alert le-alert-success">{{ noticeMsg }}</div>
    <div v-if="errorMsg" class="le-alert le-alert-danger">{{ errorMsg }}</div>

    <div v-if="loading" class="le-card empty-box">正在加载知识点讲义...</div>

    <div v-else-if="!guide" class="le-card empty-box">
      <p>当前单元（粒度：{{ granularity === 'unit' ? '整单元' : '单课节' }}）尚未生成知识点讲义。</p>
      <p class="hint-sub">注意：生成讲义前，请先在教材工作台完成本单元的逐页混合解析。</p>
      <button type="button" class="le-btn le-btn-primary" @click="handleGenerate">
        立即生成六大板块讲义
      </button>
    </div>

    <div v-else class="guide-layout">
      <div class="version-bar le-card">
        <div class="ver-left">
          <span class="le-badge le-badge-blue">版本 v{{ guide.version }}</span>
          <span v-if="guide.is_user_edited" class="le-badge le-badge-green">已人工精编修订</span>
          <span v-else class="le-badge">AI 初版生成</span>
          <span class="ver-time">最近更新：{{ guide.updated_at }}</span>
        </div>
      </div>

      <!-- 1. 知识脉络导图 -->
      <section class="le-card">
        <h2 class="le-card-title">一、知识脉络思维导图</h2>
        <div v-if="editMode" class="le-field mb-12">
          <label class="le-field-label">Mermaid 导图源码（实时安全预览）</label>
          <textarea v-model="draftSections.mindmap_mermaid" rows="6" class="le-textarea mono"></textarea>
        </div>
        <MermaidDiagram :code="draftSections.mindmap_mermaid" title="单元知识结构图" />
      </section>

      <!-- 2. 核心知识点 -->
      <section class="le-card">
        <div class="sec-head">
          <h2 class="le-card-title">二、核心知识点精讲</h2>
          <button v-if="editMode" type="button" class="le-btn le-btn-sm" @click="addCorePoint">
            + 新增知识点
          </button>
        </div>

        <div v-for="(pt, idx) in draftSections.core_points" :key="idx" class="sub-item-card">
          <template v-if="editMode">
            <div class="item-edit-row">
              <input v-model="pt.title" class="le-input" placeholder="知识点标题" />
              <input
                :value="pt.page_refs.join(',')"
                class="le-input refs-input"
                placeholder="页码如 12,13"
                @input="updatePageRefs(idx, ($event.target as HTMLInputElement).value)"
              />
              <button type="button" class="le-btn le-btn-danger le-btn-sm" @click="draftSections.core_points.splice(idx, 1)">
                删除
              </button>
            </div>
            <input v-model="pt.summary" class="le-input mb-6" placeholder="核心摘要" />
            <textarea v-model="pt.detail_md" rows="4" class="le-textarea" placeholder="详细解析（支持 Markdown 与 LaTeX 公式）"></textarea>
          </template>
          <template v-else>
            <div class="item-header">
              <strong>{{ idx + 1 }}. {{ pt.title }}</strong>
              <span v-if="pt.page_refs.length" class="le-badge">
                教材 P{{ pt.page_refs.join(', P') }}
              </span>
            </div>
            <p v-if="pt.summary" class="item-summary">{{ pt.summary }}</p>
            <MarkdownLatexView v-if="pt.detail_md" :content="pt.detail_md" />
          </template>
        </div>
      </section>

      <!-- 3. 重难点剖析 -->
      <section class="le-card">
        <div class="sec-head">
          <h2 class="le-card-title">三、重难点突破剖析</h2>
          <button v-if="editMode" type="button" class="le-btn le-btn-sm" @click="addDifficultyItem">
            + 新增重难点
          </button>
        </div>
        <div v-for="(item, idx) in draftSections.key_difficulties" :key="idx" class="sub-item-card">
          <template v-if="editMode">
            <div class="item-edit-row">
              <input
                :value="asText(item.title)"
                class="le-input"
                placeholder="重难点标题"
                @input="setField(item, 'title', ($event.target as HTMLInputElement).value)"
              />
              <button type="button" class="le-btn le-btn-danger le-btn-sm" @click="draftSections.key_difficulties.splice(idx, 1)">
                删除
              </button>
            </div>
            <textarea
              :value="asText(item.difficulty_analysis)"
              rows="2"
              class="le-textarea mb-6"
              placeholder="难点成因剖析"
              @input="setField(item, 'difficulty_analysis', ($event.target as HTMLTextAreaElement).value)"
            ></textarea>
            <textarea
              :value="asText(item.breakthrough_method)"
              rows="2"
              class="le-textarea"
              placeholder="突破方法与解题策略"
              @input="setField(item, 'breakthrough_method', ($event.target as HTMLTextAreaElement).value)"
            ></textarea>
          </template>
          <template v-else>
            <div class="item-header">
              <strong>{{ item.title || item.topic || `重难点 ${idx + 1}` }}</strong>
            </div>
            <div v-for="(val, key) in filterDisplayFields(item)" :key="key" class="kv-block">
              <span class="kv-label">{{ formatDictFieldLabel(String(key)) }}：</span>
              <MarkdownLatexView :content="String(val)" />
            </div>
          </template>
        </div>
      </section>

      <!-- 4. 易错点辨析 -->
      <section class="le-card">
        <div class="sec-head">
          <h2 class="le-card-title">四、高频易错点辨析</h2>
          <button v-if="editMode" type="button" class="le-btn le-btn-sm" @click="addPitfallItem">
            + 新增易错点
          </button>
        </div>
        <div v-for="(item, idx) in draftSections.common_pitfalls" :key="idx" class="sub-item-card pitfall-card">
          <template v-if="editMode">
            <div class="item-edit-row">
              <input
                :value="asText(item.title)"
                class="le-input"
                placeholder="易错点标题"
                @input="setField(item, 'title', ($event.target as HTMLInputElement).value)"
              />
              <button type="button" class="le-btn le-btn-danger le-btn-sm" @click="draftSections.common_pitfalls.splice(idx, 1)">
                删除
              </button>
            </div>
            <textarea
              :value="asText(item.misconception)"
              rows="2"
              class="le-textarea mb-6"
              placeholder="常见误区"
              @input="setField(item, 'misconception', ($event.target as HTMLTextAreaElement).value)"
            ></textarea>
            <textarea
              :value="asText(item.correction)"
              rows="2"
              class="le-textarea"
              placeholder="纠偏正解"
              @input="setField(item, 'correction', ($event.target as HTMLTextAreaElement).value)"
            ></textarea>
          </template>
          <template v-else>
            <div class="item-header">
              <strong>{{ item.title || `易错点 ${idx + 1}` }}</strong>
            </div>
            <div v-for="(val, key) in filterDisplayFields(item)" :key="key" class="kv-block">
              <span class="kv-label">{{ formatDictFieldLabel(String(key)) }}：</span>
              <MarkdownLatexView :content="String(val)" />
            </div>
          </template>
        </div>
      </section>

      <!-- 5. 典型例题精讲 -->
      <section class="le-card">
        <div class="sec-head">
          <h2 class="le-card-title">五、典型例题与变式训练</h2>
          <button v-if="editMode" type="button" class="le-btn le-btn-sm" @click="addExample">
            + 新增例题
          </button>
        </div>
        <div v-for="(ex, idx) in draftSections.worked_examples" :key="idx" class="sub-item-card">
          <template v-if="editMode">
            <div class="item-edit-row">
              <input v-model="ex.title" class="le-input" placeholder="例题标题" />
              <button type="button" class="le-btn le-btn-danger le-btn-sm" @click="draftSections.worked_examples.splice(idx, 1)">
                删除
              </button>
            </div>
            <textarea v-model="ex.problem_md" rows="3" class="le-textarea mb-6" placeholder="例题题干"></textarea>
            <textarea v-model="ex.hint_md" rows="2" class="le-textarea mb-6" placeholder="思路点拨"></textarea>
            <textarea v-model="ex.solution_md" rows="3" class="le-textarea mb-6" placeholder="规范解答"></textarea>
            <textarea v-model="ex.variation_md" rows="2" class="le-textarea" placeholder="变式巩固"></textarea>
          </template>
          <template v-else>
            <div class="item-header">
              <strong>例 {{ idx + 1 }}：{{ ex.title }}</strong>
            </div>
            <div class="ex-part">
              <span class="ex-tag">题干</span>
              <MarkdownLatexView :content="ex.problem_md" />
            </div>
            <div v-if="ex.hint_md" class="ex-part">
              <span class="ex-tag">思路点拨</span>
              <MarkdownLatexView :content="ex.hint_md" />
            </div>
            <div v-if="ex.solution_md" class="ex-part">
              <span class="ex-tag">规范解答</span>
              <MarkdownLatexView :content="ex.solution_md" />
            </div>
            <div v-if="ex.variation_md" class="ex-part">
              <span class="ex-tag">变式训练</span>
              <MarkdownLatexView :content="ex.variation_md" />
            </div>
          </template>
        </div>
      </section>

      <!-- 6. 天津考情提示 -->
      <section class="le-card">
        <div class="sec-head">
          <h2 class="le-card-title">六、天津本地考情与命题导向提示</h2>
          <button v-if="editMode" type="button" class="le-btn le-btn-sm" @click="draftSections.tianjin_exam_tips.push('')">
            + 新增考情提示
          </button>
        </div>
        <div v-if="editMode" class="tips-edit">
          <div v-for="(_tip, idx) in draftSections.tianjin_exam_tips" :key="idx" class="item-edit-row">
            <input v-model="draftSections.tianjin_exam_tips[idx]" class="le-input" placeholder="考情提示内容" />
            <button type="button" class="le-btn le-btn-danger le-btn-sm" @click="draftSections.tianjin_exam_tips.splice(idx, 1)">
              删
            </button>
          </div>
        </div>
        <ul v-else class="tips-list">
          <li v-for="(tip, idx) in draftSections.tianjin_exam_tips" :key="idx">
            <MarkdownLatexView :content="tip" />
          </li>
        </ul>
      </section>

      <!-- 讲义配图资产管理 -->
      <section class="le-card">
        <h2 class="le-card-title">讲义配图资产管理</h2>
        <FigureUploader
          owner-type="knowledge"
          :owner-id="guide.id"
          :assets="guideFigures"
          @changed="loadFigures"
        />
      </section>
    </div>
  </div>
</template>

<script setup lang="ts">
import { onMounted, onUnmounted, reactive, ref, watch } from 'vue';
import { RouterLink } from 'vue-router';
import {
  apiClient,
  type FigureAsset,
  type GranularityType,
  type KnowledgeGuide,
  type KnowledgeSections,
} from '@/api/client';
import FigureUploader from '@/components/FigureUploader.vue';
import MarkdownLatexView from '@/components/MarkdownLatexView.vue';
import MermaidDiagram from '@/components/MermaidDiagram.vue';
import { useTaskStore } from '@/stores/tasks';

const props = defineProps<{
  unitId: string;
}>();

const taskStore = useTaskStore();

const granularity = ref<GranularityType>('unit');
const guide = ref<KnowledgeGuide | null>(null);
const guideFigures = ref<FigureAsset[]>([]);
const loading = ref(false);
const generating = ref(false);
const saving = ref(false);
const editMode = ref(false);
const noticeMsg = ref('');
const errorMsg = ref('');

const draftSections = reactive<KnowledgeSections>({
  mindmap_mermaid: '',
  core_points: [],
  key_difficulties: [],
  common_pitfalls: [],
  worked_examples: [],
  tianjin_exam_tips: [],
});

function syncDraftFromGuide(data: KnowledgeGuide) {
  draftSections.mindmap_mermaid = data.sections.mindmap_mermaid || '';
  draftSections.core_points = JSON.parse(JSON.stringify(data.sections.core_points || []));
  draftSections.key_difficulties = JSON.parse(JSON.stringify(data.sections.key_difficulties || []));
  draftSections.common_pitfalls = JSON.parse(JSON.stringify(data.sections.common_pitfalls || []));
  draftSections.worked_examples = JSON.parse(JSON.stringify(data.sections.worked_examples || []));
  draftSections.tianjin_exam_tips = [...(data.sections.tianjin_exam_tips || [])];
}

async function loadFigures() {
  if (!guide.value) return;
  try {
    const res = await apiClient.listFigures('knowledge', guide.value.id);
    guideFigures.value = res.items;
  } catch {
    guideFigures.value = [];
  }
}

async function loadGuide() {
  loading.value = true;
  errorMsg.value = '';
  try {
    const data = await apiClient.getUnitKnowledge(props.unitId, granularity.value);
    guide.value = data;
    syncDraftFromGuide(data);
    await loadFigures();
  } catch (err) {
    guide.value = null;
    guideFigures.value = [];
    // 404 为尚未生成讲义，不视作异常故障
    const msg = err instanceof Error ? err.message : '';
    if (!msg.includes('尚未生成')) {
      errorMsg.value = msg;
    }
  } finally {
    loading.value = false;
  }
}

async function handleGenerate() {
  generating.value = true;
  errorMsg.value = '';
  noticeMsg.value = '';
  try {
    const res = await apiClient.generateUnitKnowledge(props.unitId, {
      sync: false,
      granularity: granularity.value,
    });
    if ('task_id' in res) {
      noticeMsg.value = '已提交六大板块讲义生成任务，完成后将自动加载。';
      await taskStore.trackNewTask(res.task_id, true);
    } else {
      guide.value = res;
      syncDraftFromGuide(res);
      await loadFigures();
    }
  } catch (err) {
    errorMsg.value = err instanceof Error ? err.message : '发起讲义生成失败';
  } finally {
    generating.value = false;
  }
}

async function handleSave() {
  if (!guide.value) return;
  saving.value = true;
  errorMsg.value = '';
  noticeMsg.value = '';
  try {
    const payload: KnowledgeSections = {
      mindmap_mermaid: draftSections.mindmap_mermaid,
      core_points: draftSections.core_points,
      key_difficulties: draftSections.key_difficulties,
      common_pitfalls: draftSections.common_pitfalls,
      worked_examples: draftSections.worked_examples,
      tianjin_exam_tips: draftSections.tianjin_exam_tips.filter((t) => t.trim().length > 0),
    };
    const updated = await apiClient.updateKnowledgeGuide(guide.value.id, payload);
    guide.value = updated;
    syncDraftFromGuide(updated);
    editMode.value = false;
    noticeMsg.value = `讲义修订已保存（当前版本 v${updated.version}，已自动保留历史快照）。`;
  } catch (err) {
    errorMsg.value = err instanceof Error ? err.message : '保存讲义失败';
  } finally {
    saving.value = false;
  }
}

async function handleRollback() {
  if (!guide.value) return;
  saving.value = true;
  errorMsg.value = '';
  noticeMsg.value = '';
  try {
    const restored = await apiClient.rollbackKnowledgeGuide(guide.value.id);
    guide.value = restored;
    syncDraftFromGuide(restored);
    noticeMsg.value = `已回滚至上一版本快照（当前版本 v${restored.version}）。`;
  } catch (err) {
    errorMsg.value = err instanceof Error ? err.message : '讲义回滚失败';
  } finally {
    saving.value = false;
  }
}

function addCorePoint() {
  draftSections.core_points.push({
    title: '新核心知识点',
    summary: '',
    detail_md: '',
    page_refs: [],
  });
}

function updatePageRefs(idx: number, raw: string) {
  const nums = raw
    .split(/[,，\s]+/)
    .map((s) => Number(s.trim()))
    .filter((n) => Number.isInteger(n) && n >= 1);
  draftSections.core_points[idx].page_refs = Array.from(new Set(nums));
}

function addDifficultyItem() {
  draftSections.key_difficulties.push({
    title: '新重难点',
    difficulty_analysis: '',
    breakthrough_method: '',
  });
}

function addPitfallItem() {
  draftSections.common_pitfalls.push({
    title: '新易错点',
    misconception: '',
    correction: '',
  });
}

function addExample() {
  draftSections.worked_examples.push({
    title: '新典型例题',
    problem_md: '',
    hint_md: '',
    solution_md: '',
    variation_md: '',
  });
}

const FIELD_LABELS: Record<string, string> = {
  difficulty_analysis: '难点剖析',
  breakthrough_method: '突破策略',
  misconception: '常见误区',
  correction: '纠偏正解',
  pitfall_tip: '防错提醒',
  description: '说明',
};

function asText(val: unknown): string {
  if (val === null || val === undefined) return '';
  return Array.isArray(val) ? val.join('、') : String(val);
}

function setField(obj: Record<string, unknown>, key: string, value: string) {
  obj[key] = value;
}

function formatDictFieldLabel(key: string): string {
  return FIELD_LABELS[key] || key;
}

function filterDisplayFields(obj: Record<string, unknown>): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const [k, v] of Object.entries(obj)) {
    if (k === 'title' || k === 'topic' || v === null || v === undefined || v === '') continue;
    out[k] = Array.isArray(v) ? v.join('、') : v;
  }
  return out;
}

let stopTaskListener: (() => void) | null = null;

onMounted(() => {
  void loadGuide();
  stopTaskListener = taskStore.onTaskSettled((task) => {
    if (task.task_type === 'knowledge_generate' && task.status === 'completed') {
      void loadGuide();
    }
  });
});

onUnmounted(() => {
  stopTaskListener?.();
});

watch(
  () => props.unitId,
  () => {
    void loadGuide();
  },
);
</script>

<style scoped>
.breadcrumb {
  margin-bottom: 6px;
  font-size: 13px;
}
.header-controls {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
}
.gran-select {
  width: 170px;
}
.export-group {
  display: inline-flex;
  gap: 6px;
}
.empty-box {
  text-align: center;
  padding: 40px 20px;
  color: #475569;
}
.hint-sub {
  font-size: 13px;
  color: #64748b;
}
.version-bar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 10px 16px;
}
.ver-left {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
}
.ver-time {
  font-size: 12px;
  color: #64748b;
}
.sec-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 12px;
}
.sec-head .le-card-title {
  margin: 0;
}
.sub-item-card {
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  padding: 12px 14px;
  background: #fbfdff;
  margin-bottom: 10px;
}
.pitfall-card {
  background: #fffbeb;
  border-color: #fde68a;
}
.item-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 6px;
  font-size: 15px;
  color: #0f172a;
}
.item-summary {
  margin: 0 0 6px;
  font-size: 13px;
  color: #475569;
  font-weight: 500;
}
.item-edit-row {
  display: flex;
  gap: 8px;
  margin-bottom: 8px;
  align-items: center;
}
.refs-input {
  width: 150px;
}
.mb-6 {
  margin-bottom: 6px;
}
.mb-12 {
  margin-bottom: 12px;
}
.mono {
  font-family: ui-monospace, monospace;
}
.kv-block {
  margin-top: 6px;
}
.kv-label {
  font-size: 12px;
  font-weight: 600;
  color: #475569;
}
.ex-part {
  margin-top: 8px;
}
.ex-tag {
  display: inline-block;
  padding: 1px 6px;
  border-radius: 4px;
  background: #e0f2fe;
  color: #0369a1;
  font-size: 11px;
  font-weight: 600;
  margin-bottom: 4px;
}
.tips-list {
  margin: 0;
  padding-left: 20px;
}
.tips-edit {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
</style>
