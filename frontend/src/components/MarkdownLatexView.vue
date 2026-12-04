<template>
  <div class="le-markdown-body" v-html="renderedHtml"></div>
</template>

<script setup lang="ts">
import { computed } from 'vue';
import katex from 'katex';
import 'katex/dist/katex.min.css';

const props = withDefaults(
  defineProps<{
    content: string;
  }>(),
  {
    content: '',
  },
);

const DANGEROUS_SVG_TAGS = new Set([
  'script',
  'foreignobject',
  'iframe',
  'object',
  'embed',
  'style',
  'html',
  'body',
  'head',
  'meta',
  'link',
  'base',
  'audio',
  'video',
]);

const ALLOWED_SVG_TAGS = new Set([
  'svg',
  'g',
  'path',
  'circle',
  'ellipse',
  'rect',
  'line',
  'polyline',
  'polygon',
  'text',
  'tspan',
  'defs',
  'marker',
  'clippath',
  'lineargradient',
  'radialgradient',
  'stop',
  'title',
  'desc',
]);

// 与后端 sanitizer.py 保持一致，SVG 内部引用仅允许严格本地 #id 锚点
const SAFE_SVG_INTERNAL_FRAGMENT_RE = /^#[A-Za-z_][A-Za-z0-9_.:-]*$/;

function escapeHtml(text: string): string {
  return text
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function escapeAttr(text: string): string {
  return escapeHtml(text);
}

function isSafeImageUrl(rawUrl: string): boolean {
  const url = rawUrl.trim();
  if (url.startsWith('/api/')) return true;
  if (/^data:image\/(?:png|jpeg|jpg|webp|gif|svg\+xml);base64,[A-Za-z0-9+/=]+$/i.test(url)) {
    return true;
  }
  return false;
}

function isSafeLinkUrl(rawUrl: string): boolean {
  const url = rawUrl.trim();
  if (url.startsWith('/api/') || url.startsWith('#')) return true;
  return /^https?:\/\//i.test(url);
}

/**
 * 清洗内联 SVG，剥离脚本、外嵌对象及所有 on* / javascript: 载荷；失败则返回转义文本。
 */
function sanitizeInlineSvg(rawSvg: string): string {
  if (typeof DOMParser === 'undefined') {
    return `<pre class="le-code-block"><code>${escapeHtml(rawSvg)}</code></pre>`;
  }
  try {
    const parser = new DOMParser();
    const doc = parser.parseFromString(rawSvg, 'image/svg+xml');
    const root = doc.documentElement;
    if (!root || root.tagName.toLowerCase() !== 'svg' || doc.querySelector('parsererror')) {
      return escapeHtml(rawSvg);
    }

    const walkAndClean = (el: Element): boolean => {
      const tag = el.tagName.toLowerCase();
      if (DANGEROUS_SVG_TAGS.has(tag) || !ALLOWED_SVG_TAGS.has(tag)) {
        return false;
      }
      const attrsToRemove: Array<{ name: string; namespaceURI: string | null; localName: string }> = [];
      for (const attr of Array.from(el.attributes)) {
        const name = attr.name.toLowerCase();
        const localName = (attr.localName || name).toLowerCase();
        if (name.startsWith('on')) {
          attrsToRemove.push({
            name: attr.name,
            namespaceURI: attr.namespaceURI,
            localName: attr.localName || attr.name,
          });
          continue;
        }
        if (name === 'href' || name === 'xlink:href' || localName === 'href') {
          const compactVal = attr.value.replace(/[\u0000-\u001f\u007f\s]+/g, '');
          if (
            compactVal !== attr.value.trim() ||
            !SAFE_SVG_INTERNAL_FRAGMENT_RE.test(compactVal)
          ) {
            attrsToRemove.push({
              name: attr.name,
              namespaceURI: attr.namespaceURI,
              localName: attr.localName || attr.name,
            });
            continue;
          }
          if (attr.value !== compactVal) {
            el.setAttribute(attr.name, compactVal);
          }
          continue;
        }
        if (name === 'src' || localName === 'src') {
          attrsToRemove.push({
            name: attr.name,
            namespaceURI: attr.namespaceURI,
            localName: attr.localName || attr.name,
          });
          continue;
        }
      }
      for (const attrInfo of attrsToRemove) {
        if (attrInfo.namespaceURI) {
          el.removeAttributeNS(attrInfo.namespaceURI, attrInfo.localName);
        }
        el.removeAttribute(attrInfo.name);
      }

      for (const child of Array.from(el.children)) {
        if (!walkAndClean(child)) {
          child.remove();
        }
      }
      return true;
    };

    if (!walkAndClean(root)) {
      return escapeHtml(rawSvg);
    }
    const serialized = new XMLSerializer().serializeToString(root);
    return `<div class="le-inline-svg">${serialized}</div>`;
  } catch {
    return escapeHtml(rawSvg);
  }
}

function renderKatexFormula(expr: string, displayMode: boolean): string {
  try {
    return katex.renderToString(expr.trim(), {
      displayMode,
      throwOnError: false,
      strict: false,
      output: 'html',
    });
  } catch {
    return `<code class="le-math-fallback">${escapeHtml(expr)}</code>`;
  }
}

function renderInlineMarkdown(escapedLine: string): string {
  // 还原受保护 token 前的纯文本已被 escapeHtml 转义
  let out = escapedLine;
  // 图片：![alt](url)
  out = out.replace(/!\[([^\]]*)\]\(([^)\s]+)\)/g, (_m, alt: string, url: string) => {
    const cleanUrl = url.replace(/&amp;/g, '&');
    if (!isSafeImageUrl(cleanUrl)) {
      return `[图片链接受限: ${alt}]`;
    }
    return `<img class="le-md-img" src="${escapeAttr(cleanUrl)}" alt="${escapeAttr(alt)}" loading="lazy" />`;
  });
  // 超链接：[text](url)
  out = out.replace(/\[([^\]]+)\]\(([^)\s]+)\)/g, (_m, label: string, url: string) => {
    const cleanUrl = url.replace(/&amp;/g, '&');
    if (!isSafeLinkUrl(cleanUrl)) {
      return label;
    }
    return `<a class="le-md-link" href="${escapeAttr(cleanUrl)}" target="_blank" rel="noopener noreferrer">${label}</a>`;
  });
  // 加粗与斜体
  out = out.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
  out = out.replace(/\*([^*]+)\*/g, '<em>$1</em>');
  return out;
}

function renderMarkdownWithKatex(source: string): string {
  if (!source) return '';

  const tokens: string[] = [];
  const stash = (html: string): string => {
    const id = tokens.length;
    tokens.push(html);
    return `\u0000LETOK_${id}\u0000`;
  };

  let work = source.replace(/\r\n/g, '\n').replace(/\r/g, '\n');

  // 1. 保护围栏代码块 ```...```
  work = work.replace(/```([a-zA-Z0-9_-]*)\n([\s\S]*?)```/g, (_m, lang: string, code: string) => {
    const cls = lang ? ` class="language-${escapeAttr(lang)}"` : '';
    return stash(
      `<pre class="le-code-block"><code${cls}>${escapeHtml(code.replace(/\n$/, ''))}</code></pre>`,
    );
  });

  // 2. 保护行内代码 `...`
  work = work.replace(/`([^`\n]+)`/g, (_m, code: string) => {
    return stash(`<code class="le-inline-code">${escapeHtml(code)}</code>`);
  });

  // 3. 保护安全内联 SVG（需成对闭合）
  work = work.replace(/<svg\b[\s\S]*?<\/svg>/gi, (svgBlock: string) => {
    return stash(sanitizeInlineSvg(svgBlock));
  });

  // 4. 保护块级公式 $$...$$ 与 \[...\]
  work = work.replace(/\$\$([\s\S]+?)\$\$/g, (_m, expr: string) => {
    return stash(`<div class="le-katex-block">${renderKatexFormula(expr, true)}</div>`);
  });
  work = work.replace(/\\\[([\s\S]+?)\\\]/g, (_m, expr: string) => {
    return stash(`<div class="le-katex-block">${renderKatexFormula(expr, true)}</div>`);
  });

  // 5. 保护行内公式 \(...\) 与成对 $...$
  work = work.replace(/\\\((.+?)\\\)/g, (_m, expr: string) => {
    return stash(renderKatexFormula(expr, false));
  });
  work = work.replace(/(?<!\\)\$([^$\n]+?)(?<!\\)\$/g, (_m, expr: string) => {
    if (!expr.trim()) return _m;
    return stash(renderKatexFormula(expr, false));
  });

  // 6. 对剩余所有内容执行严格 HTML 转义，防止任何 raw HTML / XSS 注入
  const escaped = escapeHtml(work);
  const lines = escaped.split('\n');
  const blocks: string[] = [];
  let i = 0;

  while (i < lines.length) {
    const line = lines[i];
    const trimmed = line.trim();

    if (!trimmed) {
      i += 1;
      continue;
    }

    // 独立成行的块级 token（如代码块、块级公式、SVG）直接输出
    if (/^\u0000LETOK_\d+\u0000$/.test(trimmed)) {
      blocks.push(trimmed);
      i += 1;
      continue;
    }

    // 标题 #..######
    const headingMatch = trimmed.match(/^(#{1,6})\s+(.+)$/);
    if (headingMatch) {
      const level = headingMatch[1].length;
      blocks.push(`<h${level} class="le-md-h${level}">${renderInlineMarkdown(headingMatch[2])}</h${level}>`);
      i += 1;
      continue;
    }

    // 分割线
    if (/^(?:---|\*\*\*|___)$/.test(trimmed)) {
      blocks.push('<hr class="le-md-hr" />');
      i += 1;
      continue;
    }

    // 引用块（转义后 '>' 为 '&gt;'）
    if (trimmed.startsWith('&gt;')) {
      const quoteLines: string[] = [];
      while (i < lines.length && lines[i].trim().startsWith('&gt;')) {
        quoteLines.push(renderInlineMarkdown(lines[i].trim().replace(/^&gt;\s?/, '')));
        i += 1;
      }
      blocks.push(`<blockquote class="le-md-quote">${quoteLines.join('<br />')}</blockquote>`);
      continue;
    }

    // Markdown 表格
    if (
      trimmed.startsWith('|') &&
      i + 1 < lines.length &&
      /^\|[\s:|-]+\|?$/.test(lines[i + 1].trim())
    ) {
      const parseRow = (rowLine: string) =>
        rowLine
          .trim()
          .replace(/^\|/, '')
          .replace(/\|$/, '')
          .split('|')
          .map((cell) => renderInlineMarkdown(cell.trim()));
      const headers = parseRow(lines[i]);
      i += 2;
      const bodyRows: string[][] = [];
      while (i < lines.length && lines[i].trim().startsWith('|')) {
        bodyRows.push(parseRow(lines[i]));
        i += 1;
      }
      const thead = `<thead><tr>${headers.map((h) => `<th>${h}</th>`).join('')}</tr></thead>`;
      const tbody = `<tbody>${bodyRows
        .map((row) => `<tr>${row.map((c) => `<td>${c}</td>`).join('')}</tr>`)
        .join('')}</tbody>`;
      blocks.push(`<div class="le-table-wrap"><table class="le-md-table">${thead}${tbody}</table></div>`);
      continue;
    }

    // 无序列表
    if (/^[-*+]\s+/.test(trimmed)) {
      const items: string[] = [];
      while (i < lines.length && /^[-*+]\s+/.test(lines[i].trim())) {
        items.push(`<li>${renderInlineMarkdown(lines[i].trim().replace(/^[-*+]\s+/, ''))}</li>`);
        i += 1;
      }
      blocks.push(`<ul class="le-md-list">${items.join('')}</ul>`);
      continue;
    }

    // 有序列表
    if (/^\d+\.\s+/.test(trimmed)) {
      const items: string[] = [];
      while (i < lines.length && /^\d+\.\s+/.test(lines[i].trim())) {
        items.push(`<li>${renderInlineMarkdown(lines[i].trim().replace(/^\d+\.\s+/, ''))}</li>`);
        i += 1;
      }
      blocks.push(`<ol class="le-md-list">${items.join('')}</ol>`);
      continue;
    }

    // 普通段落合并连续非空普通行
    const paraLines: string[] = [];
    while (
      i < lines.length &&
      lines[i].trim() &&
      !/^(#{1,6}\s+|&gt;|[-*+]\s+|\d+\.\s+|---$|\*\*\*$|___$|\u0000LETOK_\d+\u0000$)/.test(
        lines[i].trim(),
      )
    ) {
      paraLines.push(renderInlineMarkdown(lines[i].trim()));
      i += 1;
    }
    if (paraLines.length > 0) {
      blocks.push(`<p class="le-md-p">${paraLines.join('<br />')}</p>`);
    }
  }

  let finalHtml = blocks.join('\n');
  finalHtml = finalHtml.replace(/\u0000LETOK_(\d+)\u0000/g, (_m, idxStr: string) => {
    const idx = Number(idxStr);
    return tokens[idx] ?? '';
  });
  return finalHtml;
}

const renderedHtml = computed(() => renderMarkdownWithKatex(props.content));
</script>

<style scoped>
.le-markdown-body {
  font-size: 15px;
  line-height: 1.75;
  color: #1e293b;
  word-break: break-word;
}
.le-markdown-body :deep(.le-md-h1),
.le-markdown-body :deep(.le-md-h2),
.le-markdown-body :deep(.le-md-h3) {
  margin: 0.9em 0 0.45em;
  font-weight: 700;
  color: #0f172a;
}
.le-markdown-body :deep(.le-md-h1) {
  font-size: 1.35em;
}
.le-markdown-body :deep(.le-md-h2) {
  font-size: 1.18em;
}
.le-markdown-body :deep(.le-md-h3) {
  font-size: 1.06em;
}
.le-markdown-body :deep(.le-md-p) {
  margin: 0.45em 0;
}
.le-markdown-body :deep(.le-md-quote) {
  margin: 0.6em 0;
  padding: 0.5em 0.9em;
  background: #f1f5f9;
  border-left: 3px solid #3b82f6;
  border-radius: 0 6px 6px 0;
  color: #334155;
}
.le-markdown-body :deep(.le-md-list) {
  margin: 0.45em 0;
  padding-left: 1.5em;
}
.le-markdown-body :deep(.le-inline-code) {
  padding: 0.1em 0.35em;
  background: #f1f5f9;
  border: 1px solid #e2e8f0;
  border-radius: 4px;
  font-size: 0.9em;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
}
.le-markdown-body :deep(.le-code-block) {
  margin: 0.6em 0;
  padding: 0.85em 1em;
  background: #f8fafc;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  overflow-x: auto;
  font-size: 13px;
  line-height: 1.5;
}
.le-markdown-body :deep(.le-katex-block) {
  margin: 0.7em 0;
  overflow-x: auto;
  text-align: center;
}
.le-markdown-body :deep(.le-table-wrap) {
  overflow-x: auto;
  margin: 0.6em 0;
}
.le-markdown-body :deep(.le-md-table) {
  width: 100%;
  border-collapse: collapse;
  font-size: 14px;
}
.le-markdown-body :deep(.le-md-table th),
.le-markdown-body :deep(.le-md-table td) {
  border: 1px solid #cbd5e1;
  padding: 6px 10px;
  text-align: left;
}
.le-markdown-body :deep(.le-md-table th) {
  background: #f1f5f9;
  font-weight: 600;
}
.le-markdown-body :deep(.le-inline-svg) {
  margin: 0.6em 0;
  max-width: 100%;
  overflow-x: auto;
}
.le-markdown-body :deep(.le-inline-svg svg) {
  max-width: 100%;
  height: auto;
}
.le-markdown-body :deep(.le-md-img) {
  max-width: 100%;
  border-radius: 6px;
  border: 1px solid #e2e8f0;
}
</style>
