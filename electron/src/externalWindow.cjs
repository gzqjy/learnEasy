'use strict';

/**
 * 应用内全部外链的统一 Electron 内置子窗口管理器。
 * 严格仅允许 http(s) 协议，所有外链均在独立隔离的 Electron 子窗口中打开，不跳出到外部浏览器。
 */

const { isSafeExternalHttpUrl } = require('./helpers.cjs');

class ExternalWindowManager {
  /**
   * @param {{ BrowserWindow: typeof import('electron').BrowserWindow, iconPath?: string }} deps
   */
  constructor({ BrowserWindow, iconPath }) {
    this.BrowserWindow = BrowserWindow;
    this.iconPath = iconPath;
    this.windows = new Set();
  }

  /**
   * 在 Electron 内置子窗口安全打开外部 http(s) 链接。
   * @param {string} rawUrl
   * @param {{ title?: string }} [options]
   * @returns {import('electron').BrowserWindow | null}
   */
  openUrl(rawUrl, options = {}) {
    if (!isSafeExternalHttpUrl(rawUrl)) {
      return null;
    }
    const safeUrl = rawUrl.trim();
    const childWin = new this.BrowserWindow({
      width: 1180,
      height: 820,
      minWidth: 720,
      minHeight: 520,
      title: options.title || 'LearnEasy 内置浏览窗口',
      icon: this.iconPath || undefined,
      autoHideMenuBar: false,
      webPreferences: {
        contextIsolation: true,
        nodeIntegration: false,
        sandbox: true,
        partition: 'persist:external-browser',
      },
    });

    this.windows.add(childWin);
    childWin.on('closed', () => {
      this.windows.delete(childWin);
    });

    // 子窗口内再次触发 target="_blank" 或 window.open 时，同样拦截在 Electron 内部处理
    childWin.webContents.setWindowOpenHandler(({ url }) => {
      if (isSafeExternalHttpUrl(url)) {
        void childWin.loadURL(url).catch(() => {});
      }
      return { action: 'deny' };
    });

    // 阻止子窗口导航或服务端 302 重定向到非 http(s) 危险协议
    const guardNav = (event, targetUrl) => {
      if (!isSafeExternalHttpUrl(targetUrl)) {
        event.preventDefault();
      }
    };
    childWin.webContents.on('will-navigate', guardNav);
    childWin.webContents.on('will-redirect', guardNav);

    void childWin.loadURL(safeUrl).catch(() => {});
    return childWin;
  }

  closeAll() {
    for (const win of Array.from(this.windows)) {
      if (!win.isDestroyed()) {
        win.destroy();
      }
    }
    this.windows.clear();
  }
}

module.exports = { ExternalWindowManager };
