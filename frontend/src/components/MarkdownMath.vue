<template>
  <div class="md-math" v-html="renderedHtml"></div>
</template>

<script setup lang="ts">
import { computed } from 'vue';
import katex from 'katex';

const props = defineProps<{ content?: string }>();

function escapeHtml(raw: string): string {
  return raw
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function renderLatex(expr: string, displayMode: boolean): string {
  try {
    return katex.renderToString(expr.trim(), { displayMode, throwOnError: false });
  } catch {
    return escapeHtml(expr);
  }
}

const renderedHtml = computed(() => {
  const src = String(props.content || '').trim();
  if (!src) return '';

  const tokens: string[] = [];
  const stash = (html: string) => {
    const idx = tokens.length;
    tokens.push(html);
    return `@@TOKEN_${idx}@@`;
  };

  // 先提取块级公式 $$...$$ 与 \[...\]
  let text = src
    .replace(/\$\$([\s\S]+?)\$\$/g, (_, m) => stash(`<div class="math-block">${renderLatex(m, true)}</div>`))
    .replace(/\\\[([\s\S]+?)\\\]/g, (_, m) => stash(`<div class="math-block">${renderLatex(m, true)}</div>`));

  // 再提取行内公式 $...$ 与 \(...\)
  text = text
    .replace(/\\\((.+?)\\\)/g, (_, m) => stash(renderLatex(m, false)))
    .replace(/(?<!\\)\$([^$\n]+?)(?<!\\)\$/g, (_, m) => stash(renderLatex(m, false)));

  // 行内代码
  text = text.replace(/`([^`\n]+)`/g, (_, m) => stash(`<code>${escapeHtml(m)}</code>`));

  // 在转义前按行解析 Markdown 表格（已把公式/代码替换为 @@TOKEN_N@@，防止 $|x|$ 内竖线误切列）
  const isTableSep = (line: string): boolean => {
    const t = line.trim();
    if (!t.includes('|') || !t.includes('-')) return false;
    const stripped = t.replace(/^\|/, '').replace(/\|$/, '');
    const parts = stripped.split('|').map((c) => c.trim());
    return parts.length >= 2 && parts.every((c) => /^:?-{2,}:?$/.test(c));
  };

  const splitTableRow = (line: string): string[] => {
    const trimmed = line.trim().replace(/^\|/, '').replace(/\|$/, '');
    const cells: string[] = [];
    let cur = '';
    for (let i = 0; i < trimmed.length; i += 1) {
      if (trimmed[i] === '\\' && trimmed[i + 1] === '|') {
        cur += '|';
        i += 1;
      } else if (trimmed[i] === '|') {
        cells.push(cur.trim());
        cur = '';
      } else {
        cur += trimmed[i];
      }
    }
    cells.push(cur.trim());
    return cells;
  };

  const formatInlineText = (raw: string): string =>
    escapeHtml(raw)
      .replace(/\*\*([^*\n]+)\*\*/g, '<strong>$1</strong>')
      .replace(/\*([^*\n]+)\*/g, '<em>$1</em>');

  const lines = text.split(/\r?\n/);
  const outLines: string[] = [];
  for (let i = 0; i < lines.length; i += 1) {
    const curLine = lines[i] || '';
    const nextLine = i + 1 < lines.length ? lines[i + 1] || '' : '';
    if (curLine.includes('|') && isTableSep(nextLine)) {
      const headers = splitTableRow(curLine);
      const sepCells = splitTableRow(nextLine);
      const aligns = headers.map((_, colIdx) => {
        const spec = (sepCells[colIdx] || '').trim();
        if (spec.startsWith(':') && spec.endsWith(':')) return 'center';
        if (spec.endsWith(':')) return 'right';
        if (spec.startsWith(':')) return 'left';
        return 'center';
      });
      const bodyRows: string[][] = [];
      let j = i + 2;
      while (j < lines.length) {
        const rowLine = (lines[j] || '').trim();
        if (!rowLine || !rowLine.includes('|')) break;
        bodyRows.push(splitTableRow(rowLine));
        j += 1;
      }
      const colCount = Math.max(headers.length, ...bodyRows.map((r) => r.length));
      const padRow = (row: string[]) => {
        const padded = row.slice(0, colCount);
        while (padded.length < colCount) padded.push('');
        return padded;
      };
      const theadHtml = padRow(headers)
        .map((c, idx) => `<th style="text-align:${aligns[idx] || 'center'}">${formatInlineText(c)}</th>`)
        .join('');
      const tbodyHtml = bodyRows
        .map(
          (r) =>
            `<tr>${padRow(r)
              .map((c, idx) => `<td style="text-align:${aligns[idx] || 'center'}">${formatInlineText(c)}</td>`)
              .join('')}</tr>`
        )
        .join('');
      const tableToken = stash(
        `<div class="md-table-wrap"><table class="md-table"><thead><tr>${theadHtml}</tr></thead><tbody>${tbodyHtml}</tbody></table></div>`
      );
      outLines.push(tableToken);
      i = j - 1;
      continue;
    }
    outLines.push(curLine);
  }
  text = outLines.join('\n');

  // 安全转义剩余文本并转换基础 Markdown 语法
  text = escapeHtml(text);
  text = text
    .replace(/\*\*([^*\n]+)\*\*/g, '<strong>$1</strong>')
    .replace(/\*([^*\n]+)\*/g, '<em>$1</em>')
    .replace(/^###\s+(.+)$/gm, '<h4>$1</h4>')
    .replace(/^##\s+(.+)$/gm, '<h3>$1</h3>')
    .replace(/^[-*]\s+(.+)$/gm, '<li>$1</li>')
    .replace(/\n/g, '<br/>');

  // 合并相邻 li，并清理块级表格令牌前后多余的 <br/>
  text = text.replace(/(<li>.*?<\/li>)(<br\/>)?/g, '$1');
  text = text.replace(/(?:<li>.*?<\/li>)+/g, (m) => `<ul>${m}</ul>`);
  text = text.replace(/<br\/>(@@TOKEN_\d+@@)/g, (_, tok) => {
    const idx = Number(tok.match(/\d+/)?.[0] || -1);
    return tokens[idx]?.startsWith('<div class="md-table-wrap">') ? tok : `<br/>${tok}`;
  });
  text = text.replace(/(@@TOKEN_\d+@@)<br\/>/g, (_, tok) => {
    const idx = Number(tok.match(/\d+/)?.[0] || -1);
    return tokens[idx]?.startsWith('<div class="md-table-wrap">') ? tok : `${tok}<br/>`;
  });

  // 还原公式、表格和代码令牌（表格内部可能嵌套公式/代码令牌，多轮展开确保全部还原）
  for (let pass = 0; pass < 3 && /@@TOKEN_\d+@@/.test(text); pass += 1) {
    text = text.replace(/@@TOKEN_(\d+)@@/g, (_, i) => tokens[Number(i)] || '');
  }
  return text;
});
</script>

<style scoped>
.md-math {
  word-break: break-word;
  line-height: 1.72;
}
.md-math :deep(.math-block) {
  margin: 8px 0;
  overflow-x: auto;
  text-align: center;
}
.md-math :deep(ul) {
  margin: 6px 0;
  padding-left: 20px;
}
.md-math :deep(code) {
  background: #f1f5f9;
  padding: 1px 5px;
  border-radius: 4px;
  font-size: 0.92em;
}
.md-math :deep(h3),
.md-math :deep(h4) {
  margin: 10px 0 4px;
  font-size: 14.5px;
}
.md-math :deep(.md-table-wrap) {
  margin: 10px 0;
  overflow-x: auto;
  border-radius: 8px;
  border: 1px solid #cbd5e1;
  background: #ffffff;
}
.md-math :deep(.md-table) {
  width: 100%;
  border-collapse: collapse;
  font-size: 13.5px;
  line-height: 1.5;
}
.md-math :deep(.md-table th),
.md-math :deep(.md-table td) {
  padding: 7px 11px;
  border: 1px solid #cbd5e1;
  vertical-align: middle;
  white-space: normal;
  word-break: break-word;
  min-width: 60px;
}
.md-math :deep(.md-table thead th) {
  background: #eff6ff;
  color: #1e293b;
  font-weight: 700;
}
.md-math :deep(.md-table tbody tr:nth-child(even)) {
  background: #f8fafc;
}
.md-math :deep(.md-table tr:first-child th) {
  border-top: none;
}
.md-math :deep(.md-table tr:last-child td) {
  border-bottom: none;
}
.md-math :deep(.md-table th:first-child),
.md-math :deep(.md-table td:first-child) {
  border-left: none;
}
.md-math :deep(.md-table th:last-child),
.md-math :deep(.md-table td:last-child) {
  border-right: none;
}
</style>
