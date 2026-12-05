<template>
  <div class="le-page">
    <div class="le-page-header">
      <div>
        <h1 class="le-page-title">本地题库与天津历年真题库</h1>
        <p class="le-page-subtitle">
          支持天津真题多格式（JSON / Markdown / Word / PDF）批量去重导入、多维条件检索、手工编录修订与组卷使用次数追踪
        </p>
      </div>
      <div class="header-btns">
        <button
          type="button"
          class="le-btn le-btn-primary"
          data-testid="bank-create-btn"
          @click="openCreateModal"
        >
          + 手工新建题目
        </button>
      </div>
    </div>

    <div v-if="noticeMsg" class="le-alert le-alert-success">{{ noticeMsg }}</div>
    <div v-if="errorMsg" class="le-alert le-alert-danger">{{ errorMsg }}</div>

    <!-- 批量导入天津真题区域 -->
    <section class="le-card">
      <div class="sec-head">
        <div>
          <h2 class="le-card-title">批量导入天津历年真题（自动哈希去重）</h2>
          <p class="sub-hint">
            支持导入 .json、.md、.docx 或 .pdf 格式真题文件；系统将按题干/选项/答案归一化指纹自动跳过重复题目
          </p>
        </div>
      </div>

      <div class="le-grid-4 import-grid">
        <div class="le-field">
          <label class="le-field-label">真题文件 *</label>
          <input
            ref="importFileRef"
            type="file"
            accept=".json,.md,.markdown,.docx,.pdf"
            class="file-input"
            data-testid="bank-import-file"
            @change="onImportFileChange"
          />
        </div>
        <div class="le-field">
          <label class="le-field-label">学段 *</label>
          <select
            v-model="importForm.stage"
            class="le-select"
            data-testid="bank-import-stage"
          >
            <option value="primary">小学</option>
            <option value="junior">初中</option>
            <option value="senior">高中</option>
          </select>
        </div>
        <div class="le-field">
          <label class="le-field-label">学科 *</label>
          <input
            v-model="importForm.subject"
            class="le-input"
            placeholder="如：数学 / 语文 / 英语"
            data-testid="bank-import-subject"
          />
        </div>
        <div class="le-field">
          <label class="le-field-label">年级</label>
          <input
            v-model="importForm.grade"
            class="le-input"
            placeholder="如：七年级 / 九年级"
            data-testid="bank-import-grade"
          />
        </div>
        <div class="le-field">
          <label class="le-field-label">真题年份</label>
          <input
            v-model="importForm.exam_year"
            class="le-input"
            placeholder="如：2024"
            data-testid="bank-import-year"
          />
        </div>
        <div class="le-field">
          <label class="le-field-label">所属区县</label>
          <input
            v-model="importForm.district"
            class="le-input"
            placeholder="默认 天津"
            data-testid="bank-import-district"
          />
        </div>
        <div class="le-field">
          <label class="le-field-label">来源名称 / 版本</label>
          <input
            v-model="importForm.publisher_version"
            class="le-input"
            placeholder="如：2024天津中考 / 人教版"
            data-testid="bank-import-publisher"
          />
        </div>
        <div class="le-field">
          <label class="le-field-label">归属单元标签（可选）</label>
          <input
            v-model="importForm.unit_tag"
            class="le-input"
            placeholder="如：一元一次方程"
            data-testid="bank-import-unit"
          />
        </div>
      </div>

      <div class="import-actions">
        <button
          type="button"
          class="le-btn le-btn-primary"
          :disabled="importing || !importFile"
          data-testid="bank-import-submit"
          @click="handleImport"
        >
          {{ importing ? '正在解析并去重入库...' : '开始批量导入真题' }}
        </button>
      </div>

      <div v-if="importResult" class="import-result-box" data-testid="bank-import-result">
        <div class="le-alert le-alert-info">
          解析总题数：<strong>{{ importResult.total_parsed }}</strong> ｜
          成功入库：<strong>{{ importResult.imported_count }}</strong> 道 ｜
          哈希去重跳过：<strong>{{ importResult.skipped_duplicate_count ?? importResult.duplicate_count }}</strong> 道 ｜
          解析/校验失败：<strong>{{ importResult.failed_count }}</strong> 道
        </div>
        <ul v-if="importResult.errors && importResult.errors.length > 0" class="import-errors">
          <li v-for="(err, idx) in importResult.errors" :key="idx">{{ err }}</li>
        </ul>
      </div>
    </section>

    <!-- 多维筛选与题目检索区 -->
    <section class="le-card">
      <div class="sec-head">
        <h2 class="le-card-title">题库检索（共匹配 {{ totalCount }} 道题）</h2>
        <div class="pager-info">
          <button
            type="button"
            class="le-btn le-btn-sm"
            :disabled="offset <= 0 || loading"
            @click="prevPage"
          >
            上一页
          </button>
          <span class="page-text">第 {{ currentPage }} 页</span>
          <button
            type="button"
            class="le-btn le-btn-sm"
            :disabled="offset + pageSize >= totalCount || loading"
            @click="nextPage"
          >
            下一页
          </button>
        </div>
      </div>

      <div class="filters-bar">
        <select v-model="filters.stage" class="le-select filter-ctrl" data-testid="bank-filter-stage">
          <option value="">全部学段</option>
          <option value="primary">小学</option>
          <option value="junior">初中</option>
          <option value="senior">高中</option>
        </select>
        <input
          v-model="filters.subject"
          class="le-input filter-ctrl"
          placeholder="学科（如 数学）"
          data-testid="bank-filter-subject"
          @keyup.enter="searchFromStart"
        />
        <select v-model="filters.question_type" class="le-select filter-ctrl" data-testid="bank-filter-type">
          <option value="">全部题型</option>
          <option value="single_choice">单选题 (single_choice)</option>
          <option value="multi_choice">多选题 (multi_choice)</option>
          <option value="fill_blank">填空题 (fill_blank)</option>
          <option value="true_false">判断题 (true_false)</option>
          <option value="calculation">计算题 (calculation)</option>
          <option value="short_answer">简答/解答题 (short_answer)</option>
          <option value="reading_comprehension">阅读理解 (reading_comprehension)</option>
          <option value="cloze">完形填空 (cloze)</option>
          <option value="writing">写作 (writing)</option>
        </select>
        <select v-model="filters.source_origin" class="le-select filter-ctrl" data-testid="bank-filter-origin">
          <option value="">全部来源</option>
          <option value="tj_real_exam">天津真题 (tj_real_exam)</option>
          <option value="ai_verified">AI 过审沉淀 (ai_verified)</option>
          <option value="manual">手工录入 (manual)</option>
        </select>
        <select v-model="filters.difficulty" class="le-select filter-ctrl" data-testid="bank-filter-difficulty">
          <option value="">全部难度</option>
          <option value="easy">基础 (easy)</option>
          <option value="medium">中等 (medium)</option>
          <option value="hard">拔高 (hard)</option>
        </select>
        <input
          v-model="filters.keyword"
          class="le-input keyword-ctrl"
          placeholder="关键词检索题干/答案/考点..."
          data-testid="bank-filter-keyword"
          @keyup.enter="searchFromStart"
        />
        <button
          type="button"
          class="le-btn le-btn-primary le-btn-sm"
          :disabled="loading"
          data-testid="bank-search-btn"
          @click="searchFromStart"
        >
          检索题库
        </button>
        <button
          type="button"
          class="le-btn le-btn-sm"
          :disabled="loading"
          @click="resetFilters"
        >
          重置
        </button>
      </div>

      <div v-if="loading" class="empty-box">正在检索本地题库...</div>
      <div v-else-if="questions.length === 0" class="empty-box">
        暂无匹配的题库题目，您可以通过上方导入天津真题、点击右上角手工新建，或在组卷审校工作台一键沉淀试题。
      </div>

      <div v-else class="bank-list">
        <article v-for="q in questions" :key="q.id" class="bank-item-card" :data-testid="`bank-item-${q.id}`">
          <div class="item-head">
            <div class="item-badges">
              <span class="le-badge" :class="originBadgeClass(q.source_origin)">
                {{ formatSourceOrigin(q.source_origin) }}
              </span>
              <span class="le-badge le-badge-blue">{{ formatStage(q.stage) }} · {{ q.subject }}</span>
              <span v-if="q.grade" class="le-badge">{{ q.grade }}</span>
              <span class="le-badge">{{ formatQuestionType(q.question_type) }}</span>
              <span class="le-badge">{{ formatDifficulty(q.difficulty) }}</span>
              <span v-if="q.exam_year" class="le-badge">{{ q.exam_year }}年</span>
              <span v-if="q.district" class="le-badge">{{ q.district }}</span>
              <span v-if="q.unit_tag" class="le-badge">{{ q.unit_tag }}</span>
              <span class="le-badge le-badge-green" :data-testid="`bank-used-${q.id}`">
                已组卷 {{ q.used_count }} 次
              </span>
            </div>
            <div class="item-ops">
              <button
                type="button"
                class="le-btn le-btn-sm"
                :data-testid="`bank-edit-${q.id}`"
                @click="openEditModal(q)"
              >
                编辑
              </button>
              <button
                type="button"
                class="le-btn le-btn-danger le-btn-sm"
                :data-testid="`bank-delete-${q.id}`"
                @click="handleDelete(q)"
              >
                删除
              </button>
            </div>
          </div>

          <div class="item-stem">
            <MarkdownLatexView :content="q.stem_md" />
          </div>

          <ul v-if="q.options && q.options.length > 0" class="item-options">
            <li v-for="(opt, idx) in q.options" :key="idx">
              <MarkdownLatexView :content="opt" />
            </li>
          </ul>

          <div v-if="q.knowledge_tags && q.knowledge_tags.length > 0" class="tags-row">
            <span class="tag-label">考点：</span>
            <span v-for="(tag, idx) in q.knowledge_tags" :key="idx" class="le-badge">{{ tag }}</span>
          </div>

          <details class="item-details">
            <summary>查看参考答案、解析与评分标准</summary>
            <div class="details-body">
              <div><strong>参考答案：</strong><MarkdownLatexView :content="q.answer_md || '暂无'" /></div>
              <div v-if="q.analysis_md">
                <strong>详细解析：</strong><MarkdownLatexView :content="q.analysis_md" />
              </div>
              <div v-if="q.scoring_rubric_md">
                <strong>评分标准：</strong><MarkdownLatexView :content="q.scoring_rubric_md" />
              </div>
            </div>
          </details>
        </article>
      </div>
    </section>

    <!-- 新建 / 编辑题目模态框 -->
    <div v-if="modalOpen" class="le-modal-mask" @click.self="modalOpen = false">
      <div class="le-modal modal-wide">
        <div class="modal-head">
          <h3>{{ editingId ? '编辑题库题目' : '手工新建题库题目' }}</h3>
          <button type="button" class="close-btn" @click="modalOpen = false">×</button>
        </div>

        <div v-if="modalError" class="le-alert le-alert-danger">{{ modalError }}</div>

        <div class="le-grid-3 mb-10">
          <div class="le-field">
            <label class="le-field-label">学段 *</label>
            <select v-model="form.stage" class="le-select" data-testid="bank-form-stage">
              <option value="primary">小学</option>
              <option value="junior">初中</option>
              <option value="senior">高中</option>
            </select>
          </div>
          <div class="le-field">
            <label class="le-field-label">学科 *</label>
            <input
              v-model="form.subject"
              class="le-input"
              placeholder="如：数学"
              data-testid="bank-form-subject"
            />
          </div>
          <div class="le-field">
            <label class="le-field-label">年级</label>
            <input v-model="form.grade" class="le-input" placeholder="如：七年级" />
          </div>
          <div class="le-field">
            <label class="le-field-label">题型 *</label>
            <select v-model="form.question_type" class="le-select" data-testid="bank-form-type">
              <option value="single_choice">单选题 (single_choice)</option>
              <option value="multi_choice">多选题 (multi_choice)</option>
              <option value="fill_blank">填空题 (fill_blank)</option>
              <option value="true_false">判断题 (true_false)</option>
              <option value="calculation">计算题 (calculation)</option>
              <option value="short_answer">简答/解答题 (short_answer)</option>
              <option value="reading_comprehension">阅读理解 (reading_comprehension)</option>
              <option value="cloze">完形填空 (cloze)</option>
              <option value="writing">写作 (writing)</option>
            </select>
          </div>
          <div class="le-field">
            <label class="le-field-label">难度</label>
            <select v-model="form.difficulty" class="le-select">
              <option value="easy">基础 (easy)</option>
              <option value="medium">中等 (medium)</option>
              <option value="hard">拔高 (hard)</option>
            </select>
          </div>
          <div class="le-field">
            <label class="le-field-label">来源标识</label>
            <select v-model="form.source_origin" class="le-select">
              <option value="manual">手工录入 (manual)</option>
              <option value="tj_real_exam">天津真题 (tj_real_exam)</option>
              <option value="ai_verified">AI 过审沉淀 (ai_verified)</option>
            </select>
          </div>
          <div class="le-field">
            <label class="le-field-label">年份</label>
            <input v-model="form.exam_year" class="le-input" placeholder="如：2024" />
          </div>
          <div class="le-field">
            <label class="le-field-label">区县</label>
            <input v-model="form.district" class="le-input" placeholder="如：天津 / 和平区" />
          </div>
          <div class="le-field">
            <label class="le-field-label">教材版本 / 来源名称</label>
            <input v-model="form.publisher_version" class="le-input" placeholder="如：人教版" />
          </div>
        </div>

        <div class="le-grid-2 mb-10">
          <div class="le-field">
            <label class="le-field-label">单元标签</label>
            <input v-model="form.unit_tag" class="le-input" placeholder="如：一元一次方程" />
          </div>
          <div class="le-field">
            <label class="le-field-label">考点标签（逗号分隔）</label>
            <input v-model="form.knowledgeTagsText" class="le-input" placeholder="如：解方程,去括号" />
          </div>
        </div>

        <div class="le-field mb-10">
          <div class="label-with-toggle">
            <label class="le-field-label">题干（支持 Markdown 与 LaTeX 公式 $...$） *</label>
            <button type="button" class="btn-link" @click="previewStem = !previewStem">
              {{ previewStem ? '收起公式预览' : '预览题干公式' }}
            </button>
          </div>
          <textarea
            v-model="form.stem_md"
            rows="4"
            class="le-textarea"
            data-testid="bank-form-stem"
            placeholder="请输入题干文本..."
          ></textarea>
          <div v-if="previewStem" class="stem-preview-box">
            <MarkdownLatexView :content="form.stem_md" />
          </div>
        </div>

        <div class="le-field mb-10">
          <label class="le-field-label">选项（每行一个选项，非选择题留空）</label>
          <textarea
            v-model="form.optionsText"
            rows="3"
            class="le-textarea"
            placeholder="A. 选项一&#10;B. 选项二"
          ></textarea>
        </div>

        <div class="le-field mb-10">
          <label class="le-field-label">参考答案</label>
          <textarea
            v-model="form.answer_md"
            rows="2"
            class="le-textarea"
            data-testid="bank-form-answer"
          ></textarea>
        </div>

        <div class="le-field mb-10">
          <label class="le-field-label">详细解析</label>
          <textarea v-model="form.analysis_md" rows="2" class="le-textarea"></textarea>
        </div>

        <div class="le-field mb-10">
          <label class="le-field-label">评分细则</label>
          <textarea v-model="form.scoring_rubric_md" rows="2" class="le-textarea"></textarea>
        </div>

        <div class="modal-footer">
          <button type="button" class="le-btn" @click="modalOpen = false">取消</button>
          <button
            type="button"
            class="le-btn le-btn-primary"
            :disabled="saving"
            data-testid="bank-form-save"
            @click="submitForm"
          >
            {{ saving ? '正在保存...' : editingId ? '保存修改' : '确认入库' }}
          </button>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue';
import {
  apiClient,
  type BankImportResult,
  type BankQuestion,
  type BankQuestionCreate,
} from '@/api/client';
import MarkdownLatexView from '@/components/MarkdownLatexView.vue';

const questions = ref<BankQuestion[]>([]);
const totalCount = ref(0);
const loading = ref(false);
const noticeMsg = ref('');
const errorMsg = ref('');

const pageSize = 20;
const offset = ref(0);
const currentPage = computed(() => Math.floor(offset.value / pageSize) + 1);

const filters = reactive({
  stage: '',
  subject: '',
  question_type: '',
  source_origin: '',
  difficulty: '',
  keyword: '',
});

const importFile = ref<File | null>(null);
const importFileRef = ref<HTMLInputElement | null>(null);
const importing = ref(false);
const importResult = ref<BankImportResult | null>(null);
const importForm = reactive({
  stage: 'junior',
  subject: '数学',
  grade: '',
  exam_year: '',
  district: '天津',
  publisher_version: '',
  unit_tag: '',
});

const modalOpen = ref(false);
const editingId = ref<string | null>(null);
const saving = ref(false);
const modalError = ref('');
const previewStem = ref(false);

const form = reactive({
  stage: 'junior',
  grade: '',
  subject: '数学',
  publisher_version: '',
  unit_tag: '',
  source_origin: 'manual',
  exam_year: '',
  district: '天津',
  question_type: 'single_choice',
  difficulty: 'medium',
  stem_md: '',
  optionsText: '',
  answer_md: '',
  analysis_md: '',
  scoring_rubric_md: '',
  knowledgeTagsText: '',
});

function formatStage(s: string): string {
  if (s === 'primary') return '小学';
  if (s === 'junior') return '初中';
  if (s === 'senior') return '高中';
  return s;
}

function formatSourceOrigin(origin: string): string {
  if (origin === 'tj_real_exam') return '天津真题';
  if (origin === 'ai_verified' || origin === 'ai_generated') return 'AI 过审沉淀';
  return '手工录入';
}

function originBadgeClass(origin: string): string {
  if (origin === 'tj_real_exam') return 'le-badge-yellow';
  if (origin === 'ai_verified' || origin === 'ai_generated') return 'le-badge-blue';
  return '';
}

function formatDifficulty(d: string): string {
  if (d === 'easy') return '基础';
  if (d === 'medium') return '中等';
  if (d === 'hard') return '拔高';
  return d;
}

function formatQuestionType(t: string): string {
  const map: Record<string, string> = {
    single_choice: '单选题',
    multi_choice: '多选题',
    fill_blank: '填空题',
    true_false: '判断题',
    calculation: '计算题',
    short_answer: '解答题',
    reading_comprehension: '阅读理解',
    cloze: '完形填空',
    listening_choice: '听力选择',
    writing: '写作',
  };
  return map[t] || t;
}

async function fetchQuestions() {
  loading.value = true;
  errorMsg.value = '';
  try {
    const res = await apiClient.listBankQuestions({
      stage: filters.stage || undefined,
      subject: filters.subject.trim() || undefined,
      question_type: filters.question_type || undefined,
      source_origin: filters.source_origin || undefined,
      difficulty: filters.difficulty || undefined,
      keyword: filters.keyword.trim() || undefined,
      limit: pageSize,
      offset: offset.value,
    });
    questions.value = res.items;
    totalCount.value = res.total;
  } catch (err) {
    errorMsg.value = err instanceof Error ? err.message : '加载本地题库失败';
  } finally {
    loading.value = false;
  }
}

function searchFromStart() {
  offset.value = 0;
  void fetchQuestions();
}

function resetFilters() {
  filters.stage = '';
  filters.subject = '';
  filters.question_type = '';
  filters.source_origin = '';
  filters.difficulty = '';
  filters.keyword = '';
  offset.value = 0;
  void fetchQuestions();
}

function prevPage() {
  if (offset.value >= pageSize) {
    offset.value -= pageSize;
    void fetchQuestions();
  }
}

function nextPage() {
  if (offset.value + pageSize < totalCount.value) {
    offset.value += pageSize;
    void fetchQuestions();
  }
}

function onImportFileChange(event: Event) {
  const input = event.target as HTMLInputElement;
  importFile.value = input.files?.[0] ?? null;
}

async function handleImport() {
  if (!importFile.value) return;
  if (!importForm.stage.trim() || !importForm.subject.trim()) {
    errorMsg.value = '批量导入真题请填写学段与学科';
    return;
  }
  importing.value = true;
  errorMsg.value = '';
  noticeMsg.value = '';
  try {
    const fd = new FormData();
    fd.append('file', importFile.value);
    fd.append('stage', importForm.stage);
    fd.append('subject', importForm.subject.trim());
    fd.append('grade', importForm.grade.trim());
    fd.append('exam_year', importForm.exam_year.trim());
    fd.append('district', importForm.district.trim() || '天津');
    fd.append('publisher_version', importForm.publisher_version.trim());
    fd.append('unit_tag', importForm.unit_tag.trim());

    const res = await apiClient.importBankRealExam(fd);
    importResult.value = res;
    noticeMsg.value = `真题批量导入完成：新增入库 ${res.imported_count} 道，去重跳过 ${res.skipped_duplicate_count ?? res.duplicate_count} 道。`;
    importFile.value = null;
    if (importFileRef.value) importFileRef.value.value = '';
    offset.value = 0;
    await fetchQuestions();
  } catch (err) {
    errorMsg.value = err instanceof Error ? err.message : '真题批量导入失败';
  } finally {
    importing.value = false;
  }
}

function openCreateModal() {
  editingId.value = null;
  modalError.value = '';
  previewStem.value = false;
  form.stage = 'junior';
  form.grade = '';
  form.subject = '数学';
  form.publisher_version = '';
  form.unit_tag = '';
  form.source_origin = 'manual';
  form.exam_year = '';
  form.district = '天津';
  form.question_type = 'single_choice';
  form.difficulty = 'medium';
  form.stem_md = '';
  form.optionsText = '';
  form.answer_md = '';
  form.analysis_md = '';
  form.scoring_rubric_md = '';
  form.knowledgeTagsText = '';
  modalOpen.value = true;
}

function openEditModal(q: BankQuestion) {
  editingId.value = q.id;
  modalError.value = '';
  previewStem.value = false;
  form.stage = q.stage || 'junior';
  form.grade = q.grade || '';
  form.subject = q.subject || '';
  form.publisher_version = q.publisher_version || '';
  form.unit_tag = q.unit_tag || '';
  form.source_origin = q.source_origin || 'manual';
  form.exam_year = q.exam_year || '';
  form.district = q.district || '天津';
  form.question_type = q.question_type || 'single_choice';
  form.difficulty = q.difficulty || 'medium';
  form.stem_md = q.stem_md || '';
  form.optionsText = (q.options || []).join('\n');
  form.answer_md = q.answer_md || '';
  form.analysis_md = q.analysis_md || '';
  form.scoring_rubric_md = q.scoring_rubric_md || '';
  form.knowledgeTagsText = (q.knowledge_tags || []).join('，');
  modalOpen.value = true;
}

async function submitForm() {
  modalError.value = '';
  if (!form.subject.trim() || !form.stem_md.trim()) {
    modalError.value = '请填写学科与题干正文';
    return;
  }

  saving.value = true;
  errorMsg.value = '';
  noticeMsg.value = '';

  const payload: BankQuestionCreate = {
    stage: form.stage,
    grade: form.grade.trim(),
    subject: form.subject.trim(),
    publisher_version: form.publisher_version.trim(),
    unit_tag: form.unit_tag.trim(),
    source_origin: form.source_origin,
    exam_year: form.exam_year.trim(),
    district: form.district.trim() || '天津',
    question_type: form.question_type,
    difficulty: form.difficulty,
    stem_md: form.stem_md.trim(),
    options: form.optionsText
      .split('\n')
      .map((s) => s.trim())
      .filter(Boolean),
    answer_md: form.answer_md.trim(),
    analysis_md: form.analysis_md.trim(),
    scoring_rubric_md: form.scoring_rubric_md.trim(),
    knowledge_tags: form.knowledgeTagsText
      .split(/[,，;；]+/)
      .map((s) => s.trim())
      .filter(Boolean),
  };

  try {
    if (editingId.value) {
      await apiClient.updateBankQuestion(editingId.value, payload);
      noticeMsg.value = '题目修订已保存。';
    } else {
      const created = await apiClient.createBankQuestion(payload);
      noticeMsg.value = created.duplicate
        ? `检测到内容指纹完全相同的题目，已自动去重复用原题（ID: ${created.id}）。`
        : '新题目已成功入库。';
    }
    modalOpen.value = false;
    await fetchQuestions();
  } catch (err) {
    modalError.value = err instanceof Error ? err.message : '保存题库题目失败';
  } finally {
    saving.value = false;
  }
}

async function handleDelete(q: BankQuestion) {
  if (!window.confirm('确定从本地题库彻底删除该题目吗？')) return;
  errorMsg.value = '';
  noticeMsg.value = '';
  try {
    await apiClient.deleteBankQuestion(q.id);
    noticeMsg.value = '已删除题库题目。';
    await fetchQuestions();
  } catch (err) {
    errorMsg.value = err instanceof Error ? err.message : '删除题目失败';
  }
}

onMounted(() => {
  void fetchQuestions();
});
</script>

<style scoped>
.header-btns {
  display: flex;
  gap: 8px;
}
.sec-head {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  margin-bottom: 12px;
}
.sec-head .le-card-title {
  margin: 0;
}
.sub-hint {
  margin: 2px 0 0;
  font-size: 12px;
  color: #64748b;
}
.le-grid-4 {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 12px;
}
@media (max-width: 960px) {
  .le-grid-4 {
    grid-template-columns: repeat(2, 1fr);
  }
}
.import-grid {
  margin-bottom: 12px;
}
.file-input {
  font-size: 12px;
}
.import-actions {
  display: flex;
  justify-content: flex-end;
}
.import-result-box {
  margin-top: 12px;
}
.import-errors {
  margin: 6px 0 0;
  padding-left: 18px;
  font-size: 12px;
  color: #b91c1c;
}
.pager-info {
  display: flex;
  align-items: center;
  gap: 8px;
}
.page-text {
  font-size: 12px;
  color: #475569;
}
.filters-bar {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
  margin-bottom: 14px;
}
.filter-ctrl {
  width: 145px;
}
.keyword-ctrl {
  flex: 1;
  min-width: 180px;
}
.empty-box {
  padding: 30px 16px;
  text-align: center;
  color: #64748b;
  font-size: 13px;
  background: #f8fafc;
  border-radius: 8px;
}
.bank-list {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.bank-item-card {
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  padding: 12px 14px;
  background: #fbfdff;
}
.item-head {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  margin-bottom: 8px;
}
.item-badges,
.item-ops {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  align-items: center;
}
.item-stem {
  margin-bottom: 6px;
}
.item-options {
  list-style: none;
  padding: 0;
  margin: 6px 0;
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(220px, 1fr));
  gap: 6px;
}
.tags-row {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  align-items: center;
  margin-top: 6px;
}
.tag-label {
  font-size: 12px;
  color: #64748b;
}
.item-details {
  margin-top: 8px;
  font-size: 13px;
}
.item-details summary {
  cursor: pointer;
  color: #2563eb;
  font-weight: 500;
}
.details-body {
  margin-top: 8px;
  padding: 8px 10px;
  background: #ffffff;
  border: 1px solid #e2e8f0;
  border-radius: 6px;
}
.modal-wide {
  width: min(760px, 96vw);
}
.modal-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 12px;
}
.modal-head h3 {
  margin: 0;
}
.close-btn {
  border: none;
  background: transparent;
  font-size: 22px;
  cursor: pointer;
  color: #64748b;
}
.mb-10 {
  margin-bottom: 10px;
}
.label-with-toggle {
  display: flex;
  justify-content: space-between;
  align-items: center;
}
.btn-link {
  border: none;
  background: transparent;
  color: #2563eb;
  font-size: 12px;
  cursor: pointer;
}
.stem-preview-box {
  margin-top: 6px;
  padding: 8px 10px;
  border: 1px solid #cbd5e1;
  border-radius: 6px;
  background: #f8fafc;
}
.modal-footer {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  margin-top: 12px;
}
</style>
