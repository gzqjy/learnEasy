<template>
  <div class="modal-backdrop" @paste="onPaste">
    <div class="modal-panel">
      <div class="modal-head">
        <div>
          <h2 class="modal-title">📷 AI 拍照讲解与整页批改</h2>
          <div class="muted">支持本地传图、Ctrl+V 粘贴截图、电脑摄像头，或手机扫码即拍直传</div>
        </div>
        <button type="button" class="btn btn-sm" @click="$emit('close')">关闭</button>
      </div>

      <div class="modal-body">
        <div v-if="errorMsg" class="alert alert-error">{{ errorMsg }}</div>
        <div v-if="successMsg" class="alert alert-success">{{ successMsg }}</div>

        <div class="mode-bar">
          <div class="seg">
            <button type="button" class="seg-btn" :class="{ active: mode === 'single' }" @click="mode = 'single'">
              单题精讲
            </button>
            <button type="button" class="seg-btn" :class="{ active: mode === 'page_grade' }" @click="mode = 'page_grade'">
              整页试卷批改判错
            </button>
          </div>

          <div v-if="mode === 'single'" class="seg">
            <button type="button" class="seg-btn" :class="{ active: explainStyle === 'socratic' }" @click="explainStyle = 'socratic'">
              启发式引导（先看提示）
            </button>
            <button type="button" class="seg-btn" :class="{ active: explainStyle === 'direct' }" @click="explainStyle = 'direct'">
              直接完整详解
            </button>
          </div>

          <button type="button" class="btn btn-sm" @click="initNewSession">新建拍题会话</button>
        </div>

        <div class="photo-grid">
          <!-- 左侧：图片采集区 + 手机扫码传图 -->
          <div class="photo-left">
            <div class="upload-actions">
              <label class="btn btn-primary btn-sm" style="cursor:pointer;">
                📸 拍照 / 选图
                <input type="file" accept="image/*" capture="environment" style="display:none;" @change="onFileChange" />
              </label>
              <label class="btn btn-sm" style="cursor:pointer;">
                🖼️ 从相册/文件选
                <input type="file" accept="image/*" style="display:none;" @change="onFileChange" />
              </label>
              <button type="button" class="btn btn-sm" @click="toggleCamera">
                {{ cameraActive ? '关闭摄像头' : '电脑摄像头' }}
              </button>
              <button
                v-if="session?.image_path"
                type="button"
                class="btn btn-success btn-sm"
                :disabled="analyzing"
                @click="runAnalyze"
              >
                {{ analyzing ? 'AI 识图讲解中...' : '重新 AI 讲解' }}
              </button>
            </div>

            <div v-if="cameraActive" class="camera-box">
              <video ref="videoEl" autoplay playsinline class="camera-video"></video>
              <button type="button" class="btn btn-primary btn-sm" @click="captureFromCamera">📸 立即拍摄</button>
            </div>

            <div v-if="session?.image_path" class="preview-box">
              <RemoteImage :src="session.image_path" alt="题目原图" img-class="preview-img" />
            </div>
            <div v-else class="drop-placeholder">
              <div>将题目截图按 <strong>Ctrl+V</strong> 粘贴到此处，或选择本地图片</div>
              <div class="muted" style="margin-top:6px;">也可以直接用下方二维码「手机扫码即拍直传」</div>
            </div>

            <!-- 手机扫码直传卡片 -->
            <div v-if="session?.mobile_snap_qr_svg" class="snap-qr-box">
              <div class="snap-qr-svg" v-html="session.mobile_snap_qr_svg"></div>
              <div class="snap-qr-info">
                <strong>📱 手机扫码即拍直传</strong>
                <div class="muted">同一 Wi-Fi 下手机扫码直接调用后置摄像头拍题，自动同步到本窗口并解析。</div>
                <div class="muted" style="font-size:11.5px;word-break:break-all;">{{ session.mobile_snap_url }}</div>
              </div>
            </div>
          </div>

          <!-- 右侧：讲解 / 批改结果 + 追问 + 入错题本 -->
          <div class="photo-right">
            <div v-if="analyzing" class="empty-state">
              <h3>正在调用视觉大模型识图分析...</h3>
              <p>请稍候几秒，系统正在识别题目公式与解题思路。</p>
            </div>

            <template v-else-if="session?.status === 'done' && session.result">
              <!-- 单题精讲模式 -->
              <div v-if="session.mode === 'single'" class="result-stack">
                <div class="res-card">
                  <div class="res-head">
                    <strong>识别题干</strong>
                    <span class="badge">{{ session.result.knowledge_point || '综合知识点' }}</span>
                  </div>
                  <MarkdownMath :content="session.result.recognized_stem_md" />
                </div>

                <!-- 启发式逐条提示 -->
                <div v-if="session.result.hints?.length" class="res-card hint-card">
                  <div class="res-head">
                    <strong>💡 启发式思路提示</strong>
                    <button
                      v-if="revealedHints < session.result.hints.length"
                      type="button"
                      class="btn btn-sm"
                      @click="revealedHints++"
                    >
                      再看一条提示 ({{ revealedHints }}/{{ session.result.hints.length }})
                    </button>
                  </div>
                  <div
                    v-for="(h, idx) in session.result.hints.slice(0, explainStyle === 'direct' ? session.result.hints.length : revealedHints)"
                    :key="idx"
                    class="hint-row"
                  >
                    <MarkdownMath :content="h" />
                  </div>
                </div>

                <!-- 完整答案与分步解析 -->
                <div class="res-card">
                  <div class="res-head">
                    <strong>📝 完整答案与分步讲解</strong>
                    <button
                      v-if="explainStyle === 'socratic' && !showFullSolution"
                      type="button"
                      class="btn btn-primary btn-sm"
                      @click="showFullSolution = true"
                    >
                      展开完整解析与答案
                    </button>
                  </div>
                  <template v-if="explainStyle === 'direct' || showFullSolution">
                    <div v-if="session.result.student_mistake_md" class="alert alert-error" style="margin-bottom:8px;">
                      <strong>错因诊断：</strong><MarkdownMath :content="session.result.student_mistake_md" />
                    </div>
                    <div class="ans-highlight">
                      <strong>标准答案：</strong>
                      <MarkdownMath :content="session.result.answer_md" />
                    </div>
                    <MarkdownMath :content="session.result.analysis_md" />
                    <div v-if="session.result.methods?.length" style="margin-top:10px;display:flex;flex-direction:column;gap:8px;">
                      <strong style="font-size:13.5px;color:var(--primary);">🔀 多种不同解题方法详细讲解</strong>
                      <div
                        v-for="(m, mi) in session.result.methods"
                        :key="mi"
                        style="background:#f8fafc;border:1px solid var(--border);border-left:3px solid var(--primary);border-radius:8px;padding:8px 10px;"
                      >
                        <div style="display:flex;justify-content:space-between;gap:6px;flex-wrap:wrap;margin-bottom:4px;">
                          <strong>{{ m.method_name || `方法 ${mi + 1}` }}</strong>
                          <span v-if="m.suitable_for" class="muted" style="font-size:11.5px;">{{ m.suitable_for }}</span>
                        </div>
                        <MarkdownMath :content="m.steps_md" />
                      </div>
                    </div>
                    <div v-if="session.result.key_takeaway_md" class="takeaway-box">
                      <strong>避坑口诀：</strong><MarkdownMath :content="session.result.key_takeaway_md" />
                    </div>
                  </template>
                  <div v-else class="muted">先按上方提示自己思考一下，想好后再点「展开完整解析与答案」核对！</div>
                </div>

                <!-- 一键收录错题本 -->
                <div class="mistake-bar">
                  <select v-model="singleErrorReason" class="select" style="max-width:150px;">
                    <option value="思路卡壳">思路卡壳</option>
                    <option value="概念不清">概念不清</option>
                    <option value="计算失误">计算失误</option>
                    <option value="审题偏差">审题偏差</option>
                    <option value="步骤遗漏">步骤遗漏</option>
                  </select>
                  <button type="button" class="btn btn-warn" :disabled="savingMistake" @click="saveSingleMistake">
                    {{ savingMistake ? '收录中...' : '⭐ 一键收录进错题本（保留原图）' }}
                  </button>
                </div>

                <!-- 多轮追问答疑 -->
                <div class="res-card">
                  <div class="res-head"><strong>💬 继续追问 AI 老师</strong></div>
                  <div class="chat-list" v-if="session.chat_history?.length">
                    <div v-for="(msg, i) in session.chat_history" :key="i" class="chat-bubble" :class="msg.role">
                      <div class="chat-role">{{ msg.role === 'user' ? '我的追问' : 'AI 老师' }}</div>
                      <MarkdownMath :content="msg.content" />
                    </div>
                  </div>
                  <div class="chat-input-row">
                    <input
                      v-model="chatInput"
                      class="input"
                      placeholder="例如：第二步为什么可以这样化简？"
                      @keyup.enter="sendFollowUp"
                    />
                    <button type="button" class="btn btn-primary btn-sm" :disabled="chatting" @click="sendFollowUp">
                      {{ chatting ? '回复中...' : '追问' }}
                    </button>
                  </div>
                </div>
              </div>

              <!-- 整页试卷批改判错模式 -->
              <div v-else class="result-stack">
                <div class="res-card">
                  <div class="res-head">
                    <strong>整页批改总结</strong>
                    <span class="badge badge-danger">
                      识别 {{ session.result.total_detected || (session.result.items || []).length }} 题 · 错题 {{ session.result.wrong_count ?? wrongPageCount }} 题
                    </span>
                  </div>
                  <MarkdownMath :content="session.result.page_summary" />
                </div>

                <div
                  v-for="(it, idx) in session.result.items || []"
                  :key="idx"
                  class="res-card"
                  :class="{ 'wrong-border': !it.is_correct }"
                >
                  <div class="res-head">
                    <label style="display:flex;align-items:center;gap:8px;cursor:pointer;">
                      <input type="checkbox" :value="idx" v-model="selectedPageIndices" />
                      <strong>{{ it.question_no || `第 ${idx + 1} 题` }}</strong>
                      <span class="badge" :class="it.is_correct ? 'badge-success' : 'badge-danger'">
                        {{ it.is_correct ? '正确' : `错误 · ${it.error_reason || '需巩固'}` }}
                      </span>
                      <span class="badge badge-neutral">{{ it.knowledge_point }}</span>
                    </label>
                  </div>
                  <MarkdownMath :content="it.recognized_stem_md" />
                  <div class="muted" style="margin-top:6px;">学生作答：{{ it.student_answer_md || '未识别' }}</div>
                  <div style="margin-top:4px;"><strong>正确答案：</strong><MarkdownMath :content="it.correct_answer_md" /></div>
                  <div v-if="it.analysis_md" style="margin-top:4px;"><MarkdownMath :content="it.analysis_md" /></div>
                </div>

                <div class="mistake-bar">
                  <button
                    type="button"
                    class="btn btn-primary"
                    :disabled="savingMistake || selectedPageIndices.length === 0"
                    @click="savePageMistakes"
                  >
                    {{ savingMistake ? '收录中...' : `批量收录选中的 ${selectedPageIndices.length} 道错题进错题本` }}
                  </button>
                </div>
              </div>
            </template>

            <div v-else class="empty-state">
              <h3>上传或用手机扫码拍下题目</h3>
              <p>选择「单题精讲」可启发式逐步辅导并追问；选择「整页试卷批改」可自动判错并批量加入错题本。</p>
            </div>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue';
import { api } from '@/api/client';
import { useAppStore } from '@/stores/app';
import MarkdownMath from '@/components/MarkdownMath.vue';
import RemoteImage from '@/components/RemoteImage.vue';

const emit = defineEmits<{ (e: 'close'): void }>();
const app = useAppStore();

const mode = ref<'single' | 'page_grade'>('single');
const explainStyle = ref<'socratic' | 'direct'>('socratic');
const session = ref<any | null>(null);
const analyzing = ref(false);
const errorMsg = ref('');
const successMsg = ref('');
const revealedHints = ref(1);
const showFullSolution = ref(false);
const singleErrorReason = ref('思路卡壳');
const selectedPageIndices = ref<number[]>([]);
const savingMistake = ref(false);
const chatInput = ref('');
const chatting = ref(false);

const cameraActive = ref(false);
const videoEl = ref<HTMLVideoElement | null>(null);
let mediaStream: MediaStream | null = null;
let pollTimer: number | null = null;

const wrongPageCount = computed(() => {
  const items = session.value?.result?.items || [];
  return items.filter((x: any) => !x.is_correct).length;
});

function syncDefaultSelectedIndices(sess: any) {
  if (sess?.mode === 'page_grade' && Array.isArray(sess?.result?.items)) {
    selectedPageIndices.value = sess.result.items
      .map((it: any, idx: number) => (!it.is_correct ? idx : -1))
      .filter((i: number) => i >= 0);
  }
}

async function initNewSession() {
  errorMsg.value = '';
  successMsg.value = '';
  revealedHints.value = 1;
  showFullSolution.value = false;
  try {
    const res = await api.createPhotoSession({
      student_id: app.activeStudentId,
      textbook_id: app.activeTextbookId || null,
      chapter_id: app.activeChapterId || null,
      mode: mode.value,
      explain_style: explainStyle.value,
    });
    session.value = res.session;
  } catch (e: any) {
    errorMsg.value = e.message;
  }
}

async function handleImageBlob(blob: Blob, filename: string) {
  errorMsg.value = '';
  successMsg.value = '';
  if (!session.value) await initNewSession();
  if (!session.value) return;
  try {
    const up = await api.uploadPhotoImage(session.value.id, blob, filename, mode.value, explainStyle.value);
    session.value = up.session;
    await runAnalyze();
  } catch (e: any) {
    errorMsg.value = e.message;
  }
}

function onFileChange(e: Event) {
  const files = (e.target as HTMLInputElement).files;
  if (files && files[0]) {
    void handleImageBlob(files[0], files[0].name);
  }
}

function onPaste(e: ClipboardEvent) {
  const items = e.clipboardData?.items;
  if (!items) return;
  for (const item of items) {
    if (item.type.startsWith('image/')) {
      const file = item.getAsFile();
      if (file) {
        void handleImageBlob(file, 'clipboard.png');
        break;
      }
    }
  }
}

async function toggleCamera() {
  if (cameraActive.value) {
    stopCamera();
    return;
  }
  try {
    mediaStream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: 'environment' } });
    cameraActive.value = true;
    setTimeout(() => {
      if (videoEl.value && mediaStream) videoEl.value.srcObject = mediaStream;
    }, 50);
  } catch {
    errorMsg.value = '无法访问摄像头，请检查浏览器权限或改用上传图片/手机扫码拍照';
  }
}

function stopCamera() {
  if (mediaStream) {
    mediaStream.getTracks().forEach((t) => t.stop());
    mediaStream = null;
  }
  cameraActive.value = false;
}

function captureFromCamera() {
  if (!videoEl.value) return;
  const canvas = document.createElement('canvas');
  canvas.width = videoEl.value.videoWidth || 1280;
  canvas.height = videoEl.value.videoHeight || 720;
  const ctx = canvas.getContext('2d');
  if (!ctx) return;
  ctx.drawImage(videoEl.value, 0, 0, canvas.width, canvas.height);
  canvas.toBlob((blob) => {
    stopCamera();
    if (blob) void handleImageBlob(blob, 'camera_snap.jpg');
  }, 'image/jpeg', 0.9);
}

async function runAnalyze() {
  if (!session.value) return;
  analyzing.value = true;
  errorMsg.value = '';
  revealedHints.value = 1;
  showFullSolution.value = false;
  try {
    const res = await api.analyzePhotoSession(session.value.id, {
      mode: mode.value,
      explain_style: explainStyle.value,
    });
    session.value = res.session;
    syncDefaultSelectedIndices(res.session);
  } catch (e: any) {
    errorMsg.value = e.message;
  } finally {
    analyzing.value = false;
  }
}

async function sendFollowUp() {
  if (!session.value || !chatInput.value.trim()) return;
  chatting.value = true;
  errorMsg.value = '';
  try {
    const res = await api.chatPhotoSession(session.value.id, chatInput.value.trim());
    session.value = res.session;
    chatInput.value = '';
  } catch (e: any) {
    errorMsg.value = e.message;
  } finally {
    chatting.value = false;
  }
}

async function saveSingleMistake() {
  if (!session.value) return;
  savingMistake.value = true;
  errorMsg.value = '';
  try {
    await api.savePhotoToMistakes(session.value.id, { error_reason: singleErrorReason.value });
    successMsg.value = '已收录进错题本，系统已自动纳入 FSRS 复习算法与知识点掌握度！';
    await app.refreshDueCount();
  } catch (e: any) {
    errorMsg.value = e.message;
  } finally {
    savingMistake.value = false;
  }
}

async function savePageMistakes() {
  if (!session.value) return;
  savingMistake.value = true;
  errorMsg.value = '';
  try {
    const res = await api.savePhotoToMistakes(session.value.id, { selected_indices: selectedPageIndices.value });
    successMsg.value = `成功批量收录 ${res.count} 道错题进错题本！`;
    await app.refreshDueCount();
  } catch (e: any) {
    errorMsg.value = e.message;
  } finally {
    savingMistake.value = false;
  }
}

onMounted(async () => {
  await initNewSession();
  // 轮询手机扫码传图状态
  pollTimer = window.setInterval(async () => {
    if (!session.value || session.value.status === 'done' || analyzing.value) return;
    try {
      const latest = await api.getPhotoSession(session.value.id);
      if (latest.session.image_path && latest.session.image_path !== session.value.image_path) {
        session.value = latest.session;
        syncDefaultSelectedIndices(latest.session);
      } else if (latest.session.status === 'done' && session.value.status !== 'done') {
        session.value = latest.session;
        syncDefaultSelectedIndices(latest.session);
      }
    } catch {
      // 忽略瞬时轮询错误
    }
  }, 2200);
});

onUnmounted(() => {
  stopCamera();
  if (pollTimer !== null) window.clearInterval(pollTimer);
});
</script>

<style scoped>
.modal-backdrop {
  position: fixed;
  inset: 0;
  background: rgba(15, 23, 42, 0.55);
  z-index: 300;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 20px;
}
.modal-panel {
  width: 100%;
  max-width: 1120px;
  max-height: 90vh;
  background: #ffffff;
  border-radius: 16px;
  box-shadow: 0 24px 60px rgba(15, 23, 42, 0.25);
  display: flex;
  flex-direction: column;
  overflow: hidden;
}
.modal-head {
  padding: 16px 22px;
  border-bottom: 1px solid var(--border);
  display: flex;
  justify-content: space-between;
  align-items: center;
}
.modal-title {
  margin: 0;
  font-size: 17px;
}
.modal-body {
  padding: 18px 22px;
  overflow-y: auto;
  flex: 1;
}
.mode-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
  margin-bottom: 16px;
}
.seg {
  display: inline-flex;
  background: #f1f5f9;
  padding: 3px;
  border-radius: 8px;
}
.seg-btn {
  border: none;
  background: transparent;
  padding: 6px 12px;
  border-radius: 6px;
  font-size: 12.5px;
  font-weight: 600;
  color: #475569;
  cursor: pointer;
}
.seg-btn.active {
  background: #ffffff;
  color: var(--primary);
  box-shadow: 0 1px 3px rgba(15, 23, 42, 0.08);
}
.photo-grid {
  display: grid;
  grid-template-columns: 380px 1fr;
  gap: 18px;
}
.upload-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 12px;
}
.preview-box {
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 8px;
  background: #f8fafc;
  text-align: center;
}
.preview-img {
  max-width: 100%;
  max-height: 300px;
  border-radius: 6px;
  object-fit: contain;
}
.drop-placeholder {
  border: 2px dashed var(--border-strong);
  border-radius: 10px;
  padding: 32px 18px;
  text-align: center;
  background: #f8fafc;
  font-size: 13.5px;
}
.camera-box {
  margin-bottom: 12px;
  text-align: center;
}
.camera-video {
  width: 100%;
  border-radius: 8px;
  margin-bottom: 8px;
  background: #000;
}
.snap-qr-box {
  margin-top: 14px;
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 12px;
  border: 1px solid #c7d2fe;
  background: #eef2ff;
  border-radius: 10px;
}
.snap-qr-svg :deep(svg) {
  width: 92px;
  height: 92px;
  display: block;
  background: #fff;
  padding: 4px;
  border-radius: 6px;
}
.snap-qr-info {
  font-size: 12.5px;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.result-stack {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.res-card {
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 12px 14px;
  background: #ffffff;
}
.wrong-border {
  border-color: #fca5a5;
  background: #fffafb;
}
.hint-card {
  background: #fffbeb;
  border-color: #fde68a;
}
.hint-row {
  padding: 6px 0;
  border-bottom: 1px dashed #fcd34d;
}
.hint-row:last-child {
  border-bottom: none;
}
.res-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  margin-bottom: 8px;
}
.ans-highlight {
  padding: 8px 10px;
  background: var(--success-soft);
  border-radius: 8px;
  margin-bottom: 8px;
}
.takeaway-box {
  margin-top: 8px;
  padding: 8px 10px;
  background: var(--primary-soft);
  border-radius: 8px;
}
.mistake-bar {
  display: flex;
  align-items: center;
  gap: 10px;
}
.chat-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin-bottom: 10px;
  max-height: 220px;
  overflow-y: auto;
}
.chat-bubble {
  padding: 8px 11px;
  border-radius: 8px;
  font-size: 13px;
}
.chat-bubble.user {
  background: var(--primary-soft);
}
.chat-bubble.assistant {
  background: #f8fafc;
  border: 1px solid var(--border);
}
.chat-role {
  font-size: 11px;
  font-weight: 700;
  color: var(--text-muted);
  margin-bottom: 2px;
}
.chat-input-row {
  display: flex;
  gap: 8px;
}
@media (max-width: 900px) {
  .modal-backdrop {
    padding: 0;
  }
  .modal-panel {
    max-width: 100%;
    max-height: 100dvh;
    height: 100dvh;
    border-radius: 0;
  }
  .modal-head {
    padding: 12px 14px;
  }
  .modal-body {
    padding: 12px 14px 28px;
  }
  .photo-grid {
    grid-template-columns: 1fr;
  }
}
</style>
