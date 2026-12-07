'use strict';

/**
 * LearnEasy Electron 安全预加载脚本（严格启用 contextIsolation + sandbox，仅暴露最小受控接口）。
 */

const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('learneasyDesktop', {
  isElectron: true,
  platform: process.platform,

  /** 打开 Electron 内置可见官方登录子窗口并在用户登录后自动回填凭据。 */
  openZxxLogin: () => ipcRenderer.invoke('learneasy:zxx-login:start'),

  /** 主动取消并关闭官方登录子窗口。 */
  cancelZxxLogin: () => ipcRenderer.invoke('learneasy:zxx-login:cancel'),

  /** 查询当前 Electron 官方登录子窗口状态。 */
  getZxxLoginStatus: () => ipcRenderer.invoke('learneasy:zxx-login:status'),

  /** 订阅官方登录子窗口状态推送（仅脱敏摘要，绝不含明文凭据），返回取消订阅函数。 */
  onZxxLoginStatus: (callback) => {
    if (typeof callback !== 'function') return () => {};
    const listener = (_event, payload) => {
      try {
        callback(payload);
      } catch {
        // 避免渲染层回调异常影响 IPC 通道
      }
    };
    ipcRenderer.on('learneasy:zxx-login:status-changed', listener);
    return () => {
      ipcRenderer.removeListener('learneasy:zxx-login:status-changed', listener);
    };
  },

  /** 在 Electron 内置子窗口安全打开外部 http(s) 网页。 */
  openExternalInApp: (url) => ipcRenderer.invoke('learneasy:open-external', url),
});
