<template>
  <img v-if="resolvedSrc" :src="resolvedSrc" :alt="alt || '图片'" :class="imgClass" />
</template>

<script setup lang="ts">
import { ref, watch } from 'vue';
import { resolveMediaUrl } from '@/api/client';

const props = defineProps<{ src?: string; alt?: string; imgClass?: string }>();
const resolvedSrc = ref('');

watch(
  () => props.src,
  async (val) => {
    if (!val) {
      resolvedSrc.value = '';
      return;
    }
    resolvedSrc.value = await resolveMediaUrl(val);
  },
  { immediate: true }
);
</script>
