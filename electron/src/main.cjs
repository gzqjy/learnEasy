'use strict';

/**
 * LearnEasy v2 Electron 主进程入口：
 * 1. 单实例锁防止多开冲突；
 * 2. 启动即拉起自管本地后端与仅回环 PDF 打印桥，展示启动加载页直至就绪；
 * 3. 应用内所有浏览器场景（主界面、智慧教育平台官方登录、全部外链、离线 PDF 导出）均由 Electron 内部接管；
 * 4. 关闭主窗口前检查是否有运行中 AI 任务并弹二次确认；退出时彻底关闭全部子窗口、打印桥与自管后端进程组。
 */

const fs = require('node:fs');
const path = require('node:path');
const { app, BrowserWindow, dialog, ipcMain, Menu } = require('electron');

const { BackendManager, httpGetJson } = require('./backendManager.cjs');
const { ExternalWindowManager } = require('./externalWindow.cjs');
const { extractActiveTaskCount, isSafeExternalHttpUrl } = require('./helpers.cjs');
const { ElectronPrintBridge } = require('./printBridge.cjs');
const { ZxxLoginWindowManager } = require('./zxxLoginWindow.cjs');

const gotSingleLock = app.requestSingleInstanceLock();
if (!gotSingleLock) {
  app.quit();
  process.exit(0);
}

// 确保回环本地后端始终直连，不受用户全局 HTTP/SOCKS 代理配置干扰
app.commandLine.appendSwitch('proxy-bypass-list', '<-loopback>;localhost;127.0.0.1;[::1]');

let mainWindow = null;
let backendManager = null;
let printBridge = null;
let externalWindowMgr = null;
let zxxLoginMgr = null;
let isQuitting = false;
let isClosingPromptOpen = false;
let cleanupPromise = null;

function isSameOriginUrl(targetUrl, baseUrl) {
  try {
    return new URL(String(targetUrl || '')).origin === new URL(String(baseUrl || '')).origin;
  } catch {
    return false;
  }
}

function isTrustedMainSender(event) {
  if (!mainWindow || mainWindow.isDestroyed()) return false;
  if (!event || event.sender !== mainWindow.webContents) return false;
  if (!event.senderFrame || event.senderFrame !== mainWindow.webContents.mainFrame) return false;
  if (!backendManager || !backendManager.port) return false;
  return isSameOriginUrl(event.senderFrame.url, backendManager.baseUrl);
}

function resolveIconPath() {
  const candidates = [
    path.join(process.resourcesPath || '', 'icon.png'),
    path.resolve(__dirname, '..', '..', 'desktop', 'assets', 'icon.png'),
  ];
  for (const cand of candidates) {
    if (cand && fs.existsSync(cand)) return cand;
  }
  return undefined;
}

function buildLoadingDataUrl(titleText, subText) {
  const esc = (s) =>
    String(s || '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;');
  const html = `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><style>
    body{margin:0;height:100vh;display:flex;align-items:center;justify-content:center;
    font-family:-apple-system,BlinkMacSystemFont,"Noto Sans CJK SC","Microsoft YaHei",sans-serif;
    background:#f8fafc;color:#0f172a;}
    .card{text-align:center;padding:32px 40px;background:#fff;border-radius:16px;
    box-shadow:0 12px 32px rgba(15,23,42,.08);max-width:460px;}
    .spinner{width:38px;height:38px;margin:0 auto 18px;border:3.5px solid #e2e8f0;
    border-top-color:#2563eb;border-radius:50%;animation:spin .85s linear infinite;}
    @keyframes spin{to{transform:rotate(360deg)}}
    h2{margin:0 0 8px;font-size:18px;}
    p{margin:0;font-size:13px;color:#64748b;line-height:1.6;}
  </style></head><body><div class="card"><div class="spinner"></div>
  <h2>${esc(titleText)}</h2><p>${esc(subText)}</p></div></body></html>`;
  return `data:text/html;charset=utf-8,${encodeURIComponent(html)}`;
}

async function queryRunningTaskCount() {
  if (!backendManager || !backendManager.port) return 0;
  try {
    const overview = await httpGetJson(`${backendManager.baseUrl}/api/tasks/overview`, 1500);
    return extractActiveTaskCount(overview);
  } catch {
    return 0;
  }
}

async function confirmAndShutdown() {
  if (isQuitting) return true;
  if (isClosingPromptOpen) return false;
  isClosingPromptOpen = true;
  try {
    const activeCount = await queryRunningTaskCount();
    if (activeCount > 0 && mainWindow && !mainWindow.isDestroyed()) {
      const choice = await dialog.showMessageBox(mainWindow, {
        type: 'warning',
        title: '确认退出 LearnEasy',
        message: `后台仍有 ${activeCount} 项 AI 学习任务正在运行`,
        detail: '关闭应用将立即停止本地服务（未完成任务支持下次打开自动断点续跑）。确定要退出吗？',
        buttons: ['继续留在应用', '确认退出并关闭服务'],
        defaultId: 0,
        cancelId: 0,
        noLink: true,
      });
      if (choice.response !== 1) {
        return false;
      }
    }

    isQuitting = true;
    await cleanupAll();
    if (mainWindow && !mainWindow.isDestroyed()) {
      mainWindow.destroy();
    }
    app.quit();
    return true;
  } finally {
    isClosingPromptOpen = false;
  }
}

async function cleanupAll() {
  if (cleanupPromise) return cleanupPromise;
  cleanupPromise = (async () => {
    try {
      if (zxxLoginMgr) zxxLoginMgr.closeAll();
    } catch {
      // 忽略清理异常
    }
    try {
      if (externalWindowMgr) externalWindowMgr.closeAll();
    } catch {
      // 忽略清理异常
    }
    await Promise.allSettled([
      backendManager ? backendManager.stop() : Promise.resolve(),
      printBridge ? printBridge.stop() : Promise.resolve(),
    ]);
  })();
  return cleanupPromise;
}

function registerIpcHandlers() {
  ipcMain.handle('learneasy:zxx-login:start', async (event) => {
    if (!isTrustedMainSender(event)) {
      return { status: 'failed', message: '拒绝来自非受信任来源的登录请求', has_credentials: false };
    }
    if (!zxxLoginMgr) {
      return { status: 'failed', message: '桌面登录模块尚未就绪', has_credentials: false };
    }
    return zxxLoginMgr.start();
  });

  ipcMain.handle('learneasy:zxx-login:cancel', async (event) => {
    if (!isTrustedMainSender(event)) {
      return { status: 'idle', message: '非受信任来源', has_credentials: false };
    }
    if (!zxxLoginMgr) {
      return { status: 'idle', message: '尚未启动登录窗口', has_credentials: false };
    }
    return zxxLoginMgr.cancel();
  });

  ipcMain.handle('learneasy:zxx-login:status', async (event) => {
    if (!isTrustedMainSender(event)) {
      return { status: 'idle', message: '非受信任来源', has_credentials: false };
    }
    if (!zxxLoginMgr) {
      return { status: 'idle', message: '尚未启动登录窗口', has_credentials: false };
    }
    return zxxLoginMgr.getStatus();
  });

  ipcMain.handle('learneasy:open-external', async (event, url) => {
    if (!isTrustedMainSender(event)) {
      return { opened: false };
    }
    if (!externalWindowMgr || !isSafeExternalHttpUrl(url)) {
      return { opened: false };
    }
    const opened = externalWindowMgr.openUrl(url);
    return { opened: Boolean(opened) };
  });
}

async function createMainWindowAndBoot() {
  const iconPath = resolveIconPath();
  if (process.platform === 'darwin') {
    // macOS 必须保留 Edit 原生菜单，确保 Cmd+C / Cmd+V / Cmd+A 快捷键生效
    Menu.setApplicationMenu(
      Menu.buildFromTemplate([{ role: 'appMenu' }, { role: 'editMenu' }])
    );
  } else {
    Menu.setApplicationMenu(null);
  }

  mainWindow = new BrowserWindow({
    width: 1360,
    height: 880,
    minWidth: 920,
    minHeight: 640,
    title: 'LearnEasy v2 · AI 智能学习系统',
    icon: iconPath,
    show: true,
    webPreferences: {
      preload: path.join(__dirname, 'preload.cjs'),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
    },
  });

  externalWindowMgr = new ExternalWindowManager({ BrowserWindow, iconPath });
  printBridge = new ElectronPrintBridge({ BrowserWindow });
  backendManager = new BackendManager({
    isPackaged: app.isPackaged,
    resourcesPath: process.resourcesPath || '',
    repoRoot: path.resolve(__dirname, '..', '..'),
  });
  zxxLoginMgr = new ZxxLoginWindowManager({
    BrowserWindow,
    iconPath,
    getBackendBaseUrl: () => backendManager.baseUrl,
    emitStatus: (payload) => {
      if (mainWindow && !mainWindow.isDestroyed()) {
        mainWindow.webContents.send('learneasy:zxx-login:status-changed', payload);
      }
    },
  });

  // 拦截主界面全部外链（target="_blank" / window.open），全部在 Electron 内置子窗口打开
  mainWindow.webContents.setWindowOpenHandler(({ url }) => {
    if (isSafeExternalHttpUrl(url)) {
      externalWindowMgr.openUrl(url);
    }
    return { action: 'deny' };
  });

  // 防止主窗口被外部网页劫持跳转，仅允许导航到自管本地后端同源地址，外站链接改由内置子窗口打开
  const loadingUrl = buildLoadingDataUrl(
    'LearnEasy 正在启动本地引擎…',
    '正在初始化内置数据库、学习服务与离线 PDF 引擎，请稍候片刻'
  );
  const guardMainNavigation = (event, targetUrl) => {
    if ((!backendManager || !backendManager.port) && targetUrl === loadingUrl) {
      return;
    }
    if (backendManager && backendManager.port && isSameOriginUrl(targetUrl, backendManager.baseUrl)) {
      return;
    }
    event.preventDefault();
    if (isSafeExternalHttpUrl(targetUrl)) {
      externalWindowMgr.openUrl(targetUrl);
    }
  };
  mainWindow.webContents.on('will-navigate', guardMainNavigation);
  mainWindow.webContents.on('will-redirect', guardMainNavigation);

  // 关闭主窗口前检查是否有正在运行的后台 AI 任务：有任务弹二次确认，确认或无任务即退出并全停后端
  mainWindow.on('close', (event) => {
    if (isQuitting) return;
    event.preventDefault();
    void confirmAndShutdown();
  });

  try {
    await mainWindow.loadURL(loadingUrl);
    const bridgeInfo = await printBridge.start();
    const { baseUrl } = await backendManager.start({
      printBridgeUrl: bridgeInfo.url,
      printBridgeToken: bridgeInfo.token,
      timeoutMs: 35000,
    });
    if (!isQuitting && mainWindow && !mainWindow.isDestroyed()) {
      await mainWindow.loadURL(baseUrl);
    }
  } catch (err) {
    if (isQuitting) return;
    const msg = err instanceof Error ? err.message : String(err);
    if (mainWindow && !mainWindow.isDestroyed()) {
      await dialog.showMessageBox(mainWindow, {
        type: 'error',
        title: 'LearnEasy 启动失败',
        message: '内置后端服务启动异常',
        detail: msg,
      });
    }
    isQuitting = true;
    await cleanupAll();
    app.quit();
  }
}

app.on('second-instance', () => {
  if (mainWindow && !mainWindow.isDestroyed()) {
    if (mainWindow.isMinimized()) mainWindow.restore();
    mainWindow.focus();
  }
});

app.on('before-quit', (event) => {
  if (!isQuitting) {
    event.preventDefault();
    void confirmAndShutdown();
  }
});

app.on('window-all-closed', () => {
  if (!isQuitting) {
    isQuitting = true;
    void cleanupAll().finally(() => {
      app.quit();
    });
  }
});

for (const sig of ['SIGINT', 'SIGTERM']) {
  process.on(sig, () => {
    isQuitting = true;
    void cleanupAll().finally(() => {
      process.exit(0);
    });
  });
}

app.whenReady().then(() => {
  registerIpcHandlers();
  void createMainWindowAndBoot();
});
