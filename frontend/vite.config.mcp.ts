import { fileURLToPath, URL } from 'node:url';
import { defineConfig } from 'vite';
import vue from '@vitejs/plugin-vue';
import { viteSingleFile } from 'vite-plugin-singlefile';

/**
 * 在 MCP 单文件构建中精简 KaTeX 字体（PostCSS 阶段在 Vite 内联资源前生效）：
 * 1. 仅保留 woff2（现代 Chromium / Safari / Electron / WebView 全部原生支持），移除冗余 woff/ttf（省约 1.1 MB）；
 * 2. 移除 K-12 学科几乎不使用的哥特体/花体等冷门字体，确保最终单文件 HTML 严格小于 1 MiB，避免 MCP/Remote 传输超限并秒开。
 */
const dropKatexFamilies = new Set([
  'KaTeX_AMS',
  'KaTeX_Fraktur',
  'KaTeX_Script',
  'KaTeX_Typewriter',
  'KaTeX_SansSerif',
  'KaTeX_Caligraphic',
  'KaTeX_Size2',
  'KaTeX_Size3',
  'KaTeX_Size4',
]);

const katexMcpSlimPostcss = {
  postcssPlugin: 'katex-mcp-slim',
  AtRule: {
    'font-face'(atRule: any) {
      let family = '';
      let weight = '';
      let style = '';
      let srcDecl: any = null;
      atRule.walkDecls((decl: any) => {
        const prop = String(decl.prop || '').toLowerCase();
        if (prop === 'font-family') {
          family = String(decl.value || '').trim().replace(/^['"]|['"]$/g, '');
        } else if (prop === 'font-weight') {
          weight = String(decl.value || '').trim();
        } else if (prop === 'font-style') {
          style = String(decl.value || '').trim();
        } else if (prop === 'src') {
          srcDecl = decl;
        }
      });
      if (
        dropKatexFamilies.has(family) ||
        (family === 'KaTeX_Main' && style === 'italic') ||
        (family === 'KaTeX_Math' && weight === '700')
      ) {
        atRule.remove();
        return;
      }
      if (family.startsWith('KaTeX_') && srcDecl) {
        srcDecl.value = String(srcDecl.value)
          .replace(/,?\s*url\([^)]+\)\s*format\(["'](?:woff|truetype)["']\)/gi, '')
          .replace(/^,\s*/, '');
      }
    },
  },
};

export default defineConfig({
  plugins: [vue(), viteSingleFile({ removeViteModuleLoader: true })],
  define: {
    __IS_MCP_APP__: JSON.stringify(true),
  },
  esbuild: {
    legalComments: 'none',
    drop: ['debugger'],
  },
  css: {
    postcss: {
      plugins: [katexMcpSlimPostcss as any],
    },
  },
  resolve: {
    alias: {
      '@': fileURLToPath(new URL('./src', import.meta.url)),
    },
  },
  build: {
    outDir: 'dist-mcp',
    emptyOutDir: true,
    assetsInlineLimit: 100000000,
    cssCodeSplit: false,
    rollupOptions: {
      output: {
        inlineDynamicImports: true,
      },
    },
  },
});
