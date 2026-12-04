import { ref } from 'vue';
import { defineStore } from 'pinia';
import {
  apiClient,
  type ParsedPage,
  type PlatformCatalogItem,
  type ScanLocalResult,
  type Textbook,
  type TextbookUnit,
  type TocCandidate,
  type TocNode,
} from '@/api/client';

export const useTextbooksStore = defineStore('textbooks', () => {
  const textbooks = ref<Textbook[]>([]);
  const platformCatalog = ref<PlatformCatalogItem[]>([]);
  const currentTextbook = ref<Textbook | null>(null);
  const currentUnits = ref<TextbookUnit[]>([]);
  const tocCandidates = ref<TocCandidate[]>([]);
  const parsedPages = ref<ParsedPage[]>([]);
  const lastScanResult = ref<ScanLocalResult | null>(null);

  const loadingBooks = ref(false);
  const loadingCatalog = ref(false);
  const syncingCatalog = ref(false);
  const loadingDetail = ref(false);
  const errorMessage = ref('');

  async function fetchTextbooks(params?: { stage?: string; grade?: string; subject?: string }) {
    loadingBooks.value = true;
    errorMessage.value = '';
    try {
      const res = await apiClient.listTextbooks(params);
      textbooks.value = res.items;
      return res.items;
    } catch (err) {
      errorMessage.value = err instanceof Error ? err.message : '获取教材列表失败';
      throw err;
    } finally {
      loadingBooks.value = false;
    }
  }

  async function syncPlatformCatalog() {
    syncingCatalog.value = true;
    errorMessage.value = '';
    try {
      return await apiClient.syncPlatformCatalog();
    } catch (err) {
      errorMessage.value = err instanceof Error ? err.message : '同步平台教材目录失败';
      throw err;
    } finally {
      syncingCatalog.value = false;
    }
  }

  async function queryPlatformCatalog(params?: {
    stage?: string;
    grade?: string;
    term?: string;
    subject?: string;
    keyword?: string;
    district?: string;
    only_tianjin_matched?: boolean;
    only_latest_curriculum?: boolean;
    limit?: number;
  }) {
    loadingCatalog.value = true;
    errorMessage.value = '';
    try {
      const res = await apiClient.queryPlatformCatalog(params);
      platformCatalog.value = res.items;
      return res.items;
    } catch (err) {
      errorMessage.value = err instanceof Error ? err.message : '检索平台教材目录失败';
      throw err;
    } finally {
      loadingCatalog.value = false;
    }
  }

  async function downloadFromPlatform(contentId: string, metadataOverride?: Record<string, unknown>) {
    const book = await apiClient.downloadPlatformTextbook(contentId, metadataOverride);
    await fetchTextbooks();
    return book;
  }

  async function uploadPdf(formData: FormData) {
    const book = await apiClient.uploadTextbookPdf(formData);
    await fetchTextbooks();
    return book;
  }

  async function scanLocalDirectory(directory?: string, defaultMetadata?: Record<string, unknown>) {
    const res = await apiClient.scanLocalTextbooks(directory, defaultMetadata);
    lastScanResult.value = res;
    await fetchTextbooks();
    return res;
  }

  async function removeTextbook(textbookId: string) {
    await apiClient.deleteTextbook(textbookId);
    textbooks.value = textbooks.value.filter((b) => b.id !== textbookId);
    if (currentTextbook.value?.id === textbookId) {
      currentTextbook.value = null;
      currentUnits.value = [];
      parsedPages.value = [];
    }
  }

  async function loadTextbookWorkspace(textbookId: string) {
    loadingDetail.value = true;
    errorMessage.value = '';
    try {
      const [detail, unitsRes, pagesRes] = await Promise.all([
        apiClient.getTextbookDetail(textbookId),
        apiClient.listTextbookUnits(textbookId),
        apiClient.listParsedPages(textbookId),
      ]);
      currentTextbook.value = detail;
      currentUnits.value = unitsRes.items;
      parsedPages.value = pagesRes.items;
      return detail;
    } catch (err) {
      errorMessage.value = err instanceof Error ? err.message : '加载教材工作台失败';
      throw err;
    } finally {
      loadingDetail.value = false;
    }
  }

  async function extractBookmarks(textbookId: string) {
    const res = await apiClient.extractTocFromBookmarks(textbookId);
    if (res.has_bookmarks && res.items.length > 0) {
      await loadTextbookWorkspace(textbookId);
    }
    return res;
  }

  async function loadTocCandidates(textbookId: string, dpi?: number) {
    const res = await apiClient.getTocCandidates(textbookId, dpi);
    tocCandidates.value = res.items;
    return res.items;
  }

  async function extractTocWithVlm(textbookId: string, pageNos: number[], pageOffset = 0) {
    const res = await apiClient.extractTocFromVlm(textbookId, pageNos, pageOffset);
    await loadTextbookWorkspace(textbookId);
    return res.items;
  }

  async function saveUnits(textbookId: string, nodes: TocNode[]) {
    const res = await apiClient.saveTextbookUnits(textbookId, nodes);
    currentUnits.value = res.items;
    if (currentTextbook.value?.id === textbookId) {
      currentTextbook.value = await apiClient.getTextbookDetail(textbookId);
    }
    return res.items;
  }

  async function refreshParsedPages(textbookId: string, unitId?: string) {
    const res = await apiClient.listParsedPages(textbookId, unitId);
    parsedPages.value = res.items;
    return res.items;
  }

  async function saveParsedPageMarkdown(textbookId: string, pageNo: number, markdownContent: string) {
    const updated = await apiClient.updateParsedPage(textbookId, pageNo, markdownContent);
    const idx = parsedPages.value.findIndex((p) => p.page_no === pageNo);
    if (idx >= 0) {
      parsedPages.value[idx] = updated;
    } else {
      parsedPages.value.push(updated);
      parsedPages.value.sort((a, b) => a.page_no - b.page_no);
    }
    return updated;
  }

  async function reparsePage(textbookId: string, pageNo: number, mode: 'auto' | 'text' | 'vlm') {
    const updated = await apiClient.reparseSinglePage(textbookId, pageNo, mode);
    const idx = parsedPages.value.findIndex((p) => p.page_no === pageNo);
    if (idx >= 0) {
      parsedPages.value[idx] = updated;
    } else {
      parsedPages.value.push(updated);
      parsedPages.value.sort((a, b) => a.page_no - b.page_no);
    }
    return updated;
  }

  return {
    textbooks,
    platformCatalog,
    currentTextbook,
    currentUnits,
    tocCandidates,
    parsedPages,
    lastScanResult,
    loadingBooks,
    loadingCatalog,
    syncingCatalog,
    loadingDetail,
    errorMessage,
    fetchTextbooks,
    syncPlatformCatalog,
    queryPlatformCatalog,
    downloadFromPlatform,
    uploadPdf,
    scanLocalDirectory,
    removeTextbook,
    loadTextbookWorkspace,
    extractBookmarks,
    loadTocCandidates,
    extractTocWithVlm,
    saveUnits,
    refreshParsedPages,
    saveParsedPageMarkdown,
    reparsePage,
  };
});
