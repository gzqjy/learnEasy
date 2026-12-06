<template>
  <div class="m-shell">
    <header class="m-header">
      <div class="m-brand">LearnEasy 手机解析与标错</div>
      <h1 class="m-title">{{ exam?.title || '加载试卷解析中...' }}</h1>
      <div v-if="exam" class="m-sub">
        共 {{ exam.questions.length }} 题 · 已标错 {{ wrongCount }} 题（标错自动同步回电脑错题本）
      </div>
    </header>

    <div class="m-body">
      <div v-if="errorMsg" class="alert alert-error">{{ errorMsg }}</div>
      <div v-if="toastMsg" class="alert alert-success">{{ toastMsg }}</div>

      <div v-if="exam" class="m-check-bar">
        <label class="btn btn-primary btn-sm" style="cursor:pointer;">
          {{ checking ? 'AI 核对答案中...' : '📸 拍照对照本卷答案' }}
          <input type="file" accept="image/*" capture="environment" style="display:none;" :disabled="checking" @change="onMobilePhotoCheck" />
        </label>
        <span class="muted" style="font-size:12px;">拍下做完的卷子，AI 自动逐题判对错</span>
      </div>

      <div v-if="checkRes" class="m-card" style="margin-bottom:12px;border-color:#86efac;background:#f0fdf4;">
        <div class="m-card-head">
          <strong>📸 核对完成：对 {{ checkRes.correct_count }} · 错 {{ checkRes.wrong_count }}</strong>
          <button
            v-if="checkedWrongIds.length > 0"
            type="button"
            class="btn btn-primary btn-sm"
            :disabled="syncingWrong"
            @click="syncMobileWrongs"
          >
            {{ syncingWrong ? '同步中...' : `同步 ${checkedWrongIds.length} 道错题` }}
          </button>
        </div>
        <div class="muted" style="font-size:12.5px;margin-bottom:6px;">{{ checkRes.summary }}</div>
        <div v-for="it in checkRes.items" :key="it.question_id" style="padding:6px 0;border-top:1px solid #e2e8f0;font-size:13px;">
          <label style="display:flex;align-items:center;gap:6px;">
            <input type="checkbox" :value="it.question_id" v-model="checkedWrongIds" />
            <strong>第 {{ it.question_no }} 题</strong>
            <span class="badge" :class="it.is_correct ? 'badge-success' : 'badge-danger'">{{ it.is_correct ? '正确' : `错·${it.error_reason}` }}</span>
          </label>
          <div class="muted" style="font-size:12px;">作答：{{ it.student_answer_md || '未识别' }} ｜ 标答：{{ it.correct_answer_md }}</div>
        </div>
      </div>

      <div v-if="exam" class="m-list">
        <template v-for="sec in examSections" :key="sec.index + '_' + sec.short_title">
          <div style="padding:6px 10px;background:#eef2ff;border-left:3px solid #4f46e5;border-radius:6px;margin:6px 0 2px;display:flex;justify-content:space-between;align-items:center;gap:6px;font-size:13px;">
            <strong>{{ sec.short_title }}</strong>
            <span class="muted" style="font-size:11.5px;color:#3730a3;">{{ sec.summary }}</span>
          </div>
          <div v-for="q in sec.questions" :key="q.id" class="m-card" :class="{ wrong: q.is_marked_wrong }">
            <div class="m-card-head">
              <div>
                <strong>{{ q.question_no }}.</strong>
                <span class="badge badge-neutral" style="margin-left:4px;">{{ q.score }}分</span>
                <span class="badge" style="margin-left:6px;">{{ q.knowledge_point }}</span>
              </div>
              <button
                type="button"
                class="btn btn-sm"
                :class="q.is_marked_wrong ? 'btn-danger' : 'btn-warn'"
                @click="toggleWrong(q)"
              >
                {{ q.is_marked_wrong ? '✗ 已标错' : '标为错题' }}
              </button>
            </div>

            <MarkdownMath :content="q.stem_md" />
            <div v-if="q.svg_content" class="m-fig" v-html="q.svg_content"></div>
            <div v-if="q.image_path" class="m-fig"><img :src="q.image_path" alt="配图" class="m-img" /></div>

            <div class="m-ans-bar">
              <div class="m-ans-summary"><strong>参考答案：</strong><MarkdownMath :content="q.answer_md" /></div>
              <button type="button" class="btn btn-sm" @click="expanded[q.id] = !expanded[q.id]">
                {{ expanded[q.id] ? '收起详解' : '展开分步详解' }}
              </button>
            </div>

            <div v-if="expanded[q.id]" class="m-analysis">
              <MarkdownMath :content="q.analysis_md" />
            </div>
          </div>
        </template>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue';
import { api } from '@/api/client';
import MarkdownMath from '@/components/MarkdownMath.vue';

const props = defineProps<{ token: string }>();
const exam = ref<any | null>(null);
const expanded = reactive<Record<string, boolean>>({});
const errorMsg = ref('');
const toastMsg = ref('');
const checking = ref(false);
const syncingWrong = ref(false);
const checkRes = ref<any | null>(null);
const checkedWrongIds = ref<string[]>([]);

const wrongCount = computed(() => (exam.value?.questions || []).filter((q: any) => q.is_marked_wrong).length);
const examSections = computed(() => {
  const ex = exam.value;
  if (!ex) return [];
  if (Array.isArray(ex.sections) && ex.sections.length > 0) return ex.sections;
  return [{ index: 1, short_title: '试卷题目', summary: `共 ${(ex.questions || []).length} 题`, questions: ex.questions || [] }];
});

onMounted(async () => {
  try {
    const res = await api.mobileGetExam(props.token);
    exam.value = res.exam;
  } catch (e: any) {
    errorMsg.value = e.message;
  }
});

async function onMobilePhotoCheck(e: Event) {
  const input = e.target as HTMLInputElement;
  const file = input.files?.[0];
  input.value = '';
  if (!file) return;
  checking.value = true;
  errorMsg.value = '';
  try {
    const res = await api.mobilePhotoCheckExam(props.token, file, file.name, false);
    checkRes.value = res;
    checkedWrongIds.value = (res.items || []).filter((x: any) => !x.is_correct).map((x: any) => x.question_id);
    toastMsg.value = `核对完成：对 ${res.correct_count} 题，错 ${res.wrong_count} 题`;
  } catch (err: any) {
    errorMsg.value = err.message;
  } finally {
    checking.value = false;
  }
}

async function syncMobileWrongs() {
  if (!checkRes.value || checkedWrongIds.value.length === 0) return;
  syncingWrong.value = true;
  errorMsg.value = '';
  try {
    const items = (checkRes.value.items || [])
      .filter((it: any) => checkedWrongIds.value.includes(it.question_id))
      .map((it: any) => ({ question_id: it.question_id, student_answer_md: it.student_answer_md || '', error_reason: it.error_reason || '概念不清' }));
    const res = await api.mobileBatchMarkWrong(props.token, items);
    exam.value = res.exam;
    toastMsg.value = `已同步 ${res.marked_count} 道错题回电脑错题本！`;
  } catch (err: any) {
    errorMsg.value = err.message;
  } finally {
    syncingWrong.value = false;
  }
}

async function toggleWrong(q: any) {
  errorMsg.value = '';
  try {
    const res = await api.mobileMarkWrong(props.token, q.id, {
      is_wrong: !q.is_marked_wrong,
      error_reason: '概念不清',
    });
    exam.value = res.exam;
    toastMsg.value = !q.is_marked_wrong
      ? `第 ${q.question_no} 题已实时同步回电脑错题本！`
      : `已取消第 ${q.question_no} 题标错`;
  } catch (e: any) {
    errorMsg.value = e.message;
  }
}
</script>

<style scoped>
.m-shell {
  min-height: 100vh;
  background: #f1f5f9;
}
.m-header {
  background: linear-gradient(135deg, #4f46e5, #2563eb);
  color: #ffffff;
  padding: 18px 16px;
}
.m-brand {
  font-size: 12px;
  opacity: 0.85;
}
.m-title {
  margin: 4px 0;
  font-size: 18px;
}
.m-sub {
  font-size: 12.5px;
  opacity: 0.92;
}
.m-body {
  max-width: 680px;
  margin: 0 auto;
  padding: 14px 12px 40px;
}
.m-list {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.m-check-bar {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 12px;
  background: #ffffff;
  padding: 10px 12px;
  border-radius: 10px;
  border: 1px solid #e2e8f0;
}
.m-card {
  background: #ffffff;
  border-radius: 12px;
  border: 1px solid #e2e8f0;
  padding: 14px;
}
.m-card.wrong {
  border-color: #f87171;
  background: #fffafb;
}
.m-card-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 8px;
}
.m-ans-bar {
  margin-top: 10px;
  padding: 8px 10px;
  background: #ecfdf5;
  border-radius: 8px;
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
}
.m-ans-summary {
  font-size: 14px;
}
.m-analysis {
  margin-top: 8px;
  padding: 10px;
  background: #f8fafc;
  border-radius: 8px;
  font-size: 14px;
}
.m-fig {
  margin: 8px 0;
  text-align: center;
}
.m-img {
  max-width: 100%;
  border-radius: 6px;
}
</style>
