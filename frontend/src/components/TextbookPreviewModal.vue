<template>
  <div class="preview-backdrop" @click.self="$emit('close')">
    <div class="preview-shell" role="dialog" aria-modal="true" aria-label="教材预览">
      <!-- 顶部工具栏 -->
      <header class="pv-header">
        <div class="pv-title-area">
          <strong class="pv-title">{{ book?.title || '教材预览加载中...' }}</strong>
          <span v-if="book" class="pv-sub">
            {{ book.subject }} · {{ book.grade || '全年级' }} {{ book.term }} · {{ book.publisher || '通用版' }} · 共 {{ totalPages }} 页
          </span>
        </div>
        <div class="pv-controls">
          <div class="pv-mode-tabs">
            <button type="button" class="pv-tab" :class="{ active: viewMode === 'image' }" @click="viewMode = 'image'">
              原书页
            </button>
            <button type="button" class="pv-tab" :class="{ active: viewMode === 'text' }" @click="viewMode = 'text'">
              解析文本
            </button>
            <button type="button" class="pv-tab desktop-only-btn" :class="{ active: viewMode === 'split' }" @click="viewMode = 'split'">
              图文对照
            </button>
          </div>
          <div v-if="viewMode !== 'text'" class="pv-zoom">
            <button type="button" class="btn btn-sm" title="缩小" @click="adjustZoom(-15)">−</button>
            <button type="button" class="btn btn-sm" title="还原缩放" @click="zoomPct = 100">{{ zoomPct }}%</button>
            <button type="button" class="btn btn-sm" title="放大" @click="adjustZoom(15)">+</button>
          </div>
          <a
            v-if="!isMcp && textbookId"
            :href="`/api/textbooks/${textbookId}/file`"
            target="_blank"
            rel="noopener"
            class="btn btn-sm"
          >
            📄 原版 PDF ↗
          </a>
          <button type="button" class="btn btn-sm" @click="$emit('close')">✕ 关闭</button>
        </div>
      </header>

      <!-- 移动端紧凑章节跳转条 -->
      <div v-if="chapters.length" class="pv-mobile-toc">
        <span class="muted" style="white-space:nowrap;">章节跳转：</span>
        <select class="select" :value="activeChapterId" @change="onMobileChapterChange">
          <option v-for="ch in chapters" :key="ch.id" :value="ch.id">
            {{ ch.level === 'section' ? '　└ ' : '' }}{{ ch.title }} (P{{ ch.start_page }}-{{ ch.end_page }})
          </option>
        </select>
      </div>

      <!-- 主阅读区：左侧目录树 + 右侧画布 -->
      <div class="pv-body">
        <aside v-if="chapters.length" class="pv-sidebar">
          <div class="pv-side-head">
            <span>📑 目录跳转</span>
            <span class="muted">{{ chapters.length }} 项</span>
          </div>
          <div class="pv-toc-list">
            <button
              v-for="ch in chapters"
              :key="ch.id"
              type="button"
              class="pv-toc-item"
              :class="{ section: ch.level === 'section', active: ch.id === activeChapterId }"
              @click="goPage(ch.start_page)"
            >
              <span class="pv-toc-title">{{ ch.title }}</span>
              <span class="pv-toc-page">P{{ ch.start_page }}</span>
            </button>
          </div>
        </aside>

        <main class="pv-stage" :class="{ split: viewMode === 'split' }">
          <div v-if="errorMsg" class="alert alert-error" style="margin:12px;">{{ errorMsg }}</div>

          <!-- 原书图像预览 pane -->
          <div v-if="viewMode === 'image' || viewMode === 'split'" class="pv-image-pane">
            <div v-if="loadingImage" class="pv-loading">正在渲染第 {{ currentPage }} 页...</div>
            <img
              v-else-if="pageImgSrc"
              :src="pageImgSrc"
              :alt="`${book?.title || '教材'} 第 ${currentPage} 页`"
              class="pv-page-img"
              :style="{ width: `${zoomPct}%` }"
            />
            <div v-else class="pv-loading">暂无页面图像</div>
          </div>

          <!-- 解析文本 / 原生文本 pane -->
          <div v-if="viewMode === 'text' || viewMode === 'split'" class="pv-text-pane">
            <div class="pv-text-head">
              <strong>第 {{ currentPage }} 页文本内容</strong>
              <span v-if="pageInfo?.has_parsed" class="badge badge-success">
                {{ pageInfo.parser_type === 'vlm' ? '已视觉 AI 解析' : '已文本解析缓存' }}
              </span>
              <span v-else class="badge badge-neutral">PDF 原生文本层</span>
            </div>
            <div v-if="loadingInfo" class="muted" style="padding:12px 0;">正在读取本页文本...</div>
            <MarkdownMath
              v-else-if="pageInfo?.has_parsed && pageInfo.parsed_markdown"
              :content="pageInfo.parsed_markdown"
            />
            <pre v-else-if="pageInfo?.raw_text" class="pv-raw-text">{{ pageInfo.raw_text }}</pre>
            <div v-else class="muted" style="padding:16px 0;">
              本页为纯插图/扫描页且尚未运行 AI 解析，请查看「原书页」或在书架执行自动解析。
            </div>
          </div>
        </main>
      </div>

      <!-- 底部翻页栏 -->
      <footer class="pv-footer">
        <div class="pv-pager">
          <button type="button" class="btn btn-sm" :disabled="currentPage <= 1" @click="goPage(1)">⏮ 首页</button>
          <button type="button" class="btn btn-sm" :disabled="currentPage <= 1" @click="goPage(currentPage - 1)">◀ 上一页</button>
          <div class="pv-jump">
            <span>第</span>
            <input
              v-model.number="pageInput"
              type="number"
              min="1"
              :max="totalPages"
              class="pv-page-input"
              @keyup.enter="goPage(pageInput)"
              @blur="goPage(pageInput)"
            />
            <span>/ {{ totalPages }} 页</span>
          </div>
          <button type="button" class="btn btn-sm" :disabled="currentPage >= totalPages" @click="goPage(currentPage + 1)">下一页 ▶</button>
          <button type="button" class="btn btn-sm" :disabled="currentPage >= totalPages" @click="goPage(totalPages)">末页 ⏭</button>
        </div>
        <div class="muted pv-hint">提示：支持键盘 ← / → 快速翻页，Esc 关闭</div>
      </footer>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue';
import { api, isMcpAppMode, resolveMediaUrl } from '@/api/client';
import MarkdownMath from '@/components/MarkdownMath.vue';

const props = defineProps<{
  textbookId: string;
  initialPage?: number;
}>();

const emit = defineEmits<{
  (e: 'close'): void;
}>();

const isMcp = isMcpAppMode();
const book = ref<any | null>(null);
const currentPage = ref<number>(Math.max(1, props.initialPage || 1));
const pageInput = ref<number>(currentPage.value);
const viewMode = ref<'image' | 'text' | 'split'>('image');
const zoomPct = ref<number>(100);
const pageImgSrc = ref<string>('');
const loadingImage = ref<boolean>(false);
const pageInfo = ref<any | null>(null);
const loadingInfo = ref<boolean>(false);
const errorMsg = ref<string>('');

let renderSeq = 0;

const totalPages = computed(() => Math.max(1, Number(book.value?.page_count || pageInfo.value?.page_count || 1)));
const chapters = computed<any[]>(() => book.value?.chapters || []);

const activeChapterId = computed(() => {
  const p = currentPage.value;
  // 优先匹配最精确的小节，其次匹配所属一级单元
  const sec = chapters.value.find((c) => c.level === 'section' && p >= c.start_page && p <= c.end_page);
  if (sec) return sec.id;
  const unit = chapters.value.find((c) => p >= c.start_page && p <= c.end_page);
  return unit?.id || '';
});

function adjustZoom(delta: number) {
  zoomPct.value = Math.min(180, Math.max(60, zoomPct.value + delta));
}

function pageImagePath(pageNo: number): string {
  return `/api/textbooks/${props.textbookId}/pages/${pageNo}/image?dpi=140`;
}

async function loadPage(pageNo: number) {
  if (!props.textbookId) return;
  const seq = ++renderSeq;
  errorMsg.value = '';

  loadingImage.value = true;
  loadingInfo.value = true;
  const imgUrl = pageImagePath(pageNo);

  const imgPromise = resolveMediaUrl(imgUrl)
    .then((resolved) => {
      if (seq === renderSeq) {
        pageImgSrc.value = resolved;
      }
    })
    .catch((e: any) => {
      if (seq === renderSeq) {
        errorMsg.value = e?.message || '页面渲染失败';
      }
    })
    .finally(() => {
      if (seq === renderSeq) {
        loadingImage.value = false;
      }
    });

  const infoPromise = api
    .getTextbookPageInfo(props.textbookId, pageNo)
    .then((info) => {
      if (seq === renderSeq) {
        pageInfo.value = info;
      }
    })
    .catch(() => {
      if (seq === renderSeq) {
        pageInfo.value = null;
      }
    })
    .finally(() => {
      if (seq === renderSeq) {
        loadingInfo.value = false;
      }
    });

  await Promise.all([imgPromise, infoPromise]);

  // 静默预取下一页，让连续翻页接近秒切
  if (seq === renderSeq && pageNo < totalPages.value) {
    const nextUrl = pageImagePath(pageNo + 1);
    if (isMcp) {
      void resolveMediaUrl(nextUrl);
    } else {
      const preload = new Image();
      preload.src = nextUrl;
    }
  }
}

function goPage(target: number) {
  const num = Number.isFinite(target) ? Math.floor(target) : 1;
  const clamped = Math.min(totalPages.value, Math.max(1, num));
  pageInput.value = clamped;
  if (clamped !== currentPage.value) {
    currentPage.value = clamped;
  } else if (!pageImgSrc.value) {
    void loadPage(clamped);
  }
}

function onMobileChapterChange(e: Event) {
  const chId = (e.target as HTMLSelectElement).value;
  const ch = chapters.value.find((c) => c.id === chId);
  if (ch) goPage(ch.start_page);
}

async function initBook() {
  if (!props.textbookId) return;
  errorMsg.value = '';
  try {
    book.value = await api.getTextbook(props.textbookId);
    const start = Math.min(totalPages.value, Math.max(1, props.initialPage || 1));
    currentPage.value = start;
    pageInput.value = start;
    await loadPage(start);
  } catch (e: any) {
    errorMsg.value = e?.message || '加载教材失败';
  }
}

function onKeyDown(e: KeyboardEvent) {
  if (e.key === 'Escape') {
    emit('close');
    return;
  }
  const tag = (e.target as HTMLElement | null)?.tagName;
  if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return;
  if (e.key === 'ArrowLeft') {
    e.preventDefault();
    goPage(currentPage.value - 1);
  } else if (e.key === 'ArrowRight') {
    e.preventDefault();
    goPage(currentPage.value + 1);
  }
}

watch(
  () => props.textbookId,
  () => {
    void initBook();
  }
);

watch(currentPage, (nextPage) => {
  pageInput.value = nextPage;
  void loadPage(nextPage);
});

onMounted(() => {
  window.addEventListener('keydown', onKeyDown);
  void initBook();
});

onUnmounted(() => {
  window.removeEventListener('keydown', onKeyDown);
});
</script>

<style scoped>
.preview-backdrop {
  position: fixed;
  inset: 0;
  z-index: 400;
  background: rgba(15, 23, 42, 0.65);
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 14px;
}
.preview-shell {
  width: min(1240px, 100%);
  height: min(92vh, 920px);
  background: var(--surface);
  border-radius: 14px;
  border: 1px solid var(--border);
  box-shadow: 0 24px 64px rgba(15, 23, 42, 0.35);
  display: flex;
  flex-direction: column;
  overflow: hidden;
}
.pv-header {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  padding: 10px 14px;
  border-bottom: 1px solid var(--border);
  background: var(--surface);
}
.pv-title-area {
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.pv-title {
  font-size: 14.5px;
  color: var(--text);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.pv-sub {
  font-size: 11.5px;
  color: var(--text-muted);
}
.pv-controls {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}
.pv-mode-tabs {
  display: inline-flex;
  border: 1px solid var(--border-strong);
  border-radius: 8px;
  overflow: hidden;
}
.pv-tab {
  border: none;
  background: var(--surface);
  color: var(--text-muted);
  padding: 5px 10px;
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
}
.pv-tab.active {
  background: var(--primary);
  color: #ffffff;
}
.pv-zoom {
  display: inline-flex;
  gap: 3px;
}
.pv-mobile-toc {
  display: none;
  padding: 8px 12px;
  border-bottom: 1px solid var(--border);
  background: var(--surface-soft);
  align-items: center;
  gap: 8px;
}
.pv-body {
  flex: 1;
  min-height: 0;
  display: flex;
}
.pv-sidebar {
  width: 240px;
  flex-shrink: 0;
  border-right: 1px solid var(--border);
  background: var(--surface-soft);
  display: flex;
  flex-direction: column;
}
.pv-side-head {
  padding: 9px 12px;
  font-size: 12.5px;
  font-weight: 700;
  display: flex;
  justify-content: space-between;
  border-bottom: 1px solid var(--border);
}
.pv-toc-list {
  flex: 1;
  overflow-y: auto;
  padding: 6px;
  display: flex;
  flex-direction: column;
  gap: 3px;
}
.pv-toc-item {
  width: 100%;
  border: 1px solid transparent;
  background: transparent;
  border-radius: 7px;
  padding: 6px 8px;
  text-align: left;
  cursor: pointer;
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 6px;
  font-size: 12.5px;
  color: var(--text);
}
.pv-toc-item:hover {
  background: #e2e8f0;
}
.pv-toc-item.section {
  padding-left: 18px;
  font-size: 12px;
  color: var(--text-muted);
}
.pv-toc-item.active {
  background: var(--primary-soft);
  border-color: #c7d2fe;
  color: var(--primary);
  font-weight: 700;
}
.pv-toc-title {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.pv-toc-page {
  font-size: 11px;
  color: var(--text-muted);
  flex-shrink: 0;
}
.pv-stage {
  flex: 1;
  min-width: 0;
  display: flex;
  background: #e2e8f0;
  overflow: hidden;
}
.pv-stage.split {
  display: grid;
  grid-template-columns: 1.15fr 0.85fr;
}
.pv-image-pane {
  flex: 1;
  overflow: auto;
  padding: 14px;
  display: flex;
  flex-direction: column;
  align-items: center;
}
.pv-page-img {
  max-width: none;
  height: auto;
  border-radius: 6px;
  background: #ffffff;
  box-shadow: 0 6px 24px rgba(15, 23, 42, 0.22);
}
.pv-loading {
  margin: auto;
  padding: 20px 28px;
  border-radius: 10px;
  background: rgba(255, 255, 255, 0.92);
  color: #334155;
  font-size: 13.5px;
  font-weight: 600;
}
.pv-text-pane {
  flex: 1;
  overflow: auto;
  background: var(--surface);
  border-left: 1px solid var(--border);
  padding: 14px 18px;
}
.pv-text-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  padding-bottom: 8px;
  margin-bottom: 10px;
  border-bottom: 1px solid var(--border);
  font-size: 13.5px;
}
.pv-raw-text {
  margin: 0;
  white-space: pre-wrap;
  word-break: break-word;
  font-family: inherit;
  font-size: 13.5px;
  line-height: 1.75;
  color: var(--text);
}
.pv-footer {
  padding: 8px 14px;
  border-top: 1px solid var(--border);
  background: var(--surface);
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
}
.pv-pager {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}
.pv-jump {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 12.5px;
  color: var(--text);
}
.pv-page-input {
  width: 60px;
  padding: 4px 6px;
  border-radius: 6px;
  border: 1px solid var(--border-strong);
  text-align: center;
  font-size: 13px;
}
.pv-hint {
  font-size: 11.5px;
}
@media (max-width: 820px) {
  .preview-backdrop {
    padding: 0;
  }
  .preview-shell {
    width: 100%;
    height: 100vh;
    border-radius: 0;
  }
  .pv-sidebar,
  .desktop-only-btn,
  .pv-hint {
    display: none;
  }
  .pv-mobile-toc {
    display: flex;
  }
  .pv-stage.split {
    display: flex;
  }
}
</style>
