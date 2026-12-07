'use strict';

/**
 * Electron 内置离线 PDF 打印桥（仅绑定 127.0.0.1 随机端口 + 一次性强随机 Bearer Token）。
 * 供自管 Python 后端调用 Electron 内置 Chromium webContents.printToPDF() 渲染高清 A4 KaTeX PDF，
 * 实现即使目标主机未安装系统 Google Chrome 也能 100% 离线导出 PDF。
 */

const crypto = require('node:crypto');
const fs = require('node:fs');
const http = require('node:http');
const os = require('node:os');
const path = require('node:path');
const { pathToFileURL } = require('node:url');
const { verifyPrintBridgeRequest } = require('./helpers.cjs');

const MAX_BODY_BYTES = 20 * 1024 * 1024; // 20 MiB 防超大 HTML OOM

class ElectronPrintBridge {
  /**
   * @param {{ BrowserWindow: typeof import('electron').BrowserWindow }} deps
   */
  constructor({ BrowserWindow }) {
    this.BrowserWindow = BrowserWindow;
    this.token = crypto.randomBytes(32).toString('hex');
    this.server = null;
    this.port = 0;
  }

  get url() {
    return `http://127.0.0.1:${this.port}/print-pdf`;
  }

  async start() {
    if (this.server) return { url: this.url, token: this.token };
    this.server = http.createServer((req, res) => {
      void this._handleRequest(req, res);
    });
    await new Promise((resolve, reject) => {
      this.server.once('error', reject);
      this.server.listen(0, '127.0.0.1', () => {
        const addr = this.server.address();
        this.port = typeof addr === 'object' && addr ? addr.port : 0;
        resolve();
      });
    });
    return { url: this.url, token: this.token };
  }

  async stop() {
    const srv = this.server;
    this.server = null;
    this.port = 0;
    if (!srv) return;
    await new Promise((resolve) => {
      const fallbackTimer = setTimeout(resolve, 1500);
      if (typeof fallbackTimer.unref === 'function') fallbackTimer.unref();
      srv.close(() => {
        clearTimeout(fallbackTimer);
        resolve();
      });
      if (typeof srv.closeAllConnections === 'function') {
        srv.closeAllConnections();
      }
    });
  }

  async _handleRequest(req, res) {
    if (req.method !== 'POST' || req.url !== '/print-pdf') {
      res.writeHead(404, { 'Content-Type': 'text/plain; charset=utf-8' });
      res.end('Not Found');
      return;
    }

    // 先校验一次性 Bearer Token，避免未授权客户端投递大体积请求体
    const authPrecheck = verifyPrintBridgeRequest({
      authHeader: req.headers.authorization || '',
      expectedToken: this.token,
      body: { html: 'precheck' },
    });
    if (!authPrecheck.ok) {
      res.writeHead(authPrecheck.statusCode, { 'Content-Type': 'text/plain; charset=utf-8' });
      res.end(authPrecheck.error || 'Unauthorized');
      req.resume();
      return;
    }

    let rawBody;
    try {
      rawBody = await new Promise((resolve, reject) => {
        const chunks = [];
        let total = 0;
        let exceeded = false;
        req.on('data', (chunk) => {
          if (exceeded) return;
          total += chunk.length;
          if (total > MAX_BODY_BYTES) {
            exceeded = true;
            req.resume();
            reject(new Error('HTML 渲染内容体积超出安全限制'));
            return;
          }
          chunks.push(chunk);
        });
        req.on('end', () => {
          if (!exceeded) resolve(Buffer.concat(chunks).toString('utf8'));
        });
        req.on('error', (err) => {
          if (!exceeded) reject(err);
        });
      });
    } catch (err) {
      res.writeHead(413, { 'Content-Type': 'text/plain; charset=utf-8' });
      res.end(err.message);
      return;
    }

    let parsedBody = null;
    try {
      parsedBody = JSON.parse(rawBody);
    } catch {
      parsedBody = null;
    }

    const check = verifyPrintBridgeRequest({
      authHeader: req.headers.authorization || '',
      expectedToken: this.token,
      body: parsedBody,
    });
    if (!check.ok) {
      res.writeHead(check.statusCode, { 'Content-Type': 'text/plain; charset=utf-8' });
      res.end(check.error || 'Bad Request');
      return;
    }

    try {
      const pdfBuffer = await this._renderHtmlToPdf(parsedBody.html, {
        pageSize: parsedBody.pageSize || 'A4',
        printBackground: parsedBody.printBackground !== false,
      });
      res.writeHead(200, {
        'Content-Type': 'application/pdf',
        'Content-Length': String(pdfBuffer.length),
      });
      res.end(pdfBuffer);
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      res.writeHead(500, { 'Content-Type': 'text/plain; charset=utf-8' });
      res.end(`Electron printToPDF 失败: ${msg}`);
    }
  }

  async _renderHtmlToPdf(htmlContent, options) {
    const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'le_electron_pdf_'));
    const htmlPath = path.join(tmpDir, 'document.html');
    let printWin = null;
    try {
      fs.writeFileSync(htmlPath, htmlContent, 'utf8');
      printWin = new this.BrowserWindow({
        show: false,
        width: 960,
        height: 1360,
        webPreferences: {
          contextIsolation: true,
          nodeIntegration: false,
          sandbox: true,
          // 隔离到非持久化内存分区，并允许离线 HTML 加载本地 file:// KaTeX 字体与题图
          partition: 'print-bridge',
          webSecurity: false,
        },
      });

      const fileUrl = pathToFileURL(htmlPath).toString();
      if (printWin.webContents && typeof printWin.webContents.setWindowOpenHandler === 'function') {
        printWin.webContents.setWindowOpenHandler(() => ({ action: 'deny' }));
      }
      if (printWin.webContents && typeof printWin.webContents.on === 'function') {
        printWin.webContents.on('will-navigate', (event, targetUrl) => {
          if (targetUrl !== fileUrl) {
            event.preventDefault();
          }
        });
      }
      await printWin.loadURL(fileUrl);

      // 等待离线 KaTeX 字体与公式排版脚本执行完毕
      await printWin.webContents.executeJavaScript(
        `new Promise((resolve) => {
          const done = () => setTimeout(resolve, 250);
          if (document.fonts && document.fonts.ready) {
            document.fonts.ready.then(done, done);
          } else {
            done();
          }
        })`,
        false
      );

      const pdfData = await printWin.webContents.printToPDF({
        pageSize: options.pageSize || 'A4',
        printBackground: options.printBackground !== false,
        preferCSSPageSize: true,
      });
      return Buffer.from(pdfData);
    } finally {
      if (printWin && !printWin.isDestroyed()) {
        printWin.destroy();
      }
      try {
        fs.rmSync(tmpDir, { recursive: true, force: true });
      } catch {
        // 忽略临时目录清理错误
      }
    }
  }
}

module.exports = { ElectronPrintBridge };
