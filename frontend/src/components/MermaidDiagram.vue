<template>
  <div class="mermaid-card">
    <div class="mermaid-toolbar">
      <span class="mermaid-title">{{ title || '知识脉络导图' }}</span>
      <button type="button" class="btn-link" @click="showSource = !showSource">
        {{ showSource ? '收起源码' : '查看源码' }}
      </button>
    </div>

    <div v-if="renderError" class="mermaid-fallback" data-testid="mermaid-fallback">
      <div class="fallback-alert">
        <strong>思维导图渲染降级提示：</strong>
        <span>{{ renderError }}</span>
      </div>
      <pre class="fallback-source"><code>{{ code }}</code></pre>
    </div>

    <div v-else class="mermaid-canvas" v-html="svgHtml"></div>

    <pre v-if="showSource && !renderError" class="source-preview"><code>{{ code }}</code></pre>
  </div>
</template>

<script setup lang="ts">
import { onMounted, ref, watch } from 'vue';
import mermaid from 'mermaid';

const props = withDefaults(
  defineProps<{
    code: string;
    title?: string;
  }>(),
  {
    code: '',
    title: '',
  },
);

let initialized = false;
function ensureMermaidInit() {
  if (initialized) return;
  mermaid.initialize({
    startOnLoad: false,
    securityLevel: 'strict',
    theme: 'default',
    flowchart: { useMaxWidth: true, htmlLabels: false },
  });
  initialized = true;
}

const svgHtml = ref('');
const renderError = ref('');
const showSource = ref(false);
let renderCounter = 0;

async function renderDiagram() {
  const source = (props.code || '').trim();
  if (!source) {
    svgHtml.value = '';
    renderError.value = '当前知识脉络 Mermaid 源码为空，已降级展示源码区。';
    return;
  }

  renderError.value = '';
  try {
    ensureMermaidInit();
    // 先校验语法，非法语法或不受支持图表立即捕获
    await mermaid.parse(source);
    renderCounter += 1;
    const renderId = `le_mermaid_${Date.now()}_${renderCounter}`;
    const result = await mermaid.render(renderId, source);
    if (!result || !result.svg || !result.svg.includes('<svg')) {
      throw new Error('未生成有效 SVG 图形输出');
    }
    svgHtml.value = result.svg;
  } catch (err) {
    svgHtml.value = '';
    const detail = err instanceof Error ? err.message : String(err || '语法解析失败');
    renderError.value = `Mermaid 语法或图形渲染失败，已自动降级为安全源码展示（${detail}）`;
  }
}

onMounted(() => {
  void renderDiagram();
});

watch(
  () => props.code,
  () => {
    void renderDiagram();
  },
);
</script>

<style scoped>
.mermaid-card {
  border: 1px solid #e2e8f0;
  border-radius: 10px;
  background: #ffffff;
  padding: 12px 16px;
}
.mermaid-toolbar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 10px;
}
.mermaid-title {
  font-size: 14px;
  font-weight: 600;
  color: #334155;
}
.btn-link {
  border: none;
  background: transparent;
  color: #2563eb;
  font-size: 13px;
  cursor: pointer;
}
.mermaid-canvas {
  overflow-x: auto;
  text-align: center;
}
.mermaid-canvas :deep(svg) {
  max-width: 100%;
  height: auto;
}
.mermaid-fallback {
  border: 1px solid #f59e0b;
  background: #fffbeb;
  border-radius: 8px;
  padding: 12px;
}
.fallback-alert {
  font-size: 13px;
  color: #92400e;
  margin-bottom: 8px;
}
.fallback-source,
.source-preview {
  margin: 0;
  padding: 10px 12px;
  background: #f8fafc;
  border: 1px solid #e2e8f0;
  border-radius: 6px;
  font-size: 12px;
  line-height: 1.5;
  overflow-x: auto;
  color: #1e293b;
}
.source-preview {
  margin-top: 10px;
}
</style>
