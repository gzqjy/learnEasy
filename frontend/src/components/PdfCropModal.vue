<template>
  <div v-if="open" class="le-modal-mask" @click.self="emit('close')">
    <div class="le-modal crop-modal">
      <div class="modal-head">
        <h3>从教材 PDF 原页框选裁图</h3>
        <button type="button" class="close-btn" aria-label="关闭" @click="emit('close')">×</button>
      </div>

      <div v-if="errorMsg" class="le-alert le-alert-danger">{{ errorMsg }}</div>

      <div class="crop-controls-top">
        <div class="le-field book-field">
          <label class="le-field-label">选择教材</label>
          <select
            v-model="selectedTextbookId"
            class="le-select"
            data-testid="crop-textbook-select"
          >
            <option value="">请选择本地已入库教材...</option>
            <option v-for="tb in availableTextbooks" :key="tb.id" :value="tb.id">
              {{ tb.title }}（共 {{ tb.page_count }} 页）
            </option>
          </select>
        </div>

        <div class="le-field page-field">
          <label class="le-field-label">物理页码</label>
          <div class="page-nav">
            <button
              type="button"
              class="le-btn le-btn-sm"
              :disabled="pageNo <= 1"
              @click="pageNo = Math.max(1, pageNo - 1)"
            >
              上一页
            </button>
            <input
              v-model.number="pageNo"
              type="number"
              min="1"
              :max="maxPageCount"
              class="le-input page-input"
              data-testid="crop-page-input"
            />
            <button
              type="button"
              class="le-btn le-btn-sm"
              :disabled="pageNo >= maxPageCount"
              @click="pageNo = Math.min(maxPageCount, pageNo + 1)"
            >
              下一页
            </button>
          </div>
        </div>

        <div class="le-field dpi-field">
          <label class="le-field-label">裁剪清晰度 (DPI: 72~600)</label>
          <input
            v-model.number="dpi"
            type="number"
            min="72"
            max="600"
            placeholder="留空沿用系统配置，或填 72–600"
            class="le-input"
            data-testid="crop-dpi-input"
          />
        </div>
      </div>

      <div class="crop-workspace">
        <div v-if="!selectedTextbookId" class="empty-stage">
          请先在上方选择一本教材，随后可在原页图上按住鼠标左键拖拽框选配图区域。
        </div>
        <div v-else class="stage-outer">
          <div class="stage-hint">
            提示：在教材原页上按住鼠标左键拖拽即可框选区域，亦可在下方微调归一化坐标（0.0 ~ 1.0）。
          </div>
          <div
            ref="stageRef"
            class="crop-stage"
            data-testid="crop-stage"
            @mousedown="onStageMouseDown"
            @mousemove="onStageMouseMove"
            @mouseup="onStageMouseUp"
            @mouseleave="onStageMouseUp"
          >
            <img
              :src="pageImageUrl"
              :alt="`教材第 ${pageNo} 页预览`"
              class="crop-preview-img"
              data-testid="crop-preview-img"
              draggable="false"
            />
            <div
              class="crop-selection-box"
              data-testid="crop-selection-box"
              :style="selectionBoxStyle"
            >
              <span class="box-coord-tag">
                ({{ x0.toFixed(2) }}, {{ y0.toFixed(2) }}) - ({{ x1.toFixed(2) }}, {{ y1.toFixed(2) }})
              </span>
            </div>
          </div>
        </div>
      </div>

      <div class="coords-grid">
        <div class="le-field">
          <label class="le-field-label">左边界 x0</label>
          <input
            v-model.number="x0"
            type="number"
            step="0.01"
            min="0"
            max="1"
            class="le-input"
            data-testid="crop-x0"
          />
        </div>
        <div class="le-field">
          <label class="le-field-label">上边界 y0</label>
          <input
            v-model.number="y0"
            type="number"
            step="0.01"
            min="0"
            max="1"
            class="le-input"
            data-testid="crop-y0"
          />
        </div>
        <div class="le-field">
          <label class="le-field-label">右边界 x1</label>
          <input
            v-model.number="x1"
            type="number"
            step="0.01"
            min="0"
            max="1"
            class="le-input"
            data-testid="crop-x1"
          />
        </div>
        <div class="le-field">
          <label class="le-field-label">下边界 y1</label>
          <input
            v-model.number="y1"
            type="number"
            step="0.01"
            min="0"
            max="1"
            class="le-input"
            data-testid="crop-y1"
          />
        </div>
      </div>

      <div class="meta-row">
        <div class="le-field caption-field">
          <label class="le-field-label">配图图注说明</label>
          <input
            v-model="caption"
            type="text"
            class="le-input"
            placeholder="例如：教材第 15 页几何示意图"
            data-testid="crop-caption-input"
          />
        </div>
        <div class="le-field width-field">
          <label class="le-field-label">排版宽占比 (%)</label>
          <input
            v-model.number="widthPercent"
            type="number"
            min="10"
            max="100"
            class="le-input"
            data-testid="crop-width-input"
          />
        </div>
      </div>

      <div class="modal-footer">
        <button type="button" class="le-btn" @click="emit('close')">取消</button>
        <button
          type="button"
          class="le-btn le-btn-primary"
          :disabled="busy || !selectedTextbookId"
          data-testid="crop-submit-btn"
          @click="submitCrop"
        >
          {{ busy ? '正在高清裁剪...' : '确认裁图并绑定' }}
        </button>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import {
  apiClient,
  type FigureAsset,
  type FigureOwnerType,
  type Textbook,
} from '@/api/client';

const props = withDefaults(
  defineProps<{
    open: boolean;
    ownerType: FigureOwnerType;
    ownerId: string;
    textbooks?: Textbook[];
    defaultTextbookId?: string;
  }>(),
  {
    textbooks: () => [],
    defaultTextbookId: '',
  },
);

const emit = defineEmits<{
  (e: 'close'): void;
  (e: 'uploaded', asset: FigureAsset): void;
}>();

const loadedTextbooks = ref<Textbook[]>([]);
const selectedTextbookId = ref('');
const pageNo = ref(1);
const dpi = ref<number | null>(null);
const x0 = ref(0.15);
const y0 = ref(0.2);
const x1 = ref(0.75);
const y1 = ref(0.65);
const caption = ref('');
const widthPercent = ref(65);
const busy = ref(false);
const errorMsg = ref('');

const stageRef = ref<HTMLElement | null>(null);
const dragging = ref(false);
const dragStart = ref<{ x: number; y: number } | null>(null);

const availableTextbooks = computed(() => {
  if (props.textbooks && props.textbooks.length > 0) {
    return props.textbooks;
  }
  return loadedTextbooks.value;
});

const selectedTextbook = computed(() =>
  availableTextbooks.value.find((tb) => tb.id === selectedTextbookId.value) ?? null,
);

const maxPageCount = computed(() => Math.max(1, selectedTextbook.value?.page_count || 999));

const pageImageUrl = computed(() => {
  if (!selectedTextbookId.value) return '';
  const safePage = Math.max(1, Math.floor(Number(pageNo.value) || 1));
  return apiClient.getTextbookPageImageUrl(selectedTextbookId.value, safePage);
});

const selectionBoxStyle = computed(() => {
  const left = Math.max(0, Math.min(1, x0.value)) * 100;
  const top = Math.max(0, Math.min(1, y0.value)) * 100;
  const width = Math.max(0, Math.min(1, x1.value) - Math.max(0, x0.value)) * 100;
  const height = Math.max(0, Math.min(1, y1.value) - Math.max(0, y0.value)) * 100;
  return {
    left: `${left}%`,
    top: `${top}%`,
    width: `${width}%`,
    height: `${height}%`,
  };
});

function roundCoord(val: number): number {
  const clamped = Math.max(0, Math.min(1, val));
  return Math.round(clamped * 10000) / 10000;
}

function getNormalizedPoint(event: MouseEvent): { x: number; y: number } | null {
  const el = stageRef.value;
  if (!el) return null;
  const rect = el.getBoundingClientRect();
  if (!rect || rect.width <= 0 || rect.height <= 0) return null;
  const nx = roundCoord((event.clientX - rect.left) / rect.width);
  const ny = roundCoord((event.clientY - rect.top) / rect.height);
  return { x: nx, y: ny };
}

function onStageMouseDown(event: MouseEvent) {
  const pt = getNormalizedPoint(event);
  if (!pt) return;
  dragging.value = true;
  dragStart.value = pt;
}

function onStageMouseMove(event: MouseEvent) {
  if (!dragging.value || !dragStart.value) return;
  const pt = getNormalizedPoint(event);
  if (!pt) return;
  const minX = Math.min(dragStart.value.x, pt.x);
  const maxX = Math.max(dragStart.value.x, pt.x);
  const minY = Math.min(dragStart.value.y, pt.y);
  const maxY = Math.max(dragStart.value.y, pt.y);
  if (maxX - minX >= 0.01 && maxY - minY >= 0.01) {
    x0.value = minX;
    y0.value = minY;
    x1.value = maxX;
    y1.value = maxY;
  }
}

function onStageMouseUp(event: MouseEvent) {
  if (!dragging.value) return;
  onStageMouseMove(event);
  dragging.value = false;
  dragStart.value = null;
}

function initializeSelection() {
  const list = availableTextbooks.value;
  if (props.defaultTextbookId && list.some((t) => t.id === props.defaultTextbookId)) {
    selectedTextbookId.value = props.defaultTextbookId;
  } else if (!selectedTextbookId.value && list.length > 0) {
    selectedTextbookId.value = list[0].id;
  }
}

watch(
  () => props.open,
  async (isOpen) => {
    if (!isOpen) return;
    errorMsg.value = '';
    if ((!props.textbooks || props.textbooks.length === 0) && loadedTextbooks.value.length === 0) {
      try {
        const res = await apiClient.listTextbooks();
        loadedTextbooks.value = res.items;
      } catch (err) {
        errorMsg.value = err instanceof Error ? err.message : '加载教材列表失败';
      }
    }
    initializeSelection();
  },
  { immediate: true },
);

watch(
  () => [props.textbooks, props.defaultTextbookId],
  () => {
    initializeSelection();
  },
);

async function submitCrop() {
  errorMsg.value = '';
  if (!selectedTextbookId.value) {
    errorMsg.value = '请先选择要裁剪的教材';
    return;
  }
  const safePage = Math.floor(Number(pageNo.value) || 0);
  if (safePage < 1 || safePage > maxPageCount.value) {
    errorMsg.value = `物理页码必须在 1 至 ${maxPageCount.value} 之间`;
    return;
  }
  let explicitDpi: number | undefined;
  const rawDpi = dpi.value as number | string | null;
  if (rawDpi !== null && rawDpi !== undefined && String(rawDpi).trim() !== '') {
    const safeDpi = Math.floor(Number(rawDpi));
    if (!Number.isFinite(Number(rawDpi)) || safeDpi < 72 || safeDpi > 600) {
      errorMsg.value = '裁剪 DPI 必须在 72 至 600 之间';
      return;
    }
    explicitDpi = safeDpi;
  }
  if (
    x0.value < 0 ||
    y0.value < 0 ||
    x1.value > 1 ||
    y1.value > 1 ||
    x1.value - x0.value < 0.01 ||
    y1.value - y0.value < 0.01
  ) {
    errorMsg.value = '请确保选区归一化坐标有效且宽高均不少于 0.01';
    return;
  }

  busy.value = true;
  try {
    const cropPayload = {
      textbook_id: selectedTextbookId.value,
      page_no: safePage,
      x0: x0.value,
      y0: y0.value,
      x1: x1.value,
      y1: y1.value,
      owner_type: props.ownerType,
      owner_id: props.ownerId,
      caption: caption.value.trim(),
      width_percent: Math.min(100, Math.max(10, Math.round(Number(widthPercent.value) || 65))),
      ...(explicitDpi !== undefined ? { dpi: explicitDpi } : {}),
    };
    const asset = await apiClient.cropPdfFigure(cropPayload);
    caption.value = '';
    emit('uploaded', asset);
    emit('close');
  } catch (err) {
    errorMsg.value = err instanceof Error ? err.message : '教材裁图失败';
  } finally {
    busy.value = false;
  }
}
</script>

<style scoped>
.crop-modal {
  width: min(860px, 96vw);
}
.modal-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 12px;
}
.modal-head h3 {
  margin: 0;
  font-size: 17px;
}
.close-btn {
  border: none;
  background: transparent;
  font-size: 22px;
  line-height: 1;
  color: #64748b;
  cursor: pointer;
}
.crop-controls-top {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  margin-bottom: 12px;
}
.book-field {
  flex: 2;
  min-width: 220px;
}
.page-field {
  flex: 1;
  min-width: 190px;
}
.dpi-field {
  width: 150px;
}
.page-nav {
  display: flex;
  align-items: center;
  gap: 6px;
}
.page-input {
  width: 72px;
  text-align: center;
}
.crop-workspace {
  margin-bottom: 12px;
}
.empty-stage {
  padding: 40px 16px;
  text-align: center;
  background: #f8fafc;
  border: 1px dashed #cbd5e1;
  border-radius: 8px;
  color: #64748b;
  font-size: 13px;
}
.stage-hint {
  font-size: 12px;
  color: #475569;
  margin-bottom: 6px;
}
.stage-outer {
  background: #f1f5f9;
  border: 1px solid #cbd5e1;
  border-radius: 8px;
  padding: 10px;
  text-align: center;
}
.crop-stage {
  position: relative;
  display: inline-block;
  max-width: 100%;
  max-height: 52vh;
  overflow: hidden;
  cursor: crosshair;
  user-select: none;
  background: #ffffff;
  border: 1px solid #94a3b8;
}
.crop-preview-img {
  display: block;
  max-width: 100%;
  max-height: 50vh;
  width: auto;
  height: auto;
  pointer-events: none;
}
.crop-selection-box {
  position: absolute;
  border: 2px solid #2563eb;
  background: rgba(37, 99, 235, 0.16);
  box-shadow: 0 0 0 9999px rgba(15, 23, 42, 0.25);
  pointer-events: none;
}
.box-coord-tag {
  position: absolute;
  left: 0;
  top: 0;
  background: #1d4ed8;
  color: #ffffff;
  font-size: 10px;
  padding: 1px 4px;
  border-bottom-right-radius: 4px;
  white-space: nowrap;
}
.coords-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 10px;
  margin-bottom: 12px;
}
.meta-row {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  margin-bottom: 14px;
}
.caption-field {
  flex: 1;
  min-width: 220px;
}
.width-field {
  width: 140px;
}
.modal-footer {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
}
</style>
