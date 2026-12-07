import { afterEach, describe, expect, it, vi } from 'vitest';
import { mount } from '@vue/test-utils';
import MarkdownMath from '@/components/MarkdownMath.vue';
import QrCodeCard from '@/components/QrCodeCard.vue';
import { formatPdfEngineBadge, isElectronDesktop, startUnifiedZxxLogin } from '@/utils/desktopBridge';

describe('LearnEasy v2 核心组件', () => {
  it('MarkdownMath 安全渲染 LaTeX 公式并转义恶意脚本', () => {
    const wrapper = mount(MarkdownMath, {
      props: { content: '解方程 $2x + 3 = 11$，防注入 <script>alert(1)</script>' },
    });
    expect(wrapper.html()).toContain('katex');
    expect(wrapper.html()).not.toContain('<script>');
  });

  it('MarkdownMath 将含公式的 Markdown 表格渲染为规范 HTML 表格', () => {
    const md = [
      '根据下表数据：',
      '| 介质 | 声速 | 绝对值 |',
      '| :--- | :---: | ---: |',
      '| 空气 | $340\\,\\text{m/s}$ | $|x|=1$ |',
      '| 铁 | 5200 | $|-2|=2$ |',
    ].join('\n');
    const wrapper = mount(MarkdownMath, { props: { content: md } });
    expect(wrapper.find('table.md-table').exists()).toBe(true);
    expect(wrapper.findAll('table.md-table thead th').length).toBe(3);
    expect(wrapper.findAll('table.md-table tbody tr').length).toBe(2);
    expect(wrapper.html()).toContain('katex');
  });

  it('QrCodeCard 正确展示双模式答案二维码并派发模式切换事件', async () => {
    const wrapper = mount(QrCodeCard, {
      props: {
        editable: true,
        qr: {
          mode: 'both',
          mobile_url: 'http://192.168.1.10:8765/m/exam/demo',
          lan_qr_svg: '<svg id="lan"></svg>',
          offline_qr_svg: '<svg id="off"></svg>',
        },
      },
    });
    expect(wrapper.text()).toContain('手机扫码看高清解析');
    expect(wrapper.text()).toContain('纯离线简明答案码');
    const btns = wrapper.findAll('button');
    await btns[1].trigger('click');
    expect(wrapper.emitted('change-mode')?.[0]).toEqual(['offline_text']);
  });
});

describe('Electron 桌面桥接与 PDF 引擎状态', () => {
  afterEach(() => {
    delete window.learneasyDesktop;
    vi.useRealTimers();
  });

  it('formatPdfEngineBadge 优先识别 Electron 内置 PDF 引擎并正确降级到 Chrome/无引擎', () => {
    const electronBadge = formatPdfEngineBadge({ pdf_engine: 'electron', electron_pdf_available: true, chrome_available: false });
    expect(electronBadge.ok).toBe(true);
    expect(electronBadge.label).toContain('Electron');

    const chromeBadge = formatPdfEngineBadge({ pdf_engine: 'chrome', chrome_available: true, chrome_path: '/usr/bin/google-chrome' });
    expect(chromeBadge.ok).toBe(true);
    expect(chromeBadge.label).toContain('/usr/bin/google-chrome');

    const noneBadge = formatPdfEngineBadge({ pdf_engine: 'none', chrome_available: false });
    expect(noneBadge.ok).toBe(false);
  });

  it('Electron 环境下通过内置登录子窗口桥接并正确处理成功事件与退订', async () => {
    const statusListeners: Array<(payload: any) => void> = [];
    const unsubscribeSpy = vi.fn();
    const openSpy = vi.fn().mockResolvedValue({ status: 'waiting_for_login', message: '已打开内置窗口' });
    const cancelSpy = vi.fn().mockResolvedValue({ status: 'cancelled', message: '已取消' });

    window.learneasyDesktop = {
      isElectron: true,
      platform: 'linux',
      openZxxLogin: openSpy,
      cancelZxxLogin: cancelSpy,
      getZxxLoginStatus: vi.fn(),
      onZxxLoginStatus: (cb) => {
        statusListeners.push(cb);
        return unsubscribeSpy;
      },
      openExternalInApp: vi.fn(),
    };
    expect(isElectronDesktop()).toBe(true);

    const apiMock = {
      startZxxBrowserLogin: vi.fn(),
      getZxxBrowserLoginStatus: vi.fn(),
      cancelZxxBrowserLogin: vi.fn(),
    };
    const onStatus = vi.fn();
    const onSucceeded = vi.fn();
    const onError = vi.fn();
    const onFinished = vi.fn();

    const ctrl = await startUnifiedZxxLogin(apiMock, { onStatus, onSucceeded, onError, onFinished });
    expect(ctrl.mode).toBe('electron');
    expect(openSpy).toHaveBeenCalledTimes(1);
    expect(apiMock.startZxxBrowserLogin).not.toHaveBeenCalled();

    expect(statusListeners.length).toBe(1);
    statusListeners[0]({ status: 'succeeded', message: '登录成功' });
    expect(onSucceeded).toHaveBeenCalledWith('登录成功');
    expect(unsubscribeSpy).toHaveBeenCalledTimes(1);
    expect(onFinished).toHaveBeenCalledTimes(1);
    expect(onError).not.toHaveBeenCalled();
  });

  it('非 Electron 环境下回退后端 API 轮询，收到 failed 状态时透传错误并停止轮询', async () => {
    vi.useFakeTimers();
    expect(isElectronDesktop()).toBe(false);

    const apiMock = {
      startZxxBrowserLogin: vi.fn().mockResolvedValue({ status: 'waiting_for_login', message: '已拉起 Chrome' }),
      getZxxBrowserLoginStatus: vi.fn().mockResolvedValue({ status: 'failed', message: 'Chrome 启动失败: GLIBC 错误' }),
      cancelZxxBrowserLogin: vi.fn().mockResolvedValue({ status: 'cancelled' }),
    };
    const onStatus = vi.fn();
    const onSucceeded = vi.fn();
    const onError = vi.fn();
    const onFinished = vi.fn();

    const ctrl = await startUnifiedZxxLogin(apiMock, { onStatus, onSucceeded, onError, onFinished }, 1000);
    expect(ctrl.mode).toBe('browser');
    expect(apiMock.startZxxBrowserLogin).toHaveBeenCalledTimes(1);

    await vi.advanceTimersByTimeAsync(1000);
    expect(onError).toHaveBeenCalledWith('Chrome 启动失败: GLIBC 错误');
    expect(onFinished).toHaveBeenCalledTimes(1);

    // 确认失败后不再继续轮询
    await vi.advanceTimersByTimeAsync(3000);
    expect(apiMock.getZxxBrowserLoginStatus).toHaveBeenCalledTimes(1);
  });
});
