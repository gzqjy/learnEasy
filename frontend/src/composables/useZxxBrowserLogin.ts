import { computed, onUnmounted, ref } from 'vue';
import { apiClient, type ZxxBrowserLoginStatusData } from '@/api/client';

/**
 * 国家中小学智慧教育平台本机可见 Chrome 一键官方登录轮询 Composable。
 * 负责启动/恢复引导状态、按间隔只读轮询、终态回调，以及卸载时防定时器泄漏与幽灵回调。
 */
export function useZxxBrowserLogin(options?: {
  pollIntervalMs?: number;
  onSucceeded?: (status: ZxxBrowserLoginStatusData) => void | Promise<void>;
  onEnded?: (status: ZxxBrowserLoginStatusData) => void | Promise<void>;
  onError?: (message: string) => void;
}) {
  const loginState = ref<ZxxBrowserLoginStatusData | null>(null);
  const busy = ref(false);
  let pollTimer: number | null = null;
  let pollingInFlight = false;
  let disposed = false;

  const isWaiting = computed(() => loginState.value?.status === 'waiting_for_login');

  function stopPolling() {
    if (pollTimer !== null) {
      window.clearInterval(pollTimer);
      pollTimer = null;
    }
  }

  async function handleTerminalStatus(st: ZxxBrowserLoginStatusData) {
    if (disposed) return;
    if (st.status === 'succeeded') {
      await options?.onSucceeded?.(st);
    } else if (
      st.status === 'timeout' ||
      st.status === 'cancelled' ||
      st.status === 'failed'
    ) {
      await options?.onEnded?.(st);
    }
  }

  async function pollOnce() {
    if (disposed || pollingInFlight) return;
    pollingInFlight = true;
    try {
      const st = await apiClient.getZxxBrowserLoginStatus();
      if (disposed) return;
      loginState.value = st;
      if (st.status !== 'waiting_for_login') {
        stopPolling();
        await handleTerminalStatus(st);
      }
    } catch (err) {
      stopPolling();
      if (disposed) return;
      const msg = err instanceof Error ? err.message : '查询官方登录引导状态失败';
      options?.onError?.(msg);
    } finally {
      pollingInFlight = false;
    }
  }

  function startPolling() {
    if (disposed) return;
    stopPolling();
    const intervalMs = Math.max(500, options?.pollIntervalMs ?? 1500);
    pollTimer = window.setInterval(() => {
      void pollOnce();
    }, intervalMs);
  }

  async function syncStatus(): Promise<ZxxBrowserLoginStatusData | null> {
    if (disposed) return null;
    try {
      const st = await apiClient.getZxxBrowserLoginStatus();
      if (disposed) return null;
      if (st.status === 'waiting_for_login') {
        loginState.value = st;
        startPolling();
      }
      return st;
    } catch {
      return null;
    }
  }

  async function startLogin(): Promise<ZxxBrowserLoginStatusData | null> {
    if (disposed) return null;
    busy.value = true;
    try {
      const st = await apiClient.startZxxBrowserLogin();
      if (disposed) return null;
      loginState.value = st;
      if (st.status === 'waiting_for_login') {
        startPolling();
      } else {
        await handleTerminalStatus(st);
      }
      return st;
    } catch (err) {
      stopPolling();
      if (disposed) return null;
      const msg = err instanceof Error ? err.message : '启动官方登录引导窗口失败';
      options?.onError?.(msg);
      return null;
    } finally {
      if (!disposed) {
        busy.value = false;
      }
    }
  }

  async function cancelLogin(): Promise<ZxxBrowserLoginStatusData | null> {
    if (disposed) return null;
    busy.value = true;
    stopPolling();
    try {
      const st = await apiClient.cancelZxxBrowserLogin();
      if (disposed) return null;
      loginState.value = st;
      return st;
    } catch (err) {
      if (disposed) return null;
      const msg = err instanceof Error ? err.message : '取消官方登录引导失败';
      options?.onError?.(msg);
      return null;
    } finally {
      if (!disposed) {
        busy.value = false;
      }
    }
  }

  onUnmounted(() => {
    disposed = true;
    stopPolling();
  });

  return {
    loginState,
    busy,
    isWaiting,
    startLogin,
    cancelLogin,
    syncStatus,
    stopPolling,
  };
}
