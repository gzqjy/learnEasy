<template>
  <div class="le-page">
    <div class="le-page-header">
      <div>
        <h1 class="le-page-title">系统设置、凭据管理与天津本地配置</h1>
        <p class="le-page-subtitle">
          三角色大模型路由与连通测试、0600 脱敏凭据隔离（环境变量覆写项自动只读锁定）、导出工具链自检与天津映射/蓝图管理
        </p>
      </div>
    </div>

    <div v-if="noticeMsg" class="le-alert le-alert-success">{{ noticeMsg }}</div>
    <div v-if="errorMsg" class="le-alert le-alert-danger">{{ errorMsg }}</div>

    <div class="settings-tabs">
      <button
        type="button"
        class="le-btn"
        :class="{ 'le-btn-primary': activeTab === 'ai' }"
        @click="activeTab = 'ai'"
      >
        AI 模型与三角色路由
      </button>
      <button
        type="button"
        class="le-btn"
        :class="{ 'le-btn-primary': activeTab === 'platform' }"
        @click="activeTab = 'platform'"
      >
        平台凭据与解析/导出参数
      </button>
      <button
        type="button"
        class="le-btn"
        :class="{ 'le-btn-primary': activeTab === 'toolchain' }"
        @click="activeTab = 'toolchain'"
      >
        导出工具链自检
      </button>
      <button
        type="button"
        class="le-btn"
        :class="{ 'le-btn-primary': activeTab === 'tianjin' }"
        @click="activeTab = 'tianjin'"
      >
        天津版本映射与试卷蓝图
      </button>
    </div>

    <!-- ==================== 页签 1：AI 模型三角色配置与连通测试 ==================== -->
    <section v-if="activeTab === 'ai'" class="le-card">
      <div class="sec-head">
        <h2 class="le-card-title">四槽位 OpenAI 兼容模型配置与连通探针</h2>
        <button type="button" class="le-btn le-btn-primary" :disabled="settingsStore.saving" @click="saveAllLlmSettings">
          保存所有非敏感 AI 配置
        </button>
      </div>

      <div class="roles-grid">
        <article v-for="roleInfo in LLM_ROLES" :key="roleInfo.key" class="role-card">
          <div class="role-head">
            <div>
              <strong>{{ roleInfo.title }}</strong>
              <div class="role-desc">{{ roleInfo.desc }}</div>
            </div>
            <button
              v-if="roleInfo.key !== 'default'"
              type="button"
              class="le-btn le-btn-sm"
              :disabled="testingRole === roleInfo.key"
              @click="runLlmTest(roleInfo.key)"
            >
              {{ testingRole === roleInfo.key ? '探测中...' : '测试连通' }}
            </button>
          </div>

          <div
            v-if="roleInfo.key !== 'default' && settingsStore.llmTestResults[roleInfo.key]"
            class="le-alert"
            :class="settingsStore.llmTestResults[roleInfo.key]?.ok ? 'le-alert-success' : 'le-alert-danger'"
          >
            {{ settingsStore.llmTestResults[roleInfo.key]?.message }}
            （耗时 {{ settingsStore.llmTestResults[roleInfo.key]?.latency_ms }} ms）
          </div>

          <div class="le-grid-2">
            <div class="le-field">
              <label class="le-field-label">
                Base URL
                <span v-if="isLocked(`llm.${roleInfo.key}.base_url`)" class="le-lock-tag">由环境变量覆写</span>
              </label>
              <input
                v-model="llmForm[roleInfo.key].base_url"
                class="le-input"
                :disabled="isLocked(`llm.${roleInfo.key}.base_url`)"
                placeholder="留空回退至 default"
              />
            </div>

            <div class="le-field">
              <label class="le-field-label">
                模型名称 (model)
                <span v-if="isLocked(`llm.${roleInfo.key}.model`)" class="le-lock-tag">由环境变量覆写</span>
              </label>
              <input
                v-model="llmForm[roleInfo.key].model"
                class="le-input"
                :disabled="isLocked(`llm.${roleInfo.key}.model`)"
                placeholder="留空回退至 default"
              />
            </div>

            <div class="le-field">
              <label class="le-field-label">超时秒数</label>
              <input
                v-model.number="llmForm[roleInfo.key].timeout_seconds"
                type="number"
                class="le-input"
                :disabled="isLocked(`llm.${roleInfo.key}.timeout_seconds`)"
              />
            </div>

            <div class="le-field">
              <label class="le-field-label">温度 (temperature)</label>
              <input
                v-model.number="llmForm[roleInfo.key].temperature"
                type="number"
                step="0.1"
                class="le-input"
                :disabled="isLocked(`llm.${roleInfo.key}.temperature`)"
              />
            </div>
          </div>

          <!-- 脱敏 API Key 独立保存/删除 -->
          <div class="secret-row">
            <div class="le-field secret-input-col">
              <label class="le-field-label">
                API Key（当前脱敏：{{ maskedApiKey(roleInfo.key) || '未配置' }}）
                <span v-if="isLocked(`llm.${roleInfo.key}.api_key`)" class="le-lock-tag">由环境变量覆写</span>
              </label>
              <input
                v-model="secretDraft[`llm.${roleInfo.key}.api_key`]"
                type="password"
                autocomplete="off"
                class="le-input"
                :disabled="isLocked(`llm.${roleInfo.key}.api_key`)"
                placeholder="输入新 API Key 后点击右侧保存"
              />
            </div>
            <div class="secret-btns">
              <button
                type="button"
                class="le-btn le-btn-primary le-btn-sm"
                :disabled="isLocked(`llm.${roleInfo.key}.api_key`) || !secretDraft[`llm.${roleInfo.key}.api_key`]"
                @click="saveSingleSecret(`llm.${roleInfo.key}.api_key`)"
              >
                写入 0600 凭据
              </button>
              <button
                type="button"
                class="le-btn le-btn-danger le-btn-sm"
                :disabled="isLocked(`llm.${roleInfo.key}.api_key`) || !maskedApiKey(roleInfo.key)"
                @click="deleteSingleSecret(`llm.${roleInfo.key}.api_key`)"
              >
                清除
              </button>
            </div>
          </div>
        </article>
      </div>
    </section>

    <!-- ==================== 页签 2：平台凭据与解析/导出配置 ==================== -->
    <section v-if="activeTab === 'platform'" class="le-card">
      <h2 class="le-card-title">国家智慧教育平台凭据、混合解析阈值与导出工具路径</h2>

      <h3 class="sub-sec-title">1. 平台合规凭据（写入 0600 secrets.json，严格脱敏）</h3>
      <div class="browser-login-box mb-16">
        <div class="browser-login-head">
          <div>
            <div class="auth-helper-title">
              推荐方式：本机可见 Chrome 一键官方登录（免 F12、自动回填凭据）
              <span
                v-if="
                  isLocked('zxx_platform.access_token') ||
                  isLocked('zxx_platform.mac_key') ||
                  isLocked('zxx_platform.x_nd_auth')
                "
                class="le-lock-tag"
              >
                由环境变量覆写锁定
              </span>
            </div>
            <div class="browser-login-desc">
              点击后将在本机拉起独立可见 Chrome 窗口打开官方登录页，由您本人完成扫码/账密登录及任何风控验证；登录成功后自动提取
              <code>access_token</code> 与 <code>mac_key</code> 写入 0600 凭据并关闭窗口（绝不保存密码或绕过验证）。
            </div>
          </div>
          <div class="browser-login-actions">
            <button
              type="button"
              class="le-btn le-btn-primary le-btn-sm"
              data-testid="zxx-browser-login-start"
              :disabled="
                browserLoginBusy ||
                browserLoginWaiting ||
                isLocked('zxx_platform.access_token') ||
                isLocked('zxx_platform.mac_key') ||
                isLocked('zxx_platform.x_nd_auth')
              "
              @click="handleStartZxxBrowserLogin"
            >
              {{
                browserLoginWaiting
                  ? '等待窗口完成登录...'
                  : maskedPlatformSecret('access_token')
                    ? '重新登录刷新凭据'
                    : '一键打开官方登录页获取凭据'
              }}
            </button>
            <button
              v-if="browserLoginWaiting"
              type="button"
              class="le-btn le-btn-danger le-btn-sm"
              data-testid="zxx-browser-login-cancel"
              :disabled="browserLoginBusy"
              @click="handleCancelZxxBrowserLogin"
            >
              取消登录
            </button>
          </div>
        </div>
        <div v-if="browserLoginState && browserLoginState.status !== 'idle'" class="browser-login-status">
          <span
            class="le-badge"
            :class="{
              'le-badge-blue': browserLoginState.status === 'waiting_for_login',
              'le-badge-green': browserLoginState.status === 'succeeded',
              'le-badge-yellow':
                browserLoginState.status === 'cancelled' || browserLoginState.status === 'timeout',
              'le-badge-red': browserLoginState.status === 'failed',
            }"
          >
            {{
              browserLoginState.status === 'waiting_for_login'
                ? `等待登录（剩余 ${browserLoginState.remaining_seconds} 秒）`
                : browserLoginState.status === 'succeeded'
                  ? '凭据已自动写入'
                  : browserLoginState.status === 'timeout'
                    ? '登录超时'
                    : browserLoginState.status === 'cancelled'
                      ? '已取消'
                      : '异常'
            }}
          </span>
          <span class="browser-login-msg">{{ browserLoginState.message }}</span>
        </div>
      </div>

      <div class="auth-helper-box mb-16">
        <div class="auth-helper-title">备选方式：手动复制粘贴本人 ND_UC_AUTH 凭据（适用于无图形桌面环境）</div>
        <ol class="auth-helper-steps">
          <li>在浏览器打开国家中小学智慧教育平台（<code>basic.smartedu.cn</code>）并用本人手机号完成登录。</li>
          <li>按 <code>F12</code> 打开开发者工具 → 切换到 <strong>控制台 (Console)</strong>，输入并回车：<code>copy(Object.entries(localStorage).find(([k]) =&gt; k.startsWith('ND_UC_AUTH'))?.[1] || '')</code></li>
          <li>将剪贴板内容粘贴到下方输入框，点击「解析并保存至 0600 凭据」即可自动写入 <code>access_token</code> 与 <code>mac_key</code>。</li>
        </ol>
        <div class="auth-helper-input-row">
          <textarea
            v-model="rawAuthJsonDraft"
            rows="2"
            class="le-textarea mono"
            :disabled="isLocked('zxx_platform.access_token') || isLocked('zxx_platform.mac_key')"
            placeholder="粘贴浏览器 localStorage 中 ND_UC_AUTH-* 的 JSON 值..."
          ></textarea>
          <button
            type="button"
            class="le-btn le-btn-primary le-btn-sm"
            :disabled="
              !rawAuthJsonDraft.trim() ||
              isLocked('zxx_platform.access_token') ||
              isLocked('zxx_platform.mac_key')
            "
            @click="importSmartEduAuthJson"
          >
            解析并保存至 0600 凭据
          </button>
        </div>
      </div>
      <div class="le-grid-2 mb-16">
        <div v-for="secKey in PLATFORM_SECRET_KEYS" :key="secKey.path" class="secret-row-card">
          <label class="le-field-label">
            {{ secKey.label }}（当前：{{ maskedPlatformSecret(secKey.field) || '未配置' }}）
            <span v-if="isLocked(secKey.path)" class="le-lock-tag">由环境变量覆写</span>
          </label>
          <div class="inline-secret-actions">
            <input
              v-model="secretDraft[secKey.path]"
              type="password"
              autocomplete="off"
              class="le-input"
              :disabled="isLocked(secKey.path)"
              :placeholder="`输入新 ${secKey.label}`"
            />
            <button
              type="button"
              class="le-btn le-btn-primary le-btn-sm"
              :disabled="isLocked(secKey.path) || !secretDraft[secKey.path]"
              @click="saveSingleSecret(secKey.path)"
            >
              保存
            </button>
            <button
              type="button"
              class="le-btn le-btn-danger le-btn-sm"
              :disabled="isLocked(secKey.path) || !maskedPlatformSecret(secKey.field)"
              @click="deleteSingleSecret(secKey.path)"
            >
              清除
            </button>
          </div>
        </div>
      </div>

      <h3 class="sub-sec-title">2. 解析阈值、外部二进制工具路径与排版参数</h3>
      <div class="le-grid-3 mb-14">
        <div class="le-field">
          <label class="le-field-label">
            无书签扫描初筛页数 (toc_scan_pages)
            <span v-if="isLocked('parser.toc_scan_pages')" class="le-lock-tag">由环境变量覆写</span>
          </label>
          <input
            v-model.number="miscForm.parser.toc_scan_pages"
            type="number"
            class="le-input"
            :disabled="isLocked('parser.toc_scan_pages')"
          />
        </div>
        <div class="le-field">
          <label class="le-field-label">
            VLM 渲染 DPI (render_dpi)
            <span v-if="isLocked('parser.render_dpi')" class="le-lock-tag">由环境变量覆写</span>
          </label>
          <input
            v-model.number="miscForm.parser.render_dpi"
            type="number"
            class="le-input"
            :disabled="isLocked('parser.render_dpi')"
          />
        </div>
        <div class="le-field">
          <label class="le-field-label">
            纯文本页最小字符数 (min_text_chars_per_page)
            <span v-if="isLocked('parser.min_text_chars_per_page')" class="le-lock-tag">由环境变量覆写</span>
          </label>
          <input
            v-model.number="miscForm.parser.min_text_chars_per_page"
            type="number"
            class="le-input"
            :disabled="isLocked('parser.min_text_chars_per_page')"
          />
        </div>
        <div class="le-field">
          <label class="le-field-label">
            Pandoc 路径（auto 或绝对路径）
            <span v-if="isLocked('tools.pandoc_bin')" class="le-lock-tag">由环境变量覆写</span>
          </label>
          <input
            v-model="miscForm.tools.pandoc_bin"
            class="le-input"
            :disabled="isLocked('tools.pandoc_bin')"
          />
        </div>
        <div class="le-field">
          <label class="le-field-label">
            Chrome 路径（auto 或绝对路径）
            <span v-if="isLocked('tools.chrome_bin')" class="le-lock-tag">由环境变量覆写</span>
          </label>
          <input
            v-model="miscForm.tools.chrome_bin"
            class="le-input"
            :disabled="isLocked('tools.chrome_bin')"
          />
        </div>
        <div class="le-field">
          <label class="le-field-label">
            本地扫描导入目录 (paths.local_import_dir)
            <span v-if="isLocked('paths.local_import_dir')" class="le-lock-tag">由环境变量覆写</span>
          </label>
          <input
            v-model="miscForm.paths.local_import_dir"
            class="le-input"
            :disabled="isLocked('paths.local_import_dir')"
          />
        </div>
      </div>

      <h3 class="sub-sec-title">3. 扫描页解析引擎（VLM 视觉大模型 / 本地离线 OCR 插件）</h3>
      <div class="ocr-panel mb-16">
        <div class="le-grid-3 mb-10">
          <div class="le-field">
            <label class="le-field-label">
              扫描页解析提供方 (parser.provider)
              <span v-if="isLocked('parser.provider')" class="le-lock-tag">由环境变量覆写</span>
            </label>
            <select
              v-model="miscForm.parser.provider"
              class="le-select"
              data-testid="setting-parser-provider"
              :disabled="isLocked('parser.provider')"
            >
              <option value="vlm">视觉大模型 VLM (vlm)</option>
              <option value="ocr">本地离线 OCR 插件 (ocr)</option>
            </select>
          </div>
          <div class="le-field">
            <label class="le-field-label">
              OCR 引擎适配器 (engine_type)
              <span v-if="isLocked('parser.ocr.engine_type')" class="le-lock-tag">由环境变量覆写</span>
            </label>
            <select
              v-model="miscForm.parser.ocr.engine_type"
              class="le-select"
              data-testid="setting-ocr-engine-type"
              :disabled="isLocked('parser.ocr.engine_type')"
            >
              <option value="mineru">MinerU (mineru)</option>
              <option value="paddleocr">PaddleOCR (paddleocr)</option>
              <option value="generic">通用 HTTP 适配器 (generic)</option>
            </select>
          </div>
          <div class="le-field">
            <label class="le-field-label">
              OCR 请求超时秒数 (timeout_seconds)
              <span v-if="isLocked('parser.ocr.timeout_seconds')" class="le-lock-tag">由环境变量覆写</span>
            </label>
            <input
              v-model.number="miscForm.parser.ocr.timeout_seconds"
              type="number"
              min="1"
              class="le-input"
              data-testid="setting-ocr-timeout"
              :disabled="isLocked('parser.ocr.timeout_seconds')"
            />
          </div>
        </div>

        <div class="le-field mb-10">
          <label class="le-field-label">
            本地离线 OCR 服务端点地址 (endpoint_url)
            <span v-if="isLocked('parser.ocr.endpoint_url')" class="le-lock-tag">由环境变量覆写</span>
          </label>
          <input
            v-model="miscForm.parser.ocr.endpoint_url"
            class="le-input"
            placeholder="请输入本地离线 OCR 服务的 HTTP 端点地址（留空则不可调用 OCR）"
            data-testid="setting-ocr-endpoint-url"
            :disabled="isLocked('parser.ocr.endpoint_url')"
          />
        </div>

        <div class="secret-row-card">
          <label class="le-field-label">
            OCR 插件 API Token（严格写入 0600 secrets.json，当前：{{ maskedOcrToken() || '未配置' }}）
            <span v-if="isLocked('parser.ocr.api_token')" class="le-lock-tag">由环境变量覆写</span>
          </label>
          <div class="inline-secret-actions">
            <input
              v-model="secretDraft['parser.ocr.api_token']"
              type="password"
              autocomplete="off"
              class="le-input"
              placeholder="输入 OCR 认证令牌（绝不随普通配置提交）"
              data-testid="setting-ocr-token-input"
              :disabled="isLocked('parser.ocr.api_token')"
            />
            <button
              type="button"
              class="le-btn le-btn-primary le-btn-sm"
              data-testid="setting-ocr-token-save"
              :disabled="isLocked('parser.ocr.api_token') || !secretDraft['parser.ocr.api_token']"
              @click="saveSingleSecret('parser.ocr.api_token')"
            >
              写入 0600 凭据
            </button>
            <button
              type="button"
              class="le-btn le-btn-danger le-btn-sm"
              data-testid="setting-ocr-token-delete"
              :disabled="isLocked('parser.ocr.api_token') || !maskedOcrToken()"
              @click="deleteSingleSecret('parser.ocr.api_token')"
            >
              清除
            </button>
          </div>
        </div>
      </div>

      <h3 class="sub-sec-title">4. 教材裁图、绘图沙箱与题库批量参数</h3>
      <div class="le-grid-3 mb-14">
        <div class="le-field">
          <label class="le-field-label">
            PDF 裁图默认清晰度 (diagram.crop_dpi)
            <span v-if="isLocked('diagram.crop_dpi')" class="le-lock-tag">由环境变量覆写</span>
          </label>
          <input
            v-model.number="miscForm.diagram.crop_dpi"
            type="number"
            min="72"
            max="600"
            class="le-input"
            data-testid="setting-diagram-crop-dpi"
            :disabled="isLocked('diagram.crop_dpi')"
          />
        </div>
        <div class="le-field">
          <label class="le-field-label">
            绘图沙箱超时秒数 (diagram.plot.timeout_seconds)
            <span v-if="isLocked('diagram.plot.timeout_seconds')" class="le-lock-tag">由环境变量覆写</span>
          </label>
          <input
            v-model.number="miscForm.diagram.plot.timeout_seconds"
            type="number"
            min="1"
            class="le-input"
            :disabled="isLocked('diagram.plot.timeout_seconds')"
          />
        </div>
        <div class="le-field">
          <label class="le-field-label">
            绘图沙箱内存上限 MB (diagram.plot.max_memory_mb)
            <span v-if="isLocked('diagram.plot.max_memory_mb')" class="le-lock-tag">由环境变量覆写</span>
          </label>
          <input
            v-model.number="miscForm.diagram.plot.max_memory_mb"
            type="number"
            min="64"
            class="le-input"
            :disabled="isLocked('diagram.plot.max_memory_mb')"
          />
        </div>
        <div class="le-field">
          <label class="le-field-label">
            绘图输出清晰度 (diagram.plot.dpi)
            <span v-if="isLocked('diagram.plot.dpi')" class="le-lock-tag">由环境变量覆写</span>
          </label>
          <input
            v-model.number="miscForm.diagram.plot.dpi"
            type="number"
            min="72"
            max="600"
            class="le-input"
            :disabled="isLocked('diagram.plot.dpi')"
          />
        </div>
        <div class="le-field">
          <label class="le-field-label">
            真题单批导入上限 (bank.max_import_batch)
            <span v-if="isLocked('bank.max_import_batch')" class="le-lock-tag">由环境变量覆写</span>
          </label>
          <input
            v-model.number="miscForm.bank.max_import_batch"
            type="number"
            min="1"
            class="le-input"
            data-testid="setting-bank-max-batch"
            :disabled="isLocked('bank.max_import_batch')"
          />
        </div>
        <div class="le-field">
          <label class="le-field-label">
            绘图字体列表（逗号分隔，diagram.plot.font_families）
            <span v-if="isLocked('diagram.plot.font_families')" class="le-lock-tag">由环境变量覆写</span>
          </label>
          <input
            v-model="miscForm.diagram.plot.fontFamiliesText"
            class="le-input"
            :disabled="isLocked('diagram.plot.font_families')"
          />
        </div>
      </div>

      <button
        type="button"
        class="le-btn le-btn-primary"
        :disabled="settingsStore.saving"
        data-testid="setting-save-misc-btn"
        @click="saveMiscSettings"
      >
        保存解析、绘图、题库与工具配置
      </button>
    </section>

    <!-- ==================== 页签 3：导出工具链自检面板 ==================== -->
    <section v-if="activeTab === 'toolchain'" class="le-card">
      <div class="sec-head">
        <h2 class="le-card-title">文档导出工具链实时自检（Pandoc / Google Chrome / 离线 KaTeX）</h2>
        <button type="button" class="le-btn le-btn-sm" @click="settingsStore.fetchToolchain()">
          重新执行检测
        </button>
      </div>

      <div v-if="settingsStore.toolchain" class="le-grid-3">
        <div class="tool-card">
          <div class="tool-head">
            <strong>Pandoc (Word .docx 导出)</strong>
            <span
              class="le-badge"
              :class="settingsStore.toolchain.pandoc.available ? 'le-badge-green' : 'le-badge-red'"
            >
              {{ settingsStore.toolchain.pandoc.available ? '可用' : '未就绪' }}
            </span>
          </div>
          <div class="tool-meta">路径：{{ settingsStore.toolchain.pandoc.path || '未探测到' }}</div>
          <div class="tool-meta">版本：{{ settingsStore.toolchain.pandoc.version || '-' }}</div>
        </div>

        <div class="tool-card">
          <div class="tool-head">
            <strong>Google Chrome (PDF 矢量打印)</strong>
            <span
              class="le-badge"
              :class="settingsStore.toolchain.chrome.available ? 'le-badge-green' : 'le-badge-red'"
            >
              {{ settingsStore.toolchain.chrome.available ? '可用' : '未就绪' }}
            </span>
          </div>
          <div class="tool-meta">路径：{{ settingsStore.toolchain.chrome.path || '未探测到' }}</div>
          <div class="tool-meta">版本：{{ settingsStore.toolchain.chrome.version || '-' }}</div>
        </div>

        <div class="tool-card">
          <div class="tool-head">
            <strong>本地离线 KaTeX 资源包</strong>
            <span
              class="le-badge"
              :class="settingsStore.toolchain.katex.available ? 'le-badge-green' : 'le-badge-red'"
            >
              {{ settingsStore.toolchain.katex.available ? '可用' : '缺失' }}
            </span>
          </div>
          <div class="tool-meta">目录：{{ settingsStore.toolchain.katex.path || '未配置' }}</div>
        </div>
      </div>
    </section>

    <!-- ==================== 页签 4：天津教材映射与试卷蓝图管理 ==================== -->
    <section v-if="activeTab === 'tianjin'" class="le-card">
      <div class="sec-head">
        <div>
          <h2 class="le-card-title">天津全学段教材版本映射与试卷蓝图管理</h2>
          <p class="sub-note">所有修改写入 SQLite 覆写表，保留出厂 YAML 基线，支持一键恢复默认及 JSON 配置包导入导出</p>
        </div>
        <div class="bundle-btns">
          <button type="button" class="le-btn le-btn-sm" @click="handleExportBundle">
            导出配置包 (.json)
          </button>
          <label class="le-btn le-btn-sm upload-lbl">
            导入配置包
            <input type="file" accept=".json,application/json" hidden @change="handleImportBundleFile" />
          </label>
        </div>
      </div>

      <!-- 版本映射表 -->
      <div class="tj-block">
        <div class="sub-sec-head">
          <h3>教材版本映射（共 {{ settingsStore.tianjinVersions.length }} 条）</h3>
          <div class="inline-actions">
            <select v-model="verFilter.stage" class="le-select filter-sm" @change="loadVersions">
              <option value="">全部学段</option>
              <option value="primary">小学</option>
              <option value="junior">初中</option>
              <option value="senior">高中</option>
            </select>
            <input
              v-model="verFilter.subject"
              class="le-input filter-sm"
              placeholder="学科"
              @keyup.enter="loadVersions"
            />
            <button type="button" class="le-btn le-btn-sm" @click="loadVersions">筛选</button>
            <button type="button" class="le-btn le-btn-warning le-btn-sm" @click="handleResetVersions">
              恢复出厂映射
            </button>
          </div>
        </div>

        <div class="override-form">
          <select v-model="newVersion.stage" class="le-select sm-field">
            <option value="primary">小学</option>
            <option value="junior">初中</option>
            <option value="senior">高中</option>
          </select>
          <input v-model="newVersion.grade" class="le-input sm-field" placeholder="年级如 7" />
          <input v-model="newVersion.term" class="le-input sm-field" placeholder="学期如 上册" />
          <input v-model="newVersion.subject" class="le-input sm-field" placeholder="学科如 数学" />
          <input v-model="newVersion.publisher_version" class="le-input sm-field" placeholder="出版版本如 人教版" />
          <input v-model="newVersion.district" class="le-input sm-field" placeholder="区县(default)" />
          <button type="button" class="le-btn le-btn-primary le-btn-sm" @click="saveVersionOverride">
            保存覆写条目
          </button>
        </div>

        <div class="table-scroll">
          <table class="tj-table">
            <thead>
              <tr>
                <th>学段</th>
                <th>年级/学期</th>
                <th>学科</th>
                <th>出版版本</th>
                <th>区县</th>
                <th>版次/备注</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="(v, idx) in settingsStore.tianjinVersions.slice(0, 60)" :key="idx">
                <td>{{ v.stage }}</td>
                <td>{{ v.grade }} · {{ v.term }}</td>
                <td>{{ v.subject }}</td>
                <td><strong>{{ v.publisher_version }}</strong></td>
                <td>{{ v.district }}</td>
                <td>{{ v.edition_year }} {{ v.notes }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>

      <!-- 试卷蓝图管理 -->
      <div class="tj-block">
        <div class="sub-sec-head">
          <h3>试卷蓝图模板（共 {{ settingsStore.tianjinBlueprints.length }} 套）</h3>
          <div class="inline-actions">
            <button type="button" class="le-btn le-btn-warning le-btn-sm" @click="handleResetBlueprints">
              恢复出厂蓝图
            </button>
          </div>
        </div>

        <div class="bp-cards">
          <div v-for="bp in settingsStore.tianjinBlueprints" :key="bp.id" class="bp-mini-card">
            <div class="bp-mini-head">
              <strong>{{ bp.name }}</strong>
              <span v-if="bp.is_custom" class="le-badge le-badge-blue">自定义覆写</span>
            </div>
            <div class="bp-mini-meta">
              {{ bp.stage }} · {{ bp.subject }} · {{ bp.exam_type }} · {{ bp.total_score }}分 / {{ bp.duration_minutes }}分钟
            </div>
            <button type="button" class="le-btn le-btn-sm" @click="editBlueprintJson(bp)">
              编辑 / 覆写 JSON
            </button>
          </div>
        </div>

        <div v-if="editingBlueprintJson" class="bp-json-editor">
          <h4>编辑蓝图 JSON（总分必须等于各大题分值之和，difficulty_ratio 之和等于 1.0）</h4>
          <textarea v-model="editingBlueprintJson" rows="10" class="le-textarea mono"></textarea>
          <div class="inline-actions mt-8">
            <button type="button" class="le-btn le-btn-sm" @click="editingBlueprintJson = ''">取消</button>
            <button type="button" class="le-btn le-btn-primary le-btn-sm" @click="saveEditedBlueprint">
              保存自定义蓝图
            </button>
          </div>
        </div>
      </div>
    </section>
  </div>
</template>

<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue';
import { useRoute } from 'vue-router';
import type {
  AllLLMRole,
  ExamBlueprint,
  LLMRole,
  TextbookVersionEntry,
} from '@/api/client';
import { useSettingsStore } from '@/stores/settings';
import { useZxxBrowserLogin } from '@/composables/useZxxBrowserLogin';
import { normalizeOptionalNumber } from '@/utils/number';
import { parseSmartEduAuthJson } from '@/utils/zxxAuthHelper';

const route = useRoute();
const settingsStore = useSettingsStore();

const activeTab = ref<'ai' | 'platform' | 'toolchain' | 'tianjin'>('ai');
const noticeMsg = ref('');
const errorMsg = ref('');
const testingRole = ref<LLMRole | null>(null);
const rawAuthJsonDraft = ref('');

const {
  loginState: browserLoginState,
  busy: browserLoginBusy,
  isWaiting: browserLoginWaiting,
  startLogin: startBrowserLoginFlow,
  cancelLogin: cancelBrowserLoginFlow,
  syncStatus: syncBrowserLoginStatus,
} = useZxxBrowserLogin({
  onSucceeded: async (st) => {
    await settingsStore.fetchSettings();
    syncFormsFromStore();
    noticeMsg.value = st.message || '已成功获取官方登录凭据并安全写入 0600 secrets.json。';
  },
  onEnded: (st) => {
    if (st.status === 'failed' || st.status === 'timeout') {
      errorMsg.value = st.message || '官方登录引导未完成，请重新尝试。';
    } else if (st.message) {
      noticeMsg.value = st.message;
    }
  },
  onError: (msg) => {
    errorMsg.value = msg;
  },
});

async function handleStartZxxBrowserLogin() {
  errorMsg.value = '';
  noticeMsg.value = '';
  await startBrowserLoginFlow();
}

async function handleCancelZxxBrowserLogin() {
  errorMsg.value = '';
  const st = await cancelBrowserLoginFlow();
  if (st?.message) {
    noticeMsg.value = st.message;
  }
}

const LLM_ROLES: Array<{ key: AllLLMRole; title: string; desc: string }> = [
  { key: 'default', title: '默认回退槽位 (default)', desc: '子角色留空字段时自动继承此配置' },
  { key: 'vision', title: '视觉识图角色 (vision)', desc: '负责扫描版目录与无文本页多模态识图' },
  { key: 'generation', title: '讲义与智能命题角色 (generation)', desc: '负责六大板块梳理、细目表与试题编写' },
  { key: 'verification', title: '独立二次验算角色 (verification)', desc: '交叉核对答案正确性、LaTeX 与超纲检查' },
];

const PLATFORM_SECRET_KEYS: Array<{
  path: string;
  field: 'cookie' | 'x_nd_auth' | 'access_token' | 'mac_key';
  label: string;
}> = [
  { path: 'zxx_platform.cookie', field: 'cookie', label: 'Cookie' },
  { path: 'zxx_platform.x_nd_auth', field: 'x_nd_auth', label: 'X-ND-AUTH' },
  { path: 'zxx_platform.access_token', field: 'access_token', label: 'Access Token' },
  { path: 'zxx_platform.mac_key', field: 'mac_key', label: 'MAC Key' },
];

const llmForm = reactive<
  Record<
    AllLLMRole,
    {
      base_url: string;
      model: string;
      timeout_seconds: number | string | null;
      temperature: number | string | null;
    }
  >
>({
  default: { base_url: '', model: '', timeout_seconds: 60, temperature: 0.2 },
  vision: { base_url: '', model: '', timeout_seconds: null, temperature: null },
  generation: { base_url: '', model: '', timeout_seconds: null, temperature: null },
  verification: { base_url: '', model: '', timeout_seconds: null, temperature: null },
});

const miscForm = reactive({
  parser: {
    toc_scan_pages: 12 as number | string | null,
    render_dpi: 180 as number | string | null,
    min_text_chars_per_page: 80 as number | string | null,
    provider: 'vlm' as 'vlm' | 'ocr',
    ocr: {
      engine_type: 'generic' as 'mineru' | 'paddleocr' | 'generic',
      endpoint_url: '',
      timeout_seconds: 60 as number | string | null,
    },
  },
  tools: {
    pandoc_bin: 'auto',
    chrome_bin: 'auto',
  },
  paths: {
    local_import_dir: './data/local_imports',
  },
  diagram: {
    crop_dpi: 220 as number | string | null,
    plot: {
      timeout_seconds: 15 as number | string | null,
      max_memory_mb: 512 as number | string | null,
      dpi: 180 as number | string | null,
      fontFamiliesText: 'Noto Sans CJK SC, WenQuanYi Zen Hei, AR PL UMing CN, DejaVu Sans',
    },
  },
  bank: {
    max_import_batch: 200 as number | string | null,
  },
});

const secretDraft = reactive<Record<string, string>>({});

const verFilter = reactive({
  stage: '',
  subject: '',
});

const newVersion = reactive<TextbookVersionEntry>({
  stage: 'junior',
  grade: '7',
  term: '上册',
  subject: '数学',
  publisher_version: '人教版',
  edition_year: '',
  zxx_tag_keywords: [],
  district: 'default',
  notes: '',
});

const editingBlueprintJson = ref('');

function isLocked(path: string): boolean {
  return settingsStore.isFieldLocked(path);
}

function maskedApiKey(role: AllLLMRole): string {
  return settingsStore.settings?.llm[role]?.api_key || '';
}

function maskedPlatformSecret(field: 'cookie' | 'x_nd_auth' | 'access_token' | 'mac_key'): string {
  return settingsStore.settings?.zxx_platform[field] || '';
}

function maskedOcrToken(): string {
  return settingsStore.settings?.parser?.ocr?.api_token || '';
}

function syncFormsFromStore() {
  const s = settingsStore.settings;
  if (!s) return;
  for (const role of ['default', 'vision', 'generation', 'verification'] as AllLLMRole[]) {
    llmForm[role].base_url = s.llm[role].base_url || '';
    llmForm[role].model = s.llm[role].model || '';
    llmForm[role].timeout_seconds = s.llm[role].timeout_seconds;
    llmForm[role].temperature = s.llm[role].temperature;
  }
  miscForm.parser.toc_scan_pages = s.parser.toc_scan_pages;
  miscForm.parser.render_dpi = s.parser.render_dpi;
  miscForm.parser.min_text_chars_per_page = s.parser.min_text_chars_per_page;
  miscForm.parser.provider = s.parser.provider === 'ocr' ? 'ocr' : 'vlm';
  if (s.parser.ocr) {
    miscForm.parser.ocr.engine_type = s.parser.ocr.engine_type || 'generic';
    miscForm.parser.ocr.endpoint_url = s.parser.ocr.endpoint_url || '';
    miscForm.parser.ocr.timeout_seconds = s.parser.ocr.timeout_seconds;
  }
  miscForm.tools.pandoc_bin = s.tools.pandoc_bin || 'auto';
  miscForm.tools.chrome_bin = s.tools.chrome_bin || 'auto';
  miscForm.paths.local_import_dir = s.paths.local_import_dir || '';
  if (s.diagram) {
    miscForm.diagram.crop_dpi = s.diagram.crop_dpi;
    if (s.diagram.plot) {
      miscForm.diagram.plot.timeout_seconds = s.diagram.plot.timeout_seconds;
      miscForm.diagram.plot.max_memory_mb = s.diagram.plot.max_memory_mb;
      miscForm.diagram.plot.dpi = s.diagram.plot.dpi;
      if (Array.isArray(s.diagram.plot.font_families)) {
        miscForm.diagram.plot.fontFamiliesText = s.diagram.plot.font_families.join(', ');
      }
    }
  }
  if (s.bank) {
    miscForm.bank.max_import_batch = s.bank.max_import_batch;
  }
}

async function saveAllLlmSettings() {
  errorMsg.value = '';
  noticeMsg.value = '';
  try {
    const patch: Record<string, Record<string, unknown>> = {};
    for (const role of ['default', 'vision', 'generation', 'verification'] as AllLLMRole[]) {
      const rolePatch: Record<string, unknown> = {};
      if (!isLocked(`llm.${role}.base_url`)) rolePatch.base_url = llmForm[role].base_url.trim();
      if (!isLocked(`llm.${role}.model`)) rolePatch.model = llmForm[role].model.trim();
      if (!isLocked(`llm.${role}.timeout_seconds`)) {
        rolePatch.timeout_seconds = normalizeOptionalNumber(llmForm[role].timeout_seconds);
      }
      if (!isLocked(`llm.${role}.temperature`)) {
        rolePatch.temperature = normalizeOptionalNumber(llmForm[role].temperature);
      }
      patch[role] = rolePatch;
    }
    await settingsStore.saveNonSecretSettings({ llm: patch });
    syncFormsFromStore();
    noticeMsg.value = '非敏感 AI 模型配置已持久化保存至 SQLite。';
  } catch (err) {
    errorMsg.value = err instanceof Error ? err.message : '保存 AI 配置失败';
  }
}

async function saveSingleSecret(keyPath: string) {
  const val = (secretDraft[keyPath] || '').trim();
  if (!val) return;
  errorMsg.value = '';
  noticeMsg.value = '';
  try {
    await settingsStore.saveSecrets({ [keyPath]: val });
    secretDraft[keyPath] = '';
    noticeMsg.value = `凭据 ${keyPath} 已写入 0600 权限 secrets.json（仅展示脱敏掩码）。`;
  } catch (err) {
    errorMsg.value = err instanceof Error ? err.message : '写入凭据失败';
  }
}

async function importSmartEduAuthJson() {
  errorMsg.value = '';
  noticeMsg.value = '';
  try {
    const { accessToken, macKey } = parseSmartEduAuthJson(rawAuthJsonDraft.value);
    await settingsStore.saveSecrets({
      'zxx_platform.access_token': accessToken,
      'zxx_platform.mac_key': macKey,
    });
    rawAuthJsonDraft.value = '';
    noticeMsg.value = '已从本人登录 JSON 提取并保存 access_token 与 mac_key 至 0600 secrets.json。';
  } catch (err) {
    errorMsg.value = err instanceof Error ? err.message : '解析平台凭据 JSON 失败';
  }
}

async function deleteSingleSecret(keyPath: string) {
  errorMsg.value = '';
  noticeMsg.value = '';
  try {
    await settingsStore.removeSecret(keyPath);
    noticeMsg.value = `凭据 ${keyPath} 已从本地凭据存储移除。`;
  } catch (err) {
    errorMsg.value = err instanceof Error ? err.message : '清除凭据失败';
  }
}

async function runLlmTest(role: LLMRole) {
  testingRole.value = role;
  errorMsg.value = '';
  try {
    await settingsStore.testLlmRole(role);
  } catch (err) {
    errorMsg.value = err instanceof Error ? err.message : '连通测试失败';
  } finally {
    testingRole.value = null;
  }
}

async function saveMiscSettings() {
  errorMsg.value = '';
  noticeMsg.value = '';
  try {
    const parserPatch: Record<string, unknown> = {};
    if (!isLocked('parser.toc_scan_pages')) {
      parserPatch.toc_scan_pages = normalizeOptionalNumber(miscForm.parser.toc_scan_pages);
    }
    if (!isLocked('parser.render_dpi')) {
      parserPatch.render_dpi = normalizeOptionalNumber(miscForm.parser.render_dpi);
    }
    if (!isLocked('parser.min_text_chars_per_page')) {
      parserPatch.min_text_chars_per_page = normalizeOptionalNumber(
        miscForm.parser.min_text_chars_per_page,
      );
    }
    if (!isLocked('parser.provider')) {
      parserPatch.provider = miscForm.parser.provider;
    }

    // 严格只提交非敏感 OCR 配置字段，绝不包含 api_token
    const ocrPatch: Record<string, unknown> = {};
    if (!isLocked('parser.ocr.engine_type')) {
      ocrPatch.engine_type = miscForm.parser.ocr.engine_type;
    }
    if (!isLocked('parser.ocr.endpoint_url')) {
      ocrPatch.endpoint_url = miscForm.parser.ocr.endpoint_url.trim();
    }
    if (!isLocked('parser.ocr.timeout_seconds')) {
      ocrPatch.timeout_seconds = normalizeOptionalNumber(miscForm.parser.ocr.timeout_seconds);
    }
    if (Object.keys(ocrPatch).length > 0) {
      parserPatch.ocr = ocrPatch;
    }

    const toolsPatch: Record<string, unknown> = {};
    if (!isLocked('tools.pandoc_bin')) {
      toolsPatch.pandoc_bin = miscForm.tools.pandoc_bin.trim() || 'auto';
    }
    if (!isLocked('tools.chrome_bin')) {
      toolsPatch.chrome_bin = miscForm.tools.chrome_bin.trim() || 'auto';
    }

    const pathsPatch: Record<string, unknown> = {};
    if (!isLocked('paths.local_import_dir')) {
      pathsPatch.local_import_dir = miscForm.paths.local_import_dir.trim();
    }

    const diagramPatch: Record<string, unknown> = {};
    if (!isLocked('diagram.crop_dpi')) {
      diagramPatch.crop_dpi = normalizeOptionalNumber(miscForm.diagram.crop_dpi);
    }
    const plotPatch: Record<string, unknown> = {};
    if (!isLocked('diagram.plot.timeout_seconds')) {
      plotPatch.timeout_seconds = normalizeOptionalNumber(miscForm.diagram.plot.timeout_seconds);
    }
    if (!isLocked('diagram.plot.max_memory_mb')) {
      plotPatch.max_memory_mb = normalizeOptionalNumber(miscForm.diagram.plot.max_memory_mb);
    }
    if (!isLocked('diagram.plot.dpi')) {
      plotPatch.dpi = normalizeOptionalNumber(miscForm.diagram.plot.dpi);
    }
    if (!isLocked('diagram.plot.font_families')) {
      const fonts = miscForm.diagram.plot.fontFamiliesText
        .split(/[,，]/)
        .map((f) => f.trim())
        .filter(Boolean);
      if (fonts.length > 0) {
        plotPatch.font_families = fonts;
      }
    }
    if (Object.keys(plotPatch).length > 0) {
      diagramPatch.plot = plotPatch;
    }

    const payload: Record<string, unknown> = {};
    if (Object.keys(parserPatch).length > 0) payload.parser = parserPatch;
    if (Object.keys(toolsPatch).length > 0) payload.tools = toolsPatch;
    if (Object.keys(pathsPatch).length > 0) payload.paths = pathsPatch;
    if (Object.keys(diagramPatch).length > 0) payload.diagram = diagramPatch;
    if (!isLocked('bank.max_import_batch')) {
      const maxBatch = normalizeOptionalNumber(miscForm.bank.max_import_batch);
      if (maxBatch !== null) {
        payload.bank = { max_import_batch: maxBatch };
      }
    }

    await settingsStore.saveNonSecretSettings(payload);
    syncFormsFromStore();
    noticeMsg.value = '解析、OCR 引擎、裁图绘图与题库参数配置已保存。';
  } catch (err) {
    errorMsg.value = err instanceof Error ? err.message : '保存系统配置失败';
  }
}

async function loadVersions() {
  errorMsg.value = '';
  try {
    await settingsStore.fetchTianjinVersions({
      stage: verFilter.stage || undefined,
      subject: verFilter.subject.trim() || undefined,
    });
  } catch (err) {
    errorMsg.value = err instanceof Error ? err.message : '加载天津教材版本映射失败';
  }
}

async function saveVersionOverride() {
  errorMsg.value = '';
  noticeMsg.value = '';
  try {
    await settingsStore.saveTianjinVersionOverride({ ...newVersion });
    noticeMsg.value = '天津教材版本映射覆写已保存。';
  } catch (err) {
    errorMsg.value = err instanceof Error ? err.message : '保存版本映射失败';
  }
}

async function handleResetVersions() {
  if (!window.confirm('确定清空自定义覆写，恢复天津教材版本映射出厂基线吗？')) return;
  errorMsg.value = '';
  noticeMsg.value = '';
  try {
    const res = await settingsStore.resetTianjinVersions();
    noticeMsg.value = res.message;
  } catch (err) {
    errorMsg.value = err instanceof Error ? err.message : '恢复天津版本映射失败';
  }
}

function editBlueprintJson(bp: ExamBlueprint) {
  editingBlueprintJson.value = JSON.stringify(bp, null, 2);
}

async function saveEditedBlueprint() {
  errorMsg.value = '';
  noticeMsg.value = '';
  try {
    const parsed = JSON.parse(editingBlueprintJson.value) as ExamBlueprint;
    await settingsStore.saveTianjinBlueprint(parsed);
    editingBlueprintJson.value = '';
    noticeMsg.value = '自定义天津试卷蓝图校验通过并已保存。';
  } catch (err) {
    errorMsg.value = err instanceof Error ? err.message : '保存蓝图失败，请核对 JSON 与分值之和';
  }
}

async function handleResetBlueprints() {
  if (!window.confirm('确定恢复全部天津试卷蓝图至出厂基线吗？')) return;
  errorMsg.value = '';
  noticeMsg.value = '';
  try {
    const res = await settingsStore.resetTianjinBlueprints();
    noticeMsg.value = res.message;
  } catch (err) {
    errorMsg.value = err instanceof Error ? err.message : '恢复天津试卷蓝图失败';
  }
}

async function handleExportBundle() {
  try {
    const bundle = await settingsStore.exportTianjinBundle();
    const blob = new Blob([JSON.stringify(bundle, null, 2)], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `tianjin_bundle_${new Date().toISOString().slice(0, 10)}.json`;
    a.click();
    URL.revokeObjectURL(url);
  } catch (err) {
    errorMsg.value = err instanceof Error ? err.message : '导出配置包失败';
  }
}

async function handleImportBundleFile(event: Event) {
  const input = event.target as HTMLInputElement;
  const file = input.files?.[0];
  if (!file) return;
  errorMsg.value = '';
  noticeMsg.value = '';
  try {
    const raw = await file.text();
    const parsed = JSON.parse(raw) as Record<string, unknown>;
    const stats = await settingsStore.importTianjinBundle(parsed);
    noticeMsg.value = `配置包导入完成：${JSON.stringify(stats)}`;
  } catch (err) {
    errorMsg.value = err instanceof Error ? err.message : '导入配置包失败';
  } finally {
    input.value = '';
  }
}

onMounted(async () => {
  const queryTab = typeof route.query.tab === 'string' ? route.query.tab : '';
  if (queryTab === 'ai' || queryTab === 'platform' || queryTab === 'toolchain' || queryTab === 'tianjin') {
    activeTab.value = queryTab;
  }
  await Promise.all([
    settingsStore.fetchSettings().then(syncFormsFromStore).catch(() => undefined),
    settingsStore.fetchToolchain(),
    settingsStore.fetchTianjinVersions().catch(() => undefined),
    settingsStore.fetchTianjinBlueprints().catch(() => undefined),
    syncBrowserLoginStatus().catch(() => undefined),
  ]);
});
</script>

<style scoped>
.settings-tabs {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 16px;
}
.auth-helper-box {
  background: #f8fafc;
  border: 1px solid #cbd5e1;
  border-radius: 8px;
  padding: 12px 14px;
}
.browser-login-box {
  background: #eff6ff;
  border: 1px solid #bfdbfe;
  border-radius: 8px;
  padding: 12px 14px;
}
.browser-login-head {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
}
.browser-login-desc {
  font-size: 12px;
  color: #1e3a8a;
  line-height: 1.6;
}
.browser-login-actions {
  display: flex;
  gap: 8px;
  align-items: center;
}
.browser-login-status {
  margin-top: 10px;
  padding-top: 8px;
  border-top: 1px dashed #93c5fd;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  font-size: 12px;
  color: #1e293b;
}
.browser-login-msg {
  flex: 1;
}
.auth-helper-title {
  font-weight: 600;
  color: #0f172a;
  margin-bottom: 6px;
  font-size: 13px;
}
.auth-helper-steps {
  margin: 0 0 10px 18px;
  padding: 0;
  font-size: 12px;
  color: #334155;
  line-height: 1.7;
}
.auth-helper-steps code {
  background: #e2e8f0;
  padding: 1px 4px;
  border-radius: 4px;
  font-size: 11px;
}
.auth-helper-input-row {
  display: flex;
  gap: 10px;
  align-items: flex-start;
}
.sec-head {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  margin-bottom: 14px;
}
.sec-head .le-card-title {
  margin: 0;
}
.roles-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 14px;
}
@media (max-width: 960px) {
  .roles-grid {
    grid-template-columns: 1fr;
  }
}
.role-card {
  border: 1px solid #e2e8f0;
  border-radius: 10px;
  padding: 14px 16px;
  background: #fbfdff;
}
.role-head {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  margin-bottom: 10px;
}
.role-desc {
  font-size: 12px;
  color: #64748b;
}
.secret-row {
  margin-top: 12px;
  padding-top: 10px;
  border-top: 1px dashed #cbd5e1;
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: flex-end;
}
.secret-input-col {
  flex: 1;
  min-width: 200px;
}
.secret-btns {
  display: flex;
  gap: 6px;
}
.sub-sec-title {
  margin: 10px 0 10px;
  font-size: 14px;
  color: #0f172a;
}
.mb-16 {
  margin-bottom: 16px;
}
.mb-14 {
  margin-bottom: 14px;
}
.mb-10 {
  margin-bottom: 10px;
}
.ocr-panel {
  border: 1px solid #cbd5e1;
  border-radius: 8px;
  padding: 12px 14px;
  background: #fbfdff;
}
.secret-row-card {
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  padding: 10px 12px;
  background: #f8fafc;
}
.inline-secret-actions {
  display: flex;
  gap: 6px;
  margin-top: 6px;
}
.tool-card {
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  padding: 14px;
  background: #fbfdff;
}
.tool-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 8px;
  font-size: 14px;
}
.tool-meta {
  font-size: 12px;
  color: #475569;
  word-break: break-all;
}
.sub-note {
  margin: 2px 0 0;
  font-size: 12px;
  color: #64748b;
}
.bundle-btns {
  display: flex;
  gap: 8px;
}
.upload-lbl {
  cursor: pointer;
}
.tj-block {
  margin-top: 16px;
  padding-top: 14px;
  border-top: 1px solid #e2e8f0;
}
.sub-sec-head {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  margin-bottom: 10px;
}
.sub-sec-head h3 {
  margin: 0;
  font-size: 15px;
}
.inline-actions {
  display: flex;
  gap: 8px;
  align-items: center;
}
.filter-sm {
  width: 120px;
}
.override-form {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-bottom: 10px;
}
.sm-field {
  width: 120px;
}
.table-scroll {
  max-height: 280px;
  overflow: auto;
  border: 1px solid #e2e8f0;
  border-radius: 6px;
}
.tj-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 12px;
}
.tj-table th,
.tj-table td {
  padding: 6px 10px;
  border-bottom: 1px solid #e2e8f0;
  text-align: left;
}
.tj-table th {
  background: #f8fafc;
  position: sticky;
  top: 0;
}
.bp-cards {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(260px, 1fr));
  gap: 10px;
}
.bp-mini-card {
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  padding: 10px 12px;
  background: #f8fafc;
}
.bp-mini-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  font-size: 13px;
  margin-bottom: 4px;
}
.bp-mini-meta {
  font-size: 12px;
  color: #64748b;
  margin-bottom: 8px;
}
.bp-json-editor {
  margin-top: 12px;
  padding: 12px;
  background: #f8fafc;
  border: 1px solid #cbd5e1;
  border-radius: 8px;
}
.mono {
  font-family: ui-monospace, monospace;
}
.mt-8 {
  margin-top: 8px;
}
</style>
