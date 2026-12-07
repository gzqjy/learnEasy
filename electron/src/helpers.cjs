'use strict';

/**
 * LearnEasy Electron 桌面端核心纯函数与安全校验助手（零 Electron UI 依赖，100% 可单测）。
 */

const crypto = require('node:crypto');
const net = require('node:net');

const LOOPBACK_HOSTS = new Set(['127.0.0.1', 'localhost', '::1', '[::1]']);

const MULTI_PART_PUBLIC_SUFFIXES = new Set([
  'edu.cn',
  'com.cn',
  'gov.cn',
  'org.cn',
  'net.cn',
  'ac.cn',
  'co.uk',
  'org.uk',
  'com.hk',
  'edu.hk',
  'com.tw',
  'edu.tw',
]);

/**
 * 探测并独占一个可用端口：优先尝试 preferredPort，冲突时自动由操作系统分配随机空闲端口。
 * @param {number} preferredPort
 * @param {string} bindHost
 * @returns {Promise<number>}
 */
function pickAvailablePort(preferredPort = 8765, bindHost = '0.0.0.0') {
  const tryBind = (port) =>
    new Promise((resolve, reject) => {
      const server = net.createServer();
      server.unref();
      server.once('error', reject);
      server.listen({ port, host: bindHost, exclusive: true }, () => {
        const addr = server.address();
        const actualPort = typeof addr === 'object' && addr ? addr.port : port;
        server.close(() => resolve(actualPort));
      });
    });

  const safePref = Number.isInteger(preferredPort) && preferredPort >= 1 && preferredPort <= 65535 ? preferredPort : 8765;
  return tryBind(safePref).catch(() => tryBind(0));
}

/**
 * 严格校验外部链接是否属于安全 http/https 协议，彻底拦截 javascript:/file:/data: 等协议。
 * @param {string} rawUrl
 * @returns {boolean}
 */
function isSafeExternalHttpUrl(rawUrl) {
  if (typeof rawUrl !== 'string') return false;
  const trimmed = rawUrl.trim();
  if (!trimmed || /[\u0000-\u001f\u007f]/.test(trimmed)) return false;
  try {
    const parsed = new URL(trimmed);
    return (parsed.protocol === 'http:' || parsed.protocol === 'https:') && Boolean(parsed.hostname);
  } catch {
    return false;
  }
}

/**
 * 提取标准域名根域（正确识别 .edu.cn / .com.cn 等多级公共后缀）。
 * @param {string} host
 * @returns {string}
 */
function extractRootDomain(host) {
  const clean = String(host || '').trim().toLowerCase().replace(/\.+$/, '');
  const parts = clean.split('.').filter(Boolean);
  if (parts.length >= 3 && MULTI_PART_PUBLIC_SUFFIXES.has(parts.slice(-2).join('.'))) {
    return parts.slice(-3).join('.');
  }
  if (parts.length >= 2) {
    return parts.slice(-2).join('.');
  }
  return clean;
}

/**
 * 校验登录窗口当前页面是否属于官方 loginUrl 同根域（禁止第三方页面读取及 HTTPS 降级）。
 * @param {string} pageUrl
 * @param {string} loginUrl
 * @returns {boolean}
 */
function isAllowedDomainForLogin(pageUrl, loginUrl) {
  try {
    const target = new URL(String(pageUrl || '').trim());
    const origin = new URL(String(loginUrl || '').trim());
    if (
      (target.protocol !== 'http:' && target.protocol !== 'https:') ||
      (origin.protocol !== 'http:' && origin.protocol !== 'https:')
    ) {
      return false;
    }
    const targetHost = target.hostname.toLowerCase();
    const originHost = origin.hostname.toLowerCase();
    if (!targetHost || !originHost) return false;

    if (LOOPBACK_HOSTS.has(originHost)) {
      return LOOPBACK_HOSTS.has(targetHost);
    }
    if (origin.protocol === 'https:' && target.protocol !== 'https:') {
      return false;
    }
    const bareOrigin = originHost.replace(/^\[|\]$/g, '');
    const bareTarget = targetHost.replace(/^\[|\]$/g, '');
    if (net.isIP(bareOrigin) !== 0) {
      return bareTarget === bareOrigin;
    }
    if (targetHost === originHost) return true;

    const root = extractRootDomain(originHost);
    if (!root || !root.includes('.') || MULTI_PART_PUBLIC_SUFFIXES.has(root)) return false;
    return targetHost === root || targetHost.endsWith(`.${root}`);
  } catch {
    return false;
  }
}

/**
 * 解析官方 localStorage ND_UC_AUTH 载荷，提取非空 { accessToken, macKey }。
 * @param {unknown} rawValue
 * @returns {{ accessToken: string, macKey: string } | null}
 */
function parseNdUcAuthPayload(rawValue) {
  const parseObj = (val) => {
    if (val && typeof val === 'object' && !Array.isArray(val)) return val;
    if (typeof val !== 'string') return null;
    const text = val.trim();
    if (!text) return null;
    try {
      const obj = JSON.parse(text);
      return obj && typeof obj === 'object' && !Array.isArray(obj) ? obj : null;
    } catch {
      return null;
    }
  };

  let obj = parseObj(rawValue);
  if (!obj) return null;

  if ('value' in obj && (!obj.access_token || !obj.mac_key)) {
    const inner = parseObj(obj.value);
    if (inner) obj = inner;
  }

  const accessToken = typeof obj.access_token === 'string' ? obj.access_token.trim() : '';
  const macKey = typeof obj.mac_key === 'string' ? obj.mac_key.trim() : '';
  if (!accessToken || !macKey) return null;
  return { accessToken, macKey };
}

/**
 * 从 localStorage 键值条目列表中优先提取包含 token 标识的 ND_UC_AUTH 凭据。
 * @param {Array<{ key: string, value: unknown }>} entries
 * @returns {{ accessToken: string, macKey: string } | null}
 */
function extractNdUcAuthFromEntries(entries) {
  if (!Array.isArray(entries) || entries.length === 0) return null;
  const candidates = entries
    .filter((item) => item && typeof item.key === 'string' && item.key.startsWith('ND_UC_AUTH'))
    .sort((a, b) => {
      const aHas = a.key.toLowerCase().includes('token') ? 0 : 1;
      const bHas = b.key.toLowerCase().includes('token') ? 0 : 1;
      return aHas - bHas || a.key.localeCompare(b.key);
    });

  for (const item of candidates) {
    const parsed = parseNdUcAuthPayload(item.value);
    if (parsed) return parsed;
  }
  return null;
}

/**
 * 从后端 /api/tasks/overview 响应中安全提取当前正在运行的后台 AI 任务数。
 * @param {unknown} overviewJson
 * @returns {number}
 */
function extractActiveTaskCount(overviewJson) {
  if (!overviewJson || typeof overviewJson !== 'object') return 0;
  const runtime = overviewJson.runtime;
  if (!runtime || typeof runtime !== 'object') return 0;
  const total = Number(runtime.total_active ?? 0);
  if (Number.isFinite(total) && total > 0) return Math.floor(total);
  const sum = Number(runtime.books_active ?? 0) + Number(runtime.exams_active ?? 0);
  return Number.isFinite(sum) && sum > 0 ? Math.floor(sum) : 0;
}

/**
 * 常量时间校验打印桥 Bearer Token 及请求体合法性。
 * @param {{ authHeader: string, expectedToken: string, body: unknown }} params
 * @returns {{ ok: boolean, statusCode: number, error?: string }}
 */
function verifyPrintBridgeRequest({ authHeader, expectedToken, body }) {
  const expected = `Bearer ${String(expectedToken || '')}`;
  const provided = String(authHeader || '');
  const expBuf = Buffer.from(expected, 'utf8');
  const provBuf = Buffer.from(provided, 'utf8');
  const tokenOk =
    expectedToken &&
    expBuf.length === provBuf.length &&
    crypto.timingSafeEqual(expBuf, provBuf);
  if (!tokenOk) {
    return { ok: false, statusCode: 401, error: 'Unauthorized' };
  }
  if (!body || typeof body !== 'object' || typeof body.html !== 'string' || !body.html.trim()) {
    return { ok: false, statusCode: 400, error: 'Missing html payload' };
  }
  return { ok: true, statusCode: 200 };
}

module.exports = {
  LOOPBACK_HOSTS,
  extractActiveTaskCount,
  extractNdUcAuthFromEntries,
  extractRootDomain,
  isAllowedDomainForLogin,
  isSafeExternalHttpUrl,
  parseNdUcAuthPayload,
  pickAvailablePort,
  verifyPrintBridgeRequest,
};
