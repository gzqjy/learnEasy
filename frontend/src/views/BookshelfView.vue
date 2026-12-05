<template>
  <div class="le-page">
    <div class="le-page-header">
      <div>
        <h1 class="le-page-title">教材书架与获取中心</h1>
        <p class="le-page-subtitle">
          集中管理本地已入库教材，支持同步智慧教育平台目录、天津推荐版本匹配、本地 PDF 上传与目录扫描
        </p>
      </div>
      <div class="header-btns">
        <RouterLink to="/exams" class="le-btn le-btn-primary">前往智能组卷</RouterLink>
        <RouterLink to="/settings" class="le-btn">系统设置与天津映射</RouterLink>
      </div>
    </div>

    <div v-if="noticeMsg" class="le-alert le-alert-success">{{ noticeMsg }}</div>
    <div v-if="browserLoginState && browserLoginState.status === 'waiting_for_login'" class="le-alert le-alert-info browser-login-banner">
      <span>
        {{ browserLoginState.message }}（剩余 {{ browserLoginState.remaining_seconds }} 秒）
      </span>
      <button
        type="button"
        class="le-btn le-btn-danger le-btn-sm"
        :disabled="browserLoginBusy"
        @click="handleCancelBookshelfLogin"
      >
        取消登录
      </button>
    </div>
    <div v-if="errorMsg" class="le-alert le-alert-danger">
      <div>{{ errorMsg }}</div>
      <div
        v-if="isAuthErrorCode || isSafeHttpUrl(errorPreviewUrl) || errorFallbackHint"
        class="fallback-links"
      >
        <span v-if="errorFallbackHint">{{ errorFallbackHint }}</span>
        <button
          v-if="isAuthErrorCode"
          type="button"
          class="le-btn le-btn-primary le-btn-sm"
          data-testid="bookshelf-auth-quick-login"
          :disabled="browserLoginBusy || browserLoginWaiting"
          @click="handleStartBookshelfLogin"
        >
          {{ browserLoginWaiting ? '等待官方登录完成...' : '一键打开官方登录页刷新凭据' }}
        </button>
        <a
          v-if="errorPreviewUrl && isSafeHttpUrl(errorPreviewUrl)"
          :href="errorPreviewUrl.trim()"
          target="_blank"
          rel="noopener noreferrer"
          class="preview-anchor"
        >
          打开官方在线预览页
        </a>
        <RouterLink to="/settings?tab=platform" class="preview-anchor">前往设置配置本人平台凭据</RouterLink>
      </div>
    </div>

    <!-- 本地已入库教材书架 -->
    <section class="le-card">
      <div class="section-head">
        <h2 class="le-card-title">本地已入库教材（{{ textbooksStore.textbooks.length }} 本）</h2>
        <div class="filters-row">
          <select v-model="filterStage" class="le-select filter-ctrl" @change="loadBooks">
            <option value="">全部学段</option>
            <option value="primary">小学</option>
            <option value="junior">初中</option>
            <option value="senior">高中</option>
          </select>
          <input
            v-model="filterGrade"
            type="text"
            class="le-input filter-ctrl"
            placeholder="按年级筛选（如 7）"
            @keyup.enter="loadBooks"
          />
          <select v-model="filterSubject" class="le-select filter-ctrl" @change="loadBooks">
            <option value="">全部学科</option>
            <option v-for="sub in dynamicSubjects" :key="sub" :value="sub">{{ sub }}</option>
          </select>
          <button type="button" class="le-btn le-btn-sm" @click="loadBooks">刷新书架</button>
        </div>
      </div>

      <div v-if="textbooksStore.loadingBooks" class="empty-box">正在加载教材书架...</div>
      <div v-else-if="textbooksStore.textbooks.length === 0" class="empty-box">
        暂无本地教材，请通过下方「平台目录拉取」「本地 PDF 上传」或「扫描本地导入目录」添加教材。
      </div>

      <div v-else class="books-grid">
        <article v-for="book in textbooksStore.textbooks" :key="book.id" class="book-card">
          <div class="book-badges">
            <span class="le-badge le-badge-blue">{{ formatStage(book.stage) }}</span>
            <span v-if="book.grade" class="le-badge">{{ book.grade }}年级{{ book.term }}</span>
            <span v-if="book.subject" class="le-badge">{{ book.subject }}</span>
            <span class="le-badge" :class="tocStatusClass(book.toc_status)">
              {{ formatTocStatus(book.toc_status) }}
            </span>
          </div>

          <h3 class="book-title">{{ book.title }}</h3>
          <div class="book-meta">
            <div>版本：{{ book.publisher_version || '未标明' }} {{ book.edition_year }}</div>
            <div>总页数：{{ book.page_count }} 页 · 来源：{{ formatSourceType(book.source_type) }}</div>
          </div>

          <div class="book-actions">
            <RouterLink :to="`/textbooks/${book.id}`" class="le-btn le-btn-primary le-btn-sm">
              目录与解析工作台
            </RouterLink>
            <button
              type="button"
              class="le-btn le-btn-danger le-btn-sm"
              @click="confirmDeleteBook(book)"
            >
              删除
            </button>
          </div>
        </article>
      </div>
    </section>

    <!-- 教材获取三大通道 -->
    <section class="le-card">
      <div class="channel-tabs">
        <button
          type="button"
          class="le-btn"
          :class="{ 'le-btn-primary': activeTab === 'platform' }"
          @click="activeTab = 'platform'"
        >
          智慧教育平台目录检索
        </button>
        <button
          type="button"
          class="le-btn"
          :class="{ 'le-btn-primary': activeTab === 'upload' }"
          @click="activeTab = 'upload'"
        >
          上传本地 PDF 教材
        </button>
        <button
          type="button"
          class="le-btn"
          :class="{ 'le-btn-primary': activeTab === 'scan' }"
          @click="activeTab = 'scan'"
        >
          扫描本地导入目录
        </button>
      </div>

      <!-- 通道1：智慧教育平台目录同步与检索 -->
      <div v-if="activeTab === 'platform'" class="tab-panel">
        <div class="platform-bar">
          <button
            type="button"
            class="le-btn le-btn-primary"
            :disabled="textbooksStore.syncingCatalog"
            @click="handleSyncPlatform"
          >
            {{ textbooksStore.syncingCatalog ? '正在同步目录...' : '同步国家平台教材目录' }}
          </button>

          <button
            type="button"
            class="le-btn"
            data-testid="bookshelf-toolbar-login"
            :disabled="browserLoginBusy || browserLoginWaiting"
            @click="handleStartBookshelfLogin"
          >
            {{ browserLoginWaiting ? '等待官方登录...' : '一键登录智慧平台' }}
          </button>

          <select v-model="platFilter.stage" class="le-select filter-ctrl">
            <option value="">学段（不限）</option>
            <option value="primary">小学</option>
            <option value="junior">初中</option>
            <option value="senior">高中</option>
          </select>
          <input v-model="platFilter.grade" class="le-input filter-ctrl" placeholder="年级（如 7）" />
          <select v-model="platFilter.subject" class="le-select filter-ctrl">
            <option value="">学科（不限）</option>
            <option v-for="sub in dynamicSubjects" :key="sub" :value="sub">{{ sub }}</option>
          </select>
          <input
            v-model="platFilter.district"
            class="le-input filter-ctrl"
            placeholder="区县映射（默认 default）"
          />
          <input
            v-model="platFilter.keyword"
            class="le-input filter-ctrl"
            placeholder="关键词（书名/出版社）"
            @keyup.enter="handleSearchPlatform"
          />
          <label class="checkbox-label">
            <input v-model="platFilter.only_tianjin_matched" type="checkbox" />
            仅看天津推荐版本
          </label>
          <label class="checkbox-label">
            <input v-model="platFilter.only_latest_curriculum" type="checkbox" />
            仅看新课标/最新版
          </label>
          <button
            type="button"
            class="le-btn"
            :disabled="textbooksStore.loadingCatalog"
            @click="handleSearchPlatform"
          >
            检索缓存目录
          </button>
        </div>

        <div v-if="textbooksStore.platformCatalog.length === 0" class="empty-box">
          暂无检索结果，请先点击「同步国家平台教材目录」或调整筛选条件后点击「检索缓存目录」。
        </div>

        <div v-else class="catalog-table-wrap">
          <table class="catalog-table">
            <thead>
              <tr>
                <th>教材名称</th>
                <th>学段/年级/学科</th>
                <th>出版版本</th>
                <th>天津匹配状态</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="item in textbooksStore.platformCatalog" :key="item.content_id">
                <td>
                  <div class="cat-title">
                    {{ item.title }}
                    <span v-if="item.edition_badge" class="le-badge le-badge-blue ml-6">
                      {{ item.edition_badge }}
                    </span>
                  </div>
                  <div class="cat-id">ID: {{ item.content_id }}</div>
                </td>
                <td>{{ formatStage(item.stage) }} · {{ item.grade }} {{ item.term }} · {{ item.subject }}</td>
                <td>{{ item.publisher_version || '-' }}</td>
                <td>
                  <span v-if="item.tianjin_recommended" class="le-badge le-badge-green">
                    天津推荐（{{ item.matched_tianjin_version || `匹配度 ${item.match_score}` }}）
                  </span>
                  <span v-else class="le-badge">普通目录项</span>
                </td>
                <td>
                  <div class="row-actions">
                    <button
                      type="button"
                      class="le-btn le-btn-primary le-btn-sm"
                      :disabled="downloadingId === item.content_id"
                      @click="handleDownloadPlatform(item)"
                    >
                      {{ downloadingId === item.content_id ? '拉取中...' : '下载入库' }}
                    </button>
                    <a
                      v-if="isSafeHttpUrl(item.preview_url)"
                      :href="item.preview_url.trim()"
                      target="_blank"
                      rel="noopener noreferrer"
                      class="le-btn le-btn-sm"
                    >
                      官方预览
                    </a>
                  </div>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>

      <!-- 通道2：本地 PDF 上传 -->
      <div v-else-if="activeTab === 'upload'" class="tab-panel">
        <div class="le-grid-3">
          <div class="le-field">
            <label class="le-field-label">选择 PDF 文件 *</label>
            <input ref="uploadInputRef" type="file" accept="application/pdf,.pdf" @change="onUploadFile" />
          </div>
          <div class="le-field">
            <label class="le-field-label">教材名称</label>
            <input v-model="uploadForm.title" class="le-input" placeholder="留空默认使用文件名" />
          </div>
          <div class="le-field">
            <label class="le-field-label">学段</label>
            <select v-model="uploadForm.stage" class="le-select">
              <option value="primary">小学</option>
              <option value="junior">初中</option>
              <option value="senior">高中</option>
            </select>
          </div>
          <div class="le-field">
            <label class="le-field-label">年级</label>
            <input v-model="uploadForm.grade" class="le-input" placeholder="例如 7 / 高一" />
          </div>
          <div class="le-field">
            <label class="le-field-label">学期</label>
            <select v-model="uploadForm.term" class="le-select">
              <option value="上册">上册</option>
              <option value="下册">下册</option>
              <option value="全一册">全一册</option>
              <option value="必修第一册">必修第一册</option>
              <option value="必修第二册">必修第二册</option>
            </select>
          </div>
          <div class="le-field">
            <label class="le-field-label">学科</label>
            <input
              v-model="uploadForm.subject"
              list="tianjin-subjects-list"
              class="le-input"
              placeholder="如 数学 / 语文 / 英语"
            />
            <datalist id="tianjin-subjects-list">
              <option v-for="sub in dynamicSubjects" :key="sub" :value="sub" />
            </datalist>
          </div>
          <div class="le-field">
            <label class="le-field-label">出版版本</label>
            <input
              v-model="uploadForm.publisher_version"
              list="tianjin-publishers-list"
              class="le-input"
              placeholder="如 人教版 / 统编版 / 外研版"
            />
            <datalist id="tianjin-publishers-list">
              <option v-for="pub in dynamicPublishers" :key="pub" :value="pub" />
            </datalist>
          </div>
          <div class="le-field">
            <label class="le-field-label">版次年份</label>
            <input v-model="uploadForm.edition_year" class="le-input" placeholder="如 2024" />
          </div>
        </div>
        <div class="submit-row">
          <button
            type="button"
            class="le-btn le-btn-primary"
            :disabled="uploading || !uploadFile"
            @click="handleUploadPdf"
          >
            {{ uploading ? '校验并入库中...' : '校验魔数并上传入库' }}
          </button>
        </div>
      </div>

      <!-- 通道3：扫描本地导入目录 -->
      <div v-else class="tab-panel">
        <p class="scan-hint">
          扫描系统配置中 <code>paths.local_import_dir</code> 及其合法子目录下的所有 PDF 教材并自动 SHA-256 去重入库。
        </p>
        <div class="scan-bar">
          <input
            v-model="scanDir"
            class="le-input"
            placeholder="可选：指定配置的本地导入目录内子目录路径（留空扫描根目录）"
          />
          <button
            type="button"
            class="le-btn le-btn-primary"
            :disabled="scanning"
            @click="handleScanLocal"
          >
            {{ scanning ? '正在扫描...' : '立即扫描并导入' }}
          </button>
        </div>

        <div v-if="textbooksStore.lastScanResult" class="scan-result">
          <div class="le-alert le-alert-info">
            扫描目录：{{ textbooksStore.lastScanResult.directory }} ｜
            共发现 {{ textbooksStore.lastScanResult.total_scanned }} 份 PDF：
            新增入库 {{ textbooksStore.lastScanResult.imported_count }} 本，
            去重跳过 {{ textbooksStore.lastScanResult.skipped_count }} 本，
            失败 {{ textbooksStore.lastScanResult.failed_count }} 本。
          </div>
          <ul v-if="textbooksStore.lastScanResult.failed.length > 0" class="failed-list">
            <li v-for="fail in textbooksStore.lastScanResult.failed" :key="fail.path">
              {{ fail.filename }}：{{ fail.error }}
            </li>
          </ul>
        </div>
      </div>
    </section>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue';
import { RouterLink } from 'vue-router';
import { ApiError, type PlatformCatalogItem, type Textbook } from '@/api/client';
import { useSettingsStore } from '@/stores/settings';
import { useTextbooksStore } from '@/stores/textbooks';
import { useZxxBrowserLogin } from '@/composables/useZxxBrowserLogin';

const textbooksStore = useTextbooksStore();
const settingsStore = useSettingsStore();

const activeTab = ref<'platform' | 'upload' | 'scan'>('platform');
const filterStage = ref('');
const filterGrade = ref('');
const filterSubject = ref('');

const noticeMsg = ref('');
const errorMsg = ref('');
const errorCode = ref('');
const errorPreviewUrl = ref<string | null>(null);
const errorFallbackHint = ref<string | null>(null);
const downloadingId = ref<string | null>(null);

const isAuthErrorCode = computed(
  () => errorCode.value === 'AUTH_MISSING' || errorCode.value === 'AUTH_EXPIRED',
);

const {
  loginState: browserLoginState,
  busy: browserLoginBusy,
  isWaiting: browserLoginWaiting,
  startLogin: startBrowserLoginFlow,
  cancelLogin: cancelBrowserLoginFlow,
  syncStatus: syncBrowserLoginStatus,
} = useZxxBrowserLogin({
  onSucceeded: async (st) => {
    errorMsg.value = '';
    errorCode.value = '';
    errorPreviewUrl.value = null;
    errorFallbackHint.value = null;
    await settingsStore.fetchSettings().catch(() => undefined);
    noticeMsg.value = st.message || '已成功获取官方登录凭据，现在可直接点击「下载入库」拉取教材！';
  },
  onEnded: (st) => {
    if (st.status === 'timeout' || st.status === 'failed') {
      errorMsg.value = st.message || '官方登录引导已结束，未获取到有效凭据，请重试。';
    } else if (st.message) {
      noticeMsg.value = st.message;
    }
  },
  onError: (msg) => {
    errorMsg.value = msg;
  },
});

async function handleStartBookshelfLogin() {
  noticeMsg.value = '';
  await startBrowserLoginFlow();
}

async function handleCancelBookshelfLogin() {
  const st = await cancelBrowserLoginFlow();
  if (st?.message) {
    noticeMsg.value = st.message;
  }
}

const platFilter = reactive({
  stage: '',
  grade: '',
  term: '',
  subject: '',
  keyword: '',
  district: 'default',
  only_tianjin_matched: false,
  only_latest_curriculum: false,
});

const uploadFile = ref<File | null>(null);
const uploadInputRef = ref<HTMLInputElement | null>(null);
const uploading = ref(false);
const uploadForm = reactive({
  title: '',
  stage: 'junior',
  grade: '7',
  term: '上册',
  subject: '',
  publisher_version: '',
  edition_year: '',
});

const scanDir = ref('');
const scanning = ref(false);

const dynamicSubjects = computed(() => {
  const set = new Set<string>();
  for (const v of settingsStore.tianjinVersions) {
    if (v.subject) set.add(v.subject);
  }
  for (const b of textbooksStore.textbooks) {
    if (b.subject) set.add(b.subject);
  }
  return Array.from(set);
});

const dynamicPublishers = computed(() => {
  const set = new Set<string>();
  for (const v of settingsStore.tianjinVersions) {
    if (v.publisher_version) set.add(v.publisher_version);
  }
  return Array.from(set);
});

function isSafeHttpUrl(rawUrl: string | null | undefined): boolean {
  if (!rawUrl) return false;
  const trimmed = rawUrl.trim();
  if (!trimmed || /[\u0000-\u001f\u007f]/.test(trimmed)) {
    return false;
  }
  return /^https?:\/\//i.test(trimmed);
}

function clearMessages() {
  noticeMsg.value = '';
  errorMsg.value = '';
  errorCode.value = '';
  errorPreviewUrl.value = null;
  errorFallbackHint.value = null;
}

function captureError(err: unknown, fallback: string) {
  if (err instanceof ApiError) {
    errorCode.value = err.code;
    errorMsg.value = `[${err.code}] ${err.message}`;
    errorPreviewUrl.value = err.previewUrl ?? null;
    errorFallbackHint.value = err.fallbackHint ?? null;
  } else {
    errorCode.value = '';
    errorMsg.value = err instanceof Error ? err.message : fallback;
  }
}

function formatStage(stage: string): string {
  if (stage === 'primary') return '小学';
  if (stage === 'junior') return '初中';
  if (stage === 'senior') return '高中';
  return stage || '未设学段';
}

function formatTocStatus(status: string): string {
  if (status === 'ready') return '目录已就绪';
  if (status === 'pending') return '待划分目录';
  return status || '待处理';
}

function tocStatusClass(status: string): string {
  return status === 'ready' ? 'le-badge-green' : 'le-badge-yellow';
}

function formatSourceType(src: string): string {
  if (src === 'zxx') return '智慧教育平台';
  if (src === 'local') return '本地导入';
  return src;
}

async function loadBooks() {
  clearMessages();
  try {
    await textbooksStore.fetchTextbooks({
      stage: filterStage.value || undefined,
      grade: filterGrade.value.trim() || undefined,
      subject: filterSubject.value || undefined,
    });
  } catch (err) {
    captureError(err, '读取教材书架失败');
  }
}

async function handleSyncPlatform() {
  clearMessages();
  try {
    const res = await textbooksStore.syncPlatformCatalog();
    noticeMsg.value = `平台目录同步完成：共同步 ${res.synced_count} 条教材记录（${res.part_count} 个分片）。`;
    await handleSearchPlatform();
  } catch (err) {
    captureError(err, '同步平台目录失败');
  }
}

async function handleSearchPlatform() {
  clearMessages();
  try {
    await textbooksStore.queryPlatformCatalog({
      stage: platFilter.stage || undefined,
      grade: platFilter.grade.trim() || undefined,
      term: platFilter.term.trim() || undefined,
      subject: platFilter.subject || undefined,
      keyword: platFilter.keyword.trim() || undefined,
      district: platFilter.district.trim() || 'default',
      only_tianjin_matched: platFilter.only_tianjin_matched,
      only_latest_curriculum: platFilter.only_latest_curriculum,
      limit: 100,
    });
  } catch (err) {
    captureError(err, '检索平台目录失败');
  }
}

async function handleDownloadPlatform(item: PlatformCatalogItem) {
  clearMessages();
  downloadingId.value = item.content_id;
  try {
    const book = await textbooksStore.downloadFromPlatform(item.content_id);
    noticeMsg.value = book.deduplicated
      ? `教材《${book.title}》已在本地书架中（SHA-256 去重复用）。`
      : `教材《${book.title}》下载并校验入库成功！`;
  } catch (err) {
    captureError(err, '平台教材下载失败');
  } finally {
    downloadingId.value = null;
  }
}

function onUploadFile(event: Event) {
  const input = event.target as HTMLInputElement;
  uploadFile.value = input.files?.[0] ?? null;
}

async function handleUploadPdf() {
  if (!uploadFile.value) return;
  clearMessages();
  uploading.value = true;
  try {
    const fd = new FormData();
    fd.append('file', uploadFile.value);
    fd.append('title', uploadForm.title.trim());
    fd.append('stage', uploadForm.stage);
    fd.append('grade', uploadForm.grade.trim());
    fd.append('term', uploadForm.term);
    fd.append('subject', uploadForm.subject.trim());
    fd.append('publisher_version', uploadForm.publisher_version.trim());
    fd.append('edition_year', uploadForm.edition_year.trim());
    const book = await textbooksStore.uploadPdf(fd);
    noticeMsg.value = book.deduplicated
      ? `检测到相同 PDF（SHA-256 去重），已定位至教材《${book.title}》。`
      : `本地 PDF《${book.title}》已入库成功（共 ${book.page_count} 页）！`;
    uploadFile.value = null;
    if (uploadInputRef.value) uploadInputRef.value.value = '';
    uploadForm.title = '';
  } catch (err) {
    captureError(err, '上传本地 PDF 失败');
  } finally {
    uploading.value = false;
  }
}

async function handleScanLocal() {
  clearMessages();
  scanning.value = true;
  try {
    const res = await textbooksStore.scanLocalDirectory(scanDir.value);
    noticeMsg.value = `本地扫描完成：新增 ${res.imported_count} 本，跳过重复 ${res.skipped_count} 本。`;
  } catch (err) {
    captureError(err, '扫描本地导入目录失败');
  } finally {
    scanning.value = false;
  }
}

async function confirmDeleteBook(book: Textbook) {
  if (!window.confirm(`确定要彻底删除教材《${book.title}》及其关联目录、解析缓存与讲义吗？`)) {
    return;
  }
  clearMessages();
  try {
    await textbooksStore.removeTextbook(book.id);
    noticeMsg.value = `已删除教材《${book.title}》。`;
  } catch (err) {
    captureError(err, '删除教材失败');
  }
}

onMounted(async () => {
  await Promise.all([
    loadBooks(),
    settingsStore.fetchTianjinVersions().catch(() => undefined),
    syncBrowserLoginStatus().catch(() => undefined),
  ]);
});
</script>

<style scoped>
.header-btns {
  display: flex;
  gap: 8px;
}
.browser-login-banner {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
}
.section-head {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  margin-bottom: 14px;
}
.section-head .le-card-title {
  margin: 0;
}
.filters-row {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
}
.filter-ctrl {
  width: 150px;
}
.empty-box {
  padding: 28px 16px;
  text-align: center;
  color: #64748b;
  font-size: 13px;
  background: #f8fafc;
  border-radius: 8px;
}
.books-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(290px, 1fr));
  gap: 14px;
}
.book-card {
  border: 1px solid #e2e8f0;
  border-radius: 10px;
  padding: 14px 16px;
  background: #fbfdff;
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.book-badges {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.book-title {
  margin: 0;
  font-size: 15px;
  font-weight: 700;
  color: #0f172a;
}
.book-meta {
  font-size: 12px;
  color: #475569;
  line-height: 1.6;
}
.book-actions {
  margin-top: auto;
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
}
.channel-tabs {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 14px;
  padding-bottom: 12px;
  border-bottom: 1px solid #e2e8f0;
}
.platform-bar {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
  margin-bottom: 14px;
}
.checkbox-label {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 13px;
  color: #334155;
}
.catalog-table-wrap {
  overflow-x: auto;
}
.catalog-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 13px;
}
.catalog-table th,
.catalog-table td {
  padding: 9px 10px;
  border-bottom: 1px solid #e2e8f0;
  text-align: left;
}
.catalog-table th {
  background: #f8fafc;
  color: #475569;
  font-weight: 600;
}
.cat-title {
  font-weight: 600;
  color: #0f172a;
}
.ml-6 {
  margin-left: 6px;
}
.le-badge-blue {
  background: #dbeafe;
  color: #1d4ed8;
}
.cat-id {
  font-size: 11px;
  color: #64748b;
}
.row-actions {
  display: flex;
  gap: 6px;
}
.submit-row {
  margin-top: 14px;
}
.scan-hint {
  margin: 0 0 10px;
  font-size: 13px;
  color: #475569;
}
.scan-bar {
  display: flex;
  gap: 10px;
}
.scan-result {
  margin-top: 12px;
}
.failed-list {
  margin: 8px 0 0;
  padding-left: 18px;
  font-size: 12px;
  color: #b91c1c;
}
.fallback-links {
  margin-top: 6px;
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  align-items: center;
}
.preview-anchor {
  font-weight: 600;
  text-decoration: underline;
}
</style>
