/** Antigravity MCP Apps SDK 官方桥接层（通过 JSON-RPC postMessage 穿透 Antigravity App & 手机端 App Remote）。 */

import {
  App,
  applyDocumentTheme,
  applyHostStyleVariables,
} from '@modelcontextprotocol/ext-apps';

export function isNativeAppMode(): boolean {
  if (typeof window === 'undefined') return false;
  const cap = (window as any).Capacitor;
  if (cap && typeof cap.isNativePlatform === 'function') {
    return Boolean(cap.isNativePlatform());
  }
  return window.location.protocol === 'capacitor:';
}

export function isMcpAppMode(): boolean {
  if (isNativeAppMode()) return false;
  if (typeof __IS_MCP_APP__ !== 'undefined' && __IS_MCP_APP__) {
    return true;
  }
  if (typeof window !== 'undefined') {
    const proto = window.location.protocol;
    if (proto !== 'http:' && proto !== 'https:') return true;
  }
  return false;
}

let appInstance: App | null = null;
let connectPromise: Promise<App> | null = null;
let pendingTabCallback: ((tab: string) => void) | null = null;
const imageCache = new Map<string, string>();

export function setMcpTabListener(cb: (tab: string) => void): void {
  pendingTabCallback = cb;
}

export async function ensureMcpConnected(): Promise<App> {
  if (appInstance && connectPromise) {
    return connectPromise;
  }
  const inst = new App({ name: 'LearnEasy', version: '2.0.0' }, {});
  appInstance = inst;

  inst.ontoolinput = (input: any) => {
    const tab = input?.arguments?.tab;
    if (typeof tab === 'string' && tab && pendingTabCallback) {
      pendingTabCallback(tab);
    }
  };

  inst.ontoolresult = (result: any) => {
    const tab = result?.structuredContent?.tab;
    if (typeof tab === 'string' && tab && pendingTabCallback) {
      pendingTabCallback(tab);
    }
  };

  inst.onhostcontextchanged = (ctx: any) => {
    if (ctx?.theme) applyDocumentTheme(ctx.theme);
    if (ctx?.styles?.variables) applyHostStyleVariables(ctx.styles.variables);
  };

  connectPromise = inst
    .connect()
    .then(() => {
      const ctx = inst.getHostContext();
      if (ctx?.theme) applyDocumentTheme(ctx.theme);
      if (ctx?.styles?.variables) applyHostStyleVariables(ctx.styles.variables);
      return inst;
    })
    .catch((err) => {
      appInstance = null;
      connectPromise = null;
      throw err;
    });

  return connectPromise;
}

async function blobToBase64(blob: Blob): Promise<string> {
  const buf = await blob.arrayBuffer();
  const bytes = new Uint8Array(buf);
  let binary = '';
  const chunk = 0x8000;
  for (let i = 0; i < bytes.length; i += chunk) {
    binary += String.fromCharCode(...bytes.subarray(i, i + chunk));
  }
  return btoa(binary);
}

/** 手机端拍图在上传前自动压缩至安全尺寸（确保 Base64 远低于 MCP 1 MiB 限制且识图清晰）。 */
export async function compressImageIfNeeded(file: File | Blob, maxDim = 1440, quality = 0.82): Promise<Blob> {
  if (typeof document === 'undefined' || !file.type.startsWith('image/') || file.size < 450 * 1024) {
    return file;
  }
  try {
    const bmp = await createImageBitmap(file);
    const scale = Math.min(1, maxDim / Math.max(bmp.width, bmp.height));
    const w = Math.max(1, Math.round(bmp.width * scale));
    const h = Math.max(1, Math.round(bmp.height * scale));
    const canvas = document.createElement('canvas');
    canvas.width = w;
    canvas.height = h;
    const ctx = canvas.getContext('2d');
    if (!ctx) return file;
    ctx.drawImage(bmp, 0, 0, w, h);
    bmp.close();
    const out = await new Promise<Blob | null>((resolve) => canvas.toBlob(resolve, 'image/jpeg', quality));
    return out && out.size < file.size ? out : file;
  } catch {
    return file;
  }
}

export async function mcpCallLearnEasyApi(args: Record<string, any>): Promise<any> {
  const app = await ensureMcpConnected();
  const res: any = await app.callServerTool(
    {
      name: 'learneasy_api',
      arguments: args,
    },
    { timeout: 240_000 }
  );
  const sc = res?.structuredContent;
  if (!sc) {
    throw new Error('MCP 服务未返回结构化响应');
  }
  if (!sc.ok) {
    throw new Error(sc.error || `请求失败（HTTP ${sc.status || 500}）`);
  }
  return sc;
}

export async function mcpRequestFromFetchInit<T>(url: string, init?: RequestInit): Promise<T> {
  const method = (init?.method || 'GET').toUpperCase();
  const args: Record<string, any> = { method, path: url };

  if (init?.body instanceof FormData) {
    const formFields: Record<string, string> = {};
    for (const [k, v] of init.body.entries()) {
      if (v instanceof Blob) {
        const prepared = await compressImageIfNeeded(v);
        args.file_field = k;
        args.file_name = (v as File).name || 'upload.jpg';
        args.file_mime = prepared.type || 'application/octet-stream';
        args.file_base64 = await blobToBase64(prepared);
      } else {
        formFields[k] = String(v);
      }
    }
    args.form_fields = formFields;
  } else if (typeof init?.body === 'string' && init.body) {
    try {
      args.body = JSON.parse(init.body);
    } catch {
      args.body = {};
    }
  }

  const sc = await mcpCallLearnEasyApi(args);
  return sc.data as T;
}

export async function mcpDownloadBinary(
  method: 'GET' | 'POST',
  url: string,
  body?: unknown,
  fallbackName = 'learneasy.pdf'
): Promise<void> {
  const sc = await mcpCallLearnEasyApi({
    method,
    path: url,
    body: body !== undefined ? body : undefined,
    expect_binary: true,
  });
  if (!sc.binary_base64) {
    throw new Error('未获取到文件二进制内容');
  }
  const binStr = atob(sc.binary_base64);
  const bytes = new Uint8Array(binStr.length);
  for (let i = 0; i < binStr.length; i++) {
    bytes[i] = binStr.charCodeAt(i);
  }
  const blob = new Blob([bytes], { type: sc.content_type || 'application/pdf' });
  const objUrl = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = objUrl;
  a.download = sc.filename || fallbackName;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(objUrl), 5000);
}

export async function resolveMediaUrl(path: string): Promise<string> {
  if (!path) return '';
  if (!isMcpAppMode() || path.startsWith('data:') || path.startsWith('blob:')) {
    return path;
  }
  if (imageCache.has(path)) {
    return imageCache.get(path)!;
  }
  try {
    const sc = await mcpCallLearnEasyApi({ method: 'GET', path, expect_binary: true });
    if (sc.binary_base64) {
      const uri = `data:${sc.content_type || 'image/jpeg'};base64,${sc.binary_base64}`;
      if (imageCache.size >= 40) {
        const oldestKey = imageCache.keys().next().value;
        if (oldestKey) imageCache.delete(oldestKey);
      }
      imageCache.set(path, uri);
      return uri;
    }
  } catch {
    // ignore
  }
  return path;
}
