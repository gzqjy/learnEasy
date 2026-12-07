/// <reference types="vite/client" />

export interface ZxxDesktopLoginStatus {
  status: 'idle' | 'waiting_for_login' | 'succeeded' | 'failed' | 'timeout' | 'cancelled' | string;
  message?: string;
  has_credentials?: boolean;
  remaining_seconds?: number;
}

export interface LearnEasyDesktopBridge {
  isElectron: boolean;
  platform: string;
  openZxxLogin: () => Promise<ZxxDesktopLoginStatus>;
  cancelZxxLogin: () => Promise<ZxxDesktopLoginStatus>;
  getZxxLoginStatus: () => Promise<ZxxDesktopLoginStatus>;
  onZxxLoginStatus: (callback: (payload: ZxxDesktopLoginStatus) => void) => () => void;
  openExternalInApp: (url: string) => Promise<{ opened: boolean }>;
}

declare global {
  const __IS_MCP_APP__: boolean;
  interface Window {
    learneasyDesktop?: LearnEasyDesktopBridge;
  }
}
