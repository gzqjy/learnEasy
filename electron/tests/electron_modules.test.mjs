import assert from 'node:assert/strict';
import crypto from 'node:crypto';
import { EventEmitter } from 'node:events';
import fs from 'node:fs';
import http from 'node:http';
import net from 'node:net';
import os from 'node:os';
import path from 'node:path';
import { test } from 'node:test';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const helpers = require('../src/helpers.cjs');
const { ElectronPrintBridge } = require('../src/printBridge.cjs');
const { BackendManager } = require('../src/backendManager.cjs');
const { ExternalWindowManager } = require('../src/externalWindow.cjs');
const { ZxxLoginWindowManager } = require('../src/zxxLoginWindow.cjs');

/** 辅助函数：发送本地 HTTP 请求并返回 { status, headers, body } */
function sendHttpRequest(url, { method = 'GET', headers = {}, body = '' } = {}) {
  return new Promise((resolve, reject) => {
    const parsed = new URL(url);
    const req = http.request(
      {
        hostname: parsed.hostname,
        port: parsed.port,
        path: parsed.pathname + parsed.search,
        method,
        headers,
      },
      (res) => {
        const chunks = [];
        res.on('data', (c) => chunks.push(c));
        res.on('end', () => {
          resolve({
            status: res.statusCode || 0,
            headers: res.headers,
            body: Buffer.concat(chunks),
          });
        });
      }
    );
    req.on('error', reject);
    if (body) req.write(body);
    req.end();
  });
}

test('helpers: pickAvailablePort 优先使用空闲端口，冲突时自动切新空闲端口', async () => {
  const occupied = net.createServer();
  await new Promise((resolve) => occupied.listen(0, '127.0.0.1', resolve));
  const busyPort = occupied.address().port;

  try {
    const picked = await helpers.pickAvailablePort(busyPort, '127.0.0.1');
    assert.notEqual(picked, busyPort, '端口被占时应分配新的空闲端口');
    assert.ok(picked > 0 && picked <= 65535);
  } finally {
    await new Promise((resolve) => occupied.close(resolve));
  }

  const reused = await helpers.pickAvailablePort(busyPort, '127.0.0.1');
  assert.equal(reused, busyPort, '端口释放后应可命中首选端口');
});

test('helpers: isSafeExternalHttpUrl 仅放行安全 http/https，彻底拦截危险协议', () => {
  assert.equal(helpers.isSafeExternalHttpUrl('https://basic.smartedu.cn/tchMaterial'), true);
  assert.equal(helpers.isSafeExternalHttpUrl('http://127.0.0.1:8765/'), true);
  assert.equal(helpers.isSafeExternalHttpUrl('javascript:alert(1)'), false);
  assert.equal(helpers.isSafeExternalHttpUrl('file:///etc/passwd'), false);
  assert.equal(helpers.isSafeExternalHttpUrl('data:text/html,<h1>x</h1>'), false);
  assert.equal(helpers.isSafeExternalHttpUrl('chrome://settings'), false);
  assert.equal(helpers.isSafeExternalHttpUrl('https://example.com/\r\nSet-Cookie:a=1'), false);
  assert.equal(helpers.isSafeExternalHttpUrl(''), false);
  assert.equal(helpers.isSafeExternalHttpUrl(null), false);
});

test('helpers: isAllowedDomainForLogin 正确处理同根域、多级公共后缀、HTTPS 降级与纯 IP', () => {
  const official = 'https://basic.smartedu.cn/tchMaterial';
  assert.equal(helpers.isAllowedDomainForLogin('https://auth.smartedu.cn/login', official), true);
  assert.equal(helpers.isAllowedDomainForLogin('https://smartedu.cn/', official), true);
  // 禁止 HTTPS -> HTTP 降级
  assert.equal(helpers.isAllowedDomainForLogin('http://auth.smartedu.cn/login', official), false);
  // 禁止伪造后缀域名
  assert.equal(helpers.isAllowedDomainForLogin('https://evil-smartedu.cn/phish', official), false);
  // 多级公共后缀防越权（a.edu.cn 不能跨到 b.edu.cn）
  assert.equal(
    helpers.isAllowedDomainForLogin('https://sso.foo.edu.cn/cb', 'https://portal.foo.edu.cn/'),
    true
  );
  assert.equal(
    helpers.isAllowedDomainForLogin('https://evil.edu.cn/cb', 'https://portal.foo.edu.cn/'),
    false
  );
  // 纯 IP 必须严格一致
  assert.equal(helpers.isAllowedDomainForLogin('http://192.168.1.10:8080/ok', 'http://192.168.1.10/'), true);
  assert.equal(helpers.isAllowedDomainForLogin('http://192.168.1.11:8080/ok', 'http://192.168.1.10/'), false);
  // 回环地址允许本地回环
  assert.equal(helpers.isAllowedDomainForLogin('http://localhost:9000/ok', 'http://127.0.0.1:8000/'), true);
});

test('helpers: parseNdUcAuthPayload 与 extractNdUcAuthFromEntries 兼容嵌套/扁平 JSON 并优先 token 键', () => {
  const nested = JSON.stringify({
    value: JSON.stringify({ access_token: 'tok_nested_123', mac_key: 'mac_nested_456' }),
  });
  assert.deepEqual(helpers.parseNdUcAuthPayload(nested), {
    accessToken: 'tok_nested_123',
    macKey: 'mac_nested_456',
  });

  const flat = JSON.stringify({ access_token: 'tok_flat', mac_key: 'mac_flat' });
  assert.deepEqual(helpers.parseNdUcAuthPayload(flat), {
    accessToken: 'tok_flat',
    macKey: 'mac_flat',
  });

  assert.equal(helpers.parseNdUcAuthPayload('{"access_token":"only"}'), null);
  assert.equal(helpers.parseNdUcAuthPayload('not-json'), null);

  const picked = helpers.extractNdUcAuthFromEntries([
    { key: 'OTHER_KEY', value: flat },
    { key: 'ND_UC_AUTH-other', value: flat },
    { key: 'ND_UC_AUTH-prod-token', value: nested },
  ]);
  assert.deepEqual(picked, {
    accessToken: 'tok_nested_123',
    macKey: 'mac_nested_456',
  });
});

test('helpers: extractActiveTaskCount 与 verifyPrintBridgeRequest 边界验证', () => {
  assert.equal(helpers.extractActiveTaskCount({ runtime: { total_active: 3 } }), 3);
  assert.equal(helpers.extractActiveTaskCount({ runtime: { books_active: 1, exams_active: 2 } }), 3);
  assert.equal(helpers.extractActiveTaskCount({ runtime: { total_active: 0 } }), 0);
  assert.equal(helpers.extractActiveTaskCount(null), 0);

  const token = 'secret-bridge-token-0123456789';
  assert.equal(
    helpers.verifyPrintBridgeRequest({
      authHeader: `Bearer ${token}`,
      expectedToken: token,
      body: { html: '<h1>OK</h1>' },
    }).ok,
    true
  );
  assert.equal(
    helpers.verifyPrintBridgeRequest({
      authHeader: 'Bearer wrong',
      expectedToken: token,
      body: { html: '<h1>OK</h1>' },
    }).statusCode,
    401
  );
  assert.equal(
    helpers.verifyPrintBridgeRequest({
      authHeader: `Bearer ${token}`,
      expectedToken: token,
      body: { html: '   ' },
    }).statusCode,
    400
  );
});

test('ExternalWindowManager: 安全隔离打开外链、拦截危险协议并支持一键关闭', () => {
  const createdWindows = [];
  class FakeBrowserWindow extends EventEmitter {
    constructor(opts) {
      super();
      this.opts = opts;
      this.destroyed = false;
      this.loadedUrls = [];
      this.webContents = new EventEmitter();
      this.webContents.setWindowOpenHandler = (fn) => {
        this._openHandler = fn;
      };
      createdWindows.push(this);
    }
    loadURL(url) {
      this.loadedUrls.push(url);
      return Promise.resolve();
    }
    isDestroyed() {
      return this.destroyed;
    }
    destroy() {
      this.destroyed = true;
      this.emit('closed');
    }
  }

  const mgr = new ExternalWindowManager({ BrowserWindow: FakeBrowserWindow });
  assert.equal(mgr.openUrl('javascript:alert(1)'), null);
  assert.equal(mgr.openUrl('file:///etc/hosts'), null);
  assert.equal(createdWindows.length, 0);

  const win = mgr.openUrl('https://docs.example.org/guide');
  assert.ok(win);
  assert.equal(win.opts.webPreferences.contextIsolation, true);
  assert.equal(win.opts.webPreferences.nodeIntegration, false);
  assert.equal(win.opts.webPreferences.sandbox, true);
  assert.deepEqual(win.loadedUrls, ['https://docs.example.org/guide']);

  // 子窗口触发新窗打开合法 URL 时应在内部跳转而非弹出外部浏览器
  assert.deepEqual(win._openHandler({ url: 'https://docs.example.org/page2' }), { action: 'deny' });
  assert.equal(win.loadedUrls.at(-1), 'https://docs.example.org/page2');

  // 拦截危险导航
  let prevented = false;
  win.webContents.emit('will-navigate', { preventDefault: () => { prevented = true; } }, 'file:///tmp/a');
  assert.equal(prevented, true);

  mgr.closeAll();
  assert.equal(win.isDestroyed(), true);
  assert.equal(mgr.windows.size, 0);
});

test('ElectronPrintBridge: 本地回环鉴权、404/401/400 防护、真实 PDF 返回与临时目录清理', async () => {
  const observedTmpPaths = [];
  let createdWin = null;

  class FakePrintWindow {
    constructor(opts) {
      this.opts = opts;
      this.destroyed = false;
      createdWin = this;
      this.webContents = {
        executeJavaScript: async () => true,
        printToPDF: async () => Buffer.from('%PDF-1.4\n%MockElectronPDF\n%%EOF\n', 'utf8'),
      };
    }
    async loadURL(fileUrl) {
      const parsed = new URL(fileUrl);
      const htmlPath = decodeURIComponent(parsed.pathname);
      assert.equal(fs.existsSync(htmlPath), true, '渲染前临时 HTML 文件必须存在');
      observedTmpPaths.push(path.dirname(htmlPath));
    }
    isDestroyed() {
      return this.destroyed;
    }
    destroy() {
      this.destroyed = true;
    }
  }

  const bridge = new ElectronPrintBridge({ BrowserWindow: FakePrintWindow });
  const { url, token } = await bridge.start();
  try {
    assert.ok(url.startsWith('http://127.0.0.1:'), '打印桥必须仅监听 127.0.0.1');
    assert.ok(token.length >= 64);

    // 1. 404 未知路径
    const badPath = await sendHttpRequest(url.replace('/print-pdf', '/other'), { method: 'GET' });
    assert.equal(badPath.status, 404);

    // 2. 401 缺失/错误 Token
    const unauth = await sendHttpRequest(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Authorization: 'Bearer invalid-token' },
      body: JSON.stringify({ html: '<h1>test</h1>' }),
    });
    assert.equal(unauth.status, 401);

    // 3. 400 缺失 HTML
    const badBody = await sendHttpRequest(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${token}` },
      body: JSON.stringify({ html: '' }),
    });
    assert.equal(badBody.status, 400);

    // 4. 200 正常渲染返回 %PDF- 字节流，并清理窗口和临时目录
    const okRes = await sendHttpRequest(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${token}` },
      body: JSON.stringify({ html: '<!doctype html><html><body><h1>Hi</h1></body></html>' }),
    });
    assert.equal(okRes.status, 200);
    assert.equal(okRes.headers['content-type'], 'application/pdf');
    assert.equal(okRes.body.subarray(0, 5).toString('ascii'), '%PDF-');
    assert.equal(createdWin.isDestroyed(), true, '打印完成后隐形窗口必须立即销毁');
    assert.equal(observedTmpPaths.length, 1);
    assert.equal(fs.existsSync(observedTmpPaths[0]), false, '打印完成后临时目录必须彻底清理');
  } finally {
    await bridge.stop();
  }
});

test('ZxxLoginWindowManager: 完整官方登录提取、安全域限制、旧态跳过与明文零泄露', async () => {
  const savedPayloads = [];
  let serverTokenHash = '';
  const mockBackend = http.createServer((req, res) => {
    if (req.method === 'GET' && req.url === '/api/settings/overview') {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(
        JSON.stringify({
          zxx: {
            login_url: 'https://basic.smartedu.cn/tchMaterial',
            browser_login_timeout_seconds: 60,
            access_token_sha256: serverTokenHash,
          },
        })
      );
      return;
    }
    if (req.method === 'PUT' && req.url === '/api/settings/zxx/credentials') {
      const chunks = [];
      req.on('data', (c) => chunks.push(c));
      req.on('end', () => {
        savedPayloads.push(JSON.parse(Buffer.concat(chunks).toString('utf8')));
        res.writeHead(200, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify({ status: 'ok' }));
      });
      return;
    }
    res.writeHead(404);
    res.end();
  });

  await new Promise((resolve) => mockBackend.listen(0, '127.0.0.1', resolve));
  const backendPort = mockBackend.address().port;
  const backendBase = `http://127.0.0.1:${backendPort}`;

  let currentPageUrl = 'https://evil.example.com/landing';
  let currentStorageJson = '[]';
  let execCount = 0;
  let windowCreateCount = 0;

  class FakeLoginWindow extends EventEmitter {
    constructor(opts) {
      super();
      windowCreateCount += 1;
      this.opts = opts;
      this.destroyed = false;
      this.closed = false;
      this.webContents = new EventEmitter();
      this.webContents.setWindowOpenHandler = () => {};
      this.webContents.getURL = () => currentPageUrl;
      this.webContents.executeJavaScript = async () => {
        execCount += 1;
        return currentStorageJson;
      };
    }
    loadURL() {
      return Promise.resolve();
    }
    focus() {}
    isDestroyed() {
      return this.destroyed;
    }
    close() {
      this.closed = true;
      this.destroyed = true;
      this.emit('closed');
    }
    destroy() {
      this.destroyed = true;
    }
  }

  const broadcasted = [];
  const mgr = new ZxxLoginWindowManager({
    BrowserWindow: FakeLoginWindow,
    getBackendBaseUrl: () => backendBase,
    emitStatus: (payload) => broadcasted.push(payload),
  });

  try {
    const startRes = await mgr.start();
    assert.equal(startRes.status, 'waiting_for_login');
    assert.equal(mgr.loginWin.opts.webPreferences.partition, 'persist:zxx');

    // 1. 页面停留在第三方域名时，禁止执行只读 JS 提取
    await mgr._pollOnce();
    assert.equal(execCount, 0, '非官方域名不得执行 localStorage 读取');

    // 2. 回到官方域名并写入有效 ND_UC_AUTH 凭据
    currentPageUrl = 'https://basic.smartedu.cn/tchMaterial';
    currentStorageJson = JSON.stringify([
      {
        key: 'ND_UC_AUTH-prod-token',
        value: JSON.stringify({
          value: JSON.stringify({ access_token: 'LIVE_TOK_SECRET_999', mac_key: 'LIVE_MAC_SECRET_888' }),
        }),
      },
    ]);
    await mgr._pollOnce();

    assert.equal(savedPayloads.length, 1);
    assert.deepEqual(savedPayloads[0], {
      access_token: 'LIVE_TOK_SECRET_999',
      mac_key: 'LIVE_MAC_SECRET_888',
      x_nd_auth: '__CLEAR__',
    });
    assert.equal(mgr.getStatus().status, 'succeeded');
    assert.equal(mgr.getStatus().has_credentials, true);

    // 验证全部广播消息绝不泄露明文凭据
    const allBroadcastText = JSON.stringify(broadcasted);
    assert.equal(allBroadcastText.includes('LIVE_TOK_SECRET_999'), false);
    assert.equal(allBroadcastText.includes('LIVE_MAC_SECRET_888'), false);

    // 3. 再次打开登录窗且仍是旧 token，应当跳过旧态而不是重复提交
    await mgr.start();
    await mgr._pollOnce();
    assert.equal(savedPayloads.length, 1, '旧 token 不得重复回填');
    assert.equal(mgr.getStatus().status, 'waiting_for_login');

    // 4. 并发双击 start() 防重入：必须只创建一个登录窗口
    const mgr2 = new ZxxLoginWindowManager({
      BrowserWindow: FakeLoginWindow,
      getBackendBaseUrl: () => backendBase,
      emitStatus: () => {},
    });
    // 模拟应用重启后，后端返回上次已落盘 token 的 SHA-256 指纹
    serverTokenHash = crypto.createHash('sha256').update('LIVE_TOK_SECRET_999', 'utf8').digest('hex');
    const beforeCount = windowCreateCount;
    await Promise.all([mgr2.start(), mgr2.start()]);
    assert.equal(windowCreateCount - beforeCount, 1, '并发双击 start() 仅应创建一个登录窗口');
    // 跨重启验证：仍为旧 token 时必须跳过，不得误回填
    await mgr2._pollOnce();
    assert.equal(savedPayloads.length, 1, '跨重启后旧 token 指纹必须被跳过');
    assert.equal(mgr2.getStatus().status, 'waiting_for_login');
    mgr2.closeAll();

    // 5. 用户主动取消
    const cancelRes = mgr.cancel();
    assert.equal(cancelRes.status, 'cancelled');
  } finally {
    mgr.closeAll();
    await new Promise((resolve) => mockBackend.close(resolve));
  }
});

test('BackendManager: 真实子进程拉起、端口冲突避让、健康检查与 SIGTERM 零残留停机', async () => {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'le_mock_backend_'));
  const mockServerScript = path.join(tmpDir, 'mock_backend.mjs');
  fs.writeFileSync(
    mockServerScript,
    `
import http from 'node:http';
const args = process.argv.slice(2);
const hostIdx = args.indexOf('--host');
const portIdx = args.indexOf('--port');
const host = hostIdx >= 0 ? args[hostIdx + 1] : '127.0.0.1';
const port = portIdx >= 0 ? Number(args[portIdx + 1]) : 0;

const server = http.createServer((req, res) => {
  if (req.url === '/api/health') {
    res.writeHead(200, { 'Content-Type': 'application/json' });
    res.end(JSON.stringify({
      status: 'ok',
      port_env: process.env.LEARNEASY_SERVER__PORT,
      shell: process.env.LEARNEASY_DESKTOP_SHELL,
      print_url: process.env.LEARNEASY_ELECTRON_PRINT_URL,
    }));
    return;
  }
  res.writeHead(404);
  res.end();
});
server.listen(port, host);
process.on('SIGTERM', () => {
  server.close(() => process.exit(0));
});
`,
    'utf8'
  );

  // 故意占用一个首选端口，验证 BackendManager 自动切新空闲端口
  const blocker = net.createServer();
  await new Promise((resolve) => blocker.listen(0, '127.0.0.1', resolve));
  const occupiedPort = blocker.address().port;

  const manager = new BackendManager({
    isPackaged: false,
    resourcesPath: '',
    repoRoot: tmpDir,
    bindHost: '127.0.0.1',
    preferredPort: occupiedPort,
  });
  manager.resolveBackendCommand = () => ({
    command: process.execPath,
    args: [mockServerScript],
    cwd: tmpDir,
  });

  try {
    const info = await manager.start({
      printBridgeUrl: 'http://127.0.0.1:41234/print-pdf',
      printBridgeToken: 'mock-token',
      timeoutMs: 8000,
    });
    assert.notEqual(info.port, occupiedPort, '首选端口被占用时应自动切换到新空闲端口');
    const healthRes = await sendHttpRequest(`${info.baseUrl}/api/health`);
    assert.equal(healthRes.status, 200);
    const payload = JSON.parse(healthRes.body.toString('utf8'));
    assert.equal(payload.status, 'ok');
    assert.equal(payload.port_env, String(info.port));
    assert.equal(payload.shell, 'electron');
    assert.equal(payload.print_url, 'http://127.0.0.1:41234/print-pdf');

    const childPid = manager.proc.pid;
    await manager.stop();
    assert.equal(manager.proc, null);

    // 验证子进程已彻底退出（kill(pid, 0) 应抛出 ESRCH）
    let stillAlive = false;
    try {
      process.kill(childPid, 0);
      stillAlive = true;
    } catch {
      stillAlive = false;
    }
    assert.equal(stillAlive, false, 'BackendManager.stop() 后子进程必须彻底退出无残留');
  } finally {
    await manager.stop();
    await new Promise((resolve) => blocker.close(resolve));
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
});
