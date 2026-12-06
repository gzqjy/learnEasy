<template>
  <div class="redraw-inline no-print">
    <input
      v-model="hint"
      class="input redraw-input"
      :disabled="busy"
      placeholder="可选：说明哪里不对（如“指针应指向2.4V”“应画成并联”），留空则由视觉 AI 自动诊断并重绘"
      @keyup.enter="submit"
    />
    <button type="button" class="btn btn-primary btn-sm" :disabled="busy" @click="submit">
      {{ busy ? '视觉诊断重绘中...' : '开始重绘' }}
    </button>
    <button type="button" class="btn btn-sm" :disabled="busy" @click="$emit('cancel')">取消</button>
  </div>
</template>

<script setup lang="ts">
import { ref } from 'vue';

const props = defineProps<{ busy?: boolean }>();
const emit = defineEmits<{
  (e: 'submit', hint: string): void;
  (e: 'cancel'): void;
}>();

const hint = ref('');

function submit() {
  if (props.busy) return;
  emit('submit', hint.value.trim());
}
</script>

<style scoped>
.redraw-inline {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin: 8px 0 10px;
  padding: 8px 10px;
  border-radius: 8px;
  background: #f8fafc;
  border: 1px dashed #93c5fd;
}
.redraw-input {
  flex: 1;
  min-width: 210px;
  font-size: 12.5px;
  padding: 6px 10px;
}
</style>
