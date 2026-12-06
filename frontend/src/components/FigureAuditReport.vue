<template>
  <div v-if="report" class="fig-report no-print" :class="{ readonly: !allowItemRedraw && isHistorical }">
    <div class="fig-report-head">
      <div class="fig-report-summary">
        <strong>{{ title || '🔍 插图视觉检测与修复报告' }}</strong>
        <span class="badge">共检 {{ report.checked_count || 0 }} 图</span>
        <span v-if="report.passed_count > 0" class="badge badge-success">✓ 正常 {{ report.passed_count }}</span>
        <span v-if="fixedTotal > 0" class="badge badge-primary">🎨 已修/补绘 {{ fixedTotal }}</span>
        <span v-if="report.remaining_issue_count > 0" class="badge badge-warn">⚠️ 待复核 {{ report.remaining_issue_count }}</span>
        <span v-if="reportTime" class="muted" style="font-size:11.5px;">{{ reportTime }}</span>
      </div>
      <div style="display:flex;gap:6px;align-items:center;">
        <button
          v-if="collapsible"
          type="button"
          class="btn btn-sm"
          @click="collapsed = !collapsed"
        >
          {{ collapsed ? `展开明细 (${report.items?.length || 0})` : '收起明细' }}
        </button>
        <button v-if="showClose" type="button" class="btn btn-sm" @click="$emit('close')">关闭</button>
      </div>
    </div>

    <template v-if="!collapsed">
      <div v-if="!report.items?.length" class="muted" style="font-size:12.5px;">
        当前暂无可检测的插图记录。
      </div>
      <div v-else class="fig-report-list">
        <div v-for="(it, idx) in report.items" :key="(it.id || idx) + '_' + idx" class="fig-report-item-wrap">
          <div class="fig-report-row">
            <span class="badge" :class="badgeClass(it.status)">{{ statusLabel(it.status) }}</span>
            <strong class="fig-report-label">{{ it.label }}</strong>
            <span class="fig-report-msg" style="flex:1;">{{ it.issues }}</span>
            <button
              v-if="allowItemRedraw"
              type="button"
              class="btn btn-sm"
              style="padding:2px 8px;font-size:11.5px;"
              :disabled="redrawingKey === itemKey(it, idx)"
              @click="toggleRowRedraw(it, idx)"
            >
              {{ redrawingKey === itemKey(it, idx) ? '重绘中...' : '🎨 重绘' }}
            </button>
          </div>
          <FigureRedrawInline
            v-if="allowItemRedraw && openRowKey === itemKey(it, idx)"
            :busy="redrawingKey === itemKey(it, idx)"
            @submit="(hint) => onSubmitRowRedraw(it, idx, hint)"
            @cancel="openRowKey = ''"
          />
        </div>
      </div>
    </template>
  </div>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import FigureRedrawInline from '@/components/FigureRedrawInline.vue';

const props = withDefaults(
  defineProps<{
    report: any | null;
    title?: string;
    collapsible?: boolean;
    defaultCollapsed?: boolean;
    showClose?: boolean;
    allowItemRedraw?: boolean;
    isHistorical?: boolean;
    redrawingKey?: string;
  }>(),
  {
    title: '',
    collapsible: true,
    defaultCollapsed: true,
    showClose: true,
    allowItemRedraw: false,
    isHistorical: false,
    redrawingKey: '',
  }
);

const emit = defineEmits<{
  (e: 'close'): void;
  (e: 'redraw-item', item: any, hint: string): void;
}>();

const collapsed = ref(props.defaultCollapsed);
const openRowKey = ref('');

watch(
  () => props.defaultCollapsed,
  (v) => {
    collapsed.value = v;
  }
);
watch(
  () => props.report,
  () => {
    openRowKey.value = '';
  }
);

const fixedTotal = computed(
  () => Number(props.report?.filled_count || 0) + Number(props.report?.fixed_count || 0)
);

const reportTime = computed(() => {
  const raw = props.report?.finished_at || props.report?.created_at;
  if (!raw) return '';
  const iso = String(raw).includes('T') ? String(raw) : `${String(raw).replace(' ', 'T')}Z`;
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return String(raw);
  const p = (n: number) => String(n).padStart(2, '0');
  return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
});

function itemKey(it: any, idx: number): string {
  return `${it.section || ''}:${it.id || idx}:${it.index ?? idx}`;
}

function toggleRowRedraw(it: any, idx: number) {
  const k = itemKey(it, idx);
  openRowKey.value = openRowKey.value === k ? '' : k;
}

function onSubmitRowRedraw(it: any, idx: number, hint: string) {
  emit('redraw-item', { ...it, _key: itemKey(it, idx) }, hint);
}

function statusLabel(st: string): string {
  if (st === 'filled') return '已补绘';
  if (st === 'fixed') return '已修复';
  if (st === 'needs_attention') return '待复核';
  return '✓ 正常';
}

function badgeClass(st: string): string {
  if (st === 'filled' || st === 'fixed') return 'badge-primary';
  if (st === 'needs_attention') return 'badge-warn';
  return 'badge-success';
}
</script>

<style scoped>
.fig-report {
  margin-bottom: 12px;
  padding: 10px 12px;
  border-radius: 10px;
  border: 1px solid #bfdbfe;
  background: #f0f9ff;
}
.fig-report.readonly {
  border-color: #e2e8f0;
  background: #f8fafc;
}
.fig-report-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}
.fig-report-summary {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  font-size: 13px;
}
.fig-report-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin-top: 8px;
  max-height: 240px;
  overflow-y: auto;
}
.fig-report-item-wrap {
  display: flex;
  flex-direction: column;
}
.fig-report-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  font-size: 12.5px;
  line-height: 1.45;
  padding: 5px 8px;
  border-radius: 6px;
  background: #ffffff;
  border: 1px solid #e2e8f0;
}
.fig-report-label {
  white-space: nowrap;
  color: #0f172a;
}
.fig-report-msg {
  color: #334155;
  word-break: break-word;
}
.badge-primary {
  background: #dbeafe;
  color: #1d4ed8;
}
</style>
