import { flushPromises, mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiError, apiClient, type PlatformCatalogItem } from '@/api/client';
import { useTextbooksStore } from '@/stores/textbooks';
import BookshelfView from '@/views/BookshelfView.vue';

describe('BookshelfView 外链协议安全过滤测试', () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    vi.restoreAllMocks();
    vi.spyOn(apiClient, 'listTextbooks').mockResolvedValue({ items: [], total: 0 });
    vi.spyOn(apiClient, 'listTianjinVersions').mockResolvedValue({ items: [], total: 0 });
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('仅在 https?:// 协议下渲染平台预览链接，拦截 javascript: 等危险协议', async () => {
    const store = useTextbooksStore();
    const evilItem: PlatformCatalogItem = {
      content_id: 'evil-1',
      title: '危险外链测试教材',
      stage: 'junior',
      grade: '7',
      term: '上册',
      subject: '数学',
      publisher_version: '人教版',
      tag_paths: [],
      preview_url: 'javascript:alert(1)',
      download_meta: {},
      synced_at: '2026-01-01T00:00:00Z',
      tianjin_recommended: false,
      match_score: 0,
    };
    const safeItem: PlatformCatalogItem = {
      ...evilItem,
      content_id: 'safe-1',
      title: '安全外链测试教材',
      preview_url: 'https://basic.smartedu.cn/tchMaterial/detail?contentId=safe-1',
    };
    store.platformCatalog = [evilItem, safeItem];

    vi.spyOn(apiClient, 'downloadPlatformTextbook')
      .mockRejectedValueOnce(
        new ApiError(403, 'CAPTCHA_OR_FORBIDDEN', '需要人机验证', {
          previewUrl: 'javascript:alert(2)',
          fallbackHint: '请手动打开官方页面',
        }),
      )
      .mockRejectedValueOnce(
        new ApiError(403, 'CAPTCHA_OR_FORBIDDEN', '需要人机验证', {
          previewUrl: 'https://basic.smartedu.cn/tchMaterial/detail?contentId=safe-1',
          fallbackHint: '请手动打开官方页面',
        }),
      );

    const wrapper = mount(BookshelfView, {
      global: {
        stubs: {
          RouterLink: {
            template: '<a><slot /></a>',
          },
        },
      },
    });
    await flushPromises();

    // 1. 目录表中危险 preview_url 不应渲染为 <a>，仅安全 https 链接渲染
    const rowAnchors = wrapper.findAll('table.catalog-table a');
    expect(rowAnchors.length).toBe(1);
    expect(rowAnchors[0].attributes('href')).toBe(
      'https://basic.smartedu.cn/tchMaterial/detail?contentId=safe-1',
    );

    // 2. 报错回退区：第一次下载返回 javascript: errorPreviewUrl -> 不渲染外链 <a>
    const downloadBtns = wrapper.findAll('table.catalog-table button');
    await downloadBtns[0].trigger('click');
    await flushPromises();
    expect(wrapper.find('a.preview-anchor[href]').exists()).toBe(false);

    // 3. 第二次下载返回 https:// errorPreviewUrl -> 正常渲染外链 <a>
    await downloadBtns[1].trigger('click');
    await flushPromises();
    const safeErrAnchor = wrapper.find('a.preview-anchor[href]');
    expect(safeErrAnchor.exists()).toBe(true);
    expect(safeErrAnchor.attributes('href')).toBe(
      'https://basic.smartedu.cn/tchMaterial/detail?contentId=safe-1',
    );
  });
});
