<template>
  <div class="figure-uploader">
    <div v-if="figureHint" class="figure-hint-banner">
      <span>插图建议：{{ figureHint }}</span>
      <span v-if="figureStatus === 'needs_manual_image'" class="badge-warning">待补上传/配图</span>
    </div>

    <div v-if="assets.length > 0" class="assets-grid">
      <div v-for="asset in assets" :key="asset.id" class="asset-card">
        <div class="asset-preview">
          <img
            :src="apiClient.getFigureFileUrl(asset.id)"
            :alt="asset.caption || '配图预览'"
            :style="{ width: `${asset.width_percent || 60}%` }"
          />
        </div>
        <div class="asset-meta">
          <div class="asset-caption">
            <span class="badge-tag">{{ formatAssetSource(asset) }}</span>
            <span>{{ asset.caption || '未填写图注' }}（{{ asset.width_percent }}%）</span>
          </div>
          <button
            type="button"
            class="btn-danger-sm"
            :disabled="busy"
            @click="handleDelete(asset.id)"
          >
            删除配图
          </button>
        </div>
      </div>
    </div>

    <div class="upload-tabs">
      <button
        type="button"
        class="tab-btn"
        :class="{ active: mode === 'upload' }"
        @click="mode = 'upload'"
      >
        上传图片文件
      </button>
      <button
        type="button"
        class="tab-btn"
        :class="{ active: mode === 'svg' }"
        @click="mode = 'svg'"
      >
        录入/预览安全 SVG
      </button>
      <button
        type="button"
        class="tab-btn tab-btn-accent"
        data-testid="open-pdf-crop-btn"
        @click="cropModalOpen = true"
      >
        从教材裁图
      </button>
      <button
        type="button"
        class="tab-btn tab-btn-accent"
        data-testid="open-plot-modal-btn"
        @click="plotModalOpen = true"
      >
        精准绘图
      </button>
    </div>

    <div v-if="mode === 'upload'" class="upload-form">
      <div class="form-row">
        <input
          ref="fileInputRef"
          type="file"
          accept="image/png,image/jpeg,image/webp,image/gif"
          @change="onFileChange"
        />
        <input
          v-model="caption"
          type="text"
          class="input-sm"
          placeholder="图注说明（如：图1 几何示意图）"
        />
        <label class="width-label">
          宽(%)
          <input v-model.number="widthPercent" type="number" min="10" max="100" class="input-xs" />
        </label>
        <button
          type="button"
          class="btn-primary-sm"
          :disabled="busy || !selectedFile"
          @click="submitImageUpload"
        >
          {{ busy ? '上传中...' : '确认上传' }}
        </button>
      </div>
    </div>

    <div v-else class="svg-form">
      <textarea
        v-model="svgContent"
        rows="4"
        class="svg-textarea"
        placeholder="粘贴标准 <svg viewBox='0 0 240 140'>...</svg> 源码，后端将自动执行 DOM 白名单安全消毒"
      ></textarea>
      <div class="form-row">
        <input v-model="caption" type="text" class="input-sm" placeholder="矢量图注说明" />
        <label class="width-label">
          宽(%)
          <input v-model.number="widthPercent" type="number" min="10" max="100" class="input-xs" />
        </label>
        <button
          type="button"
          class="btn-primary-sm"
          :disabled="busy || !svgContent.trim()"
          @click="submitSvg"
        >
          {{ busy ? '保存中...' : '安全保存 SVG' }}
        </button>
      </div>
    </div>

    <p v-if="errorMsg" class="error-text">{{ errorMsg }}</p>

    <PdfCropModal
      :open="cropModalOpen"
      :owner-type="ownerType"
      :owner-id="ownerId"
      :textbooks="textbooks"
      :default-textbook-id="defaultTextbookId"
      @close="cropModalOpen = false"
      @uploaded="handleModalUploaded"
    />

    <PlotGeneratorModal
      :open="plotModalOpen"
      :owner-type="ownerType"
      :owner-id="ownerId"
      @close="plotModalOpen = false"
      @uploaded="handleModalUploaded"
    />
  </div>
</template>

<script setup lang="ts">
import { ref } from 'vue';
import {
  apiClient,
  type FigureAsset,
  type FigureOwnerType,
  type Textbook,
} from '@/api/client';
import PdfCropModal from '@/components/PdfCropModal.vue';
import PlotGeneratorModal from '@/components/PlotGeneratorModal.vue';

const props = defineProps<{
  ownerType: FigureOwnerType;
  ownerId: string;
  assets: FigureAsset[];
  figureHint?: string;
  figureStatus?: string;
  defaultTextbookId?: string;
  textbooks?: Textbook[];
}>();

const emit = defineEmits<{
  (e: 'changed'): void;
}>();

const mode = ref<'upload' | 'svg'>('upload');
const cropModalOpen = ref(false);
const plotModalOpen = ref(false);
const selectedFile = ref<File | null>(null);
const fileInputRef = ref<HTMLInputElement | null>(null);
const caption = ref('');
const widthPercent = ref(60);
const svgContent = ref('');
const busy = ref(false);
const errorMsg = ref('');

function formatAssetSource(asset: FigureAsset): string {
  if (asset.source_type === 'svg') return '矢量 SVG';
  if (asset.source_type === 'pdf_crop') return '教材裁图';
  if (asset.source_type === 'script') {
    return asset.svg_content ? '精准绘图 (SVG)' : '精准绘图 (PNG)';
  }
  return '上传图片';
}

function handleModalUploaded() {
  emit('changed');
}

function onFileChange(event: Event) {
  const target = event.target as HTMLInputElement;
  selectedFile.value = target.files?.[0] ?? null;
}

async function submitImageUpload() {
  if (!selectedFile.value) return;
  busy.value = true;
  errorMsg.value = '';
  try {
    const fd = new FormData();
    fd.append('owner_type', props.ownerType);
    fd.append('owner_id', props.ownerId);
    fd.append('caption', caption.value.trim());
    fd.append('width_percent', String(Math.min(100, Math.max(10, widthPercent.value || 60))));
    fd.append('file', selectedFile.value);
    await apiClient.uploadFigureImage(fd);
    selectedFile.value = null;
    if (fileInputRef.value) fileInputRef.value.value = '';
    caption.value = '';
    emit('changed');
  } catch (err) {
    errorMsg.value = err instanceof Error ? err.message : '上传图片失败';
  } finally {
    busy.value = false;
  }
}

async function submitSvg() {
  if (!svgContent.value.trim()) return;
  busy.value = true;
  errorMsg.value = '';
  try {
    await apiClient.attachSvgFigure({
      owner_type: props.ownerType,
      owner_id: props.ownerId,
      svg_content: svgContent.value,
      caption: caption.value.trim(),
      width_percent: Math.min(100, Math.max(10, widthPercent.value || 60)),
    });
    svgContent.value = '';
    caption.value = '';
    emit('changed');
  } catch (err) {
    errorMsg.value = err instanceof Error ? err.message : '保存 SVG 配图失败';
  } finally {
    busy.value = false;
  }
}

async function handleDelete(assetId: string) {
  busy.value = true;
  errorMsg.value = '';
  try {
    await apiClient.deleteFigure(assetId);
    emit('changed');
  } catch (err) {
    errorMsg.value = err instanceof Error ? err.message : '删除配图失败';
  } finally {
    busy.value = false;
  }
}
</script>

<style scoped>
.figure-uploader {
  border: 1px dashed #cbd5e1;
  border-radius: 8px;
  background: #f8fafc;
  padding: 10px 12px;
  margin-top: 8px;
}
.figure-hint-banner {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  padding: 6px 10px;
  margin-bottom: 8px;
  background: #fef3c7;
  border: 1px solid #fcd34d;
  border-radius: 6px;
  font-size: 12px;
  color: #92400e;
}
.badge-warning {
  padding: 2px 6px;
  border-radius: 4px;
  background: #d97706;
  color: #ffffff;
  font-weight: 600;
}
.assets-grid {
  display: grid;
  gap: 8px;
  margin-bottom: 10px;
}
.asset-card {
  background: #ffffff;
  border: 1px solid #e2e8f0;
  border-radius: 6px;
  padding: 8px;
}
.asset-preview {
  text-align: center;
  margin-bottom: 6px;
}
.asset-preview img {
  max-width: 100%;
  height: auto;
  border-radius: 4px;
}
.asset-meta {
  display: flex;
  justify-content: space-between;
  align-items: center;
  font-size: 12px;
  color: #475569;
}
.asset-caption {
  display: flex;
  align-items: center;
  gap: 6px;
}
.badge-tag {
  padding: 1px 6px;
  border-radius: 4px;
  background: #e0f2fe;
  color: #0369a1;
  font-weight: 600;
}
.upload-tabs {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-bottom: 8px;
}
.tab-btn {
  padding: 4px 10px;
  border: 1px solid #cbd5e1;
  border-radius: 6px;
  background: #ffffff;
  font-size: 12px;
  cursor: pointer;
}
.tab-btn.active {
  background: #eff6ff;
  border-color: #2563eb;
  color: #1d4ed8;
  font-weight: 600;
}
.tab-btn-accent {
  border-color: #93c5fd;
  background: #f0f9ff;
  color: #0369a1;
  font-weight: 500;
}
.tab-btn-accent:hover {
  background: #e0f2fe;
}
.form-row {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
}
.input-sm {
  flex: 1;
  min-width: 160px;
  padding: 5px 8px;
  border: 1px solid #cbd5e1;
  border-radius: 6px;
  font-size: 12px;
}
.input-xs {
  width: 60px;
  padding: 4px 6px;
  border: 1px solid #cbd5e1;
  border-radius: 6px;
  font-size: 12px;
}
.width-label {
  font-size: 12px;
  color: #475569;
  display: flex;
  align-items: center;
  gap: 4px;
}
.svg-textarea {
  width: 100%;
  box-sizing: border-box;
  margin-bottom: 8px;
  padding: 6px 8px;
  border: 1px solid #cbd5e1;
  border-radius: 6px;
  font-family: ui-monospace, monospace;
  font-size: 12px;
}
.btn-primary-sm {
  padding: 5px 12px;
  border: none;
  border-radius: 6px;
  background: #2563eb;
  color: #ffffff;
  font-size: 12px;
  cursor: pointer;
}
.btn-primary-sm:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}
.btn-danger-sm {
  padding: 3px 8px;
  border: 1px solid #fca5a5;
  border-radius: 4px;
  background: #fef2f2;
  color: #dc2626;
  font-size: 12px;
  cursor: pointer;
}
.error-text {
  margin: 6px 0 0;
  font-size: 12px;
  color: #dc2626;
}
</style>
