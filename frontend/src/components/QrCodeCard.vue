<template>
  <div class="qr-card" v-if="qr">
    <div class="qr-top no-print">
      <div>
        <div class="qr-title">答案二维码（支持打印附在卷头）</div>
        <div class="muted">当前局域网地址：{{ qr.mobile_url }}</div>
      </div>
      <div class="qr-mode-switch" v-if="editable">
        <button
          type="button"
          class="btn btn-sm"
          :class="{ 'btn-primary': qr.mode === 'lan_web' }"
          @click="$emit('change-mode', 'lan_web')"
        >
          局域网手机解析码
        </button>
        <button
          type="button"
          class="btn btn-sm"
          :class="{ 'btn-primary': qr.mode === 'offline_text' }"
          @click="$emit('change-mode', 'offline_text')"
        >
          无网离线答案码
        </button>
        <button
          type="button"
          class="btn btn-sm"
          :class="{ 'btn-primary': qr.mode === 'both' }"
          @click="$emit('change-mode', 'both')"
        >
          双码并行
        </button>
      </div>
    </div>

    <div class="qr-boxes">
      <div v-if="qr.mode === 'lan_web' || qr.mode === 'both'" class="qr-item">
        <div class="qr-svg" v-html="qr.lan_qr_svg"></div>
        <div class="qr-caption">
          <strong>手机扫码看高清解析</strong>
          <span>同一 Wi-Fi 扫码查答案并一键标错回传电脑</span>
          <a :href="qr.mobile_url" target="_blank" class="no-print" style="font-size:12px;">电脑预览手机页 ↗</a>
        </div>
      </div>

      <div v-if="qr.mode === 'offline_text' || qr.mode === 'both'" class="qr-item">
        <div class="qr-svg" v-html="qr.offline_qr_svg"></div>
        <div class="qr-caption">
          <strong>纯离线简明答案码</strong>
          <span>无需联网，扫码直接显示核对答案文本</span>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
defineProps<{ qr: any; editable?: boolean }>();
defineEmits<{ (e: 'change-mode', mode: string): void }>();
</script>

<style scoped>
.qr-card {
  background: #f8fafc;
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 14px;
}
.qr-top {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  margin-bottom: 12px;
}
.qr-title {
  font-weight: 700;
  font-size: 14px;
}
.qr-mode-switch {
  display: flex;
  gap: 6px;
}
.qr-boxes {
  display: flex;
  flex-wrap: wrap;
  gap: 14px;
}
.qr-item {
  display: flex;
  align-items: center;
  gap: 12px;
  background: #ffffff;
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 10px 12px;
}
.qr-svg :deep(svg) {
  width: 96px;
  height: 96px;
  display: block;
}
.qr-caption {
  display: flex;
  flex-direction: column;
  gap: 3px;
  font-size: 12.5px;
  color: var(--text-muted);
}
.qr-caption strong {
  color: var(--text);
  font-size: 13.5px;
}
</style>
