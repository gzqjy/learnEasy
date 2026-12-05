<template>
  <div class="le-page">
    <div class="le-page-header">
      <div>
        <div class="breadcrumb">
          <RouterLink v-if="guide?.textbook_id" :to="`/textbooks/${guide.textbook_id}`">
            ← 返回教材工作台
          </RouterLink>
          <RouterLink v-else to="/">← 返回教材书架</RouterLink>
        </div>
        <h1 class="le-page-title">
          {{ activeWorkspace === 'topic' ? '跨单元 / 跨册总复习专题工作台' : '六大板块知识点讲义工作台' }}
        </h1>
        <p class="le-page-subtitle">
          {{
            activeWorkspace === 'topic'
              ? '支持同段同科多教材多单元期中期末横向串联、知识脉络图谱、在线修订、单步回滚与三格式导出'
              : '含知识脉络思维导图、核心知识点、重难点剖析、易错点辨析、典型例题精讲与天津考情提示'
          }}
        </p>
      </div>

      <div v-if="activeWorkspace === 'single' && unitId" class="header-controls">
        <select v-model="granularity" class="le-select gran-select" @change="loadGuide">
          <option value="unit">整单元整合 (unit)</option>
          <option value="lesson">单课节精细 (lesson)</option>
        </select>

        <button
          type="button"
          class="le-btn le-btn-primary"
          :disabled="generating"
          @click="handleGenerate"
        >
          {{ generating ? '已提交生成任务...' : guide ? '重新生成讲义' : 'AI 生成讲义' }}
        </button>

        <template v-if="guide">
          <button type="button" class="le-btn" @click="editMode = !editMode">
            {{ editMode ? '预览阅读模式' : '在线编辑六大板块' }}
          </button>
          <button
            v-if="editMode"
            type="button"
            class="le-btn le-btn-success"
            :disabled="saving"
            @click="handleSave"
          >
            {{ saving ? '保存中...' : '保存修订' }}
          </button>
          <button
            type="button"
            class="le-btn le-btn-warning"
            :disabled="!guide.has_previous_snapshot || saving"
            @click="handleRollback"
          >
            单步回滚
          </button>
          <div class="export-group">
            <a :href="apiClient.getKnowledgeExportUrl(guide.id, 'pdf')" class="le-btn le-btn-sm">
              导出 PDF
            </a>
            <a :href="apiClient.getKnowledgeExportUrl(guide.id, 'docx')" class="le-btn le-btn-sm">
              导出 Word
            </a>
            <a :href="apiClient.getKnowledgeExportUrl(guide.id, 'md')" class="le-btn le-btn-sm">
              导出 MD
            </a>
          </div>
        </template>
      </div>
    </div>

    <div class="workspace-tabs">
      <button
        type="button"
        class="le-btn"
        :class="{ 'le-btn-primary': activeWorkspace === 'single' }"
        data-testid="tab-single-guide"
        @click="activeWorkspace = 'single'"
      >
        单单元/课节讲义
      </button>
      <button
        type="button"
        class="le-btn"
        :class="{ 'le-btn-primary': activeWorkspace === 'topic' }"
        data-testid="tab-topic-review"
        @click="switchToTopicWorkspace"
      >
        跨单元/跨册总复习专题
      </button>
    </div>

    <div v-if="noticeMsg" class="le-alert le-alert-success">{{ noticeMsg }}</div>
    <div v-if="errorMsg" class="le-alert le-alert-danger">{{ errorMsg }}</div>

    <!-- ==================== 模式 A：单单元/课节六大板块讲义 ==================== -->
    <template v-if="activeWorkspace === 'single'">
      <div v-if="!unitId" class="le-card empty-box">
        <p>当前未指定教材单元 ID，请从「教材书架 → 目录与解析工作台」选择单元进入单单元讲义，或切换至「跨单元/跨册总复习专题」。</p>
        <button type="button" class="le-btn le-btn-primary" @click="switchToTopicWorkspace">
          前往跨单元/跨册总复习专题
        </button>
      </div>

      <div v-else-if="loading" class="le-card empty-box">正在加载知识点讲义...</div>

      <div v-else-if="!guide" class="le-card empty-box">
        <p>当前单元（粒度：{{ granularity === 'unit' ? '整单元' : '单课节' }}）尚未生成知识点讲义。</p>
        <p class="hint-sub">注意：生成讲义前，请先在教材工作台完成本单元的逐页混合解析。</p>
        <button type="button" class="le-btn le-btn-primary" @click="handleGenerate">
          立即生成六大板块讲义
        </button>
      </div>

    <div v-else class="guide-layout">
      <div class="version-bar le-card">
        <div class="ver-left">
          <span class="le-badge le-badge-blue">版本 v{{ guide.version }}</span>
          <span v-if="guide.is_user_edited" class="le-badge le-badge-green">已人工精编修订</span>
          <span v-else class="le-badge">AI 初版生成</span>
          <span class="ver-time">最近更新：{{ guide.updated_at }}</span>
        </div>
      </div>

      <!-- 1. 知识脉络导图 -->
      <section class="le-card">
        <h2 class="le-card-title">一、知识脉络思维导图</h2>
        <div v-if="editMode" class="le-field mb-12">
          <label class="le-field-label">Mermaid 导图源码（实时安全预览）</label>
          <textarea v-model="draftSections.mindmap_mermaid" rows="6" class="le-textarea mono"></textarea>
        </div>
        <MermaidDiagram :code="draftSections.mindmap_mermaid" title="单元知识结构图" />
      </section>

      <!-- 2. 核心知识点 -->
      <section class="le-card">
        <div class="sec-head">
          <h2 class="le-card-title">二、核心知识点精讲</h2>
          <button v-if="editMode" type="button" class="le-btn le-btn-sm" @click="addCorePoint">
            + 新增知识点
          </button>
        </div>

        <div v-for="(pt, idx) in draftSections.core_points" :key="idx" class="sub-item-card">
          <template v-if="editMode">
            <div class="item-edit-row">
              <input v-model="pt.title" class="le-input" placeholder="知识点标题" />
              <input
                :value="pt.page_refs.join(',')"
                class="le-input refs-input"
                placeholder="页码如 12,13"
                @input="updatePageRefs(idx, ($event.target as HTMLInputElement).value)"
              />
              <button type="button" class="le-btn le-btn-danger le-btn-sm" @click="draftSections.core_points.splice(idx, 1)">
                删除
              </button>
            </div>
            <input v-model="pt.summary" class="le-input mb-6" placeholder="核心摘要" />
            <textarea v-model="pt.detail_md" rows="4" class="le-textarea" placeholder="详细解析（支持 Markdown 与 LaTeX 公式）"></textarea>
          </template>
          <template v-else>
            <div class="item-header">
              <strong>{{ idx + 1 }}. {{ pt.title }}</strong>
              <span v-if="pt.page_refs.length" class="le-badge">
                教材 P{{ pt.page_refs.join(', P') }}
              </span>
            </div>
            <p v-if="pt.summary" class="item-summary">{{ pt.summary }}</p>
            <MarkdownLatexView v-if="pt.detail_md" :content="pt.detail_md" />
          </template>
        </div>
      </section>

      <!-- 3. 重难点剖析 -->
      <section class="le-card">
        <div class="sec-head">
          <h2 class="le-card-title">三、重难点突破剖析</h2>
          <button v-if="editMode" type="button" class="le-btn le-btn-sm" @click="addDifficultyItem">
            + 新增重难点
          </button>
        </div>
        <div v-for="(item, idx) in draftSections.key_difficulties" :key="idx" class="sub-item-card">
          <template v-if="editMode">
            <div class="item-edit-row">
              <input
                :value="asText(item.title)"
                class="le-input"
                placeholder="重难点标题"
                @input="setField(item, 'title', ($event.target as HTMLInputElement).value)"
              />
              <button type="button" class="le-btn le-btn-danger le-btn-sm" @click="draftSections.key_difficulties.splice(idx, 1)">
                删除
              </button>
            </div>
            <textarea
              :value="asText(item.difficulty_analysis)"
              rows="2"
              class="le-textarea mb-6"
              placeholder="难点成因剖析"
              @input="setField(item, 'difficulty_analysis', ($event.target as HTMLTextAreaElement).value)"
            ></textarea>
            <textarea
              :value="asText(item.breakthrough_method)"
              rows="2"
              class="le-textarea"
              placeholder="突破方法与解题策略"
              @input="setField(item, 'breakthrough_method', ($event.target as HTMLTextAreaElement).value)"
            ></textarea>
          </template>
          <template v-else>
            <div class="item-header">
              <strong>{{ item.title || item.topic || `重难点 ${idx + 1}` }}</strong>
            </div>
            <div v-for="(val, key) in filterDisplayFields(item)" :key="key" class="kv-block">
              <span class="kv-label">{{ formatDictFieldLabel(String(key)) }}：</span>
              <MarkdownLatexView :content="String(val)" />
            </div>
          </template>
        </div>
      </section>

      <!-- 4. 易错点辨析 -->
      <section class="le-card">
        <div class="sec-head">
          <h2 class="le-card-title">四、高频易错点辨析</h2>
          <button v-if="editMode" type="button" class="le-btn le-btn-sm" @click="addPitfallItem">
            + 新增易错点
          </button>
        </div>
        <div v-for="(item, idx) in draftSections.common_pitfalls" :key="idx" class="sub-item-card pitfall-card">
          <template v-if="editMode">
            <div class="item-edit-row">
              <input
                :value="asText(item.title)"
                class="le-input"
                placeholder="易错点标题"
                @input="setField(item, 'title', ($event.target as HTMLInputElement).value)"
              />
              <button type="button" class="le-btn le-btn-danger le-btn-sm" @click="draftSections.common_pitfalls.splice(idx, 1)">
                删除
              </button>
            </div>
            <textarea
              :value="asText(item.misconception)"
              rows="2"
              class="le-textarea mb-6"
              placeholder="常见误区"
              @input="setField(item, 'misconception', ($event.target as HTMLTextAreaElement).value)"
            ></textarea>
            <textarea
              :value="asText(item.correction)"
              rows="2"
              class="le-textarea"
              placeholder="纠偏正解"
              @input="setField(item, 'correction', ($event.target as HTMLTextAreaElement).value)"
            ></textarea>
          </template>
          <template v-else>
            <div class="item-header">
              <strong>{{ item.title || `易错点 ${idx + 1}` }}</strong>
            </div>
            <div v-for="(val, key) in filterDisplayFields(item)" :key="key" class="kv-block">
              <span class="kv-label">{{ formatDictFieldLabel(String(key)) }}：</span>
              <MarkdownLatexView :content="String(val)" />
            </div>
          </template>
        </div>
      </section>

      <!-- 5. 典型例题精讲 -->
      <section class="le-card">
        <div class="sec-head">
          <h2 class="le-card-title">五、典型例题与变式训练</h2>
          <button v-if="editMode" type="button" class="le-btn le-btn-sm" @click="addExample">
            + 新增例题
          </button>
        </div>
        <div v-for="(ex, idx) in draftSections.worked_examples" :key="idx" class="sub-item-card">
          <template v-if="editMode">
            <div class="item-edit-row">
              <input v-model="ex.title" class="le-input" placeholder="例题标题" />
              <button type="button" class="le-btn le-btn-danger le-btn-sm" @click="draftSections.worked_examples.splice(idx, 1)">
                删除
              </button>
            </div>
            <textarea v-model="ex.problem_md" rows="3" class="le-textarea mb-6" placeholder="例题题干"></textarea>
            <textarea v-model="ex.hint_md" rows="2" class="le-textarea mb-6" placeholder="思路点拨"></textarea>
            <textarea v-model="ex.solution_md" rows="3" class="le-textarea mb-6" placeholder="规范解答"></textarea>
            <textarea v-model="ex.variation_md" rows="2" class="le-textarea" placeholder="变式巩固"></textarea>
          </template>
          <template v-else>
            <div class="item-header">
              <strong>例 {{ idx + 1 }}：{{ ex.title }}</strong>
            </div>
            <div class="ex-part">
              <span class="ex-tag">题干</span>
              <MarkdownLatexView :content="ex.problem_md" />
            </div>
            <div v-if="ex.hint_md" class="ex-part">
              <span class="ex-tag">思路点拨</span>
              <MarkdownLatexView :content="ex.hint_md" />
            </div>
            <div v-if="ex.solution_md" class="ex-part">
              <span class="ex-tag">规范解答</span>
              <MarkdownLatexView :content="ex.solution_md" />
            </div>
            <div v-if="ex.variation_md" class="ex-part">
              <span class="ex-tag">变式训练</span>
              <MarkdownLatexView :content="ex.variation_md" />
            </div>
          </template>
        </div>
      </section>

      <!-- 6. 天津考情提示 -->
      <section class="le-card">
        <div class="sec-head">
          <h2 class="le-card-title">六、天津本地考情与命题导向提示</h2>
          <button v-if="editMode" type="button" class="le-btn le-btn-sm" @click="draftSections.tianjin_exam_tips.push('')">
            + 新增考情提示
          </button>
        </div>
        <div v-if="editMode" class="tips-edit">
          <div v-for="(_tip, idx) in draftSections.tianjin_exam_tips" :key="idx" class="item-edit-row">
            <input v-model="draftSections.tianjin_exam_tips[idx]" class="le-input" placeholder="考情提示内容" />
            <button type="button" class="le-btn le-btn-danger le-btn-sm" @click="draftSections.tianjin_exam_tips.splice(idx, 1)">
              删
            </button>
          </div>
        </div>
        <ul v-else class="tips-list">
          <li v-for="(tip, idx) in draftSections.tianjin_exam_tips" :key="idx">
            <MarkdownLatexView :content="tip" />
          </li>
        </ul>
      </section>

      <!-- 讲义配图资产管理 -->
      <section class="le-card">
        <h2 class="le-card-title">讲义配图资产管理</h2>
        <FigureUploader
          owner-type="knowledge"
          :owner-id="guide.id"
          :assets="guideFigures"
          :default-textbook-id="guide.textbook_id"
          @changed="loadFigures"
        />
      </section>
    </div>
    </template>

    <!-- ==================== 模式 B：跨单元/跨册总复习专题 ==================== -->
    <template v-else>
      <section class="le-card">
        <div class="sec-head">
          <h2 class="le-card-title">新建跨单元 / 跨册期中期末总复习专题</h2>
          <button type="button" class="le-btn le-btn-sm" @click="loadTopicScopeResources">
            刷新教材与单元
          </button>
        </div>

        <div class="le-grid-4 mb-12">
          <div class="le-field">
            <label class="le-field-label">专题名称 *</label>
            <input
              v-model="topicForm.title"
              class="le-input"
              placeholder="如：七年级数学期中总复习专题"
              data-testid="topic-title-input"
            />
          </div>
          <div class="le-field">
            <label class="le-field-label">学段 *</label>
            <select
              v-model="topicForm.stage"
              class="le-select"
              data-testid="topic-stage-select"
              @change="onTopicMetaChange"
            >
              <option value="primary">小学</option>
              <option value="junior">初中</option>
              <option value="senior">高中</option>
            </select>
          </div>
          <div class="le-field">
            <label class="le-field-label">学科 *</label>
            <input
              v-model="topicForm.subject"
              class="le-input"
              placeholder="如：数学 / 语文 / 英语"
              data-testid="topic-subject-input"
              @change="onTopicMetaChange"
            />
          </div>
          <div class="le-field">
            <label class="le-field-label">年级标注（可选）</label>
            <input v-model="topicForm.grade" class="le-input" placeholder="如：七年级" />
          </div>
        </div>

        <div class="topic-units-box">
          <div class="topic-units-head">
            <strong>选择同段同科教材单元（支持跨册多选，已选 {{ topicForm.unitIds.length }} 个）</strong>
          </div>
          <div v-if="topicBooksWithUnits.length === 0" class="hint-sub">
            当前学段与学科下暂无已划分目录单元的教材，请先前往教材书架导入并划分目录。
          </div>
          <div v-else class="topic-books-grid">
            <div v-for="entry in topicBooksWithUnits" :key="entry.book.id" class="topic-book-group">
              <div class="topic-book-title">
                {{ entry.book.title }}（{{ entry.book.grade }}年级{{ entry.book.term }}）
              </div>
              <div class="topic-unit-checks">
                <label v-for="u in entry.units" :key="u.id" class="topic-unit-check">
                  <input
                    type="checkbox"
                    :value="u.id"
                    :checked="topicForm.unitIds.includes(u.id)"
                    :data-testid="`topic-unit-${u.id}`"
                    @change="toggleTopicUnit(u.id)"
                  />
                  <span>{{ u.level === 'lesson' ? '└ ' : '' }}{{ u.title }}（P{{ u.start_page }}-{{ u.end_page }}）</span>
                </label>
              </div>
            </div>
          </div>
        </div>

        <div class="topic-gen-actions">
          <button
            type="button"
            class="le-btn le-btn-primary"
            :disabled="topicGenerating || topicForm.unitIds.length === 0 || !topicForm.title.trim()"
            data-testid="topic-generate-btn"
            @click="handleGenerateTopicReview"
          >
            {{ topicGenerating ? '正在综合串联生成专题...' : '生成跨单元总复习专题' }}
          </button>
        </div>
      </section>

      <!-- 已有专题切换列表 -->
      <section class="le-card">
        <div class="sec-head">
          <h2 class="le-card-title">已生成的跨单元复习专题（{{ topicReviews.length }} 份）</h2>
          <button type="button" class="le-btn le-btn-sm" @click="loadTopicReviews">刷新列表</button>
        </div>
        <div v-if="topicReviews.length === 0" class="hint-sub">
          暂无跨单元总复习专题记录，请在上方选择单元后生成。
        </div>
        <div v-else class="topic-pills">
          <div
            v-for="tr in topicReviews"
            :key="tr.id"
            class="topic-pill"
            :class="{ active: activeTopic?.id === tr.id }"
          >
            <button type="button" class="topic-pill-btn" @click="selectTopicReview(tr)">
              <strong>{{ tr.title }}</strong>
              <span class="le-badge le-badge-blue">{{ tr.subject }}</span>
              <span class="le-badge">v{{ tr.version }}</span>
            </button>
          </div>
        </div>
      </section>

      <!-- 选中专题的六大板块展示、修订、回滚与导出 -->
      <div v-if="activeTopic" class="guide-layout">
        <div class="version-bar le-card">
          <div class="ver-left">
            <strong>{{ activeTopic.title }}</strong>
            <span class="le-badge le-badge-blue">版本 v{{ activeTopic.version }}</span>
            <span v-if="activeTopic.is_user_edited" class="le-badge le-badge-green">已人工精编修订</span>
            <span v-else class="le-badge">AI 初版生成</span>
            <span class="ver-time">最近更新：{{ activeTopic.updated_at }}</span>
          </div>
          <div class="header-controls">
            <button
              type="button"
              class="le-btn le-btn-sm"
              data-testid="topic-edit-toggle"
              @click="topicEditMode = !topicEditMode"
            >
              {{ topicEditMode ? '预览阅读模式' : '在线编辑专题' }}
            </button>
            <button
              v-if="topicEditMode"
              type="button"
              class="le-btn le-btn-success le-btn-sm"
              :disabled="topicSaving"
              data-testid="topic-save-btn"
              @click="handleSaveTopicReview"
            >
              {{ topicSaving ? '保存中...' : '保存修订' }}
            </button>
            <button
              type="button"
              class="le-btn le-btn-warning le-btn-sm"
              :disabled="!activeTopic.has_previous_snapshot || topicSaving"
              data-testid="topic-rollback-btn"
              @click="handleRollbackTopicReview"
            >
              单步回滚
            </button>
            <button
              type="button"
              class="le-btn le-btn-danger le-btn-sm"
              :disabled="topicSaving"
              data-testid="topic-delete-btn"
              @click="handleDeleteTopicReview"
            >
              删除专题
            </button>
            <div class="export-group">
              <a
                :href="apiClient.getTopicReviewExportUrl(activeTopic.id, 'pdf')"
                class="le-btn le-btn-sm"
                data-testid="topic-export-pdf"
              >
                导出 PDF
              </a>
              <a
                :href="apiClient.getTopicReviewExportUrl(activeTopic.id, 'docx')"
                class="le-btn le-btn-sm"
                data-testid="topic-export-docx"
              >
                导出 Word
              </a>
              <a
                :href="apiClient.getTopicReviewExportUrl(activeTopic.id, 'md')"
                class="le-btn le-btn-sm"
                data-testid="topic-export-md"
              >
                导出 MD
              </a>
            </div>
          </div>
        </div>

        <section v-if="topicEditMode" class="le-card">
          <div class="le-field">
            <label class="le-field-label">专题标题</label>
            <input v-model="topicDraftTitle" class="le-input" />
          </div>
        </section>

        <!-- 1. 跨单元知识脉络图 -->
        <section class="le-card">
          <h2 class="le-card-title">一、跨单元知识脉络思维导图</h2>
          <div v-if="topicEditMode" class="le-field mb-12">
            <label class="le-field-label">Mermaid 导图源码（实时安全预览）</label>
            <textarea v-model="topicDraftSections.mindmap_mermaid" rows="6" class="le-textarea mono"></textarea>
          </div>
          <MermaidDiagram :code="topicDraftSections.mindmap_mermaid" title="跨单元专题知识网络" />
        </section>

        <!-- 2. 跨单元核心主题 -->
        <section class="le-card">
          <div class="sec-head">
            <h2 class="le-card-title">二、跨单元整合核心主题</h2>
            <button v-if="topicEditMode" type="button" class="le-btn le-btn-sm" @click="addTopicTheme">
              + 新增主题
            </button>
          </div>
          <div v-for="(item, idx) in topicDraftSections.cross_unit_themes" :key="idx" class="sub-item-card">
            <template v-if="topicEditMode">
              <div class="item-edit-row">
                <input
                  :value="asText(item.title)"
                  class="le-input"
                  placeholder="主题名称"
                  @input="setField(item, 'title', ($event.target as HTMLInputElement).value)"
                />
                <button type="button" class="le-btn le-btn-danger le-btn-sm" @click="topicDraftSections.cross_unit_themes.splice(idx, 1)">
                  删除
                </button>
              </div>
              <textarea
                :value="asText(item.summary)"
                rows="2"
                class="le-textarea mb-6"
                placeholder="主题综合概述"
                @input="setField(item, 'summary', ($event.target as HTMLTextAreaElement).value)"
              ></textarea>
              <input
                :value="asText(item.unit_titles)"
                class="le-input mb-6"
                placeholder="关联单元（顿号分隔）"
                @input="setArrayField(item, 'unit_titles', ($event.target as HTMLInputElement).value)"
              />
              <input
                :value="asText(item.core_ideas)"
                class="le-input"
                placeholder="核心思想方法（顿号分隔）"
                @input="setArrayField(item, 'core_ideas', ($event.target as HTMLInputElement).value)"
              />
            </template>
            <template v-else>
              <div class="item-header">
                <strong>{{ idx + 1 }}. {{ item.title || `核心主题 ${idx + 1}` }}</strong>
              </div>
              <div v-for="(val, key) in filterDisplayFields(item)" :key="key" class="kv-block">
                <span class="kv-label">{{ formatTopicFieldLabel(String(key)) }}：</span>
                <MarkdownLatexView :content="String(val)" />
              </div>
            </template>
          </div>
        </section>

        <!-- 3. 知识横向关联 -->
        <section class="le-card">
          <div class="sec-head">
            <h2 class="le-card-title">三、知识点横向迁移与关联</h2>
            <button v-if="topicEditMode" type="button" class="le-btn le-btn-sm" @click="addTopicConnection">
              + 新增关联
            </button>
          </div>
          <div v-for="(item, idx) in topicDraftSections.key_connections" :key="idx" class="sub-item-card">
            <template v-if="topicEditMode">
              <div class="item-edit-row">
                <input
                  :value="asText(item.title)"
                  class="le-input"
                  placeholder="关联标题"
                  @input="setField(item, 'title', ($event.target as HTMLInputElement).value)"
                />
                <button type="button" class="le-btn le-btn-danger le-btn-sm" @click="topicDraftSections.key_connections.splice(idx, 1)">
                  删除
                </button>
              </div>
              <div class="item-edit-row">
                <input
                  :value="asText(item.from_topic)"
                  class="le-input"
                  placeholder="起点知识点"
                  @input="setField(item, 'from_topic', ($event.target as HTMLInputElement).value)"
                />
                <input
                  :value="asText(item.to_topic)"
                  class="le-input"
                  placeholder="迁移目标知识点"
                  @input="setField(item, 'to_topic', ($event.target as HTMLInputElement).value)"
                />
              </div>
              <textarea
                :value="asText(item.connection)"
                rows="2"
                class="le-textarea"
                placeholder="关联阐释（支持 LaTeX 公式）"
                @input="setField(item, 'connection', ($event.target as HTMLTextAreaElement).value)"
              ></textarea>
            </template>
            <template v-else>
              <div class="item-header">
                <strong>{{ item.title || `知识关联 ${idx + 1}` }}</strong>
              </div>
              <div v-for="(val, key) in filterDisplayFields(item)" :key="key" class="kv-block">
                <span class="kv-label">{{ formatTopicFieldLabel(String(key)) }}：</span>
                <MarkdownLatexView :content="String(val)" />
              </div>
            </template>
          </div>
        </section>

        <!-- 4. 高频易错专练辨析 -->
        <section class="le-card">
          <div class="sec-head">
            <h2 class="le-card-title">四、总复习高频易错点辨析</h2>
            <button v-if="topicEditMode" type="button" class="le-btn le-btn-sm" @click="addTopicPitfall">
              + 新增易错点
            </button>
          </div>
          <div v-for="(item, idx) in topicDraftSections.high_freq_pitfalls" :key="idx" class="sub-item-card pitfall-card">
            <template v-if="topicEditMode">
              <div class="item-edit-row">
                <input
                  :value="asText(item.title)"
                  class="le-input"
                  placeholder="易错点标题"
                  @input="setField(item, 'title', ($event.target as HTMLInputElement).value)"
                />
                <button type="button" class="le-btn le-btn-danger le-btn-sm" @click="topicDraftSections.high_freq_pitfalls.splice(idx, 1)">
                  删除
                </button>
              </div>
              <textarea
                :value="asText(item.misconception)"
                rows="2"
                class="le-textarea mb-6"
                placeholder="常见误区"
                @input="setField(item, 'misconception', ($event.target as HTMLTextAreaElement).value)"
              ></textarea>
              <textarea
                :value="asText(item.correction)"
                rows="2"
                class="le-textarea"
                placeholder="纠偏正解"
                @input="setField(item, 'correction', ($event.target as HTMLTextAreaElement).value)"
              ></textarea>
            </template>
            <template v-else>
              <div class="item-header">
                <strong>{{ item.title || `高频易错点 ${idx + 1}` }}</strong>
              </div>
              <div v-for="(val, key) in filterDisplayFields(item)" :key="key" class="kv-block">
                <span class="kv-label">{{ formatTopicFieldLabel(String(key)) }}：</span>
                <MarkdownLatexView :content="String(val)" />
              </div>
            </template>
          </div>
        </section>

        <!-- 5. 考前冲刺策略 -->
        <section class="le-card">
          <div class="sec-head">
            <h2 class="le-card-title">五、期中 / 期末冲刺复习策略</h2>
            <button v-if="topicEditMode" type="button" class="le-btn le-btn-sm" @click="addTopicStrategy">
              + 新增策略
            </button>
          </div>
          <div v-for="(item, idx) in topicDraftSections.exam_sprint_strategy" :key="idx" class="sub-item-card">
            <template v-if="topicEditMode">
              <div class="item-edit-row">
                <input
                  :value="asText(item.title)"
                  class="le-input"
                  placeholder="策略标题"
                  @input="setField(item, 'title', ($event.target as HTMLInputElement).value)"
                />
                <input
                  :value="asText(item.phase)"
                  class="le-input refs-input"
                  placeholder="阶段如 考前一周"
                  @input="setField(item, 'phase', ($event.target as HTMLInputElement).value)"
                />
                <button type="button" class="le-btn le-btn-danger le-btn-sm" @click="topicDraftSections.exam_sprint_strategy.splice(idx, 1)">
                  删除
                </button>
              </div>
              <textarea
                :value="asText(item.action_plan)"
                rows="2"
                class="le-textarea"
                placeholder="具体行动方案"
                @input="setField(item, 'action_plan', ($event.target as HTMLTextAreaElement).value)"
              ></textarea>
            </template>
            <template v-else>
              <div class="item-header">
                <strong>{{ item.title || `冲刺策略 ${idx + 1}` }}</strong>
                <span v-if="item.phase" class="le-badge le-badge-blue">{{ item.phase }}</span>
              </div>
              <div v-for="(val, key) in filterDisplayFields(item)" :key="key" class="kv-block">
                <span v-if="key !== 'phase'" class="kv-label">{{ formatTopicFieldLabel(String(key)) }}：</span>
                <MarkdownLatexView v-if="key !== 'phase'" :content="String(val)" />
              </div>
            </template>
          </div>
        </section>

        <!-- 6. 天津本地考情综合提示 -->
        <section class="le-card">
          <div class="sec-head">
            <h2 class="le-card-title">六、天津本地考情与命题导向提示</h2>
            <button v-if="topicEditMode" type="button" class="le-btn le-btn-sm" @click="topicDraftSections.tianjin_exam_tips.push('')">
              + 新增考情提示
            </button>
          </div>
          <div v-if="topicEditMode" class="tips-edit">
            <div v-for="(_tip, idx) in topicDraftSections.tianjin_exam_tips" :key="idx" class="item-edit-row">
              <input v-model="topicDraftSections.tianjin_exam_tips[idx]" class="le-input" placeholder="考情提示内容" />
              <button type="button" class="le-btn le-btn-danger le-btn-sm" @click="topicDraftSections.tianjin_exam_tips.splice(idx, 1)">
                删
              </button>
            </div>
          </div>
          <ul v-else class="tips-list">
            <li v-for="(tip, idx) in topicDraftSections.tianjin_exam_tips" :key="idx">
              <MarkdownLatexView :content="tip" />
            </li>
          </ul>
        </section>
      </div>
    </template>
  </div>
</template>

<script setup lang="ts">
import { onMounted, onUnmounted, reactive, ref, watch } from 'vue';
import { RouterLink } from 'vue-router';
import {
  apiClient,
  type FigureAsset,
  type GranularityType,
  type KnowledgeGuide,
  type KnowledgeSections,
  type Textbook,
  type TextbookUnit,
  type TopicReview,
  type TopicReviewSections,
} from '@/api/client';
import FigureUploader from '@/components/FigureUploader.vue';
import MarkdownLatexView from '@/components/MarkdownLatexView.vue';
import MermaidDiagram from '@/components/MermaidDiagram.vue';
import { useTaskStore } from '@/stores/tasks';

const props = defineProps<{
  unitId?: string;
}>();

const taskStore = useTaskStore();

const activeWorkspace = ref<'single' | 'topic'>(props.unitId ? 'single' : 'topic');
const granularity = ref<GranularityType>('unit');
const guide = ref<KnowledgeGuide | null>(null);
const guideFigures = ref<FigureAsset[]>([]);
const loading = ref(false);
const generating = ref(false);
const saving = ref(false);
const editMode = ref(false);
const noticeMsg = ref('');
const errorMsg = ref('');

const draftSections = reactive<KnowledgeSections>({
  mindmap_mermaid: '',
  core_points: [],
  key_difficulties: [],
  common_pitfalls: [],
  worked_examples: [],
  tianjin_exam_tips: [],
});

function syncDraftFromGuide(data: KnowledgeGuide) {
  draftSections.mindmap_mermaid = data.sections.mindmap_mermaid || '';
  draftSections.core_points = JSON.parse(JSON.stringify(data.sections.core_points || []));
  draftSections.key_difficulties = JSON.parse(JSON.stringify(data.sections.key_difficulties || []));
  draftSections.common_pitfalls = JSON.parse(JSON.stringify(data.sections.common_pitfalls || []));
  draftSections.worked_examples = JSON.parse(JSON.stringify(data.sections.worked_examples || []));
  draftSections.tianjin_exam_tips = [...(data.sections.tianjin_exam_tips || [])];
}

async function loadFigures() {
  if (!guide.value) return;
  try {
    const res = await apiClient.listFigures('knowledge', guide.value.id);
    guideFigures.value = res.items;
  } catch {
    guideFigures.value = [];
  }
}

async function loadGuide() {
  if (!props.unitId) {
    guide.value = null;
    guideFigures.value = [];
    return;
  }
  loading.value = true;
  errorMsg.value = '';
  try {
    const data = await apiClient.getUnitKnowledge(props.unitId, granularity.value);
    guide.value = data;
    syncDraftFromGuide(data);
    await loadFigures();
  } catch (err) {
    guide.value = null;
    guideFigures.value = [];
    // 404 为尚未生成讲义，不视作异常故障
    const msg = err instanceof Error ? err.message : '';
    if (!msg.includes('尚未生成')) {
      errorMsg.value = msg;
    }
  } finally {
    loading.value = false;
  }
}

async function handleGenerate() {
  if (!props.unitId) return;
  generating.value = true;
  errorMsg.value = '';
  noticeMsg.value = '';
  try {
    const res = await apiClient.generateUnitKnowledge(props.unitId, {
      sync: false,
      granularity: granularity.value,
    });
    if ('task_id' in res) {
      noticeMsg.value = '已提交六大板块讲义生成任务，完成后将自动加载。';
      await taskStore.trackNewTask(res.task_id, true);
    } else {
      guide.value = res;
      syncDraftFromGuide(res);
      await loadFigures();
    }
  } catch (err) {
    errorMsg.value = err instanceof Error ? err.message : '发起讲义生成失败';
  } finally {
    generating.value = false;
  }
}

async function handleSave() {
  if (!guide.value) return;
  saving.value = true;
  errorMsg.value = '';
  noticeMsg.value = '';
  try {
    const payload: KnowledgeSections = {
      mindmap_mermaid: draftSections.mindmap_mermaid,
      core_points: draftSections.core_points,
      key_difficulties: draftSections.key_difficulties,
      common_pitfalls: draftSections.common_pitfalls,
      worked_examples: draftSections.worked_examples,
      tianjin_exam_tips: draftSections.tianjin_exam_tips.filter((t) => t.trim().length > 0),
    };
    const updated = await apiClient.updateKnowledgeGuide(guide.value.id, payload);
    guide.value = updated;
    syncDraftFromGuide(updated);
    editMode.value = false;
    noticeMsg.value = `讲义修订已保存（当前版本 v${updated.version}，已自动保留历史快照）。`;
  } catch (err) {
    errorMsg.value = err instanceof Error ? err.message : '保存讲义失败';
  } finally {
    saving.value = false;
  }
}

async function handleRollback() {
  if (!guide.value) return;
  saving.value = true;
  errorMsg.value = '';
  noticeMsg.value = '';
  try {
    const restored = await apiClient.rollbackKnowledgeGuide(guide.value.id);
    guide.value = restored;
    syncDraftFromGuide(restored);
    noticeMsg.value = `已回滚至上一版本快照（当前版本 v${restored.version}）。`;
  } catch (err) {
    errorMsg.value = err instanceof Error ? err.message : '讲义回滚失败';
  } finally {
    saving.value = false;
  }
}

function addCorePoint() {
  draftSections.core_points.push({
    title: '新核心知识点',
    summary: '',
    detail_md: '',
    page_refs: [],
  });
}

function updatePageRefs(idx: number, raw: string) {
  const nums = raw
    .split(/[,，\s]+/)
    .map((s) => Number(s.trim()))
    .filter((n) => Number.isInteger(n) && n >= 1);
  draftSections.core_points[idx].page_refs = Array.from(new Set(nums));
}

function addDifficultyItem() {
  draftSections.key_difficulties.push({
    title: '新重难点',
    difficulty_analysis: '',
    breakthrough_method: '',
  });
}

function addPitfallItem() {
  draftSections.common_pitfalls.push({
    title: '新易错点',
    misconception: '',
    correction: '',
  });
}

function addExample() {
  draftSections.worked_examples.push({
    title: '新典型例题',
    problem_md: '',
    hint_md: '',
    solution_md: '',
    variation_md: '',
  });
}

const FIELD_LABELS: Record<string, string> = {
  difficulty_analysis: '难点剖析',
  breakthrough_method: '突破策略',
  misconception: '常见误区',
  correction: '纠偏正解',
  pitfall_tip: '防错提醒',
  description: '说明',
};

function asText(val: unknown): string {
  if (val === null || val === undefined) return '';
  return Array.isArray(val) ? val.join('、') : String(val);
}

function setField(obj: Record<string, unknown>, key: string, value: string) {
  obj[key] = value;
}

function setArrayField(obj: Record<string, unknown>, key: string, raw: string) {
  obj[key] = raw
    .split(/[、,，;；]+/)
    .map((s) => s.trim())
    .filter(Boolean);
}

const TOPIC_FIELD_LABELS: Record<string, string> = {
  summary: '综合概述',
  unit_titles: '关联单元',
  core_ideas: '核心思想方法',
  from_topic: '起始知识点',
  to_topic: '迁移知识点',
  connection: '横向关联阐释',
  misconception: '常见误区',
  correction: '纠偏正解',
  phase: '冲刺阶段',
  action_plan: '行动方案',
};

function formatTopicFieldLabel(key: string): string {
  return TOPIC_FIELD_LABELS[key] || FIELD_LABELS[key] || key;
}

// ==================== 跨单元/跨册总复习专题状态与操作 ====================
const topicReviews = ref<TopicReview[]>([]);
const activeTopic = ref<TopicReview | null>(null);
const topicBooksWithUnits = ref<Array<{ book: Textbook; units: TextbookUnit[] }>>([]);
const topicGenerating = ref(false);
const topicSaving = ref(false);
const topicEditMode = ref(false);
const topicDraftTitle = ref('');

const topicForm = reactive({
  title: '跨单元期中期末总复习专题',
  stage: 'junior',
  grade: '',
  subject: '数学',
  unitIds: [] as string[],
});

const topicDraftSections = reactive<TopicReviewSections>({
  mindmap_mermaid: '',
  cross_unit_themes: [],
  key_connections: [],
  high_freq_pitfalls: [],
  exam_sprint_strategy: [],
  tianjin_exam_tips: [],
});

function syncTopicDraft(tr: TopicReview) {
  topicDraftTitle.value = tr.title;
  topicDraftSections.mindmap_mermaid = tr.sections.mindmap_mermaid || '';
  topicDraftSections.cross_unit_themes = JSON.parse(
    JSON.stringify(tr.sections.cross_unit_themes || []),
  );
  topicDraftSections.key_connections = JSON.parse(
    JSON.stringify(tr.sections.key_connections || []),
  );
  topicDraftSections.high_freq_pitfalls = JSON.parse(
    JSON.stringify(tr.sections.high_freq_pitfalls || []),
  );
  topicDraftSections.exam_sprint_strategy = JSON.parse(
    JSON.stringify(tr.sections.exam_sprint_strategy || []),
  );
  topicDraftSections.tianjin_exam_tips = [...(tr.sections.tianjin_exam_tips || [])];
}

function selectTopicReview(tr: TopicReview) {
  activeTopic.value = tr;
  topicEditMode.value = false;
  syncTopicDraft(tr);
}

async function loadTopicScopeResources() {
  try {
    const booksRes = await apiClient.listTextbooks({
      stage: topicForm.stage,
      subject: topicForm.subject.trim() || undefined,
    });
    const pairs = await Promise.all(
      booksRes.items.map(async (book) => {
        try {
          const uRes = await apiClient.listTextbookUnits(book.id);
          return { book, units: uRes.items };
        } catch {
          return { book, units: [] };
        }
      }),
    );
    topicBooksWithUnits.value = pairs.filter((p) => p.units.length > 0);
  } catch (err) {
    errorMsg.value = err instanceof Error ? err.message : '加载同段同科教材单元失败';
  }
}

async function loadTopicReviews() {
  try {
    const res = await apiClient.listTopicReviews();
    topicReviews.value = res.items;
    if (!activeTopic.value && res.items.length > 0) {
      selectTopicReview(res.items[0]);
    }
  } catch (err) {
    errorMsg.value = err instanceof Error ? err.message : '加载总复习专题列表失败';
  }
}

function onTopicMetaChange() {
  topicForm.unitIds = [];
  void loadTopicScopeResources();
}

function toggleTopicUnit(unitId: string) {
  if (topicForm.unitIds.includes(unitId)) {
    topicForm.unitIds = topicForm.unitIds.filter((id) => id !== unitId);
  } else {
    topicForm.unitIds = [...topicForm.unitIds, unitId];
  }
}

async function switchToTopicWorkspace() {
  activeWorkspace.value = 'topic';
  await Promise.all([loadTopicScopeResources(), loadTopicReviews()]);
}

async function handleGenerateTopicReview() {
  if (topicForm.unitIds.length === 0 || !topicForm.title.trim()) return;
  topicGenerating.value = true;
  errorMsg.value = '';
  noticeMsg.value = '';
  try {
    const created = await apiClient.generateTopicReview({
      title: topicForm.title.trim(),
      stage: topicForm.stage,
      grade: topicForm.grade.trim(),
      subject: topicForm.subject.trim(),
      unit_ids: topicForm.unitIds,
    });
    selectTopicReview(created);
    topicReviews.value = [created, ...topicReviews.value.filter((t) => t.id !== created.id)];
    noticeMsg.value = `跨单元总复习专题《${created.title}》生成成功！`;
  } catch (err) {
    errorMsg.value = err instanceof Error ? err.message : '生成跨单元总复习专题失败';
  } finally {
    topicGenerating.value = false;
  }
}

async function handleSaveTopicReview() {
  if (!activeTopic.value) return;
  topicSaving.value = true;
  errorMsg.value = '';
  noticeMsg.value = '';
  try {
    const updated = await apiClient.updateTopicReview(activeTopic.value.id, {
      title: topicDraftTitle.value.trim() || activeTopic.value.title,
      sections: {
        mindmap_mermaid: topicDraftSections.mindmap_mermaid,
        cross_unit_themes: topicDraftSections.cross_unit_themes,
        key_connections: topicDraftSections.key_connections,
        high_freq_pitfalls: topicDraftSections.high_freq_pitfalls,
        exam_sprint_strategy: topicDraftSections.exam_sprint_strategy,
        tianjin_exam_tips: topicDraftSections.tianjin_exam_tips.filter((t) => t.trim().length > 0),
      },
    });
    selectTopicReview(updated);
    topicReviews.value = topicReviews.value.map((t) => (t.id === updated.id ? updated : t));
    noticeMsg.value = `专题讲义修订已保存（版本 v${updated.version}）。`;
  } catch (err) {
    errorMsg.value = err instanceof Error ? err.message : '保存专题修订失败';
  } finally {
    topicSaving.value = false;
  }
}

async function handleRollbackTopicReview() {
  if (!activeTopic.value) return;
  topicSaving.value = true;
  errorMsg.value = '';
  noticeMsg.value = '';
  try {
    const restored = await apiClient.rollbackTopicReview(activeTopic.value.id);
    selectTopicReview(restored);
    topicReviews.value = topicReviews.value.map((t) => (t.id === restored.id ? restored : t));
    noticeMsg.value = `专题讲义已回滚至上一版本快照（当前版本 v${restored.version}）。`;
  } catch (err) {
    errorMsg.value = err instanceof Error ? err.message : '回滚专题讲义失败';
  } finally {
    topicSaving.value = false;
  }
}

async function handleDeleteTopicReview() {
  if (!activeTopic.value) return;
  if (!window.confirm(`确定彻底删除专题《${activeTopic.value.title}》吗？`)) return;
  topicSaving.value = true;
  errorMsg.value = '';
  noticeMsg.value = '';
  try {
    const deletedId = activeTopic.value.id;
    await apiClient.deleteTopicReview(deletedId);
    topicReviews.value = topicReviews.value.filter((t) => t.id !== deletedId);
    if (topicReviews.value.length > 0) {
      selectTopicReview(topicReviews.value[0]);
    } else {
      activeTopic.value = null;
    }
    noticeMsg.value = '已删除跨单元总复习专题。';
  } catch (err) {
    errorMsg.value = err instanceof Error ? err.message : '删除专题讲义失败';
  } finally {
    topicSaving.value = false;
  }
}

function addTopicTheme() {
  topicDraftSections.cross_unit_themes.push({
    title: '新综合主题',
    summary: '',
    unit_titles: [],
    core_ideas: [],
  });
}

function addTopicConnection() {
  topicDraftSections.key_connections.push({
    title: '新横向关联',
    from_topic: '',
    to_topic: '',
    connection: '',
  });
}

function addTopicPitfall() {
  topicDraftSections.high_freq_pitfalls.push({
    title: '新易错专练点',
    misconception: '',
    correction: '',
  });
}

function addTopicStrategy() {
  topicDraftSections.exam_sprint_strategy.push({
    title: '新冲刺阶段',
    phase: '考前巩固',
    action_plan: '',
  });
}

function formatDictFieldLabel(key: string): string {
  return FIELD_LABELS[key] || key;
}

function filterDisplayFields(obj: Record<string, unknown>): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const [k, v] of Object.entries(obj)) {
    if (k === 'title' || k === 'topic' || v === null || v === undefined || v === '') continue;
    out[k] = Array.isArray(v) ? v.join('、') : v;
  }
  return out;
}

let stopTaskListener: (() => void) | null = null;

onMounted(() => {
  if (props.unitId) {
    activeWorkspace.value = 'single';
    void loadGuide();
  } else {
    void switchToTopicWorkspace();
  }
  stopTaskListener = taskStore.onTaskSettled((task) => {
    if (task.task_type === 'knowledge_generate' && task.status === 'completed') {
      void loadGuide();
    }
  });
});

onUnmounted(() => {
  stopTaskListener?.();
});

watch(
  () => props.unitId,
  (nextUnitId) => {
    if (nextUnitId) {
      activeWorkspace.value = 'single';
      void loadGuide();
    } else {
      void switchToTopicWorkspace();
    }
  },
);
</script>

<style scoped>
.breadcrumb {
  margin-bottom: 6px;
  font-size: 13px;
}
.header-controls {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
}
.gran-select {
  width: 170px;
}
.export-group {
  display: inline-flex;
  gap: 6px;
}
.empty-box {
  text-align: center;
  padding: 40px 20px;
  color: #475569;
}
.hint-sub {
  font-size: 13px;
  color: #64748b;
}
.version-bar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 10px 16px;
}
.ver-left {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
}
.ver-time {
  font-size: 12px;
  color: #64748b;
}
.sec-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 12px;
}
.sec-head .le-card-title {
  margin: 0;
}
.sub-item-card {
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  padding: 12px 14px;
  background: #fbfdff;
  margin-bottom: 10px;
}
.pitfall-card {
  background: #fffbeb;
  border-color: #fde68a;
}
.item-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 6px;
  font-size: 15px;
  color: #0f172a;
}
.item-summary {
  margin: 0 0 6px;
  font-size: 13px;
  color: #475569;
  font-weight: 500;
}
.item-edit-row {
  display: flex;
  gap: 8px;
  margin-bottom: 8px;
  align-items: center;
}
.refs-input {
  width: 150px;
}
.mb-6 {
  margin-bottom: 6px;
}
.mb-12 {
  margin-bottom: 12px;
}
.mono {
  font-family: ui-monospace, monospace;
}
.kv-block {
  margin-top: 6px;
}
.kv-label {
  font-size: 12px;
  font-weight: 600;
  color: #475569;
}
.ex-part {
  margin-top: 8px;
}
.ex-tag {
  display: inline-block;
  padding: 1px 6px;
  border-radius: 4px;
  background: #e0f2fe;
  color: #0369a1;
  font-size: 11px;
  font-weight: 600;
  margin-bottom: 4px;
}
.tips-list {
  margin: 0;
  padding-left: 20px;
}
.tips-edit {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.workspace-tabs {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 14px;
}
.le-grid-4 {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 12px;
}
@media (max-width: 960px) {
  .le-grid-4 {
    grid-template-columns: repeat(2, 1fr);
  }
}
.topic-units-box {
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  padding: 12px;
  background: #f8fafc;
  margin-bottom: 12px;
}
.topic-units-head {
  margin-bottom: 8px;
  font-size: 13px;
}
.topic-books-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(260px, 1fr));
  gap: 10px;
}
.topic-book-group {
  background: #ffffff;
  border: 1px solid #cbd5e1;
  border-radius: 6px;
  padding: 8px 10px;
}
.topic-book-title {
  font-size: 13px;
  font-weight: 600;
  color: #0f172a;
  margin-bottom: 6px;
}
.topic-unit-checks {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.topic-unit-check {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: #334155;
  cursor: pointer;
}
.topic-gen-actions {
  display: flex;
  justify-content: flex-end;
}
.topic-pills {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
.topic-pill {
  border: 1px solid #cbd5e1;
  border-radius: 8px;
  background: #f8fafc;
}
.topic-pill.active {
  border-color: #2563eb;
  background: #eff6ff;
}
.topic-pill-btn {
  border: none;
  background: transparent;
  padding: 6px 12px;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
  cursor: pointer;
}
</style>
