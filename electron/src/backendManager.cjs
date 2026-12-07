'use strict';

/**
 * LearnEasy 自管 Python 后端子进程生命周期管理器：
 * - 始终独立拉起并独占后端（优先 0.0.0.0:8765，冲突自动分配空闲端口）；
 * - 自动识别打包态（resources/backend/learneasy-backend）与开发态（.venv + desktop/backend_entry.py）；
 * - 应用退出时彻底终止整个进程组（Linux/macOS SIGTERM -> SIGKILL，Windows taskkill /T /F），绝不遗留孤儿进程。
 */

const { spawn, execFileSync } = require('node:child_process');
const fs = require('node:fs');
const http = require('node:http');
const path = require('node:path');
const { pickAvailablePort } = require('./helpers.cjs');

function httpGetJson(url, timeoutMs = 2000) {
  return new Promise((resolve, reject) => {
    const req = http.get(url, { timeout: timeoutMs }, (res) => {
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
          reject(new Error(`HTTP ${res.statusCode}`));
        }
      });
    });
    req.on('timeout', () => {
      req.destroy(new Error('timeout'));
    });
    req.on('error', reject);
  });
}

class BackendManager {
  /**
   * @param {{
   *   isPackaged: boolean,
   *   resourcesPath: string,
   *   repoRoot: string,
   *   bindHost?: string,
   *   preferredPort?: number,
   * }} options
   */
  constructor(options) {
    this.isPackaged = Boolean(options.isPackaged);
    this.resourcesPath = options.resourcesPath || '';
    this.repoRoot = options.repoRoot || path.resolve(__dirname, '..', '..');
    this.bindHost = options.bindHost || process.env.LEARNEASY_SERVER__HOST || '0.0.0.0';
    this.preferredPort =
      Number(options.preferredPort || process.env.LEARNEASY_PORT || process.env.LEARNEASY_SERVER__PORT || 8765) ||
      8765;
    this.port = 0;
    this.proc = null;
    this.stderrLines = [];
    this.stopping = false;
  }

  get baseUrl() {
    return `http://127.0.0.1:${this.port}`;
  }

  resolveBackendCommand() {
    if (this.isPackaged) {
      const exeName = process.platform === 'win32' ? 'learneasy-backend.exe' : 'learneasy-backend';
      const candidate = path.join(this.resourcesPath, 'backend', exeName);
      if (!fs.existsSync(candidate)) {
        throw new Error(`未找到内置 LearnEasy 后端可执行文件: ${candidate}`);
      }
      return { command: candidate, args: [], cwd: path.dirname(candidate) };
    }

    const entryScript = path.join(this.repoRoot, 'desktop', 'backend_entry.py');
    if (!fs.existsSync(entryScript)) {
      throw new Error(`未找到开发态后端入口脚本: ${entryScript}`);
    }
    const venvPy =
      process.platform === 'win32'
        ? path.join(this.repoRoot, '.venv', 'Scripts', 'python.exe')
        : path.join(this.repoRoot, '.venv', 'bin', 'python');
    const pythonBin = fs.existsSync(venvPy) ? venvPy : process.platform === 'win32' ? 'python' : 'python3';
    return { command: pythonBin, args: [entryScript], cwd: this.repoRoot };
  }

  /**
   * 启动后端并等待 /api/health 返回 200 就绪。
   * @param {{ printBridgeUrl?: string, printBridgeToken?: string, timeoutMs?: number }} [opts]
   */
  async start(opts = {}) {
    if (this.proc && this.proc.exitCode === null) {
      return { port: this.port, baseUrl: this.baseUrl };
    }

    this.stopping = false;
    this.stderrLines = [];
    this.port = await pickAvailablePort(this.preferredPort, this.bindHost);

    const spec = this.resolveBackendCommand();
    const spawnArgs = [...spec.args, '--host', this.bindHost, '--port', String(this.port)];
    const childEnv = {
      ...process.env,
      LEARNEASY_SERVER__HOST: this.bindHost,
      LEARNEASY_SERVER__PORT: String(this.port),
      LEARNEASY_DESKTOP_SHELL: 'electron',
    };
    if (opts.printBridgeUrl && opts.printBridgeToken) {
      childEnv.LEARNEASY_ELECTRON_PRINT_URL = opts.printBridgeUrl;
      childEnv.LEARNEASY_ELECTRON_PRINT_TOKEN = opts.printBridgeToken;
    }

    const child = spawn(spec.command, spawnArgs, {
      cwd: spec.cwd,
      env: childEnv,
      stdio: ['ignore', 'pipe', 'pipe'],
      // POSIX 上新建独立进程组，便于退出时清理后端及派生子进程
      detached: process.platform !== 'win32',
      windowsHide: true,
    });
    this.proc = child;

    const recordOutput = (buf) => {
      const lines = buf
        .toString('utf8')
        .split(/\r?\n/)
        .map((s) => s.trim())
        .filter(Boolean);
      for (const ln of lines) {
        this.stderrLines.push(ln);
        if (this.stderrLines.length > 40) this.stderrLines.shift();
      }
    };
    if (child.stdout) child.stdout.on('data', recordOutput);
    if (child.stderr) child.stderr.on('data', recordOutput);

    let spawnError = null;
    child.once('error', (err) => {
      spawnError = err;
    });

    const timeoutMs = Number(opts.timeoutMs || 30000);
    const deadline = Date.now() + timeoutMs;
    while (Date.now() < deadline) {
      if (spawnError) {
        await this.stop();
        throw new Error(`启动 LearnEasy 后端进程失败: ${spawnError.message}`);
      }
      if (child.exitCode !== null) {
        const tail = this.stderrLines.slice(-6).join(' | ');
        throw new Error(
          `LearnEasy 后端进程提前退出（退出码 ${child.exitCode}）${tail ? `: ${tail}` : ''}`
        );
      }
      try {
        const health = await httpGetJson(`${this.baseUrl}/api/health`, 1200);
        if (health && health.status === 'ok') {
          return { port: this.port, baseUrl: this.baseUrl };
        }
      } catch {
        // 服务尚在初始化，继续等待
      }
      await new Promise((r) => setTimeout(r, 250));
    }

    const tail = this.stderrLines.slice(-6).join(' | ');
    await this.stop();
    throw new Error(`等待 LearnEasy 后端就绪超时（>${timeoutMs}ms）${tail ? `: ${tail}` : ''}`);
  }

  /**
   * 优雅关闭自管后端进程及其子进程树。
   */
  async stop() {
    const child = this.proc;
    this.proc = null;
    this.stopping = true;
    if (!child || child.exitCode !== null || !child.pid) {
      return;
    }

    const pid = child.pid;
    const waitExit = (ms) =>
      new Promise((resolve) => {
        if (child.exitCode !== null || child.signalCode !== null) return resolve(true);
        const timer = setTimeout(() => {
          child.removeListener('exit', onExit);
          resolve(false);
        }, ms);
        const onExit = () => {
          clearTimeout(timer);
          resolve(true);
        };
        child.once('exit', onExit);
      });

    if (process.platform === 'win32') {
      try {
        execFileSync('taskkill', ['/pid', String(pid), '/T', '/F'], {
          stdio: 'ignore',
          windowsHide: true,
          timeout: 5000,
        });
      } catch {
        try {
          child.kill();
        } catch {
          // 忽略已退出错误
        }
      }
      await waitExit(2000);
      return;
    }

    // POSIX：优先向整个进程组发送 SIGTERM，触发 FastAPI lifespan 优雅停机（含停止按需 Ollama）
    try {
      process.kill(-pid, 'SIGTERM');
    } catch {
      try {
        child.kill('SIGTERM');
      } catch {
        // 进程可能已退出
      }
    }

    const exitedGracefully = await waitExit(4000);
    if (!exitedGracefully && child.exitCode === null) {
      try {
        process.kill(-pid, 'SIGKILL');
      } catch {
        try {
          child.kill('SIGKILL');
        } catch {
          // 忽略已退出
        }
      }
      await waitExit(1500);
    }
  }
}

module.exports = { BackendManager, httpGetJson };
