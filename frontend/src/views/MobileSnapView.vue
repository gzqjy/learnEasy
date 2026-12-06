<template>
  <div class="m-shell">
    <header class="m-header">
      <div class="m-brand">LearnEasy 手机拍题直传</div>
      <h1 class="m-title">📷 拍下题目，即时同步至电脑讲解</h1>
    </header>

    <div class="m-body">
      <div v-if="errorMsg" class="alert alert-error">{{ errorMsg }}</div>
      <div v-if="successMsg" class="alert alert-success">{{ successMsg }}</div>

      <div class="m-card">
        <div class="mode-row">
          <button type="button" class="btn btn-sm" :class="{ 'btn-primary': mode === 'single' }" @click="mode = 'single'">
            单题精讲
          </button>
          <button type="button" class="btn btn-sm" :class="{ 'btn-primary': mode === 'page_grade' }" @click="mode = 'page_grade'">
            整页试卷批改
          </button>
        </div>

        <label class="snap-btn">
          <span>{{ uploading ? '正在上传并 AI 识图讲解...' : '📸 点击调用手机摄像头拍照 / 选相册' }}</span>
          <input
            type="file"
            accept="image/*"
            capture="environment"
            style="display:none;"
            :disabled="uploading"
            @change="onCapture"
          />
        </label>

        <div v-if="session?.image_path" style="margin-top:12px;text-align:center;">
          <img :src="session.image_path" alt="已拍照片" class="m-img" />
        </div>
      </div>

      <div v-if="session?.status === 'done' && session.result" class="m-card" style="margin-top:12px;">
        <h3 style="margin:0 0 8px;">AI 讲解结果（已同步电脑端）</h3>
        <template v-if="session.mode === 'single'">
          <div><strong>识别题目：</strong><MarkdownMath :content="session.result.recognized_stem_md" /></div>
          <div class="m-ans"><strong>答案：</strong><MarkdownMath :content="session.result.answer_md" /></div>
          <div style="margin-top:8px;"><strong>讲解：</strong><MarkdownMath :content="session.result.analysis_md" /></div>
        </template>
        <template v-else>
          <MarkdownMath :content="session.result.page_summary" />
          <div class="muted" style="margin-top:8px;">请在电脑端查看逐题批改并一键勾选批量收录错题。</div>
        </template>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { onMounted, ref } from 'vue';
import { api } from '@/api/client';
import MarkdownMath from '@/components/MarkdownMath.vue';

const props = defineProps<{ token: string }>();
const session = ref<any | null>(null);
const mode = ref<'single' | 'page_grade'>('single');
const uploading = ref(false);
const errorMsg = ref('');
const successMsg = ref('');

onMounted(async () => {
  try {
    const res = await api.mobileGetSnap(props.token);
    session.value = res.session;
    mode.value = res.session.mode || 'single';
  } catch (e: any) {
    errorMsg.value = e.message;
  }
});

async function onCapture(e: Event) {
  const file = (e.target as HTMLInputElement).files?.[0];
  if (!file) return;
  uploading.value = true;
  errorMsg.value = '';
  successMsg.value = '';
  try {
    const res = await api.mobileUploadSnap(props.token, file, mode.value, true);
    session.value = res.session;
    successMsg.value = '照片已成功上传并同步到电脑端！';
  } catch (err: any) {
    errorMsg.value = err.message;
  } finally {
    uploading.value = false;
  }
}
</script>

<style scoped>
.m-shell {
  min-height: 100vh;
  background: #f1f5f9;
}
.m-header {
  background: linear-gradient(135deg, #0ea5e9, #4f46e5);
  color: #ffffff;
  padding: 18px 16px;
}
.m-brand {
  font-size: 12px;
  opacity: 0.9;
}
.m-title {
  margin: 4px 0 0;
  font-size: 18px;
}
.m-body {
  max-width: 560px;
  margin: 0 auto;
  padding: 16px 12px 40px;
}
.m-card {
  background: #ffffff;
  border-radius: 12px;
  border: 1px solid #e2e8f0;
  padding: 16px;
}
.mode-row {
  display: flex;
  gap: 8px;
  margin-bottom: 14px;
}
.snap-btn {
  display: block;
  width: 100%;
  text-align: center;
  padding: 18px 14px;
  border-radius: 12px;
  background: linear-gradient(135deg, #4f46e5, #0ea5e9);
  color: #ffffff;
  font-size: 15px;
  font-weight: 700;
  cursor: pointer;
}
.m-img {
  max-width: 100%;
  max-height: 280px;
  border-radius: 8px;
}
.m-ans {
  margin-top: 8px;
  padding: 8px 10px;
  background: #ecfdf5;
  border-radius: 8px;
}
</style>
