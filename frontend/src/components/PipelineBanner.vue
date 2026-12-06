<template>
  <div v-if="shouldShow" class="pipeline-banner no-print" :class="bannerClass">
    <div class="pb-top">
      <div class="pb-title">
        <span class="pb-badge" :class="badgeClass">{{ statusLabel }}</span>
        <span class="pb-step">{{ stepText }}</span>
      </div>
      <div class="pb-actions">
        <button
          v-if="isActive && job?.id"
          type="button"
          class="btn btn-sm"
          :disabled="busy"
          @click="onCancel"
        >
          取消
        </button>
        <button
          v-else-if="job && (job.status === 'partial_failed' || job.status === 'failed')"
          type="button"
          class="btn btn-primary btn-sm"
          :disabled="busy"
          @click="onRun('retry_failed')"
        >
          🔁 重试失败项
        </button>
        <button
          v-else-if="job && (job.status === 'interrupted' || job.status === 'cancelled')"
          type="button"
          class="btn btn-primary btn-sm"
          :disabled="busy"
          @click="onRun('incremental')"
        >
          ▶️ 继续补跑
        </button>
        <button
          v-else-if="hasMissingCoverage"
          type="button"
          class="btn btn-primary btn-sm"
          :disabled="busy"
          @click="onRun('incremental')"
        >
          🚀 一键补跑全书
        </button>
      </div>
    </div>

    <div v-if="isActive || (job && job.total_units > 0)" class="pb-bar-row">
      <div class="pb-track">
        <div class="pb-fill" :class="{ active: isActive, warn: job?.status === 'partial_failed' || job?.status === 'interrupted', danger: job?.status === 'failed' }" :style="{ width: `${progressPct}%` }"></div>
      </div>
      <span class="pb-pct">
        {{ job?.completed_units || 0 }}/{{ job?.total_units || coverage?.unit_count || 0 }} 单元（{{ progressPct }}%）
      </span>
    </div>

    <div v-if="job?.error_message && !isActive" class="pb-err">{{ job.error_message }}</div>
  </div>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue';
import { useAppStore } from '@/stores/app';

const props = defineProps<{ textbookId: string }>();
const app = useAppStore();
const busy = ref(false);

const job = computed(() => (props.textbookId ? app.pipelineJobsByBook[props.textbookId] || null : null));
const coverage = computed(() => (props.textbookId ? app.pipelineCoverageByBook[props.textbookId] || null : null));

const isActive = computed(() => job.value?.status === 'queued' || job.value?.status === 'running');
const hasMissingCoverage = computed(() => {
  const c = coverage.value;
  if (!c) return false;
  if (c.pending_diff_sync) return true;
  if (!c.toc_ready) return true;
  if (c.unit_count === 0) return true;
  return (
    c.parsed_unit_count < c.unit_count ||
    c.knowledge_unit_count < c.unit_count ||
    c.breakthrough_unit_count < c.unit_count
  );
});

const shouldShow = computed(() => {
  if (!props.textbookId) return false;
  if (isActive.value) return true;
  if (job.value && ['partial_failed', 'failed', 'interrupted', 'cancelled'].includes(job.value.status)) return true;
  return hasMissingCoverage.value;
});

const progressPct = computed(() => {
  if (job.value) return Number(job.value.progress_percent || 0);
  const c = coverage.value;
  if (!c || c.unit_count === 0) return 0;
  const doneUnits = Math.min(c.parsed_unit_count, c.knowledge_unit_count, c.breakthrough_unit_count);
  return Math.min(100, Math.round((doneUnits * 100) / c.unit_count));
});

const statusLabel = computed(() => {
  const st = job.value?.status;
  if (st === 'queued') return '排队中';
  if (st === 'running') return '自动生成中';
  if (st === 'partial_failed') return '部分失败';
  if (st === 'failed') return '执行失败';
  if (st === 'interrupted') return '已中断';
  if (st === 'cancelled') return '已取消';
  return '可一键补齐';
});

const stepText = computed(() => {
  if (job.value?.current_step) return job.value.current_step;
  const c = coverage.value;
  if (!c) return '';
  return `当前教材已解析 ${c.parsed_unit_count}/${c.unit_count} 单元 · 知识点 ${c.knowledge_unit_count}/${c.unit_count} · 难点 ${c.breakthrough_unit_count}/${c.unit_count}`;
});

const bannerClass = computed(() => {
  const st = job.value?.status;
  if (st === 'failed') return 'pb-danger';
  if (st === 'partial_failed' || st === 'interrupted') return 'pb-warn';
  if (isActive.value) return 'pb-info';
  return 'pb-neutral';
});

const badgeClass = computed(() => {
  const st = job.value?.status;
  if (st === 'failed') return 'b-danger';
  if (st === 'partial_failed' || st === 'interrupted') return 'b-warn';
  if (isActive.value) return 'b-info';
  return 'b-neutral';
});

async function onRun(mode: 'incremental' | 'force' | 'retry_failed') {
  if (!props.textbookId) return;
  busy.value = true;
  try {
    await app.triggerTextbookPipeline(props.textbookId, { mode });
  } finally {
    busy.value = false;
  }
}

async function onCancel() {
  if (!job.value?.id) return;
  busy.value = true;
  try {
    await app.cancelTextbookPipeline(job.value.id);
  } finally {
    busy.value = false;
  }
}
</script>

<style scoped>
.pipeline-banner {
  border-radius: 10px;
  padding: 10px 12px;
  margin-bottom: 12px;
  border: 1px solid var(--border);
  background: var(--surface-soft);
}
.pb-info {
  background: #eef2ff;
  border-color: #c7d2fe;
}
.pb-warn {
  background: #fffbeb;
  border-color: #fde68a;
}
.pb-danger {
  background: #fef2f2;
  border-color: #fecaca;
}
.pb-top {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
}
.pb-title {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  min-width: 0;
  flex: 1;
}
.pb-badge {
  font-size: 11px;
  font-weight: 700;
  padding: 2px 7px;
  border-radius: 999px;
  white-space: nowrap;
}
.b-info {
  background: #4f46e5;
  color: #fff;
}
.b-warn {
  background: #d97706;
  color: #fff;
}
.b-danger {
  background: #dc2626;
  color: #fff;
}
.b-neutral {
  background: #475569;
  color: #fff;
}
.pb-step {
  font-size: 12.5px;
  color: var(--text);
  font-weight: 500;
}
.pb-actions {
  display: flex;
  gap: 6px;
  flex-shrink: 0;
}
.pb-bar-row {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-top: 8px;
}
.pb-track {
  flex: 1;
  height: 7px;
  border-radius: 999px;
  background: rgba(15, 23, 42, 0.1);
  overflow: hidden;
}
.pb-fill {
  height: 100%;
  background: #10b981;
  transition: width 0.35s ease;
}
.pb-fill.active {
  background: linear-gradient(90deg, #4f46e5, #0ea5e9);
}
.pb-fill.warn {
  background: #f59e0b;
}
.pb-fill.danger {
  background: #ef4444;
}
.pb-pct {
  font-size: 11.5px;
  font-weight: 600;
  color: var(--text-muted);
  white-space: nowrap;
}
.pb-err {
  margin-top: 6px;
  font-size: 11.5px;
  color: #991b1b;
  word-break: break-word;
}
</style>
