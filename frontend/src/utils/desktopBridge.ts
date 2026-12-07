/**
 * 前端与 Electron 桌面壳的统一桥接层：
 * - 在 Electron 内运行时，直接调用内置可见官方登录子窗口（无需外部 Chrome）；
 * - 在普通浏览器/手机局域网访问时，自动回退原有后端 API 轮询与取消流程；
 * - 统一格式化离线 PDF 引擎状态（优先识别 Electron 内置打印桥）。
 */

export interface ZxxLoginApiAdapter {
  startZxxBrowserLogin: () => Promise<any>;
  getZxxBrowserLoginStatus: () => Promise<any>;
  cancelZxxBrowserLogin: () => Promise<any>;
}

export interface ZxxLoginCallbacks {
  onStatus: (message: string, raw?: any) => void;
  onSucceeded: (message: string) => void;
  onError: (message: string) => void;
  onFinished: () => void;
}

export interface ZxxLoginController {
  mode: 'electron' | 'browser';
  cancel: () => Promise<void>;
  cleanup: () => void;
}

export function isElectronDesktop(): boolean {
  return typeof window !== 'undefined' && Boolean(window.learneasyDesktop?.isElectron);
}

export function formatPdfEngineBadge(toolsState: any): { ok: boolean; label: string } {
  if (toolsState?.pdf_engine === 'electron' || toolsState?.electron_pdf_available) {
    return {
      ok: true,
      label: '✓ 已启用 Electron 内置离线 PDF 引擎（无需系统 Chrome）',
    };
  }
  if (toolsState?.chrome_available) {
    return {
      ok: true,
      label: `✓ 已检测到 Chrome (${toolsState.chrome_path})`,
    };
  }
  return {
    ok: false,
    label: '未检测到离线 PDF 引擎（仍可使用浏览器打印）',
  };
}

export async function startUnifiedZxxLogin(
  apiAdapter: ZxxLoginApiAdapter,
  callbacks: ZxxLoginCallbacks,
  pollIntervalMs = 2000
): Promise<ZxxLoginController> {
  const bridge = typeof window !== 'undefined' ? window.learneasyDesktop : undefined;

  if (bridge?.isElectron) {
    let cleaned = false;
    let unsubscribe = () => {};

    const cleanup = () => {
      if (cleaned) return;
      cleaned = true;
      try {
        unsubscribe();
      } catch {
        // 忽略退订异常
      }
      callbacks.onFinished();
    };

    const handleState = (st: any) => {
      if (!st || cleaned) return;
      const msg = st.message || st.status || '';
      callbacks.onStatus(msg, st);
      if (st.status === 'succeeded') {
        cleanup();
        callbacks.onSucceeded(msg || '智慧教育平台官方登录成功，凭据已安全保存！');
      } else if (st.status === 'failed' || st.status === 'timeout') {
        cleanup();
        callbacks.onError(msg || '官方登录未成功，请重试');
      } else if (st.status === 'cancelled') {
        cleanup();
      }
    };

    unsubscribe = bridge.onZxxLoginStatus(handleState);
    try {
      const initRes = await bridge.openZxxLogin();
      handleState(initRes);
    } catch (err: any) {
      cleanup();
      callbacks.onError(err?.message || '无法打开应用内官方登录窗口');
    }

    return {
      mode: 'electron',
      cancel: async () => {
        try {
          const st = await bridge.cancelZxxLogin();
          if (st?.message) callbacks.onStatus(st.message, st);
        } finally {
          cleanup();
        }
      },
      cleanup,
    };
  }

  // 非 Electron 模式：沿用主机 Chrome 登录 API + 轮询，并支持错误透传与卸载清理
  let timerId: number | null = null;
  let cleaned = false;

  const cleanup = () => {
    if (cleaned) return;
    cleaned = true;
    if (timerId !== null) {
      window.clearInterval(timerId);
      timerId = null;
    }
    callbacks.onFinished();
  };

  try {
    const res = await apiAdapter.startZxxBrowserLogin();
    const initMsg = res?.message || '已拉起本机 Chrome 登录窗口，请在窗口内完成官方登录...';
    callbacks.onStatus(initMsg, res);
    if (res?.status === 'failed' || res?.status === 'timeout') {
      cleanup();
      callbacks.onError(initMsg);
      return { mode: 'browser', cancel: async () => {}, cleanup };
    }
  } catch (err: any) {
    cleanup();
    callbacks.onError(err?.message || '启动主机 Chrome 登录窗口失败');
    return { mode: 'browser', cancel: async () => {}, cleanup };
  }

  timerId = window.setInterval(async () => {
    if (cleaned) return;
    try {
      const st = await apiAdapter.getZxxBrowserLoginStatus();
      if (cleaned) return;
      const msg = st?.message || st?.status || '';
      callbacks.onStatus(msg, st);
      if (st?.status === 'succeeded') {
        cleanup();
        callbacks.onSucceeded('智慧教育平台官方登录成功，凭据已安全保存！');
      } else if (st?.status === 'failed' || st?.status === 'timeout') {
        cleanup();
        callbacks.onError(msg || '主机 Chrome 登录失败或超时');
      } else if (st?.status === 'cancelled') {
        cleanup();
      }
    } catch (err: any) {
      cleanup();
      callbacks.onError(err?.message || '查询登录状态失败');
    }
  }, pollIntervalMs);

  return {
    mode: 'browser',
    cancel: async () => {
      try {
        const st = await apiAdapter.cancelZxxBrowserLogin();
        if (st?.message) callbacks.onStatus(st.message, st);
      } finally {
        cleanup();
      }
    },
    cleanup,
  };
}
