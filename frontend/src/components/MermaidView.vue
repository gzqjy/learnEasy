<template>
  <div class="mermaid-wrap">
    <div v-if="svgHtml" class="mermaid-svg" v-html="svgHtml"></div>
    <div v-else-if="outlineLines.length" class="mindmap-outline">
      <div
        v-for="(item, idx) in outlineLines"
        :key="idx"
        class="outline-node"
        :style="{ paddingLeft: `${item.depth * 18}px` }"
      >
        <span class="outline-dot"></span>
        <span>{{ item.text }}</span>
      </div>
    </div>
    <pre v-else class="mermaid-fallback">{{ code }}</pre>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue';

const props = defineProps<{ code: string }>();
const svgHtml = ref('');

let initialized = false;

const outlineLines = computed(() => {
  const src = (props.code || '').trim();
  if (!src) return [];
  const lines = src.split('\n');
  const out: Array<{ depth: number; text: string }> = [];
  for (const raw of lines) {
    const trimmed = raw.trim();
    if (!trimmed || /^(mindmap|flowchart|graph)\b/i.test(trimmed) || trimmed.startsWith('%%')) {
      continue;
    }
    const edgeMatch = trimmed.match(/\[([^\]]+)\]\s*(?:-->|---)\s*[A-Za-z0-9_]*\[([^\]]+)\]/);
    if (edgeMatch) {
      out.push({ depth: 0, text: `${edgeMatch[1]} → ${edgeMatch[2]}` });
      continue;
    }
    const indent = raw.search(/\S/);
    const depth = Math.min(4, Math.max(0, Math.floor(indent / 2)));
    const cleaned = trimmed.replace(/^[\w-]+\s*[\[\(\{]+|[\]\)\}]+$/g, '').replace(/"/g, '').trim();
    if (cleaned) out.push({ depth, text: cleaned });
  }
  return out;
});

async function renderGraph() {
  const src = (props.code || '').trim();
  if (!src) {
    svgHtml.value = '';
    return;
  }
  // 在 Antigravity MCP 单文件模式下直接渲染轻量清晰的结构化思维脉络树，保持包体极小与手机端秒开
  if (typeof __IS_MCP_APP__ !== 'undefined' && __IS_MCP_APP__) {
    svgHtml.value = '';
    return;
  }
  try {
    const mod = await import('mermaid');
    const mermaid = mod.default;
    if (!initialized) {
      mermaid.initialize({ startOnLoad: false, theme: 'default', securityLevel: 'strict' });
      initialized = true;
    }
    const id = `mmd_${Math.random().toString(36).slice(2, 10)}`;
    const { svg } = await mermaid.render(id, src);
    svgHtml.value = svg;
  } catch {
    svgHtml.value = '';
  }
}

onMounted(() => void renderGraph());
watch(() => props.code, () => void renderGraph());
</script>

<style scoped>
.mermaid-wrap {
  background: #f8fafc;
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 14px;
  overflow-x: auto;
}
.mermaid-svg :deep(svg) {
  max-width: 100%;
  height: auto;
  display: block;
  margin: 0 auto;
}
.mindmap-outline {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.outline-node {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 13.5px;
  color: var(--text);
}
.outline-dot {
  width: 7px;
  height: 7px;
  border-radius: 999px;
  background: var(--primary);
  flex-shrink: 0;
}
.mermaid-fallback {
  margin: 0;
  font-size: 12.5px;
  color: #334155;
  white-space: pre-wrap;
}
</style>
