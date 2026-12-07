'use strict';

/**
 * Electron 内置「国家中小学智慧教育平台」可见官方登录子窗口管理器。
 *
 * 合规安全边界：
 * 1. 打开独立可见子窗口（持久化分区 persist:zxx）加载官方配置 login_url，由用户本人完成登录与验证码校验；
 * 2. 绝不自动填密码、绝不点击表单、绝不绕过任何滑块/人机/短信验证；
 * 3. 仅在页面处于官方安全同根域时执行只读 localStorage 提取 ND_UC_AUTH*，
 *    拿到新凭据后直接经本机回环写入后端 0600 secrets.json 并立即关闭登录窗；
 * 4. 向渲染层广播的状态绝不包含明文 access_token / mac_key。
 */

const crypto = require('node:crypto');
const http = require('node:http');
const {
  extractNdUcAuthFromEntries,
  isAllowedDomainForLogin,
  isSafeExternalHttpUrl,
} = require('./helpers.cjs');

function sha256Hex(value) {
  return crypto.createHash('sha256').update(String(value || ''), 'utf8').digest('hex');
}

const READONLY_ND_UC_AUTH_EXPR = `(() => {
  try {
    const out = [];
    for (let i = 0; i < window.localStorage.length; i++) {
      const k = window.localStorage.key(i);
      if (k && k.startsWith("ND_UC_AUTH")) {
        out.push({ key: k, value: window.localStorage.getItem(k) || "" });
      }
    }
    return JSON.stringify(out);
  } catch (_err) {
    return "[]";
  }
})()`;

function httpRequestJson(url, method, bodyObj, timeoutMs = 4000) {
  return new Promise((resolve, reject) => {
    const parsed = new URL(url);
    const bodyStr = bodyObj ? JSON.stringify(bodyObj) : '';
    const req = http.request(
      {
        hostname: parsed.hostname,
        port: parsed.port,
        path: parsed.pathname + parsed.search,
        method,
        timeout: timeoutMs,
        headers: bodyStr
          ? {
              'Content-Type': 'application/json',
              'Content-Length': Buffer.byteLength(bodyStr),
            }
          : {},
      },
      (res) => {
        const chunks = [];
        res.on('data', (c) => chunks.push(c));
        res.on('end', () => {
          const text = Buffer.concat(chunks).toString('utf8');
          if (res.statusCode && res.statusCode >= 200 && res.statusCode < 300) {
            try {
              resolve(JSON.parse(text));
            } catch {
              resolve({});
            }
          } else {
            reject(new Error(`HTTP ${res.statusCode}: ${text.slice(0, 160)}`));
          }
        });
      }
    );
    req.on('timeout', () => req.destroy(new Error('timeout')));
    req.on('error', reject);
    if (bodyStr) req.write(bodyStr);
    req.end();
  });
}

class ZxxLoginWindowManager {
  /**
   * @param {{
   *   BrowserWindow: typeof import('electron').BrowserWindow,
   *   getBackendBaseUrl: () => string,
   *   emitStatus: (payload: object) => void,
   *   iconPath?: string,
   * }} deps
   */
  constructor({ BrowserWindow, getBackendBaseUrl, emitStatus, iconPath }) {
    this.BrowserWindow = BrowserWindow;
    this.getBackendBaseUrl = getBackendBaseUrl;
    this.emitStatus = emitStatus;
    this.iconPath = iconPath;
    this.loginWin = null;
    this.pollTimer = null;
    this.lastPersistedTokenHash = '';
    this.ignoredTokenHashes = new Set();
    this.state = {
      status: 'idle',
      message: '尚未启动官方登录窗口',
      has_credentials: false,
      remaining_seconds: 0,
    };
    this.expiresAtMs = 0;
    this.loginUrl = '';
    this._polling = false;
    this._startingPromise = null;
    this._startEpoch = 0;
  }

  getStatus() {
    const remaining =
      this.state.status === 'waiting_for_login' && this.expiresAtMs > 0
        ? Math.max(0, Math.round((this.expiresAtMs - Date.now()) / 1000))
        : 0;
    return {
      ...this.state,
      remaining_seconds: remaining,
    };
  }

  _updateState(patch) {
    this.state = { ...this.state, ...patch };
    const snapshot = this.getStatus();
    try {
      this.emitStatus(snapshot);
    } catch {
      // 忽略主窗口销毁后的广播异常
    }
    return snapshot;
  }

  _clearTimer() {
    if (this.pollTimer) {
      clearInterval(this.pollTimer);
      this.pollTimer = null;
    }
  }

  async start() {
    if (this.loginWin && !this.loginWin.isDestroyed()) {
      this.loginWin.focus();
      return this.getStatus();
    }
    if (this._startingPromise) {
      return this._startingPromise;
    }

    const epoch = ++this._startEpoch;
    this._startingPromise = (async () => {
      const baseUrl = this.getBackendBaseUrl();
      let loginUrl = 'https://basic.smartedu.cn/tchMaterial';
      let timeoutSec = 180;
      let persistedTokenHash = '';
      try {
        const overview = await httpRequestJson(`${baseUrl}/api/settings/overview`, 'GET');
        if (overview && overview.zxx && typeof overview.zxx.login_url === 'string' && overview.zxx.login_url.trim()) {
          loginUrl = overview.zxx.login_url.trim();
        }
        if (overview && overview.zxx && Number(overview.zxx.browser_login_timeout_seconds) >= 10) {
          timeoutSec = Number(overview.zxx.browser_login_timeout_seconds);
        }
        if (overview && overview.zxx && typeof overview.zxx.access_token_sha256 === 'string') {
          persistedTokenHash = overview.zxx.access_token_sha256.trim().toLowerCase();
        }
      } catch {
        // 回退默认官方地址
      }

      // 若异步拉取配置期间已被取消或关闭，直接中止，防止孤儿窗口
      if (epoch !== this._startEpoch) {
        return this.getStatus();
      }

      if (!isSafeExternalHttpUrl(loginUrl)) {
        return this._updateState({
          status: 'failed',
          message: '配置的智慧教育平台官方登录地址无效，仅允许 http/https 地址',
          has_credentials: false,
        });
      }

      this.loginUrl = loginUrl;
      this.ignoredTokenHashes = new Set();
      if (persistedTokenHash) {
        this.ignoredTokenHashes.add(persistedTokenHash);
      }
      if (this.lastPersistedTokenHash) {
        this.ignoredTokenHashes.add(this.lastPersistedTokenHash);
      }
      this.expiresAtMs = Date.now() + timeoutSec * 1000;

      const win = new this.BrowserWindow({
        width: 1120,
        height: 780,
        minWidth: 760,
        minHeight: 560,
        title: '国家中小学智慧教育平台 — 官方登录（登录成功后自动同步凭据）',
        icon: this.iconPath || undefined,
        webPreferences: {
          contextIsolation: true,
          nodeIntegration: false,
          sandbox: true,
          partition: 'persist:zxx',
        },
      });
      this.loginWin = win;

      // 官方登录窗内如弹出扫码页/统一身份认证弹窗，继续留在 Electron 内部打开
      win.webContents.setWindowOpenHandler(({ url }) => {
        if (isSafeExternalHttpUrl(url)) {
          void win.loadURL(url).catch(() => {});
        }
        return { action: 'deny' };
      });

      const guardNav = (event, targetUrl) => {
        if (!isSafeExternalHttpUrl(targetUrl)) {
          event.preventDefault();
        }
      };
      win.webContents.on('will-navigate', guardNav);
      win.webContents.on('will-redirect', guardNav);

      win.on('closed', () => {
        if (this.loginWin === win) {
          this._clearTimer();
          this.loginWin = null;
          if (this.state.status === 'waiting_for_login') {
            this._updateState({
              status: 'cancelled',
              message: '官方登录窗口已关闭，未获取到新的有效凭据',
            });
          }
        }
      });

      this._updateState({
        status: 'waiting_for_login',
        has_credentials: false,
        message: '已在应用内打开官方登录窗口，请完成扫码或账密登录（含可能出现的滑块/短信验证），成功后自动保存凭据。',
      });

      void win.loadURL(loginUrl).catch(() => {});

      this._clearTimer();
      this.pollTimer = setInterval(() => {
        void this._pollOnce();
      }, 1200);

      return this.getStatus();
    })();

    try {
      return await this._startingPromise;
    } finally {
      this._startingPromise = null;
    }
  }

  async _pollOnce() {
    if (this._polling) return;
    this._polling = true;
    try {
      const win = this.loginWin;
      if (!win || win.isDestroyed() || this.state.status !== 'waiting_for_login') {
        this._clearTimer();
        return;
      }

      if (Date.now() >= this.expiresAtMs) {
        this._clearTimer();
        this._updateState({
          status: 'timeout',
          message: '等待官方登录超时，已自动关闭登录窗口，请重新点击尝试',
        });
        if (!win.isDestroyed()) win.close();
        return;
      }

      const currentUrl = win.webContents.getURL();
      if (!isAllowedDomainForLogin(currentUrl, this.loginUrl)) {
        return;
      }

      let rawJson = '';
      try {
        rawJson = await win.webContents.executeJavaScript(READONLY_ND_UC_AUTH_EXPR, false);
      } catch {
        return;
      }
      if (typeof rawJson !== 'string' || !rawJson.trim()) return;

      let entries = null;
      try {
        entries = JSON.parse(rawJson);
      } catch {
        return;
      }

      const creds = extractNdUcAuthFromEntries(entries);
      if (!creds) return;

      const tokenHash = sha256Hex(creds.accessToken);
      if (this.ignoredTokenHashes.has(tokenHash)) {
        this._updateState({
          status: 'waiting_for_login',
          message: '检测到窗口仍保留上次旧登录态，请在页面退出后重新登录以刷新凭据...',
        });
        return;
      }

      this._clearTimer();
      try {
        const baseUrl = this.getBackendBaseUrl();
        await httpRequestJson(`${baseUrl}/api/settings/zxx/credentials`, 'PUT', {
          access_token: creds.accessToken,
          mac_key: creds.macKey,
          x_nd_auth: '__CLEAR__',
        });
        this.lastPersistedTokenHash = tokenHash;
        this._updateState({
          status: 'succeeded',
          has_credentials: true,
          message: '已成功获取官方登录凭据并安全写入 0600 secrets.json，现在可直接拉取教材！',
        });
        if (!win.isDestroyed()) {
          win.close();
        }
      } catch (err) {
        this._updateState({
          status: 'failed',
          message: `凭据保存至本地后端失败: ${err instanceof Error ? err.message : String(err)}`,
        });
      }
    } finally {
      this._polling = false;
    }
  }

  cancel() {
    this._startEpoch += 1;
    this._clearTimer();
    const win = this.loginWin;
    this.loginWin = null;
    if (this.state.status === 'waiting_for_login') {
      this._updateState({
        status: 'cancelled',
        message: '已取消官方登录并关闭登录窗口',
      });
    }
    if (win && !win.isDestroyed()) {
      win.close();
    }
    return this.getStatus();
  }

  closeAll() {
    this._startEpoch += 1;
    this._clearTimer();
    if (this.loginWin && !this.loginWin.isDestroyed()) {
      this.loginWin.destroy();
    }
    this.loginWin = null;
  }
}

module.exports = { ZxxLoginWindowManager };
