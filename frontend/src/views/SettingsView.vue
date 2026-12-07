<template>
  <div class="page-wrap">
    <div class="card">
      <div class="card-header">
        <div>
          <h2 class="card-title">⚙️ 系统设置</h2>
          <div class="muted">集中管理免费/付费 AI 引擎、教材书架、多学生档案以及局域网手机扫码设置</div>
        </div>
        <div class="tab-bar">
          <button type="button" class="btn btn-sm" :class="{ 'btn-primary': tab === 'ai' }" @click="switchTab('ai')">
            🤖 AI 引擎（默认免费 + Gemini/付费）
          </button>
          <button type="button" class="btn btn-sm" :class="{ 'btn-primary': tab === 'books' }" @click="switchTab('books')">
            📚 教材书架（{{ app.visibleTextbooks.length }}<span v-if="app.visibleTextbooks.length !== app.textbooks.length">/{{ app.textbooks.length }}</span>）
          </button>
          <button type="button" class="btn btn-sm" :class="{ 'btn-primary': tab === 'students' }" @click="switchTab('students')">
            👨‍👩‍👧 学生档案（{{ app.students.length }}）
          </button>
          <button type="button" class="btn btn-sm" :class="{ 'btn-primary': tab === 'network' }" @click="switchTab('network')">
            📱 局域网与二维码
          </button>
          <button type="button" class="btn btn-sm" :class="{ 'btn-primary': tab === 'tasks' }" @click="switchTab('tasks')">
            📋 后台任务<span v-if="app.activePipelineCount > 0" class="badge badge-warn" style="margin-left:4px;">{{ app.activePipelineCount }}</span>
          </button>
        </div>
      </div>

      <div v-if="errorMsg" class="alert alert-error">{{ errorMsg }}</div>
      <div v-if="toastMsg" class="alert alert-success">{{ toastMsg }}</div>

      <!-- ========== TAB 1: AI 引擎设置 ========== -->
      <div v-if="tab === 'ai' && aiState" class="tab-content">
        <div class="routing-box">
          <div class="routing-grid">
            <div>
              <label class="f-label">📝 常规文本（知识点梳理/追问 · 推荐轻量省流）</label>
              <select v-model="aiState.active_text_provider" class="select">
                <option v-for="p in aiState.providers" :key="p.id" :value="p.id">
                  {{ p.name }}{{ p.has_api_key || !p.requires_key ? '' : '（未填Key）' }}
                </option>
              </select>
              <div v-if="activeTextProvider" style="margin-top:6px;">
                <select
                  v-if="modelOptionsFor(activeTextProvider, 'text').length && !manualModelMode[activeTextProvider.id]"
                  v-model="activeTextProvider.text_model"
                  class="select"
                >
                  <option value="" disabled>选择文本模型</option>
                  <option v-for="m in modelOptionsFor(activeTextProvider, 'text')" :key="m" :value="m">{{ m }}</option>
                </select>
                <input v-else v-model="activeTextProvider.text_model" class="input" placeholder="输入或先拉取文本模型" />
              </div>
            </div>
            <div>
              <label class="f-label">👁️ 常规视觉（目录/扫描页 OCR · 推荐轻量省流）</label>
              <select v-model="aiState.active_vision_provider" class="select">
                <option v-for="p in visionCapableProviders" :key="p.id" :value="p.id">
                  {{ p.name }}{{ p.has_api_key || !p.requires_key ? '' : '（未填Key）' }}
                </option>
              </select>
              <div v-if="activeVisionProvider" style="margin-top:6px;">
                <select
                  v-if="modelOptionsFor(activeVisionProvider, 'vision').length && !manualModelMode[activeVisionProvider.id]"
                  v-model="activeVisionProvider.vision_model"
                  class="select"
                >
                  <option value="">同文本模型</option>
                  <option v-for="m in modelOptionsFor(activeVisionProvider, 'vision')" :key="m" :value="m">{{ m }}</option>
                </select>
                <input v-else v-model="activeVisionProvider.vision_model" class="input" placeholder="输入或先拉取视觉模型" />
              </div>
            </div>
            <div>
              <label class="f-label">🧠 强推理旗舰（难点 / 组卷 / 错题拍照解答 / 变式）</label>
              <select v-model="aiState.active_strong_provider" class="select">
                <option value="">跟随常规文本/视觉渠道</option>
                <option v-for="p in aiState.providers" :key="p.id" :value="p.id">
                  {{ p.name }}{{ p.has_api_key || !p.requires_key ? '' : '（未填Key）' }}
                </option>
              </select>
              <div v-if="effectiveStrongProvider" style="margin-top:6px;">
                <select
                  v-if="modelOptionsFor(effectiveStrongProvider, 'strong').length && !manualModelMode[effectiveStrongProvider.id]"
                  v-model="effectiveStrongProvider.strong_model"
                  class="select"
                >
                  <option value="">同该渠道常规模型</option>
                  <option v-for="m in modelOptionsFor(effectiveStrongProvider, 'strong')" :key="m" :value="m">{{ m }}</option>
                </select>
                <input v-else v-model="effectiveStrongProvider.strong_model" class="input" placeholder="如 gemini-3.8-flash / gemini-4-hydrogen" />
              </div>
            </div>
            <div>
              <label class="f-label">🛡️ 主渠道失败时自动回退渠道</label>
              <select v-model="aiState.fallback_provider" class="select">
                <option value="">不自动回退</option>
                <option v-for="p in aiState.providers" :key="p.id" :value="p.id">{{ p.name }}</option>
              </select>
              <div v-if="fallbackProviderObj" class="muted" style="font-size:11.5px;margin-top:6px;">
                回退文本：{{ fallbackProviderObj.text_model || '自动' }} · 视觉：{{ fallbackProviderObj.vision_model || fallbackProviderObj.text_model || '自动' }}
              </div>
            </div>
          </div>
          <div style="margin-top:12px;display:flex;flex-wrap:wrap;gap:10px;align-items:center;">
            <button type="button" class="btn btn-primary" :disabled="savingAi" @click="saveAi">
              {{ savingAi ? '保存中...' : '💾 保存 AI 配置与密钥' }}
            </button>
            <button type="button" class="btn" :disabled="refreshingAll" @click="refreshAllModels">
              {{ refreshingAll ? '正在通过 API 同步模型列表...' : '🔄 通过 API 刷新全部已配置模型' }}
            </button>
            <button type="button" class="btn" @click="detectOllama">🔍 探测本机免 Key Ollama</button>
            <span v-if="ollamaStatus" class="muted">{{ ollamaStatus }}</span>
          </div>
          <div v-if="aiUsage" class="usage-strip">
            <span>
              📊 <strong>Token 用量监控</strong>：今日 <strong>{{ fmtTok(aiUsage.today?.total_tokens) }}</strong>
              （{{ aiUsage.today?.calls || 0 }} 次，输入 {{ fmtTok(aiUsage.today?.prompt_tokens) }} / 输出 {{ fmtTok(aiUsage.today?.output_tokens) }} / 思考 {{ fmtTok(aiUsage.today?.thought_tokens) }}）
              · 累计 <strong>{{ fmtTok(aiUsage.total?.total_tokens) }}</strong>
            </span>
            <button type="button" class="btn btn-sm" style="padding:2px 8px;font-size:11.5px;" @click="resetUsage">清零统计</button>
          </div>
        </div>

        <!-- 离线小模型与教材自动蒸馏微调卡片 -->
        <div v-if="offlineStatus" class="p-card" style="margin-bottom:16px;border-color:#c7d2fe;">
          <div class="p-head" style="margin-bottom:8px;">
            <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
              <strong>🔌 离线小模型与教材自动微调</strong>
              <span class="badge" :class="offlineStatus.offline_mode_active ? 'badge-success' : 'badge-neutral'">
                {{ offlineStatus.offline_mode_active ? '100% 离线本地运行中' : '在线云端模式' }}
              </span>
              <span
                class="badge"
                :class="
                  offlineStatus.ollama?.reachable
                    ? 'badge-success'
                    : !offlineStatus.ollama?.selected && offlineStatus.ollama?.lifecycle?.binary_installed
                      ? 'badge-neutral'
                      : 'badge-warn'
                "
              >
                {{
                  offlineStatus.ollama?.reachable
                    ? `⚡ Ollama 按需运行中 (${offlineStatus.ollama.models?.length || 0} 模型)`
                    : !offlineStatus.ollama?.selected && offlineStatus.ollama?.lifecycle?.binary_installed
                      ? '💤 Ollama 已按需关闭（未选用省内存）'
                      : offlineStatus.ollama?.lifecycle?.binary_installed === false
                        ? 'Ollama 未安装'
                        : 'Ollama 未启动'
                }}
              </span>
              <span class="badge" :class="offlineStatus.offline_ocr?.available ? 'badge-success' : 'badge-neutral'">
                离线 OCR：{{ offlineStatus.offline_ocr?.available ? 'RapidOCR 就绪' : '未装' }}
              </span>
              <span class="badge badge-primary">
                参数化插图引擎：{{ offlineStatus.parametric_diagrams?.count || 8 }} 类学科图就绪
              </span>
            </div>
            <div style="display:flex;gap:8px;flex-wrap:wrap;">
              <button type="button" class="btn btn-sm" :class="offlineStatus.offline_mode_active ? '' : 'btn-primary'" :disabled="offlineBusy" @click="toggleOfflineMode">
                {{ offlineBusy ? '切换中...' : offlineStatus.offline_mode_active ? '切回在线云端模式' : '⚡ 一键切换 100% 离线模式' }}
              </button>
              <button type="button" class="btn btn-sm" :disabled="offlineBusy" @click="exportOfflineTraining">
                {{ offlineBusy ? '蒸馏打包中...' : '🧠 蒸馏教材语料并导出 LoRA 微调包' }}
              </button>
              <button
                v-if="offlineStatus.last_export?.zip_exists"
                type="button"
                class="btn btn-sm btn-success"
                @click="downloadOfflineZip"
              >
                ⬇️ 下载微调包 ({{ offlineStatus.last_export.total_samples }} 条样本)
              </button>
            </div>
          </div>
          <div class="muted" style="font-size:12.5px;display:flex;flex-wrap:wrap;gap:12px;">
            <span>📚 可蒸馏样本：约 <strong>{{ offlineStatus.corpus?.estimated_samples || 0 }}</strong> 条（教材 {{ offlineStatus.corpus?.textbooks || 0 }} 本 · 知识点 {{ offlineStatus.corpus?.knowledge_guides || 0 }} · 难点 {{ offlineStatus.corpus?.breakthrough_guides || 0 }} · 试卷 {{ offlineStatus.corpus?.exams || 0 }} · 已核验插图 {{ offlineStatus.corpus?.verified_svgs || 0 }}）</span>
            <span>⚡ 按需启停：任一角色选择本机 Ollama 自动开启，切回云端自动关闭省内存（支持电脑 &amp; 安卓 Termux 方案 B）。</span>
            <span>💻 {{ offlineStatus.hardware?.recommendation }}</span>
          </div>
        </div>

        <h3 class="group-h">🎁 免费 AI 默认预设（免费官方额度 / 本机免 Key）</h3>
        <div class="provider-grid">
          <div v-for="p in freeProviders" :key="p.id" class="p-card free-card">
            <div class="p-head">
              <div>
                <strong>{{ p.name }}</strong>
                <span class="badge badge-success" style="margin-left:6px;">{{ p.badge }}</span>
              </div>
              <a v-if="p.signup_url" :href="p.signup_url" target="_blank" style="font-size:12px;">获取免费 Key ↗</a>
            </div>
            <div class="muted" style="margin-bottom:8px;">{{ p.description }}</div>
            <div class="p-fields">
              <div>
                <label class="f-label">API Base URL（协议：{{ p.protocol }}）</label>
                <input v-model="p.base_url" class="input" />
              </div>
              <div class="grid-3">
                <div>
                  <label class="f-label">
                    常规文本
                    <span v-if="p.discovered_models?.length" class="muted">({{ p.discovered_models.length }})</span>
                  </label>
                  <select v-if="modelOptionsFor(p, 'text').length && !manualModelMode[p.id]" v-model="p.text_model" class="select">
                    <option value="" disabled>选择文本模型</option>
                    <option v-for="m in modelOptionsFor(p, 'text')" :key="m" :value="m">{{ m }}</option>
                  </select>
                  <input v-else v-model="p.text_model" class="input" placeholder="点「拉取模型」获取" />
                </div>
                <div>
                  <label class="f-label">
                    常规视觉
                    <span v-if="p.discovered_vision_models?.length" class="muted">({{ p.discovered_vision_models.length }})</span>
                  </label>
                  <select v-if="modelOptionsFor(p, 'vision').length && !manualModelMode[p.id]" v-model="p.vision_model" class="select">
                    <option value="">同文本模型</option>
                    <option v-for="m in modelOptionsFor(p, 'vision')" :key="m" :value="m">{{ m }}</option>
                  </select>
                  <input v-else v-model="p.vision_model" class="input" placeholder="留空同文本" />
                </div>
                <div>
                  <label class="f-label">强推理（难点/组卷/错题）</label>
                  <select v-if="modelOptionsFor(p, 'strong').length && !manualModelMode[p.id]" v-model="p.strong_model" class="select">
                    <option value="">同文本模型</option>
                    <option v-for="m in modelOptionsFor(p, 'strong')" :key="m" :value="m">{{ m }}</option>
                  </select>
                  <input v-else v-model="p.strong_model" class="input" placeholder="留空同文本" />
                </div>
              </div>
              <div v-if="p.requires_key">
                <label class="f-label">
                  API Key（存 0600 本地密钥库）
                  <span v-if="p.has_api_key" class="badge badge-success">已配置 {{ p.masked_api_key }}</span>
                </label>
                <input
                  v-model="apiKeyInputs[p.id]"
                  type="password"
                  class="input"
                  :placeholder="p.has_api_key ? '留空保持已保存密钥，输入新密钥将覆盖' : '粘贴免费 API Key'"
                />
              </div>
              <div class="p-foot">
                <button
                  type="button"
                  class="btn btn-sm"
                  :class="{ 'btn-primary': aiState.active_text_provider === p.id }"
                  @click="setRoleProvider('text', p.id)"
                >
                  {{ aiState.active_text_provider === p.id ? '✓ 文本主力' : '设为文本' }}
                </button>
                <button
                  v-if="p.supports_vision"
                  type="button"
                  class="btn btn-sm"
                  :class="{ 'btn-primary': aiState.active_vision_provider === p.id }"
                  @click="setRoleProvider('vision', p.id)"
                >
                  {{ aiState.active_vision_provider === p.id ? '✓ 视觉主力' : '设为视觉' }}
                </button>
                <button
                  type="button"
                  class="btn btn-sm"
                  :class="{ 'btn-primary': aiState.active_strong_provider === p.id }"
                  @click="setRoleProvider('strong', p.id)"
                >
                  {{ aiState.active_strong_provider === p.id ? '✓ 强推理主力' : '设为强推理' }}
                </button>
                <button type="button" class="btn btn-sm" :disabled="fetchingModelsId === p.id" @click="fetchModels(p)">
                  {{ fetchingModelsId === p.id ? '拉取中...' : '🔄 拉取模型' }}
                </button>
                <button type="button" class="btn btn-sm" :disabled="testingId === p.id" @click="testProvider(p.id)">
                  {{ testingId === p.id ? '测通中...' : '⚡ 测通' }}
                </button>
                <button
                  v-if="p.discovered_models?.length"
                  type="button"
                  class="btn btn-sm"
                  @click="manualModelMode[p.id] = !manualModelMode[p.id]"
                >
                  {{ manualModelMode[p.id] ? '切回下拉' : '手动填写' }}
                </button>
                <span v-if="testResults[p.id]" :style="{ color: testResults[p.id].ok ? 'var(--success)' : 'var(--danger)', fontSize: '12px' }">
                  {{ testResults[p.id].ok ? `✓ 通畅 · ${testResults[p.id].model} (${testResults[p.id].latency_ms}ms)` : `✗ ${testResults[p.id].error}` }}
                </span>
              </div>
            </div>
          </div>
        </div>

        <h3 class="group-h" style="margin-top:20px;">💎 Gemini 及其他主流付费 / 自定义 AI</h3>
        <div class="provider-grid">
          <div v-for="p in paidProviders" :key="p.id" class="p-card">
            <div class="p-head">
              <div>
                <strong>{{ p.name }}</strong>
                <span class="badge" style="margin-left:6px;">{{ p.badge }}</span>
              </div>
              <a v-if="p.signup_url" :href="p.signup_url" target="_blank" style="font-size:12px;">控制台 ↗</a>
            </div>
            <div class="muted" style="margin-bottom:8px;">{{ p.description }}</div>
            <div class="p-fields">
              <div class="grid-2">
                <div>
                  <label class="f-label">API Base URL</label>
                  <input v-model="p.base_url" class="input" />
                </div>
                <div>
                  <label class="f-label">协议类型</label>
                  <select v-model="p.protocol" class="select">
                    <option value="openai">OpenAI 兼容</option>
                    <option value="gemini">Google Gemini 原生</option>
                    <option value="vertex">Google Cloud Vertex AI</option>
                  </select>
                </div>
              </div>
              <div class="grid-3">
                <div>
                  <label class="f-label">
                    常规文本
                    <span v-if="p.discovered_models?.length" class="muted">({{ p.discovered_models.length }})</span>
                  </label>
                  <select v-if="modelOptionsFor(p, 'text').length && !manualModelMode[p.id]" v-model="p.text_model" class="select">
                    <option value="" disabled>请选择模型</option>
                    <option v-for="m in modelOptionsFor(p, 'text')" :key="m" :value="m">{{ m }}</option>
                  </select>
                  <input v-else v-model="p.text_model" class="input" placeholder="点「拉取模型」获取" />
                </div>
                <div>
                  <label class="f-label">常规视觉</label>
                  <select v-if="modelOptionsFor(p, 'vision').length && !manualModelMode[p.id]" v-model="p.vision_model" class="select">
                    <option value="">同文本模型</option>
                    <option v-for="m in modelOptionsFor(p, 'vision')" :key="m" :value="m">{{ m }}</option>
                  </select>
                  <input v-else v-model="p.vision_model" class="input" placeholder="留空同文本" />
                </div>
                <div>
                  <label class="f-label">强推理（难点/组卷/错题）</label>
                  <select v-if="modelOptionsFor(p, 'strong').length && !manualModelMode[p.id]" v-model="p.strong_model" class="select">
                    <option value="">同文本模型</option>
                    <option v-for="m in modelOptionsFor(p, 'strong')" :key="m" :value="m">{{ m }}</option>
                  </select>
                  <input v-else v-model="p.strong_model" class="input" placeholder="如 gemini-3.8-flash" />
                </div>
              </div>
              <div>
                <label class="f-label">
                  {{ p.protocol === 'vertex' ? 'Vertex AI API Key / Service Account JSON' : 'API Key' }}
                  <span v-if="p.has_api_key" class="badge badge-success">已配置 {{ p.masked_api_key }}</span>
                </label>
                <textarea
                  v-if="p.protocol === 'vertex'"
                  v-model="apiKeyInputs[p.id]"
                  rows="2"
                  class="textarea"
                  :placeholder="p.has_api_key ? '留空保持不变；粘贴新 Vertex AI API Key 或 GCP Service Account JSON 全文将覆盖' : '粘贴 Vertex AI API Key（AQ.../AIza...）或完整 Service Account JSON（也可填本机 .json 路径）'"
                ></textarea>
                <input
                  v-else
                  v-model="apiKeyInputs[p.id]"
                  type="password"
                  class="input"
                  :placeholder="p.has_api_key ? '留空保持不变' : '粘贴 API Key'"
                />
              </div>
              <div class="p-foot">
                <button
                  type="button"
                  class="btn btn-sm"
                  :class="{ 'btn-primary': aiState.active_text_provider === p.id }"
                  @click="setRoleProvider('text', p.id)"
                >
                  {{ aiState.active_text_provider === p.id ? '✓ 文本主力' : '设为文本' }}
                </button>
                <button
                  v-if="p.supports_vision"
                  type="button"
                  class="btn btn-sm"
                  :class="{ 'btn-primary': aiState.active_vision_provider === p.id }"
                  @click="setRoleProvider('vision', p.id)"
                >
                  {{ aiState.active_vision_provider === p.id ? '✓ 视觉主力' : '设为视觉' }}
                </button>
                <button
                  type="button"
                  class="btn btn-sm"
                  :class="{ 'btn-primary': aiState.active_strong_provider === p.id }"
                  @click="setRoleProvider('strong', p.id)"
                >
                  {{ aiState.active_strong_provider === p.id ? '✓ 强推理主力' : '设为强推理' }}
                </button>
                <button type="button" class="btn btn-sm" :disabled="fetchingModelsId === p.id" @click="fetchModels(p)">
                  {{ fetchingModelsId === p.id ? '拉取中...' : '🔄 拉取模型' }}
                </button>
                <button type="button" class="btn btn-sm" :disabled="testingId === p.id" @click="testProvider(p.id)">
                  {{ testingId === p.id ? '测通中...' : '⚡ 测通' }}
                </button>
                <button
                  v-if="p.discovered_models?.length"
                  type="button"
                  class="btn btn-sm"
                  @click="manualModelMode[p.id] = !manualModelMode[p.id]"
                >
                  {{ manualModelMode[p.id] ? '切回下拉' : '手动填写' }}
                </button>
                <span v-if="testResults[p.id]" :style="{ color: testResults[p.id].ok ? 'var(--success)' : 'var(--danger)', fontSize: '12px' }">
                  {{ testResults[p.id].ok ? `✓ 通畅 · ${testResults[p.id].model} (${testResults[p.id].latency_ms}ms)` : `✗ ${testResults[p.id].error}` }}
                </span>
              </div>
            </div>
          </div>
        </div>
      </div>

      <!-- ========== TAB 2: 教材书架 ========== -->
      <div v-if="tab === 'books'" class="tab-content">
        <div class="books-import-grid" style="margin-bottom:18px;">
          <!-- 通道 A: 本地 PDF 导入 -->
          <div class="p-card">
            <h3 class="card-title" style="margin-bottom:6px;">📤 通道一：本地上传 PDF 教材（全国通用）</h3>
            <div class="muted" style="margin-bottom:8px;font-size:12px;">
              同名或同年级/学科/册次/版本再次上传时，自动覆盖更新新版 PDF 并差异同步知识点（保留未变页缓存与学习进度）。
            </div>
            <div class="p-fields">
              <input v-model="uploadForm.title" class="input" placeholder="教材名称（留空自动取文件名）" />
              <div class="grid-3">
                <select v-model="uploadForm.stage" class="select">
                  <option value="primary">小学</option>
                  <option value="junior">初中</option>
                  <option value="senior">高中</option>
                </select>
                <input v-model="uploadForm.grade" list="grade-presets" class="input" placeholder="年级如 一年级" />
                <input v-model="uploadForm.subject" class="input" placeholder="学科如 数学" />
              </div>
              <div class="grid-2">
                <input v-model="uploadForm.term" class="input" placeholder="册次如 上册" />
                <input v-model="uploadForm.publisher" list="publisher-presets" class="input" placeholder="版本如 人教版 / 苏教版" />
              </div>
              <datalist id="grade-presets">
                <option value="一年级" /><option value="二年级" /><option value="三年级" />
                <option value="四年级" /><option value="五年级" /><option value="六年级" />
                <option value="七年级" /><option value="八年级" /><option value="九年级" />
                <option value="高一" /><option value="高二" /><option value="高三" />
              </datalist>
              <datalist id="publisher-presets">
                <option value="人教版" /><option value="统编版" /><option value="苏教版" />
                <option value="北师大版" /><option value="沪教版" /><option value="外研社版" />
                <option value="译林版" /><option value="北京版" /><option value="青岛版" />
                <option value="冀教版" /><option value="教科版" /><option value="鲁教版" />
                <option value="浙教版" /><option value="粤教版" /><option value="湘教版" />
                <option value="华东师大版" /><option value="西南大学版" /><option value="苏科版" />
              </datalist>
              <input type="file" accept="application/pdf" @change="onSelectPdf" />
              <button type="button" class="btn btn-primary" :disabled="uploadingPdf || !selectedPdfFile" @click="uploadPdf">
                {{ uploadingPdf ? '正在入库并识别目录...' : '上传并加入教材书架' }}
              </button>
            </div>
          </div>

          <!-- 通道 B: 国家智慧教育平台同步 -->
          <div class="p-card">
            <h3 class="card-title" style="margin-bottom:10px;">🌐 通道二：国家中小学智慧教育平台同步</h3>
            <div class="muted" style="margin-bottom:8px;">
              支持按学段、年级、学科与教材版本（人教版、苏教版、北师大版、统编版、沪教版等）精准筛选并直接下载入库。
            </div>
            <div style="display:flex;flex-wrap:wrap;gap:8px;margin-bottom:10px;align-items:center;">
              <span class="badge" :class="zxxHasCreds ? 'badge-success' : 'badge-warn'">
                {{ zxxHasCreds ? '✓ 平台已登录' : '未登录平台' }}
              </span>
              <button type="button" class="btn btn-primary btn-sm" :disabled="zxxLoginRunning" @click="startZxxLogin">
                {{ isElectron ? '🚀 一键打开官方登录窗口（应用内）' : '🚀 一键打开 Chrome 登录（主机桌面）' }}
              </button>
              <button v-if="zxxLoginRunning" type="button" class="btn btn-sm" @click="cancelZxxLogin">
                ✖ 取消登录
              </button>
              <button type="button" class="btn btn-sm" @click="showManualZxx = !showManualZxx">
                {{ showManualZxx ? '收起远程粘贴凭据' : '🔑 远程/手机端手动粘贴凭据' }}
              </button>
              <button type="button" class="btn btn-sm" :disabled="syncingZxx" @click="syncZxx">
                {{ syncingZxx ? '同步目录中...' : '🔄 同步公开目录' }}
              </button>
            </div>
            <div v-if="showManualZxx" class="manual-zxx-box">
              <div class="muted" style="margin-bottom:6px;">
                远程使用无法看到远端桌面 Chrome 时：在自己浏览器登录
                <a href="https://basic.smartedu.cn/tchMaterial" target="_blank">国家中小学智慧教育平台 ↗</a>，
                按 F12 在 Console 执行 <code>copy(localStorage.getItem('ND_UC_AUTH'))</code> 后粘贴到下方（也支持直接粘贴 Cookie 或 X-ND-AUTH）：
              </div>
              <textarea
                v-model="zxxPasteRaw"
                class="textarea"
                rows="3"
                placeholder='粘贴 ND_UC_AUTH JSON（含 access_token 与 mac_key）、X-ND-AUTH 或 Cookie'
              ></textarea>
              <div style="margin-top:6px;display:flex;gap:8px;">
                <button type="button" class="btn btn-primary btn-sm" :disabled="savingZxxCreds" @click="saveManualZxx">
                  {{ savingZxxCreds ? '保存中...' : '解析并保存至 0600 密钥库' }}
                </button>
              </div>
            </div>
            <div v-if="zxxLoginMsg" class="muted" style="margin-bottom:8px;">{{ zxxLoginMsg }}</div>

            <!-- 多维联动筛选：学段 / 年级 / 学科 / 版本 / 册次 -->
            <div class="zxx-filter-grid">
              <select v-model="zxxFilters.stage" class="select" aria-label="筛选学段" @change="onZxxStageChange">
                <option value="">全部学段</option>
                <option v-for="s in zxxFilterOptions.stages" :key="s.value" :value="s.value">
                  {{ s.label }} ({{ s.count }})
                </option>
              </select>
              <select v-model="zxxFilters.grade" class="select" aria-label="筛选年级" @change="onZxxGradeChange">
                <option value="">全部年级</option>
                <option v-for="g in zxxFilterOptions.grades" :key="g.value" :value="g.value">
                  {{ g.label }} ({{ g.count }})
                </option>
              </select>
              <select v-model="zxxFilters.subject" class="select" aria-label="筛选学科" @change="onZxxSubjectChange">
                <option value="">全部学科</option>
                <option v-for="sub in zxxFilterOptions.subjects" :key="sub.value" :value="sub.value">
                  {{ sub.label }} ({{ sub.count }})
                </option>
              </select>
              <select v-model="zxxFilters.publisher" class="select" aria-label="筛选教材版本" @change="onZxxPublisherChange">
                <option value="">全部版本（人教/苏教等）</option>
                <option v-for="pub in zxxFilterOptions.publishers" :key="pub.value" :value="pub.value">
                  {{ pub.label }} ({{ pub.count }})
                </option>
              </select>
              <select v-model="zxxFilters.term" class="select" aria-label="筛选册次" @change="searchZxx(true)">
                <option value="">全部册次</option>
                <option v-for="t in zxxFilterOptions.terms" :key="t.value" :value="t.value">
                  {{ t.label }} ({{ t.count }})
                </option>
              </select>
            </div>

            <!-- 常用教材版本一键快选标签 -->
            <div v-if="quickPublishers.length" class="pub-chips">
              <span class="pub-chip-label">版本快选：</span>
              <button
                type="button"
                class="pub-chip"
                :class="{ active: !zxxFilters.publisher }"
                @click="pickPublisher('')"
              >
                全部
              </button>
              <button
                v-for="pub in quickPublishers"
                :key="pub.value"
                type="button"
                class="pub-chip"
                :class="{ active: zxxFilters.publisher === pub.value }"
                @click="pickPublisher(pub.value)"
              >
                {{ pub.label }} <span class="pub-cnt">{{ pub.count }}</span>
              </button>
            </div>

            <div style="display:flex;gap:6px;margin-bottom:8px;">
              <input
                v-model="zxxKeyword"
                class="input"
                placeholder="支持空格多词检索，如 人教 一年级 数学 / 苏教 数学"
                @keyup.enter="searchZxx(true)"
              />
              <button type="button" class="btn btn-primary btn-sm" :disabled="searchingZxx" @click="searchZxx(true)">
                {{ searchingZxx ? '检索中...' : '搜索' }}
              </button>
              <button type="button" class="btn btn-sm" @click="resetZxxFilters">重置</button>
            </div>

            <div class="zxx-status-bar muted">
              <span v-if="zxxFilterOptions.total_cached > 0">
                目录共 {{ zxxFilterOptions.total_cached }} 本 · 匹配 <strong>{{ zxxTotal }}</strong> 本（已显示 {{ zxxResults.length }} 本）
              </span>
              <span v-else>
                本地尚未缓存平台目录，请先点击上方「🔄 同步公开目录」。
              </span>
            </div>

            <div v-if="zxxResults.length" class="zxx-list">
              <div v-for="item in zxxResults" :key="item.content_id" class="zxx-row">
                <div style="min-width:0;flex:1;">
                  <div style="font-size:13px;font-weight:600;line-height:1.4;">{{ item.title }}</div>
                  <div class="zxx-meta-tags">
                    <span v-if="item.publisher" class="zxx-tag zxx-tag-pub">{{ item.publisher }}</span>
                    <span v-if="item.grade" class="zxx-tag">{{ item.grade }}{{ item.term ? ' · ' + item.term : '' }}</span>
                    <span v-else-if="item.term" class="zxx-tag">{{ item.term }}</span>
                    <span v-if="item.subject" class="zxx-tag zxx-tag-sub">{{ item.subject }}</span>
                    <span v-if="item.stage === 'special'" class="zxx-tag">特殊教育</span>
                  </div>
                </div>
                <div style="display:flex;align-items:center;gap:6px;flex-shrink:0;">
                  <template v-if="importedZxxBookMap.get(item.content_id)">
                    <span class="badge badge-success">已入库</span>
                    <button
                      type="button"
                      class="btn btn-sm"
                      @click="app.openTextbookPreview(importedZxxBookMap.get(item.content_id)!, 1)"
                    >
                      👁️ 预览
                    </button>
                  </template>
                  <template v-else>
                    <a
                      v-if="!isMcp && item.preview_url"
                      :href="item.preview_url"
                      target="_blank"
                      rel="noopener"
                      class="btn btn-sm"
                      title="在智慧教育平台官方页面预览"
                    >
                      官方预览 ↗
                    </a>
                    <button
                      type="button"
                      class="btn btn-primary btn-sm"
                      :disabled="downloadingZxx === item.content_id"
                      @click="downloadZxx(item.content_id)"
                    >
                      {{ downloadingZxx === item.content_id ? '下载中...' : '下载入库' }}
                    </button>
                  </template>
                </div>
              </div>
              <div v-if="zxxResults.length < zxxTotal" style="text-align:center;padding:6px 0;">
                <button type="button" class="btn btn-sm" :disabled="searchingZxx" @click="loadMoreZxx">
                  {{ searchingZxx ? '加载中...' : `加载更多（剩余 ${zxxTotal - zxxResults.length} 本）` }}
                </button>
              </div>
            </div>
            <div v-else-if="zxxFilterOptions.total_cached > 0 && !searchingZxx" class="muted" style="padding:12px 4px;text-align:center;">
              当前筛选条件下暂无匹配教材，可放宽版本/学科条件或点「重置」。
            </div>
          </div>
        </div>

        <!-- 已入库教材列表与全自动流水线开关 -->
        <div class="shelf-head-row">
          <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
            <h3 class="group-h" style="margin:0;">📖 我的教材书架</h3>
            <span v-if="app.activeStudentGrade && !showAllGrades" class="badge badge-success">
              仅显示 {{ app.activeStudentGrade }}（{{ shelfBooks.length }} 本）
            </span>
            <label v-if="app.activeStudentGrade && app.textbooks.length > 0" style="display:inline-flex;align-items:center;gap:4px;font-size:12px;cursor:pointer;">
              <input v-model="showAllGrades" type="checkbox" />
              <span>显示全部年级（{{ app.textbooks.length }}）</span>
            </label>
          </div>
          <div style="display:flex;flex-wrap:wrap;align-items:center;gap:8px;">
            <button
              v-if="shelfBooks.length > 0"
              type="button"
              class="btn btn-primary btn-sm"
              :disabled="batchGenerating"
              @click="runAllShelfBooks"
            >
              {{ batchGenerating ? '排队中...' : `🚀 整体生成当前书架（${shelfBooks.length}本）` }}
            </button>
            <label style="display:inline-flex;align-items:center;gap:4px;font-size:12px;font-weight:600;">
              <span>⚡ 并发</span>
              <select
                class="select"
                style="width:auto;padding:3px 6px;font-size:12px;"
                :value="app.pipelineConcurrency"
                @change="onConcurrencyChange"
              >
                <option :value="1">1 (串行)</option>
                <option :value="2">2 线程</option>
                <option :value="4">4 线程 (推荐)</option>
                <option :value="6">6 线程</option>
                <option :value="8">8 线程</option>
              </select>
            </label>
            <label class="auto-pipe-toggle">
              <input
                type="checkbox"
                :checked="app.autoPipelineEnabled"
                @change="onToggleAutoPipeline"
              />
              <span>✨ 书架更新自动生成（目录 → 知识点 → 难点；组卷保持单独点击）</span>
            </label>
          </div>
        </div>
        <div v-if="shelfBooks.length === 0" class="empty-state">
          <p v-if="app.activeStudentGrade && app.textbooks.length > 0">
            当前学生「{{ app.activeStudent?.name }}」为 <strong>{{ app.activeStudentGrade }}</strong>，书架中暂无该年级教材（其他年级共 {{ app.textbooks.length }} 本已自动隐藏）。
          </p>
          <p v-else>书架为空，请通过上方上传本地 PDF 或同步智慧教育平台教材。</p>
          <div v-if="app.activeStudentGrade && app.textbooks.length > 0" style="display:flex;gap:8px;justify-content:center;margin-top:8px;">
            <button type="button" class="btn btn-sm" @click="showAllGrades = true">查看全部年级教材</button>
            <button type="button" class="btn btn-primary btn-sm" @click="tab = 'students'">修改学生年级</button>
          </div>
        </div>
        <div class="book-grid">
          <div v-for="b in shelfBooks" :key="b.id" class="p-card">
            <div class="p-head">
              <strong>{{ b.title }}</strong>
              <span class="badge badge-neutral">{{ b.page_count }} 页</span>
            </div>
            <div class="muted" style="margin-bottom:8px;">
              {{ b.subject }} · {{ b.grade || '全年级' }} {{ b.term }} · {{ b.publisher || '通用版' }}
              · 共 {{ bookCoverage(b.id).unit_count || b.chapter_count }} 章节（{{ bookCoverage(b.id).top_unit_count || 0 }} 章 + {{ bookCoverage(b.id).section_count || 0 }} 节）
            </div>

            <!-- 全书覆盖度胶囊 -->
            <div class="cov-row">
              <span class="cov-pill" :class="{ ok: bookCoverage(b.id).toc_ready }">
                {{ bookCoverage(b.id).toc_ready ? '✓ 目录就绪' : '待自动识目录' }}
              </span>
              <span v-if="bookCoverage(b.id).pending_diff_sync" class="cov-pill" style="background:rgba(245,158,11,.15);color:#b45309;">
                新版已更新 · 待差异同步
              </span>
              <span class="cov-pill" :class="{ ok: bookCoverage(b.id).unit_count > 0 && bookCoverage(b.id).parsed_unit_count >= bookCoverage(b.id).unit_count }">
                解析 {{ bookCoverage(b.id).parsed_unit_count }}/{{ bookCoverage(b.id).unit_count }}
              </span>
              <span class="cov-pill" :class="{ ok: bookCoverage(b.id).unit_count > 0 && bookCoverage(b.id).knowledge_unit_count >= bookCoverage(b.id).unit_count }">
                知识点 {{ bookCoverage(b.id).knowledge_unit_count }}/{{ bookCoverage(b.id).unit_count }}
              </span>
              <span class="cov-pill" :class="{ ok: bookCoverage(b.id).unit_count > 0 && bookCoverage(b.id).breakthrough_unit_count >= bookCoverage(b.id).unit_count }">
                难点 {{ bookCoverage(b.id).breakthrough_unit_count }}/{{ bookCoverage(b.id).unit_count }}
              </span>
            </div>

            <!-- 后台流水线实时进度 -->
            <div v-if="bookJob(b.id)" class="book-job-box" :class="'job-' + bookJob(b.id).status">
              <div class="book-job-head">
                <span class="badge" :class="jobBadgeClass(bookJob(b.id).status)">
                  {{ jobStatusText(bookJob(b.id).status) }}
                </span>
                <span class="book-job-step">{{ bookJob(b.id).current_step }}</span>
              </div>
              <div v-if="bookJob(b.id).total_units > 0 || isJobActive(b.id)" class="book-job-bar">
                <div class="pb-track">
                  <div
                    class="pb-fill"
                    :class="{ active: isJobActive(b.id), warn: bookJob(b.id).status === 'partial_failed' || bookJob(b.id).status === 'interrupted', danger: bookJob(b.id).status === 'failed' }"
                    :style="{ width: `${bookJob(b.id).progress_percent || 0}%` }"
                  ></div>
                </div>
                <span class="muted" style="font-size:11.5px;white-space:nowrap;">
                  {{ bookJob(b.id).completed_units }}/{{ bookJob(b.id).total_units }} ({{ bookJob(b.id).progress_percent || 0 }}%)
                </span>
              </div>
              <div v-if="bookJob(b.id).error_message && !isJobActive(b.id)" class="book-job-err">
                {{ bookJob(b.id).error_message }}
              </div>
            </div>

            <div style="display:flex;flex-wrap:wrap;gap:6px;margin-top:8px;">
              <button type="button" class="btn btn-primary btn-sm" @click="app.selectTextbook(b.id); toastMsg = `已切换当前教材为《${b.title}》`">
                设为当前学习教材
              </button>
              <button type="button" class="btn btn-sm" @click="app.openTextbookPreview(b.id, 1)">
                👁️ 预览教材
              </button>
              <button
                v-if="isJobActive(b.id)"
                type="button"
                class="btn btn-sm"
                :disabled="busyBookId === b.id"
                @click="cancelBookPipeline(b.id)"
              >
                ⏹ 取消任务
              </button>
              <button
                v-else-if="bookJob(b.id) && (bookJob(b.id).status === 'partial_failed' || bookJob(b.id).status === 'failed')"
                type="button"
                class="btn btn-primary btn-sm"
                :disabled="busyBookId === b.id"
                @click="runBookPipeline(b.id, 'retry_failed')"
              >
                🔁 重试失败项
              </button>
              <button
                v-else-if="bookJob(b.id) && (bookJob(b.id).status === 'interrupted' || bookJob(b.id).status === 'cancelled')"
                type="button"
                class="btn btn-primary btn-sm"
                :disabled="busyBookId === b.id"
                @click="runBookPipeline(b.id, 'incremental')"
              >
                ▶️ 继续补跑
              </button>
              <button
                v-else-if="bookCoverage(b.id).pending_diff_sync"
                type="button"
                class="btn btn-primary btn-sm"
                :disabled="busyBookId === b.id"
                @click="runBookPipeline(b.id, 'sync_diff')"
              >
                🔄 同步新版差异
              </button>
              <button
                v-else-if="needsBackfill(b.id)"
                type="button"
                class="btn btn-primary btn-sm"
                :disabled="busyBookId === b.id"
                @click="runBookPipeline(b.id, 'incremental')"
              >
                {{ bookCoverage(b.id).has_any_generated ? '✨ 增补缺失章节（含小节）' : '🚀 首次全量生成（含章+节）' }}
              </button>
              <button type="button" class="btn btn-danger btn-sm" @click="removeBook(b.id)">删除</button>
            </div>
          </div>
        </div>
      </div>

      <!-- ========== TAB 3: 学生档案 ========== -->
      <div v-if="tab === 'students'" class="tab-content">
        <div class="p-card" style="margin-bottom:16px;max-width:680px;">
          <h3 class="card-title" style="margin-bottom:10px;">➕ 新增学生档案</h3>
          <div class="grid-3">
            <input v-model="newStudent.name" class="input" placeholder="姓名或昵称，如 小明" />
            <select v-model="newStudent.stage" class="select">
              <option value="primary">小学</option>
              <option value="junior">初中</option>
              <option value="senior">高中</option>
            </select>
            <select v-model="newStudent.grade" class="select">
              <option value="">不限年级（显示全部书）</option>
              <option v-for="g in GRADE_OPTIONS" :key="g" :value="g">{{ g }}</option>
            </select>
          </div>
          <button type="button" class="btn btn-primary btn-sm" style="margin-top:10px;" @click="addStudent">创建档案</button>
        </div>

        <div class="book-grid">
          <div v-for="s in app.students" :key="s.id" class="p-card">
            <div class="p-head">
              <div style="display:flex;align-items:center;gap:8px;">
                <span class="avatar-dot" :style="{ background: s.avatar_color }">{{ s.name.slice(0, 1) }}</span>
                <strong>{{ s.name }}</strong>
                <span class="badge">{{ s.grade || '全年级' }}</span>
              </div>
              <span v-if="s.id === app.activeStudentId" class="badge badge-success">当前使用中</span>
            </div>
            <div style="display:flex;gap:6px;align-items:center;margin-top:8px;">
              <select
                class="select"
                style="flex:1;padding:4px 8px;font-size:12.5px;"
                :value="studentGradeDrafts[s.id] ?? s.grade ?? ''"
                @change="studentGradeDrafts[s.id] = ($event.target as HTMLSelectElement).value"
              >
                <option value="">不限年级（显示全部书）</option>
                <option v-for="g in GRADE_OPTIONS" :key="g" :value="g">{{ g }}</option>
              </select>
              <button
                type="button"
                class="btn btn-sm"
                :disabled="savingStudentId === s.id"
                @click="saveStudentGrade(s)"
              >
                {{ savingStudentId === s.id ? '保存中...' : '保存年级' }}
              </button>
            </div>
            <div style="margin-top:10px;display:flex;gap:8px;">
              <button v-if="s.id !== app.activeStudentId" type="button" class="btn btn-primary btn-sm" @click="app.selectStudent(s.id)">
                切换为此学生
              </button>
              <button v-if="app.students.length > 1" type="button" class="btn btn-danger btn-sm" @click="removeStudent(s.id)">
                删除
              </button>
            </div>
          </div>
        </div>
      </div>

      <!-- ========== TAB 4: 局域网与二维码 ========== -->
      <div v-if="tab === 'network' && netState" class="tab-content" style="max-width:680px;">
        <div class="p-card p-fields">
          <div>
            <label class="f-label">📱 手机扫码打开完整 LearnEasy 手机端（同一 Wi-Fi）</label>
            <div v-if="netState.home_qr_svg" class="home-qr-card">
              <div class="home-qr-svg" v-html="netState.home_qr_svg"></div>
              <div class="muted" style="font-size:12.5px;word-break:break-all;">
                <strong>{{ netState.home_url }}</strong>
                <div style="margin-top:4px;">支持底部 5 栏手机端导航；若在户外远程使用，可直接通过 <strong>Antigravity App Remote</strong> 打开本系统的 LearnEasy 插件面板！</div>
              </div>
            </div>
          </div>
          <div>
            <label class="f-label">自动探测到的本机局域网 IP</label>
            <div class="alert alert-info" style="margin:4px 0 0;">
              当前手机扫码局域网基址：<strong>{{ netState.resolved_mobile_base_url }}</strong>（自动探测 IP：{{ netState.lan_ip }}，监听 {{ netState.host }}:{{ netState.port }}）
            </div>
          </div>
          <div>
            <label class="f-label">自定义手机扫码访问前缀（选填：配置公网域名或内网穿透地址，留空自动用局域网 IP）</label>
            <input v-model="netState.public_base_url" class="input" placeholder="例如 https://study.yourdomain.com" />
          </div>
          <div>
            <label class="f-label">试卷默认二维码模式</label>
            <select v-model="netState.default_qr_mode" class="select">
              <option value="lan_web">局域网手机解析页（支持公式排版与手机标错同步）</option>
              <option value="offline_text">纯离线简明答案码（断网可用）</option>
              <option value="both">双码并行</option>
            </select>
          </div>
          <div>
            <label class="f-label">本机离线 PDF 渲染引擎</label>
            <span class="badge" :class="pdfEngineBadge.ok ? 'badge-success' : 'badge-warn'">
              {{ pdfEngineBadge.label }}
            </span>
          </div>
          <div>
            <button type="button" class="btn btn-primary" @click="saveNetwork">保存局域网与二维码设置</button>
          </div>
        </div>
      </div>

      <!-- ========== TAB 5: 三维度后台任务中心 ========== -->
      <div v-if="tab === 'tasks'" class="tab-content">
        <TaskCenterPanel />
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, onUnmounted, reactive, ref, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { api, downloadPdfGet, isMcpAppMode } from '@/api/client';
import { useAppStore } from '@/stores/app';
import TaskCenterPanel from '@/components/TaskCenterPanel.vue';
import {
  formatPdfEngineBadge,
  isElectronDesktop,
  startUnifiedZxxLogin,
  type ZxxLoginController,
} from '@/utils/desktopBridge';

const route = useRoute();
const router = useRouter();
const app = useAppStore();
const isMcp = isMcpAppMode();
const isElectron = computed(() => isElectronDesktop());
const tab = ref<'ai' | 'books' | 'students' | 'network' | 'tasks'>('ai');

function switchTab(next: 'ai' | 'books' | 'students' | 'network' | 'tasks') {
  tab.value = next;
  if (route.query.tab !== next) {
    void router.replace({ path: '/settings', query: { ...route.query, tab: next } });
  }
}
const aiState = ref<any | null>(null);
const aiUsage = ref<any | null>(null);
const netState = ref<any | null>(null);
const toolsState = ref<any | null>(null);
const pdfEngineBadge = computed(() => formatPdfEngineBadge(toolsState.value));
const zxxLoginRunning = ref(false);
let activeZxxLoginCtrl: ZxxLoginController | null = null;
const showAllGrades = ref(false);
const GRADE_OPTIONS = ['一年级', '二年级', '三年级', '四年级', '五年级', '六年级', '七年级', '八年级', '九年级', '高一', '高二', '高三'];
const studentGradeDrafts = reactive<Record<string, string>>({});
const savingStudentId = ref('');
const zxxHasCreds = ref(false);
const zxxLoginMsg = ref('');
const showManualZxx = ref(false);
const zxxPasteRaw = ref('');
const savingZxxCreds = ref(false);

const apiKeyInputs = reactive<Record<string, string>>({});
const testResults = reactive<Record<string, any>>({});
const testingId = ref('');
const fetchingModelsId = ref('');
const refreshingAll = ref(false);
const manualModelMode = reactive<Record<string, boolean>>({});
const savingAi = ref(false);
const ollamaStatus = ref('');
const offlineStatus = ref<any | null>(null);
const offlineBusy = ref(false);

const errorMsg = ref('');
const toastMsg = ref('');

// 教材上传与智慧平台
const uploadForm = reactive({ title: '', stage: 'junior', grade: '', term: '', subject: '数学', publisher: '' });
const selectedPdfFile = ref<File | null>(null);
const uploadingPdf = ref(false);
const busyBookId = ref('');
const batchGenerating = ref(false);
const syncingZxx = ref(false);
const searchingZxx = ref(false);
const zxxKeyword = ref('');
const zxxResults = ref<any[]>([]);
const zxxTotal = ref(0);
const zxxOffset = ref(0);
const zxxPageSize = 120;
const downloadingZxx = ref('');
const zxxFilters = reactive({
  stage: '',
  grade: '',
  subject: '',
  publisher: '',
  term: '',
});
const zxxFilterOptions = reactive<{
  total_cached: number;
  stages: Array<{ value: string; label: string; count: number }>;
  grades: Array<{ value: string; label: string; count: number }>;
  subjects: Array<{ value: string; label: string; count: number }>;
  publishers: Array<{ value: string; label: string; count: number }>;
  terms: Array<{ value: string; label: string; count: number }>;
}>({
  total_cached: 0,
  stages: [],
  grades: [],
  subjects: [],
  publishers: [],
  terms: [],
});
const zxxLoadedOnce = ref(false);
const quickPublishers = computed(() => zxxFilterOptions.publishers.slice(0, 12));
const importedZxxBookMap = computed(() => {
  const m = new Map<string, string>();
  for (const b of app.textbooks || []) {
    if (b.zxx_content_id) m.set(b.zxx_content_id, b.id);
  }
  return m;
});

// 学生档案
const newStudent = reactive({ name: '', stage: 'junior', grade: '' });

const shelfBooks = computed(() =>
  showAllGrades.value || !app.activeStudentGrade ? app.textbooks : app.visibleTextbooks
);
const freeProviders = computed(() => (aiState.value?.providers || []).filter((p: any) => p.tier !== 'paid'));
const paidProviders = computed(() => (aiState.value?.providers || []).filter((p: any) => p.tier === 'paid'));
const visionCapableProviders = computed(() =>
  (aiState.value?.providers || []).filter((p: any) => p.supports_vision !== false)
);
const activeTextProvider = computed(
  () => (aiState.value?.providers || []).find((p: any) => p.id === aiState.value?.active_text_provider) || null
);
const activeVisionProvider = computed(
  () => (aiState.value?.providers || []).find((p: any) => p.id === aiState.value?.active_vision_provider) || null
);
const effectiveStrongProvider = computed(() => {
  const pid = aiState.value?.active_strong_provider || aiState.value?.active_text_provider;
  return (aiState.value?.providers || []).find((p: any) => p.id === pid) || null;
});
const fallbackProviderObj = computed(
  () => (aiState.value?.providers || []).find((p: any) => p.id === aiState.value?.fallback_provider) || null
);

function fmtTok(n: number | undefined): string {
  const v = Number(n || 0);
  if (v >= 1_000_000) return `${(v / 1_000_000).toFixed(2)}M`;
  if (v >= 1_000) return `${(v / 1_000).toFixed(1)}K`;
  return String(v);
}

async function loadOverview() {
  try {
    const ov = await api.getSettingsOverview();
    aiState.value = ov.ai;
    aiUsage.value = ov.ai_usage || null;
    netState.value = ov.network;
    toolsState.value = ov.tools;
    zxxHasCreds.value = ov.zxx?.has_credentials || false;
  } catch (e: any) {
    errorMsg.value = e.message;
  }
}

async function resetUsage() {
  try {
    aiUsage.value = await api.resetAiUsage();
    toastMsg.value = '本地 Token 用量统计已清零！';
  } catch (e: any) {
    errorMsg.value = e.message;
  }
}

function setRoleProvider(role: 'text' | 'vision' | 'strong', providerId: string) {
  if (!aiState.value) return;
  if (role === 'text') {
    aiState.value.active_text_provider = providerId;
    toastMsg.value = '已指定常规文本渠道，请点击上方「保存 AI 配置与密钥」生效！';
  } else if (role === 'vision') {
    aiState.value.active_vision_provider = providerId;
    toastMsg.value = '已指定常规视觉渠道，请点击上方「保存 AI 配置与密钥」生效！';
  } else {
    aiState.value.active_strong_provider = providerId;
    toastMsg.value = '已指定强推理旗舰渠道（用于难点/组卷/错题拍照解答），请点击「保存」生效！';
  }
}

async function saveAi() {
  if (!aiState.value) return;
  savingAi.value = true;
  errorMsg.value = '';
  toastMsg.value = '';
  try {
    const providersPayload = aiState.value.providers.map((p: any) => ({
      id: p.id,
      name: p.name,
      protocol: p.protocol,
      base_url: p.base_url,
      text_model: p.text_model,
      vision_model: p.vision_model,
      strong_model: p.strong_model || '',
      enabled: p.enabled,
      api_key: apiKeyInputs[p.id] || undefined,
    }));
    const saved = await api.saveAiSettings({
      active_text_provider: aiState.value.active_text_provider,
      active_vision_provider: aiState.value.active_vision_provider,
      active_strong_provider: aiState.value.active_strong_provider || '',
      fallback_provider: aiState.value.fallback_provider,
      providers: providersPayload,
    });
    aiState.value = saved;
    Object.keys(apiKeyInputs).forEach((k) => delete apiKeyInputs[k]);
    await loadOfflineStatus();
    const lc = saved?.ollama_lifecycle;
    if (lc?.action === 'started') {
      toastMsg.value = 'AI 配置已保存，检测到选用 Ollama，已自动开启本机服务！';
    } else if (lc?.action === 'stopped') {
      toastMsg.value = 'AI 配置已保存，未选用 Ollama，已自动关闭本机服务释放内存！';
    } else if (lc?.action === 'binary_missing') {
      toastMsg.value = 'AI 配置已保存（本机尚未安装 Ollama，请先安装后使用本地模型）。';
    } else {
      toastMsg.value = 'AI 引擎分层配置与本地 0600 密钥已保存！';
    }
  } catch (e: any) {
    errorMsg.value = e.message;
  } finally {
    savingAi.value = false;
  }
}

function modelOptionsFor(p: any, kind: 'text' | 'vision' | 'strong' = 'text'): string[] {
  const base =
    kind === 'vision'
      ? Array.isArray(p.discovered_vision_models) && p.discovered_vision_models.length
        ? p.discovered_vision_models
        : p.discovered_models
      : p.discovered_models;
  const list: string[] = Array.isArray(base) ? [...base] : [];
  const currentVal = kind === 'vision' ? p.vision_model : kind === 'strong' ? p.strong_model : p.text_model;
  if (currentVal && !list.includes(currentVal)) {
    list.unshift(currentVal);
  }
  return list;
}

async function refreshAllModels() {
  refreshingAll.value = true;
  errorMsg.value = '';
  try {
    const res = await api.refreshAllAiModels();
    if (res.ai) aiState.value = res.ai;
    const okCount = (res.refreshed || []).filter((r: any) => r.ok && r.count > 0).length;
    if (okCount > 0) {
      toastMsg.value = `已通过 API 实时刷新 ${okCount} 个已配置 AI 渠道的模型列表`;
    }
  } catch (e: any) {
    errorMsg.value = e.message;
  } finally {
    refreshingAll.value = false;
  }
}

async function fetchModels(p: any) {
  fetchingModelsId.value = p.id;
  errorMsg.value = '';
  toastMsg.value = '';
  if (apiKeyInputs[p.id]) {
    await saveAi();
  }
  try {
    const res = await api.listAiProviderModels(p.id, {
      base_url: p.base_url,
      protocol: p.protocol,
      api_key: apiKeyInputs[p.id] || undefined,
      persist: true,
    });
    if (res.ok && Array.isArray(res.models) && res.models.length > 0) {
      p.discovered_models = res.models;
      p.discovered_vision_models = Array.isArray(res.vision_models) ? res.vision_models : res.models;
      manualModelMode[p.id] = false;
      if (res.selected_text_model) p.text_model = res.selected_text_model;
      if (res.selected_vision_model && p.supports_vision) p.vision_model = res.selected_vision_model;
      if (res.selected_strong_model) p.strong_model = res.selected_strong_model;
      toastMsg.value = `已获取 ${p.name} 文本 ${res.models.length} 个 / 视觉 ${p.discovered_vision_models.length} 个可用模型`;
    } else {
      errorMsg.value = res.error || '未能从接口拉取到可用模型列表';
    }
  } catch (e: any) {
    errorMsg.value = e.message;
  } finally {
    fetchingModelsId.value = '';
  }
}

async function testProvider(pid: string) {
  testingId.value = pid;
  // 测试前先自动保存最新模型名称、接口地址与密钥，确保测试的正是界面当前值
  await saveAi();
  try {
    const res = await api.testAiProvider(pid);
    testResults[pid] = res;
    if (res.ok) {
      await loadOverview();
  await loadOfflineStatus();
    }
  } catch (e: any) {
    testResults[pid] = { ok: false, error: e.message };
  } finally {
    testingId.value = '';
  }
}

async function loadOfflineStatus() {
  try {
    offlineStatus.value = await api.getOfflineStatus();
  } catch {
    // ignore
  }
}

async function toggleOfflineMode() {
  if (!offlineStatus.value) return;
  offlineBusy.value = true;
  errorMsg.value = '';
  toastMsg.value = '';
  try {
    const next = !offlineStatus.value.offline_mode_active;
    offlineStatus.value = await api.toggleOfflineMode({ enabled: next });
    await loadOverview();
    toastMsg.value = next
      ? '已切换至 100% 离线本地模型模式，并自动开启本机 Ollama。'
      : '已恢复在线云端 AI 路由配置，并自动关闭本机 Ollama 释放内存。';
  } catch (e: any) {
    errorMsg.value = e.message;
  } finally {
    offlineBusy.value = false;
  }
}

async function exportOfflineTraining() {
  offlineBusy.value = true;
  errorMsg.value = '';
  toastMsg.value = '';
  try {
    const res = await api.exportOfflineTrainingKit();
    await loadOfflineStatus();
    toastMsg.value = `已从教材与已核验数据蒸馏 ${res.export?.total_samples || 0} 条 SFT 训练样本，并生成 Mac MLX / NVIDIA Unsloth / Colab 免费云训练包！`;
  } catch (e: any) {
    errorMsg.value = e.message;
  } finally {
    offlineBusy.value = false;
  }
}

async function downloadOfflineZip() {
  try {
    const fname = offlineStatus.value?.last_export?.zip_name || 'learneasy_offline_model_kit.zip';
    await downloadPdfGet('/api/settings/offline/training-zip', fname);
  } catch (e: any) {
    errorMsg.value = e.message;
  }
}

async function detectOllama() {
  const ollama = aiState.value?.providers?.find((p: any) => p.id === 'ollama_local');
  const res = await api.detectOllama(ollama?.base_url || 'http://127.0.0.1:11434');
  if (res.available) {
    ollamaStatus.value = `✓ 在线：检测到 ${res.models.join(', ') || '0 个模型'}`;
    if (ollama && res.models.length > 0) {
      ollama.discovered_models = res.models;
      if (!ollama.text_model) ollama.text_model = res.models[0];
    }
  } else {
    ollamaStatus.value = `未检测到本机 Ollama（${res.message}）`;
  }
}

function onSelectPdf(e: Event) {
  selectedPdfFile.value = (e.target as HTMLInputElement).files?.[0] || null;
}

async function uploadPdf() {
  if (!selectedPdfFile.value) return;
  uploadingPdf.value = true;
  errorMsg.value = '';
  toastMsg.value = '';
  try {
    const fd = new FormData();
    fd.append('file', selectedPdfFile.value);
    fd.append('title', uploadForm.title);
    fd.append('stage', uploadForm.stage);
    fd.append('grade', uploadForm.grade);
    fd.append('term', uploadForm.term);
    fd.append('subject', uploadForm.subject);
    fd.append('publisher', uploadForm.publisher);
    if (app.activeStudentId) {
      fd.append('student_id', app.activeStudentId);
    }
    const created = await api.uploadTextbook(fd);
    await app.refreshAll();
    await app.selectTextbook(created.id);
    uploadForm.title = '';
    selectedPdfFile.value = null;
    if (created.book_updated) {
      toastMsg.value = created.pipeline_job
        ? `检测到已有教材，已自动更新《${created.title}》新版 PDF（变动 ${created.changed_pages || 0} 页），后台正在自动差异同步新增与删减知识点！`
        : `检测到已有教材，已自动更新《${created.title}》新版 PDF（变动 ${created.changed_pages || 0} 页）；因已关闭自动生成，可随时点击「整体生成」或「同步新版差异」完成同步。`;
    } else {
      toastMsg.value = created.pipeline_job
        ? `教材《${created.title}》已入库，后台正在自动质检目录并逐单元生成知识点与难点！`
        : `教材《${created.title}》已入库并设为当前学习教材！`;
    }
  } catch (e: any) {
    errorMsg.value = e.message;
  } finally {
    uploadingPdf.value = false;
  }
}

function bookJob(bookId: string) {
  return app.pipelineJobsByBook[bookId] || null;
}

function bookCoverage(bookId: string) {
  return (
    app.pipelineCoverageByBook[bookId] || {
      unit_count: 0,
      top_unit_count: 0,
      section_count: 0,
      parsed_unit_count: 0,
      knowledge_unit_count: 0,
      breakthrough_unit_count: 0,
      has_any_generated: 0,
      toc_ready: 0,
      pending_diff_sync: 0,
    }
  );
}

function isJobActive(bookId: string): boolean {
  const st = bookJob(bookId)?.status;
  return st === 'queued' || st === 'running';
}

function needsBackfill(bookId: string): boolean {
  const c = bookCoverage(bookId);
  if (c.pending_diff_sync) return true;
  if (!c.toc_ready || c.unit_count === 0) return true;
  return (
    c.parsed_unit_count < c.unit_count ||
    c.knowledge_unit_count < c.unit_count ||
    c.breakthrough_unit_count < c.unit_count
  );
}

function jobStatusText(status: string): string {
  const map: Record<string, string> = {
    queued: '排队中',
    running: '后台生成中',
    completed: '已完成',
    partial_failed: '部分失败',
    failed: '执行失败',
    interrupted: '已中断',
    cancelled: '已取消',
  };
  return map[status] || status;
}

function jobBadgeClass(status: string): string {
  if (status === 'completed') return 'badge-success';
  if (status === 'failed') return 'badge-danger';
  if (status === 'partial_failed' || status === 'interrupted') return 'badge-warn';
  return 'badge-neutral';
}

async function onToggleAutoPipeline(e: Event) {
  const checked = (e.target as HTMLInputElement).checked;
  errorMsg.value = '';
  try {
    await app.toggleAutoPipeline(checked);
    toastMsg.value = checked
      ? '已开启「教材更新自动执行全流程」（目录识别 → 多线程解析 → 知识点 & 难点并行）'
      : '已关闭自动全流程（入库后可随时手动点「一键补跑全流程」）';
  } catch (err: any) {
    errorMsg.value = err.message;
  }
}

async function onConcurrencyChange(e: Event) {
  const val = Number((e.target as HTMLSelectElement).value || 4);
  errorMsg.value = '';
  try {
    await app.setPipelineConcurrency(val);
    toastMsg.value = `已切换书架并发线程数为 ${val}（运行中任务即时生效）`;
  } catch (err: any) {
    errorMsg.value = err.message;
  }
}

async function runAllShelfBooks() {
  batchGenerating.value = true;
  errorMsg.value = '';
  toastMsg.value = '';
  try {
    const ids = shelfBooks.value.map((b: any) => b.id);
    const res = await app.triggerAllTextbooksPipeline({ mode: 'incremental', textbook_ids: ids });
    toastMsg.value =
      res.enqueued_count > 0
        ? `已将当前书架 ${res.enqueued_count} 本待完善/待同步教材加入并发队列（跳过已完成 ${res.skipped_count} 本），将自动完成目录质检、差异同步及全书章+节补齐！`
        : '当前书架教材的全部章与小节均已生成完毕且为最新版本。';
  } catch (e: any) {
    errorMsg.value = e.message;
  } finally {
    batchGenerating.value = false;
  }
}

async function runBookPipeline(bookId: string, mode: 'incremental' | 'force' | 'retry_failed' | 'sync_diff') {
  busyBookId.value = bookId;
  errorMsg.value = '';
  toastMsg.value = '';
  try {
    await app.triggerTextbookPipeline(bookId, { mode });
    toastMsg.value =
      mode === 'sync_diff'
        ? '已加入后台队列：将对比教材变动章节，自动增补新增知识点并删除减少的知识点（未变章节零消耗跳过）！'
        : mode === 'retry_failed'
          ? '已加入后台队列：正在重试失败章节...'
          : '已加入后台队列：正在并发生成/增补全书所有章与小节的知识点与难点！';
  } catch (e: any) {
    errorMsg.value = e.message;
  } finally {
    busyBookId.value = '';
  }
}

async function cancelBookPipeline(bookId: string) {
  const j = bookJob(bookId);
  if (!j?.id) return;
  busyBookId.value = bookId;
  errorMsg.value = '';
  try {
    await app.cancelTextbookPipeline(j.id);
    toastMsg.value = '已请求取消该教材后台流水线任务。';
  } catch (e: any) {
    errorMsg.value = e.message;
  } finally {
    busyBookId.value = '';
  }
}

async function removeBook(bookId: string) {
  await api.deleteTextbook(bookId);
  await app.refreshAll();
}

async function saveManualZxx() {
  if (!zxxPasteRaw.value.trim()) {
    errorMsg.value = '请先粘贴 ND_UC_AUTH JSON、X-ND-AUTH 或 Cookie';
    return;
  }
  savingZxxCreds.value = true;
  errorMsg.value = '';
  toastMsg.value = '';
  try {
    const res = await api.saveZxxCredentials({ nd_uc_auth_raw: zxxPasteRaw.value.trim() });
    zxxHasCreds.value = Boolean(res.has_credentials);
    zxxPasteRaw.value = '';
    showManualZxx.value = false;
    toastMsg.value = '智慧教育平台凭据已自动解析并安全保存至 0600 secrets.json！';
  } catch (e: any) {
    errorMsg.value = e.message;
  } finally {
    savingZxxCreds.value = false;
  }
}

async function startZxxLogin() {
  if (zxxLoginRunning.value) return;
  errorMsg.value = '';
  toastMsg.value = '';
  if (activeZxxLoginCtrl) {
    activeZxxLoginCtrl.cleanup();
    activeZxxLoginCtrl = null;
  }
  zxxLoginRunning.value = true;
  try {
    activeZxxLoginCtrl = await startUnifiedZxxLogin(api, {
      onStatus: (message) => {
        zxxLoginMsg.value = message;
      },
      onSucceeded: (message) => {
        zxxHasCreds.value = true;
        toastMsg.value = message;
      },
      onError: (message) => {
        errorMsg.value = message;
      },
      onFinished: () => {
        zxxLoginRunning.value = false;
        activeZxxLoginCtrl = null;
      },
    });
  } catch (e: any) {
    zxxLoginRunning.value = false;
    activeZxxLoginCtrl = null;
    errorMsg.value = e?.message || '启动官方登录失败';
  }
}

async function cancelZxxLogin() {
  if (!activeZxxLoginCtrl) return;
  const ctrl = activeZxxLoginCtrl;
  activeZxxLoginCtrl = null;
  await ctrl.cancel();
}

async function loadZxxFilters() {
  try {
    const res = await api.getZxxFilters({
      stage: zxxFilters.stage || undefined,
      grade: zxxFilters.grade || undefined,
      subject: zxxFilters.subject || undefined,
      publisher: zxxFilters.publisher || undefined,
    });
    zxxFilterOptions.total_cached = res.total_cached || 0;
    zxxFilterOptions.stages = res.stages || [];
    zxxFilterOptions.grades = res.grades || [];
    zxxFilterOptions.subjects = res.subjects || [];
    zxxFilterOptions.publishers = res.publishers || [];
    zxxFilterOptions.terms = res.terms || [];

    if (zxxFilters.grade && !zxxFilterOptions.grades.some((g) => g.value === zxxFilters.grade)) {
      zxxFilters.grade = '';
    }
    if (zxxFilters.subject && !zxxFilterOptions.subjects.some((s) => s.value === zxxFilters.subject)) {
      zxxFilters.subject = '';
    }
    if (zxxFilters.publisher && !zxxFilterOptions.publishers.some((p) => p.value === zxxFilters.publisher)) {
      zxxFilters.publisher = '';
    }
    if (zxxFilters.term && !zxxFilterOptions.terms.some((t) => t.value === zxxFilters.term)) {
      zxxFilters.term = '';
    }
  } catch (e: any) {
    errorMsg.value = e.message;
  }
}

async function onZxxStageChange() {
  zxxFilters.grade = '';
  zxxFilters.subject = '';
  zxxFilters.publisher = '';
  zxxFilters.term = '';
  await loadZxxFilters();
  await searchZxx(true);
}

async function onZxxGradeChange() {
  zxxFilters.subject = '';
  zxxFilters.publisher = '';
  zxxFilters.term = '';
  await loadZxxFilters();
  await searchZxx(true);
}

async function onZxxSubjectChange() {
  zxxFilters.publisher = '';
  zxxFilters.term = '';
  await loadZxxFilters();
  await searchZxx(true);
}

async function onZxxPublisherChange() {
  zxxFilters.term = '';
  await loadZxxFilters();
  await searchZxx(true);
}

async function pickPublisher(pub: string) {
  zxxFilters.publisher = pub;
  await onZxxPublisherChange();
}

async function resetZxxFilters() {
  zxxFilters.stage = '';
  zxxFilters.grade = '';
  zxxFilters.subject = '';
  zxxFilters.publisher = '';
  zxxFilters.term = '';
  zxxKeyword.value = '';
  await loadZxxFilters();
  await searchZxx(true);
}

async function syncZxx() {
  syncingZxx.value = true;
  errorMsg.value = '';
  try {
    const res = await api.syncZxxCatalog();
    const updCount = Number(res.auto_update?.updated_count || 0);
    if (updCount > 0) {
      const titles = (res.auto_update?.updated_books || []).map((b: any) => `《${b.title}》`).join('、');
      toastMsg.value = `已同步公开目录共 ${res.synced_count} 本，并自动发现更新了 ${updCount} 本已入库新版教材：${titles}！`;
      await app.refreshAll();
    } else {
      toastMsg.value = `已同步智慧教育平台公开目录共 ${res.synced_count} 本教材（已入库教材均为最新版）！`;
    }
    await loadZxxFilters();
    await searchZxx(true);
  } catch (e: any) {
    errorMsg.value = e.message;
  } finally {
    syncingZxx.value = false;
  }
}

async function searchZxx(reset = true) {
  searchingZxx.value = true;
  errorMsg.value = '';
  try {
    const nextOffset = reset ? 0 : zxxOffset.value;
    const res = await api.searchZxxCatalog({
      stage: zxxFilters.stage || undefined,
      grade: zxxFilters.grade || undefined,
      subject: zxxFilters.subject || undefined,
      publisher: zxxFilters.publisher || undefined,
      term: zxxFilters.term || undefined,
      keyword: zxxKeyword.value.trim() || undefined,
      limit: zxxPageSize,
      offset: nextOffset,
    });
    const items = res.items || [];
    zxxTotal.value = typeof res.total === 'number' ? res.total : items.length;
    if (reset) {
      zxxResults.value = items;
      zxxOffset.value = items.length;
    } else {
      zxxResults.value = [...zxxResults.value, ...items];
      zxxOffset.value = zxxResults.value.length;
    }
    zxxLoadedOnce.value = true;
  } catch (e: any) {
    errorMsg.value = e.message;
  } finally {
    searchingZxx.value = false;
  }
}

async function loadMoreZxx() {
  if (zxxResults.value.length >= zxxTotal.value || searchingZxx.value) return;
  await searchZxx(false);
}

async function downloadZxx(cid: string) {
  downloadingZxx.value = cid;
  errorMsg.value = '';
  toastMsg.value = '';
  try {
    const book = await api.downloadZxxTextbook(cid, app.activeStudentId || undefined);
    await app.refreshAll();
    await app.selectTextbook(book.id);
    toastMsg.value = book.pipeline_job
      ? `已下载入库《${book.title}》，后台正在自动识别目录并逐单元生成知识点与难点！`
      : `已从智慧教育平台下载并入库《${book.title}》！`;
  } catch (e: any) {
    errorMsg.value = e.message;
  } finally {
    downloadingZxx.value = '';
  }
}

async function addStudent() {
  if (!newStudent.name.trim()) return;
  try {
    const stu = await api.createStudent(newStudent);
    newStudent.name = '';
    newStudent.grade = '';
    await app.refreshAll();
    await app.selectStudent(stu.id);
    toastMsg.value = `已创建并切换至学生档案「${stu.name}」`;
  } catch (e: any) {
    errorMsg.value = e.message;
  }
}

function stageFromGrade(grade: string): string {
  if (['一年级', '二年级', '三年级', '四年级', '五年级', '六年级'].includes(grade)) return 'primary';
  if (['七年级', '八年级', '九年级'].includes(grade)) return 'junior';
  if (['高一', '高二', '高三'].includes(grade)) return 'senior';
  return 'junior';
}

async function saveStudentGrade(s: any) {
  const nextGrade = (studentGradeDrafts[s.id] ?? s.grade ?? '').trim();
  savingStudentId.value = s.id;
  errorMsg.value = '';
  try {
    const payload: Record<string, string> = { grade: nextGrade };
    if (nextGrade) payload.stage = stageFromGrade(nextGrade);
    await api.updateStudent(s.id, payload);
    await app.refreshAll();
    toastMsg.value = `已更新「${s.name}」为 ${nextGrade || '全年级'}，书架已自动切换为对应年级教材！`;
  } catch (e: any) {
    errorMsg.value = e.message;
  } finally {
    savingStudentId.value = '';
  }
}

async function removeStudent(id: string) {
  await api.deleteStudent(id);
  await app.refreshAll();
}

async function saveNetwork() {
  if (!netState.value) return;
  try {
    const res = await api.saveNetworkSettings({
      public_base_url: netState.value.public_base_url || '',
      default_qr_mode: netState.value.default_qr_mode || 'lan_web',
    });
    netState.value = { ...netState.value, ...res };
    toastMsg.value = '局域网与二维码设置已保存！';
  } catch (e: any) {
    errorMsg.value = e.message;
  }
}

watch(
  () => route.query.tab,
  (q) => {
    if (q === 'ai' || q === 'books' || q === 'students' || q === 'network' || q === 'tasks') {
      tab.value = q;
    }
  },
  { immediate: true }
);

watch(tab, async (nextTab) => {
  if (nextTab === 'tasks') {
    await app.refreshPipelineOverview();
    return;
  }
  if (nextTab === 'books') {
    if (app.activeStudentGrade && !uploadForm.grade) {
      uploadForm.grade = app.activeStudentGrade;
      uploadForm.stage = app.activeStudent?.stage || stageFromGrade(app.activeStudentGrade);
    }
    await app.refreshPipelineOverview();
    if (!zxxLoadedOnce.value) {
      await loadZxxFilters();
      if (app.activeStudentGrade && zxxFilterOptions.grades.some((g) => g.value === app.activeStudentGrade)) {
        zxxFilters.grade = app.activeStudentGrade;
        await loadZxxFilters();
      }
      if (zxxFilterOptions.total_cached > 0) {
        await searchZxx(true);
      }
    }
  }
});

onMounted(async () => {
  await loadOverview();
  await loadOfflineStatus();
  // 自动通过 API 为已配置 Key 的提供商拉取一次实时可用模型列表（无硬编码模型名）
  const needAutoFetch = (aiState.value?.providers || []).some(
    (p: any) => (p.has_api_key || !p.requires_key) && (!p.discovered_models || p.discovered_models.length === 0)
  );
  if (needAutoFetch) {
    await refreshAllModels();
  }
});
onUnmounted(() => {
  if (activeZxxLoginCtrl) {
    activeZxxLoginCtrl.cleanup();
    activeZxxLoginCtrl = null;
  }
});
</script>

<style scoped>
.tab-bar {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.tab-content {
  margin-top: 8px;
}
.routing-box {
  background: var(--primary-soft);
  border: 1px solid #c7d2fe;
  border-radius: 12px;
  padding: 14px 16px;
  margin-bottom: 18px;
}
.routing-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(225px, 1fr));
  gap: 12px;
}
.usage-strip {
  margin-top: 10px;
  padding-top: 8px;
  border-top: 1px dashed #c7d2fe;
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  font-size: 12px;
  color: #334155;
}
.task-unit-list {
  margin-top: 8px;
  padding-top: 8px;
  border-top: 1px dashed var(--border);
  max-height: 240px;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.task-unit-row {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  padding: 3px 6px;
  border-radius: 6px;
  background: #f8fafc;
}
.tu-st {
  flex-shrink: 0;
}
.group-h {
  margin: 0 0 10px;
  font-size: 15px;
}
.provider-grid,
.book-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(380px, 1fr));
  gap: 14px;
}
.p-card {
  border: 1px solid var(--border);
  border-radius: 12px;
  padding: 14px 16px;
  background: #ffffff;
}
.free-card {
  border-color: #a7f3d0;
  background: #fcfffd;
}
.p-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  margin-bottom: 6px;
}
.p-fields {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.p-foot {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin-top: 4px;
}
.f-label {
  display: block;
  font-size: 12px;
  font-weight: 700;
  color: #334155;
  margin-bottom: 3px;
}
.shelf-head-row {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  margin-bottom: 12px;
}
.auto-pipe-toggle {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  padding: 5px 11px;
  border-radius: 999px;
  background: var(--primary-soft);
  border: 1px solid #c7d2fe;
  color: var(--primary);
  font-size: 12.5px;
  font-weight: 600;
  cursor: pointer;
}
.cov-row {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
  margin-bottom: 8px;
}
.cov-pill {
  font-size: 11px;
  padding: 2px 7px;
  border-radius: 999px;
  background: #f1f5f9;
  color: #475569;
  font-weight: 600;
}
.cov-pill.ok {
  background: #dcfce7;
  color: #166534;
}
.book-job-box {
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 8px 10px;
  background: #f8fafc;
  margin-bottom: 8px;
}
.book-job-box.job-running,
.book-job-box.job-queued {
  background: #eef2ff;
  border-color: #c7d2fe;
}
.book-job-box.job-partial_failed,
.book-job-box.job-interrupted {
  background: #fffbeb;
  border-color: #fde68a;
}
.book-job-box.job-failed {
  background: #fef2f2;
  border-color: #fecaca;
}
.book-job-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}
.book-job-step {
  font-size: 12px;
  color: var(--text);
}
.book-job-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 6px;
}
.pb-track {
  flex: 1;
  height: 6px;
  border-radius: 999px;
  background: rgba(15, 23, 42, 0.1);
  overflow: hidden;
}
.pb-fill {
  height: 100%;
  background: #10b981;
  transition: width 0.35s ease;
}
.pb-fill.active {
  background: linear-gradient(90deg, #4f46e5, #0ea5e9);
}
.pb-fill.warn {
  background: #f59e0b;
}
.pb-fill.danger {
  background: #ef4444;
}
.book-job-err {
  margin-top: 5px;
  font-size: 11.5px;
  color: #991b1b;
  word-break: break-word;
}
.books-import-grid {
  display: grid;
  grid-template-columns: minmax(280px, 1fr) minmax(380px, 1.45fr);
  gap: 14px;
}
.zxx-filter-grid {
  display: grid;
  grid-template-columns: repeat(5, minmax(0, 1fr));
  gap: 6px;
  margin-bottom: 8px;
}
.pub-chips {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 5px;
  margin-bottom: 8px;
}
.pub-chip-label {
  font-size: 11.5px;
  font-weight: 700;
  color: var(--text-muted);
}
.pub-chip {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  padding: 3px 8px;
  border-radius: 999px;
  border: 1px solid var(--border-strong);
  background: var(--surface);
  color: var(--text);
  font-size: 11.5px;
  font-weight: 600;
  cursor: pointer;
}
.pub-chip:hover {
  border-color: var(--primary);
  color: var(--primary);
}
.pub-chip.active {
  background: var(--primary);
  border-color: var(--primary);
  color: #ffffff;
}
.pub-cnt {
  opacity: 0.72;
  font-size: 10.5px;
}
.zxx-status-bar {
  font-size: 12px;
  margin-bottom: 6px;
}
.zxx-list {
  max-height: 420px;
  overflow-y: auto;
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 6px;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.zxx-row {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  padding: 7px 9px;
  border-radius: 6px;
  background: #f8fafc;
}
.zxx-meta-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  margin-top: 3px;
}
.zxx-tag {
  display: inline-block;
  padding: 1px 6px;
  border-radius: 4px;
  font-size: 11px;
  background: #e2e8f0;
  color: #334155;
}
.zxx-tag-pub {
  background: #e0e7ff;
  color: #3730a3;
  font-weight: 600;
}
.zxx-tag-sub {
  background: #dcfce7;
  color: #166534;
}
.avatar-dot {
  width: 30px;
  height: 30px;
  border-radius: 999px;
  color: #fff;
  font-weight: 700;
  display: inline-flex;
  align-items: center;
  justify-content: center;
}
.manual-zxx-box {
  background: var(--surface-soft);
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 10px 12px;
  margin-bottom: 10px;
}
.home-qr-card {
  display: flex;
  align-items: center;
  gap: 14px;
  padding: 12px;
  border: 1px solid var(--border);
  border-radius: 10px;
  background: var(--surface-soft);
}
.home-qr-svg :deep(svg) {
  width: 112px;
  height: 112px;
  background: #ffffff;
  padding: 4px;
  border-radius: 6px;
  display: block;
}
@media (max-width: 960px) {
  .books-import-grid {
    grid-template-columns: 1fr;
  }
  .zxx-filter-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
@media (max-width: 720px) {
  .provider-grid,
  .book-grid {
    grid-template-columns: 1fr;
  }
}
</style>
