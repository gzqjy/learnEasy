<template>
  <div class="app-shell" :class="{ 'in-mcp': isMcp }">
    <header v-if="!isMobileRoute" class="topbar no-print">
      <div class="topbar-inner">
        <div class="brand-area">
          <div class="brand-logo">LE</div>
          <div class="brand-text">
            <div class="brand-title">LearnEasy <span class="ver-pill">v2</span></div>
            <div class="brand-sub desktop-only">AI 知识点 · 难点 · 组卷 · 错题掌握闭环</div>
          </div>
        </div>

        <nav class="main-nav desktop-only" aria-label="主导航">
          <RouterLink to="/knowledge" class="nav-link" active-class="active">1. 知识点梳理</RouterLink>
          <RouterLink to="/breakthrough" class="nav-link" active-class="active">2. 难点提高</RouterLink>
          <RouterLink to="/exams" class="nav-link" active-class="active">3. 试卷组卷</RouterLink>
          <RouterLink to="/mistakes" class="nav-link" active-class="active">
            4. 错题收集
            <span v-if="app.dueMistakeCount > 0" class="due-dot">{{ app.dueMistakeCount }}</span>
          </RouterLink>
          <RouterLink to="/settings" class="nav-link" active-class="active">5. 系统设置</RouterLink>
        </nav>

        <div class="topbar-actions">
          <RouterLink
            to="/settings?tab=tasks"
            class="btn btn-sm"
            :class="{ 'btn-primary': app.activePipelineCount > 0 }"
            title="查看后台生成与自动巡检任务"
          >
            {{ app.activePipelineCount > 0 ? `⚡ 后台 ${app.activePipelineCount}` : '📋 任务' }}
          </RouterLink>
          <button v-if="isNative" type="button" class="btn btn-sm" title="切换本机单机离线或家庭局域网服务器" @click="openServerModal">
            {{ isLocalServer ? '📱 本机离线' : '🌐 服务器' }}
          </button>
          <button v-if="!isMcp && !isNative" type="button" class="btn btn-sm desktop-only" @click="togglePhoneQr">
            📱 手机端
          </button>
          <button type="button" class="photo-btn" @click="app.photoModalOpen = true">
            📷 <span class="photo-btn-label">拍照讲解</span>
          </button>
        </div>
      </div>

      <!-- 手机扫码打开全站弹窗（仅桌面浏览器展示） -->
      <div v-if="showPhoneQr && homeQr" class="phone-qr-pop">
        <div class="phone-qr-head">
          <strong>📱 手机扫码打开 LearnEasy 手机端</strong>
          <button type="button" class="btn btn-sm" @click="showPhoneQr = false">关闭</button>
        </div>
        <div class="phone-qr-svg" v-html="homeQr.home_qr_svg"></div>
        <div class="muted" style="font-size:12px;word-break:break-all;margin-top:6px;">{{ homeQr.home_url }}</div>
      </div>

      <div class="context-bar">
        <div class="context-inner">
          <div class="ctx-group">
            <span class="ctx-label">学生</span>
            <select
              class="ctx-select"
              :value="app.activeStudentId"
              @change="onStudentChange"
            >
              <option v-for="s in app.students" :key="s.id" :value="s.id">
                {{ s.name }} {{ s.grade ? `(${s.grade})` : '' }}
              </option>
            </select>
          </div>

          <div v-if="!isSettingsRoute" class="ctx-group ctx-book-group">
            <span class="ctx-label">教材</span>
            <select
              v-if="app.visibleTextbooks.length > 0"
              class="ctx-select"
              style="flex: 1; min-width: 0;"
              :value="app.activeTextbookId"
              @change="onTextbookChange"
            >
              <option v-for="b in app.visibleTextbooks" :key="b.id" :value="b.id">
                {{ b.title }}（{{ b.subject }}{{ b.grade ? '·' + b.grade : '' }}）
              </option>
            </select>
            <button
              v-if="app.activeTextbookId && app.visibleTextbooks.length > 0"
              type="button"
              class="btn btn-sm ctx-preview-btn"
              title="预览当前教材原书"
              @click="openActiveBookPreview"
            >
              👁️ 预览原书
            </button>
            <RouterLink v-else to="/settings" class="ctx-empty-link">
              {{ app.activeStudentGrade && app.textbooks.length > 0 ? `暂无${app.activeStudentGrade}教材 → 去书架导入或改年级` : '未添加教材 → 去教材书架导入' }}
            </RouterLink>
          </div>
        </div>
      </div>
    </header>

    <main class="main-view">
      <RouterView />
    </main>

    <!-- 手机端 / Antigravity App Remote 窄屏底部 5 栏导航 -->
    <nav v-if="!isMobileRoute" class="mobile-bottom-nav no-print" aria-label="移动端主导航">
      <RouterLink to="/knowledge" class="m-nav-item" active-class="active">
        <span class="m-ico">📖</span>
        <span>知识点</span>
      </RouterLink>
      <RouterLink to="/breakthrough" class="m-nav-item" active-class="active">
        <span class="m-ico">🔥</span>
        <span>难点</span>
      </RouterLink>
      <RouterLink to="/exams" class="m-nav-item" active-class="active">
        <span class="m-ico">📝</span>
        <span>组卷</span>
      </RouterLink>
      <RouterLink to="/mistakes" class="m-nav-item" active-class="active">
        <span class="m-ico">
          🎯
          <span v-if="app.dueMistakeCount > 0" class="m-due-badge">{{ app.dueMistakeCount }}</span>
        </span>
        <span>错题</span>
      </RouterLink>
      <RouterLink to="/settings" class="m-nav-item" active-class="active">
        <span class="m-ico">⚙️</span>
        <span>设置</span>
      </RouterLink>
    </nav>

    <PhotoExplainModal v-if="!isMobileRoute && app.photoModalOpen" @close="app.photoModalOpen = false" />
    <TextbookPreviewModal
      v-if="app.previewTextbookId"
      :textbook-id="app.previewTextbookId"
      :initial-page="app.previewInitialPage"
      @close="app.closeTextbookPreview()"
    />

    <!-- 安卓 / 平板客户端服务器连接设置弹窗（支持方案 B 本机 Termux 离线与家庭局域网一键切换） -->
    <div v-if="serverModalOpen" class="srv-backdrop no-print" @click.self="closeServerModalIfConfigured">
      <div class="card srv-modal">
        <div class="card-header" style="margin-bottom:8px;">
          <h3 class="card-title">🌐 选择 LearnEasy 服务模式</h3>
          <button v-if="currentServerUrl" type="button" class="btn btn-sm" @click="serverModalOpen = false">关闭</button>
        </div>
        <div style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:10px;">
          <button type="button" class="btn btn-sm" :class="{ 'btn-primary': isLocalTermuxServerUrl(serverInput) }" :disabled="testingServer" @click="connectLocalTermux">
            📱 本机单机离线 (127.0.0.1:8765)
          </button>
          <button type="button" class="btn btn-sm" :class="{ 'btn-primary': !isLocalTermuxServerUrl(serverInput) }" :disabled="testingServer" @click="fillLanServerPreset">
            🏠 家庭电脑局域网
          </button>
        </div>
        <p class="muted" style="margin:0 0 10px;">
          出门无网可在 Termux 运行 <code>learneasy-start</code> 并选「本机单机离线」；在家可填电脑局域网地址（如 <code>http://192.168.1.10:8765</code>）。
        </p>
        <input
          v-model="serverInput"
          class="input"
          type="url"
          placeholder="http://127.0.0.1:8765 或 http://192.168.x.x:8765"
          @keyup.enter="saveAndConnectServer"
        />
        <div v-if="serverErr" class="alert alert-error" style="margin-top:8px;margin-bottom:0;">{{ serverErr }}</div>
        <div style="display:flex;gap:8px;justify-content:flex-end;margin-top:12px;">
          <button type="button" class="btn btn-primary" :disabled="testingServer" @click="saveAndConnectServer">
            {{ testingServer ? '正在测试连接...' : '连接并保存' }}
          </button>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue';
import { RouterLink, RouterView, useRoute, useRouter } from 'vue-router';
import {
  api,
  getLastLanServerUrl,
  getServerBaseUrl,
  isLocalTermuxServerUrl,
  isMcpAppMode,
  isNativeAppMode,
  LOCAL_TERMUX_SERVER_URL,
  setServerBaseUrl,
  testServerConnection,
} from '@/api/client';
import { ensureMcpConnected, setMcpTabListener } from '@/api/mcpBridge';
import { useAppStore } from '@/stores/app';
import PhotoExplainModal from '@/components/PhotoExplainModal.vue';
import TextbookPreviewModal from '@/components/TextbookPreviewModal.vue';

const route = useRoute();
const router = useRouter();
const app = useAppStore();

const isMcp = isMcpAppMode();
const isNative = isNativeAppMode();
const isMobileRoute = computed(() => Boolean(route.meta?.mobile));
const isSettingsRoute = computed(() => route.path === '/settings' || route.name === 'settings');
const showPhoneQr = ref(false);
const homeQr = ref<{ home_url: string; home_qr_svg: string } | null>(null);
const currentServerUrl = ref(getServerBaseUrl());
const isLocalServer = computed(() => isLocalTermuxServerUrl(currentServerUrl.value));
const serverModalOpen = ref(false);
const serverInput = ref(currentServerUrl.value || getLastLanServerUrl() || 'http://192.168.1.10:8765');
const serverErr = ref('');
const testingServer = ref(false);

function openServerModal() {
  serverInput.value = currentServerUrl.value || getLastLanServerUrl() || 'http://192.168.1.10:8765';
  serverErr.value = '';
  serverModalOpen.value = true;
}

function fillLanServerPreset() {
  serverInput.value = getLastLanServerUrl() || 'http://192.168.1.10:8765';
  serverErr.value = '';
}

async function connectLocalTermux() {
  serverInput.value = LOCAL_TERMUX_SERVER_URL;
  await saveAndConnectServer();
}

function closeServerModalIfConfigured() {
  if (currentServerUrl.value) serverModalOpen.value = false;
}

async function saveAndConnectServer() {
  testingServer.value = true;
  serverErr.value = '';
  try {
    const res = await testServerConnection(serverInput.value);
    if (!res.ok) {
      serverErr.value = res.error || '无法连接到该地址';
      return;
    }
    currentServerUrl.value = setServerBaseUrl(serverInput.value);
    serverModalOpen.value = false;
    await app.refreshAll();
  } finally {
    testingServer.value = false;
  }
}

if (isMcp) {
  setMcpTabListener((tab) => {
    if (tab === 'tasks') {
      void router.push({ path: '/settings', query: { tab: 'tasks' } });
      return;
    }
    const valid = ['knowledge', 'breakthrough', 'exams', 'mistakes', 'settings'];
    if (valid.includes(tab)) {
      void router.push(`/${tab}`);
    }
  });
}

onMounted(async () => {
  if (!isMobileRoute.value) {
    if (isMcp) {
      try {
        await ensureMcpConnected();
      } catch {
        // 兼容直接预览
      }
    }
    if (isNative && !currentServerUrl.value) {
      // 方案 B：优先静默探测本机 Termux 单机服务（127.0.0.1:8765），就绪即自动直连
      const localProbe = await testServerConnection(LOCAL_TERMUX_SERVER_URL, 1500);
      if (localProbe.ok) {
        currentServerUrl.value = setServerBaseUrl(LOCAL_TERMUX_SERVER_URL);
      } else {
        serverModalOpen.value = true;
        return;
      }
    }
    try {
      await app.refreshAll();
    } catch {
      if (isNative) {
        serverErr.value = '无法连接上次保存的服务器，请检查电脑端是否已启动或更新 IP 地址。';
        serverModalOpen.value = true;
      }
    }
  }
});

async function togglePhoneQr() {
  showPhoneQr.value = !showPhoneQr.value;
  if (showPhoneQr.value && !homeQr.value) {
    try {
      const ov = await api.getSettingsOverview();
      if (ov?.network?.home_qr_svg) {
        homeQr.value = { home_url: ov.network.home_url, home_qr_svg: ov.network.home_qr_svg };
      }
    } catch {
      // ignore
    }
  }
}

function onStudentChange(e: Event) {
  const val = (e.target as HTMLSelectElement).value;
  void app.selectStudent(val);
}

function onTextbookChange(e: Event) {
  const val = (e.target as HTMLSelectElement).value;
  void app.selectTextbook(val);
}

function openActiveBookPreview() {
  if (!app.activeTextbookId) return;
  const activeCh = app.chapters.find((c: any) => c.id === app.activeChapterId);
  app.openTextbookPreview(app.activeTextbookId, activeCh?.start_page || 1);
}
</script>

<style scoped>
.app-shell {
  min-height: 100vh;
  display: flex;
  flex-direction: column;
}
.topbar {
  background: var(--surface);
  border-bottom: 1px solid var(--border);
  position: sticky;
  top: 0;
  z-index: 150;
  padding-top: env(safe-area-inset-top, 0px);
}
.topbar-inner {
  max-width: 1320px;
  margin: 0 auto;
  padding: 10px 20px;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}
.brand-area {
  display: flex;
  align-items: center;
  gap: 9px;
}
.brand-logo {
  width: 32px;
  height: 32px;
  border-radius: 9px;
  background: linear-gradient(135deg, #4f46e5, #6366f1);
  color: #ffffff;
  font-weight: 800;
  font-size: 13px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}
.brand-title {
  font-size: 15.5px;
  font-weight: 800;
  color: var(--text);
  display: flex;
  align-items: center;
  gap: 5px;
}
.ver-pill {
  font-size: 10px;
  padding: 1px 6px;
  border-radius: 999px;
  background: var(--primary-soft);
  color: var(--primary);
}
.brand-sub {
  font-size: 11px;
  color: var(--text-muted);
}
.main-nav {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}
.nav-link {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 7px 12px;
  border-radius: 8px;
  font-size: 13.5px;
  font-weight: 600;
  color: var(--text-muted);
  transition: all 0.15s;
}
.nav-link:hover {
  background: var(--surface-soft);
  color: var(--text);
}
.nav-link.active {
  background: var(--primary-soft);
  color: var(--primary);
}
.due-dot {
  padding: 0 6px;
  min-width: 18px;
  height: 18px;
  border-radius: 999px;
  background: var(--danger);
  color: #ffffff;
  font-size: 11px;
  font-weight: 700;
  display: inline-flex;
  align-items: center;
  justify-content: center;
}
.topbar-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}
.photo-btn {
  padding: 7px 14px;
  border-radius: 999px;
  border: none;
  background: linear-gradient(135deg, #4f46e5, #0ea5e9);
  color: #ffffff;
  font-size: 13px;
  font-weight: 700;
  cursor: pointer;
  box-shadow: 0 2px 10px rgba(79, 70, 229, 0.25);
}
.phone-qr-pop {
  position: fixed;
  top: 60px;
  right: 24px;
  width: 260px;
  background: var(--surface);
  border: 1px solid var(--border-strong);
  border-radius: 14px;
  padding: 14px;
  box-shadow: var(--shadow-md);
  z-index: 260;
  text-align: center;
}
.phone-qr-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 10px;
  font-size: 12.5px;
}
.phone-qr-svg :deep(svg) {
  width: 180px;
  height: 180px;
  display: block;
  margin: 0 auto;
}
.context-bar {
  background: var(--surface-soft);
  border-top: 1px solid var(--border);
}
.context-inner {
  max-width: 1320px;
  margin: 0 auto;
  padding: 6px 20px;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 12px;
}
.ctx-group {
  display: flex;
  align-items: center;
  gap: 6px;
}
.ctx-book-group {
  flex: 1;
  min-width: 180px;
  max-width: 460px;
}
.ctx-label {
  font-size: 12px;
  font-weight: 600;
  color: var(--text-muted);
  white-space: nowrap;
}
.ctx-select {
  padding: 4px 8px;
  border-radius: 7px;
  border: 1px solid var(--border-strong);
  background: var(--surface);
  font-size: 12.5px;
  color: var(--text);
  max-width: 100%;
}
.ctx-empty-link {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--primary);
}
.ctx-preview-btn {
  padding: 4px 9px;
  font-size: 12px;
  white-space: nowrap;
  flex-shrink: 0;
}
.main-view {
  flex: 1;
}

/* 平板紧凑顶栏（768px - 1099px） */
@media (max-width: 1099px) and (min-width: 768px) {
  .topbar-inner {
    padding: 8px 14px;
    gap: 8px;
  }
  .brand-sub {
    display: none;
  }
  .nav-link {
    padding: 6px 9px;
    font-size: 13px;
  }
  .context-inner {
    padding: 6px 14px;
  }
}

.srv-backdrop {
  position: fixed;
  inset: 0;
  z-index: 320;
  background: rgba(15, 23, 42, 0.52);
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 16px;
}
.srv-modal {
  width: min(440px, 100%);
}

/* 移动端底部 5 栏 Tab（默认桌面与平板隐藏，< 768px 自动显示） */
.mobile-bottom-nav {
  display: none;
}

@media (max-width: 767px) {
  .desktop-only {
    display: none !important;
  }
  .topbar-inner {
    padding: 8px 12px;
  }
  .context-inner {
    padding: 6px 12px;
    gap: 8px;
  }
  .main-view {
    padding-bottom: 72px;
  }
  .mobile-bottom-nav {
    display: grid;
    grid-template-columns: repeat(5, 1fr);
    position: fixed;
    left: 0;
    right: 0;
    bottom: 0;
    z-index: 200;
    background: var(--surface);
    border-top: 1px solid var(--border);
    padding: 6px 4px calc(6px + env(safe-area-inset-bottom, 0px));
    box-shadow: 0 -4px 16px rgba(15, 23, 42, 0.06);
  }
  .m-nav-item {
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    gap: 2px;
    font-size: 11px;
    font-weight: 600;
    color: var(--text-muted);
    padding: 3px 0;
    border-radius: 8px;
  }
  .m-nav-item.active {
    color: var(--primary);
    background: var(--primary-soft);
  }
  .m-ico {
    position: relative;
    font-size: 17px;
    line-height: 1.1;
  }
  .m-due-badge {
    position: absolute;
    top: -4px;
    right: -11px;
    min-width: 15px;
    height: 15px;
    padding: 0 4px;
    border-radius: 999px;
    background: var(--danger);
    color: #fff;
    font-size: 10px;
    font-weight: 700;
    display: inline-flex;
    align-items: center;
    justify-content: center;
  }
}
</style>
