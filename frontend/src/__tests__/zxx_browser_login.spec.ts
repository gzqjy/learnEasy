import { flushPromises, mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  ApiError,
  apiClient,
  type AppSettingsData,
  type PlatformCatalogItem,
  type ZxxBrowserLoginStatusData,
} from '@/api/client';
import { useTextbooksStore } from '@/stores/textbooks';
import BookshelfView from '@/views/BookshelfView.vue';
import SettingsView from '@/views/SettingsView.vue';

vi.mock('vue-router', async (importOriginal) => {
  const actual = await importOriginal<typeof import('vue-router')>();
  return {
    ...actual,
    useRoute: () => ({ query: { tab: 'platform' } }),
  };
});

function buildMockSettings(accessTokenMasked = '', macKeyMasked = ''): AppSettingsData {
  return {
    server: { host: '127.0.0.1', port: 8765 },
    paths: {
      data_dir: './data',
      db_path: './data/learneasy.db',
      secrets_path: './data/secrets.json',
      tianjin_config_dir: './configs/tianjin',
      local_import_dir: './data/local_imports',
      export_dir: './data/exports',
    },
    tools: { pandoc_bin: 'auto', chrome_bin: 'auto' },
    zxx_platform: {
      version_url: 'https://s-file-1.ykt.cbern.com.cn/v.json',
      catalog_base_url: 'https://s-file-1.ykt.cbern.com.cn/part',
      detail_url_template: 'https://s-file-1.ykt.cbern.com.cn/details/{content_id}.json',
      pdf_url_template: '',
      preview_url_template: 'https://basic.smartedu.cn/tchMaterial',
      login_url: 'https://basic.smartedu.cn/tchMaterial',
      browser_profile_dir: './data/zxx_browser_profile',
      browser_login_timeout_seconds: 180,
      browser_login_poll_interval_seconds: 1.5,
      timeout_seconds: 30,
      user_agent: 'Mozilla/5.0',
      cookie: '',
      x_nd_auth: '',
      access_token: accessTokenMasked,
      mac_key: macKeyMasked,
    },
    parser: {
      toc_scan_pages: 12,
      render_dpi: 180,
      min_text_chars_per_page: 80,
      max_image_coverage_ratio: 0.55,
      provider: 'vlm',
      ocr: {
        engine_type: 'generic',
        endpoint_url: '',
        timeout_seconds: 60,
        api_token: '',
      },
    },
    llm: {
      default: {
        base_url: '',
        api_key: '',
        model: '',
        timeout_seconds: 60,
        max_retries: 3,
        temperature: 0.2,
        max_concurrency: 2,
      },
      vision: {
        base_url: '',
        api_key: '',
        model: '',
        timeout_seconds: null,
        max_retries: null,
        temperature: null,
        max_concurrency: null,
      },
      generation: {
        base_url: '',
        api_key: '',
        model: '',
        timeout_seconds: null,
        max_retries: null,
        temperature: null,
        max_concurrency: null,
      },
      verification: {
        base_url: '',
        api_key: '',
        model: '',
        timeout_seconds: null,
        max_retries: null,
        temperature: null,
        max_concurrency: null,
      },
    },
    export: {
      blank_lines_short_answer: 6,
      blank_lines_essay: 14,
      chrome_timeout_seconds: 45,
      katex_asset_dir: './backend/app/exporter/static/katex',
      reference_docx_path: './data/templates/reference.docx',
    },
    diagram: {
      crop_dpi: 220,
      plot: {
        timeout_seconds: 15,
        max_memory_mb: 512,
        dpi: 180,
        font_families: ['Noto Sans CJK SC'],
      },
    },
    bank: { max_import_batch: 200 },
    locked_fields: [],
  };
}

describe('智慧教育平台可见 Chrome 一键官方登录前端集成测试', () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    vi.restoreAllMocks();
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it('SettingsView 点击一键登录启动轮询，成功后自动刷新脱敏配置并支持取消', async () => {
    const getSettingsSpy = vi
      .spyOn(apiClient, 'getSettings')
      .mockResolvedValueOnce(buildMockSettings('', ''))
      .mockResolvedValueOnce(buildMockSettings('ABCD****WXYZ', '1234****9876'));
    vi.spyOn(apiClient, 'getToolchainStatus').mockResolvedValue({
      pandoc: { available: true, path: '/usr/bin/pandoc', version: '3.1.3' },
      chrome: { available: true, path: '/usr/bin/google-chrome', version: '158' },
      katex: { available: true, path: '/katex' },
    });
    vi.spyOn(apiClient, 'listTianjinVersions').mockResolvedValue({ items: [], total: 0 });
    vi.spyOn(apiClient, 'listTianjinBlueprints').mockResolvedValue({ items: [], total: 0 });

    const waitingStatus: ZxxBrowserLoginStatusData = {
      session_id: 'sess-1',
      status: 'waiting_for_login',
      login_url: 'https://basic.smartedu.cn/tchMaterial',
      started_at: '2026-12-05T07:00:00Z',
      updated_at: '2026-12-05T07:00:00Z',
      expires_at: '2026-12-05T07:03:00Z',
      remaining_seconds: 175,
      message: '已打开官方 Chrome 窗口，请完成登录',
      has_credentials: false,
      access_token_masked: '',
      mac_key_masked: '',
    };
    const succeededStatus: ZxxBrowserLoginStatusData = {
      ...waitingStatus,
      status: 'succeeded',
      remaining_seconds: 0,
      has_credentials: true,
      access_token_masked: 'ABCD****WXYZ',
      mac_key_masked: '1234****9876',
      message: '已成功获取官方登录凭据并安全写入 0600 secrets.json',
    };

    const startSpy = vi
      .spyOn(apiClient, 'startZxxBrowserLogin')
      .mockResolvedValueOnce(waitingStatus)
      .mockResolvedValueOnce({ ...waitingStatus, session_id: 'sess-2' });
    const statusSpy = vi
      .spyOn(apiClient, 'getZxxBrowserLoginStatus')
      .mockResolvedValueOnce({
        ...waitingStatus,
        session_id: '',
        status: 'idle',
        remaining_seconds: 0,
        message: '尚未启动官方登录引导',
      })
      .mockResolvedValueOnce(succeededStatus);
    const cancelSpy = vi.spyOn(apiClient, 'cancelZxxBrowserLogin').mockResolvedValue({
      ...waitingStatus,
      session_id: 'sess-2',
      status: 'cancelled',
      remaining_seconds: 0,
      message: '已取消官方登录引导并关闭浏览器窗口',
    });

    const wrapper = mount(SettingsView, {
      global: { stubs: { RouterLink: { template: '<a><slot /></a>' } } },
    });
    await flushPromises();

    // 点击一键官方登录按钮
    const startBtn = wrapper.find('[data-testid="zxx-browser-login-start"]');
    expect(startBtn.exists()).toBe(true);
    await startBtn.trigger('click');
    await flushPromises();

    expect(startSpy).toHaveBeenCalledTimes(1);
    expect(wrapper.text()).toContain('175');

    // 推进定时器触发一次轮询 -> succeeded -> 自动刷新配置
    await vi.advanceTimersByTimeAsync(1600);
    await flushPromises();

    expect(statusSpy).toHaveBeenCalledTimes(2);
    expect(getSettingsSpy).toHaveBeenCalledTimes(2);
    expect(wrapper.text()).toContain('已成功获取官方登录凭据');

    // 再次点击启动，并点击取消按钮验证调用 cancelZxxBrowserLogin
    await wrapper.find('[data-testid="zxx-browser-login-start"]').trigger('click');
    await flushPromises();
    const cancelBtn = wrapper.find('[data-testid="zxx-browser-login-cancel"]');
    expect(cancelBtn.exists()).toBe(true);
    await cancelBtn.trigger('click');
    await flushPromises();
    expect(cancelSpy).toHaveBeenCalledTimes(1);
    expect(wrapper.text()).toContain('已取消官方登录引导');

    wrapper.unmount();
  });

  it('BookshelfView 下载教材遇 AUTH_MISSING 时显示一键登录按钮并可触发登录刷新凭据', async () => {
    vi.spyOn(apiClient, 'listTextbooks').mockResolvedValue({ items: [], total: 0 });
    vi.spyOn(apiClient, 'listTianjinVersions').mockResolvedValue({ items: [], total: 0 });
    vi.spyOn(apiClient, 'getSettings').mockResolvedValue(buildMockSettings('TOK****99', 'MAC****88'));

    const store = useTextbooksStore();
    const item: PlatformCatalogItem = {
      content_id: 'book-auth-1',
      title: '三年级英语上册',
      stage: 'primary',
      grade: '3',
      term: '上册',
      subject: '英语',
      publisher_version: '人教精通版',
      tag_paths: [],
      preview_url: 'https://basic.smartedu.cn/tchMaterial/detail?contentId=book-auth-1',
      download_meta: {},
      synced_at: '2026-12-05T00:00:00Z',
      tianjin_recommended: true,
      match_score: 100,
    };
    store.platformCatalog = [item];

    vi.spyOn(apiClient, 'downloadPlatformTextbook').mockRejectedValueOnce(
      new ApiError(401, 'AUTH_MISSING', '未配置国家中小学智慧教育平台登录凭据'),
    );
    const startSpy = vi.spyOn(apiClient, 'startZxxBrowserLogin').mockResolvedValue({
      session_id: 'bs-1',
      status: 'waiting_for_login',
      login_url: 'https://basic.smartedu.cn/tchMaterial',
      started_at: '2026-12-05T07:00:00Z',
      updated_at: '2026-12-05T07:00:00Z',
      expires_at: '2026-12-05T07:03:00Z',
      remaining_seconds: 180,
      message: '已打开官方 Chrome 窗口，请完成登录',
      has_credentials: false,
      access_token_masked: '',
      mac_key_masked: '',
    });
    vi.spyOn(apiClient, 'getZxxBrowserLoginStatus')
      .mockResolvedValueOnce({
        session_id: '',
        status: 'idle',
        login_url: '',
        started_at: null,
        updated_at: null,
        expires_at: null,
        remaining_seconds: 0,
        message: '尚未启动官方登录引导',
        has_credentials: false,
        access_token_masked: '',
        mac_key_masked: '',
      })
      .mockResolvedValueOnce({
        session_id: 'bs-1',
        status: 'succeeded',
        login_url: 'https://basic.smartedu.cn/tchMaterial',
        started_at: '2026-12-05T07:00:00Z',
        updated_at: '2026-12-05T07:00:05Z',
        expires_at: '2026-12-05T07:03:00Z',
        remaining_seconds: 0,
        message: '已成功获取官方登录凭据',
        has_credentials: true,
        access_token_masked: 'TOK****99',
        mac_key_masked: 'MAC****88',
      });

    const wrapper = mount(BookshelfView, {
      global: { stubs: { RouterLink: { template: '<a><slot /></a>' } } },
    });
    await flushPromises();

    // 触发下载 -> 返回 AUTH_MISSING
    await wrapper.find('table.catalog-table button').trigger('click');
    await flushPromises();

    const quickLoginBtn = wrapper.find('[data-testid="bookshelf-auth-quick-login"]');
    expect(quickLoginBtn.exists()).toBe(true);
    await quickLoginBtn.trigger('click');
    await flushPromises();

    expect(startSpy).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(1600);
    await flushPromises();
    expect(wrapper.text()).toContain('已成功获取官方登录凭据');

    wrapper.unmount();
  });

  it('startLogin 异步返回前卸载组件不会泄漏 setInterval 定时器，且书架页展示超时终态反馈', async () => {
    vi.spyOn(apiClient, 'listTextbooks').mockResolvedValue({ items: [], total: 0 });
    vi.spyOn(apiClient, 'listTianjinVersions').mockResolvedValue({ items: [], total: 0 });

    let resolveStart!: (val: ZxxBrowserLoginStatusData) => void;
    const pendingStart = new Promise<ZxxBrowserLoginStatusData>((resolve) => {
      resolveStart = resolve;
    });
    vi.spyOn(apiClient, 'startZxxBrowserLogin').mockReturnValueOnce(pendingStart);
    const statusSpy = vi.spyOn(apiClient, 'getZxxBrowserLoginStatus').mockResolvedValue({
      session_id: '',
      status: 'idle',
      login_url: '',
      started_at: null,
      updated_at: null,
      expires_at: null,
      remaining_seconds: 0,
      message: '尚未启动',
      has_credentials: false,
      access_token_masked: '',
      mac_key_masked: '',
    });

    const w1 = mount(BookshelfView, {
      global: { stubs: { RouterLink: { template: '<a><slot /></a>' } } },
    });
    await flushPromises();
    const initialCalls = statusSpy.mock.calls.length;

    await w1.find('[data-testid="bookshelf-toolbar-login"]').trigger('click');
    // 在 startZxxBrowserLogin 尚未返回前直接卸载组件
    w1.unmount();
    resolveStart({
      session_id: 'orphan-1',
      status: 'waiting_for_login',
      login_url: 'https://basic.smartedu.cn/tchMaterial',
      started_at: '2026-12-05T07:00:00Z',
      updated_at: '2026-12-05T07:00:00Z',
      expires_at: '2026-12-05T07:03:00Z',
      remaining_seconds: 180,
      message: '等待登录',
      has_credentials: false,
      access_token_masked: '',
      mac_key_masked: '',
    });
    await flushPromises();
    await vi.advanceTimersByTimeAsync(5000);
    await flushPromises();
    // 绝不允许在卸载后继续轮询
    expect(statusSpy).toHaveBeenCalledTimes(initialCalls);

    // 场景 2：挂载恢复 waiting_for_login 后变为 timeout，应向用户展示超时错误提示
    statusSpy
      .mockResolvedValueOnce({
        session_id: 'resume-1',
        status: 'waiting_for_login',
        login_url: 'https://basic.smartedu.cn/tchMaterial',
        started_at: '2026-12-05T07:00:00Z',
        updated_at: '2026-12-05T07:00:00Z',
        expires_at: '2026-12-05T07:03:00Z',
        remaining_seconds: 12,
        message: '恢复进行中的官方登录引导',
        has_credentials: false,
        access_token_masked: '',
        mac_key_masked: '',
      })
      .mockResolvedValueOnce({
        session_id: 'resume-1',
        status: 'timeout',
        login_url: 'https://basic.smartedu.cn/tchMaterial',
        started_at: '2026-12-05T07:00:00Z',
        updated_at: '2026-12-05T07:03:00Z',
        expires_at: '2026-12-05T07:03:00Z',
        remaining_seconds: 0,
        message: '等待官方登录超时，已自动关闭引导窗口',
        has_credentials: false,
        access_token_masked: '',
        mac_key_masked: '',
      });

    const w2 = mount(BookshelfView, {
      global: { stubs: { RouterLink: { template: '<a><slot /></a>' } } },
    });
    await flushPromises();
    expect(w2.text()).toContain('恢复进行中的官方登录引导');

    await vi.advanceTimersByTimeAsync(1600);
    await flushPromises();
    expect(w2.text()).toContain('等待官方登录超时');
    w2.unmount();
  });
});
