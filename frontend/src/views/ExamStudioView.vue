<template>
  <div class="le-page">
    <div class="le-page-header">
      <div>
        <h1 class="le-page-title">智能组卷与精编审校工作台</h1>
        <p class="le-page-subtitle">
          支持四类卷型、同科跨册防超纲检验、双向细目表微调、独立二次验算、材料题组原子调序与双版本三格式导出
        </p>
      </div>
      <div class="header-btns">
        <button type="button" class="le-btn le-btn-primary" @click="startNewDraft">
          + 新建组卷向导
        </button>
      </div>
    </div>

    <div v-if="noticeMsg" class="le-alert le-alert-success">{{ noticeMsg }}</div>
    <div v-if="errorMsg" class="le-alert le-alert-danger">{{ errorMsg }}</div>

    <!-- 已有试卷快速切换栏 -->
    <section class="le-card exams-bar">
      <div class="bar-head">
        <strong>已有试卷列表（{{ examStore.exams.length }} 份）</strong>
        <button type="button" class="le-btn le-btn-sm" @click="examStore.fetchExams()">刷新列表</button>
      </div>
      <div v-if="examStore.exams.length === 0" class="empty-inline">
        暂无试卷记录，请在下方完成第一步创建试卷草稿。
      </div>
      <div v-else class="exam-pills">
        <div
          v-for="item in examStore.exams"
          :key="item.id"
          class="exam-pill"
          :class="{ active: examStore.currentExam?.id === item.id }"
        >
          <button type="button" class="pill-main" @click="selectExistingExam(item.id)">
            <span class="pill-title">{{ item.title }}</span>
            <span class="le-badge">{{ formatExamType(item.exam_type) }}</span>
            <span class="le-badge le-badge-blue">{{ item.subject }} · {{ item.total_score }}分</span>
            <span class="le-badge">{{ formatExamStatus(item.status) }}</span>
          </button>
          <button
            type="button"
            class="pill-del"
            title="删除试卷"
            @click="confirmDeleteExam(item)"
          >
            ×
          </button>
        </div>
      </div>
    </section>

    <!-- 四步组卷向导导航 -->
    <nav class="wizard-steps" aria-label="组卷四步流程">
      <button
        v-for="step in STEPS"
        :key="step.num"
        type="button"
        class="step-tab"
        :class="{ active: activeStep === step.num }"
        :data-testid="`wizard-step-${step.num}`"
        @click="activeStep = step.num"
      >
        <span class="step-num">{{ step.num }}</span>
        <span>{{ step.label }}</span>
      </button>
    </nav>

    <!-- ==================== 步骤 1：定范围与蓝图 ==================== -->
    <section v-if="activeStep === 1" class="le-card">
      <h2 class="le-card-title">第一步：确定卷型、同科跨册单元与天津试卷蓝图</h2>

      <div class="le-grid-3 mb-14">
        <div class="le-field">
          <label class="le-field-label">试卷标题 *</label>
          <input v-model="draftTitle" class="le-input" placeholder="如：天津七年级数学期中检测卷" />
        </div>
        <div class="le-field">
          <label class="le-field-label">学段 *</label>
          <select v-model="draftStage" class="le-select" @change="onScopeMetaChanged">
            <option value="primary">小学</option>
            <option value="junior">初中</option>
            <option value="senior">高中</option>
          </select>
        </div>
        <div class="le-field">
          <label class="le-field-label">学科 *</label>
          <select v-model="draftSubject" class="le-select" @change="onScopeMetaChanged">
            <option v-for="sub in availableSubjects" :key="sub" :value="sub">{{ sub }}</option>
          </select>
        </div>
        <div class="le-field">
          <label class="le-field-label">卷型 *</label>
          <select v-model="draftExamType" class="le-select" @change="onExamTypeChanged">
            <option value="unit">单元测试卷 (unit)</option>
            <option value="monthly">月度综合卷 (monthly)</option>
            <option value="midterm">期中检测卷 (midterm)</option>
            <option value="final">期末质量卷 (final)</option>
          </select>
        </div>
        <div class="le-field">
          <label class="le-field-label">年级标注</label>
          <input v-model="draftGrade" class="le-input" placeholder="如 7 / 八年级" />
        </div>
        <div class="le-field">
          <label class="le-field-label">独立二次验算</label>
          <label class="switch-row">
            <input v-model="auditEnabled" type="checkbox" />
            <span>启用跨模型（verification）自动验算与审校标黄/标红</span>
          </label>
        </div>
      </div>

      <!-- 同科跨册选书与追加单元 -->
      <div class="scope-box">
        <div class="scope-head">
          <strong>同段同科教材与跨册追加单元选择</strong>
          <span class="sub-hint">
            当前已选 {{ examStore.selectedUnits.length }} 个单元（覆盖
            {{ examStore.selectedTextbookIds.length }} 册同科教材）
          </span>
        </div>

        <div v-if="matchingTextbooks.length === 0" class="le-alert le-alert-warning">
          当前学段与学科下暂无本地已入库教材，请先前往「教材书架」导入并划分教材目录。
        </div>

        <div v-else class="book-picker">
          <div class="picker-bar">
            <select v-model="activePickerBookId" class="le-select picker-select" @change="loadPickerBookUnits">
              <option value="">选择教材查看目录单元...</option>
              <option v-for="tb in matchingTextbooks" :key="tb.id" :value="tb.id">
                {{ tb.title }}（{{ tb.grade }}年级{{ tb.term }}）
              </option>
            </select>
            <button
              type="button"
              class="le-btn le-btn-sm"
              :disabled="!activePickerBookId"
              @click="handleSuggestUnits"
            >
              按卷型推荐默认单元
            </button>
          </div>

          <div v-if="pickerUnits.length > 0" class="unit-picker-grid">
            <button
              v-for="u in pickerUnits"
              :key="u.id"
              type="button"
              class="unit-pick-btn"
              :class="{ selected: examStore.selectedUnitIds.includes(u.id) }"
              @click="toggleUnitSelection(u)"
            >
              <span>{{ u.level === 'lesson' ? '└ ' : '' }}{{ u.title }}</span>
              <span class="pick-meta">P{{ u.start_page }}-{{ u.end_page }}</span>
            </button>
          </div>
        </div>

        <!-- 已选跨册单元列表 -->
        <div v-if="examStore.selectedUnits.length > 0" class="selected-units-wrap">
          <div class="selected-label">已选考查范围（跨册单元将共同参与细目表分配）：</div>
          <div class="selected-chips">
            <span v-for="u in examStore.selectedUnits" :key="u.id" class="unit-chip">
              <span>[{{ u.textbook_title || u.textbook_id }}] {{ u.title }}</span>
              <button type="button" class="chip-rm" @click="examStore.removeSelectedUnit(u.id)">×</button>
            </span>
          </div>
        </div>
      </div>

      <!-- 天津试卷蓝图选择 -->
      <div class="blueprint-box">
        <div class="scope-head">
          <strong>匹配天津试卷蓝图（动态读取自 /api/tianjin/blueprints）</strong>
        </div>

        <div v-if="matchingBlueprints.length === 0" class="le-alert le-alert-warning">
          未查询到当前学段/学科的蓝图，请前往「系统设置 → 天津配置」创建或导入蓝图。
        </div>
        <div v-else class="bp-select-row">
          <select v-model="selectedBlueprintId" class="le-select" @change="applySelectedBlueprint">
            <option v-for="bp in matchingBlueprints" :key="bp.id" :value="bp.id">
              {{ bp.name }}（总分 {{ bp.total_score }} 分 · {{ bp.duration_minutes }} 分钟 · {{ formatExamType(bp.exam_type) }}）
            </option>
          </select>
        </div>

        <div v-if="draftBlueprint" class="bp-preview">
          <div class="bp-meta-row">
            <span>总分：<strong>{{ draftBlueprint.total_score }} 分</strong></span>
            <span>时长：<strong>{{ draftBlueprint.duration_minutes }} 分钟</strong></span>
            <span>
              难度分布：易 {{ Math.round(draftBlueprint.difficulty_ratio.easy * 100) }}% /
              中 {{ Math.round(draftBlueprint.difficulty_ratio.medium * 100) }}% /
              难 {{ Math.round(draftBlueprint.difficulty_ratio.hard * 100) }}%
            </span>
          </div>
          <div class="bp-sections-list">
            <div v-for="(sec, sIdx) in draftBlueprint.sections" :key="sIdx" class="bp-sec-item">
              {{ sec.title }} · {{ sec.count }} {{ sec.is_grouped ? '组' : '题' }} ·
              合计 {{ sec.section_total_score ?? (sec.count * (sec.score_per_question || 0)) }} 分
              <span v-if="sec.is_listening" class="le-badge le-badge-blue">含听力脚本</span>
              <span v-else-if="sec.is_grouped" class="le-badge">共享材料题组</span>
            </div>
          </div>
        </div>
      </div>

      <div class="step-actions">
        <button
          type="button"
          class="le-btn le-btn-primary"
          :disabled="busyPreflight || examStore.selectedUnitIds.length === 0 || !draftBlueprint"
          @click="handlePreflightAndPrompt"
        >
          {{ busyPreflight ? '正在校验跨册范围与依赖...' : '执行防超纲预检并创建试卷' }}
        </button>
      </div>

      <!-- 预检报告（含未学禁区） -->
      <div v-if="examStore.preflightReport" class="preflight-summary">
        <div class="le-alert le-alert-info">
          <strong>防超纲范围校验通过：</strong>
          涉及 {{ examStore.preflightReport.source_textbook_ids.length }} 本同科教材，
          自动封锁后续未学禁区 {{ examStore.preflightReport.forbidden_future_topics.length }} 项
          <span v-if="examStore.preflightReport.forbidden_future_topics.length > 0">
            （{{ examStore.preflightReport.forbidden_future_topics.slice(0, 6).join('、') }}
            {{ examStore.preflightReport.forbidden_future_topics.length > 6 ? ' 等' : '' }}）
          </span>
        </div>
      </div>
    </section>

    <!-- ==================== 步骤 2：双向细目表确认 ==================== -->
    <section v-if="activeStep === 2" class="le-card">
      <div class="sec-head">
        <div>
          <h2 class="le-card-title">第二步：双向细目表核对与智能命题</h2>
          <p class="sub-hint">可按大题微调单题/题组分值、难度、归属单元与核心考点，总分必须与蓝图严格一致</p>
        </div>
        <div v-if="examStore.currentExam" class="step-btns">
          <button
            type="button"
            class="le-btn"
            :disabled="busyExam"
            @click="triggerPrepareAndSpec(examStore.currentExam.id)"
          >
            重新补齐并生成细目表
          </button>
          <button
            type="button"
            class="le-btn le-btn-primary"
            :disabled="busyExam || examStore.specValidationErrors.length > 0"
            @click="handleSaveSpec"
          >
            保存细目表修改
          </button>
          <button
            type="button"
            class="le-btn le-btn-success"
            :disabled="busyExam || examStore.editableSpecItems.length === 0 || examStore.specValidationErrors.length > 0"
            data-testid="start-exam-gen-btn"
            @click="handleStartGeneration"
          >
            确认无误，开始智能命题
          </button>
        </div>
      </div>

      <!-- 二期题库混排与天津真题风格样本注入选项 -->
      <div v-if="examStore.currentExam" class="bank-mix-box">
        <div class="bank-mix-head">
          <label class="switch-row">
            <input v-model="bankMixEnabled" type="checkbox" data-testid="bank-mix-enable" />
            <strong>启用本地题库混排抽题与天津真题风格样本注入</strong>
          </label>
          <span class="sub-hint">
            未启用时保持纯 AI 原创命题；启用后按混排比例优先从同段同科题库抽题，并自动防历史重题
          </span>
        </div>

        <div class="bank-mix-grid">
          <div class="le-field">
            <label class="le-field-label">
              题库抽题混排比例 ({{ Math.round(bankMixForm.bank_mix_ratio * 100) }}%)
            </label>
            <input
              v-model.number="bankMixForm.bank_mix_ratio"
              type="number"
              min="0"
              max="1"
              step="0.05"
              class="le-input"
              data-testid="bank-mix-ratio-input"
              @change="if (bankMixForm.bank_mix_ratio > 0) bankMixEnabled = true;"
            />
          </div>
          <div class="le-field">
            <label class="le-field-label">注入风格样本数 (0~10)</label>
            <input
              v-model.number="bankMixForm.max_style_samples"
              type="number"
              min="0"
              max="10"
              class="le-input"
              data-testid="bank-mix-max-samples"
            />
          </div>
          <div class="bank-mix-flags">
            <label class="switch-row">
              <input v-model="bankMixForm.prefer_real_exam" type="checkbox" data-testid="bank-mix-prefer-real" />
              <span>优先抽取天津真题 (prefer_real_exam)</span>
            </label>
            <label class="switch-row">
              <input v-model="bankMixForm.avoid_history_duplicates" type="checkbox" data-testid="bank-mix-avoid-dup" />
              <span>避开历史卷已用重题 (avoid_history_duplicates)</span>
            </label>
            <label class="switch-row">
              <input v-model="bankMixForm.inject_style_samples" type="checkbox" data-testid="bank-mix-style-samples" />
              <span>注入真题风格参考样本 (inject_style_samples)</span>
            </label>
          </div>
        </div>
      </div>

      <div v-if="!examStore.currentExam" class="empty-inline">
        请先在第一步创建试卷草稿，或从上方已有试卷列表中选择一份试卷。
      </div>

      <template v-else>
        <!-- 分值实时核对条 -->
        <div class="spec-score-bar">
          <div>
            细目表当前总分：<strong>{{ examStore.specTotalScore }} 分</strong>
            ／ 蓝图目标总分：<strong>{{ examStore.specTargetTotalScore }} 分</strong>
            <span
              class="le-badge"
              :class="examStore.specScoreDiff === 0 ? 'le-badge-green' : 'le-badge-red'"
            >
              差值 {{ examStore.specScoreDiff > 0 ? `+${examStore.specScoreDiff}` : examStore.specScoreDiff }} 分
            </span>
          </div>
          <div class="sec-summaries">
            <span
              v-for="s in examStore.sectionScoreSummaries"
              :key="s.sectionIndex"
              class="le-badge"
              :class="s.diff === 0 && s.actualCount === s.targetCount ? 'le-badge-green' : 'le-badge-yellow'"
            >
              {{ s.title }}: {{ s.actualScore }}/{{ s.targetScore }}分 ({{ s.actualCount }}/{{ s.targetCount }}项)
            </span>
          </div>
        </div>

        <div v-if="examStore.specValidationErrors.length > 0" class="le-alert le-alert-danger">
          <div v-for="(err, idx) in examStore.specValidationErrors" :key="idx">• {{ err }}</div>
        </div>

        <div v-if="examStore.editableSpecItems.length === 0" class="empty-inline">
          当前试卷尚未生成双向细目表（若刚刚触发准备任务，请等待 SSE 任务完成）。
        </div>

        <div v-else class="spec-table-wrap">
          <table class="spec-table">
            <thead>
              <tr>
                <th>题号</th>
                <th>所属大题</th>
                <th>题型 / 形态</th>
                <th>分值</th>
                <th>难度</th>
                <th>考查单元</th>
                <th>核心考点</th>
                <th>能力层次</th>
                <th>配图</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="(item, idx) in examStore.editableSpecItems" :key="`${item.item_no}_${idx}`">
                <td><strong>{{ item.item_no }}</strong></td>
                <td>{{ item.section_title }}</td>
                <td>
                  {{ item.question_type }}
                  <span v-if="item.is_grouped" class="le-badge">组({{ item.sub_question_count }}题)</span>
                </td>
                <td>
                  <input
                    :value="item.score"
                    type="number"
                    min="0.5"
                    step="0.5"
                    class="le-input score-input"
                    @input="examStore.updateSpecItemScore(idx, Number(($event.target as HTMLInputElement).value))"
                  />
                </td>
                <td>
                  <select
                    :value="item.difficulty"
                    class="le-select"
                    @change="examStore.updateSpecItem(idx, { difficulty: ($event.target as HTMLSelectElement).value as 'easy' | 'medium' | 'hard' })"
                  >
                    <option value="easy">基础 (easy)</option>
                    <option value="medium">中等 (medium)</option>
                    <option value="hard">拔高 (hard)</option>
                  </select>
                </td>
                <td>
                  <select
                    :value="item.unit_id"
                    class="le-select"
                    @change="onSpecUnitChange(idx, ($event.target as HTMLSelectElement).value)"
                  >
                    <option
                      v-for="u in examStore.currentExam.source_units"
                      :key="u.id"
                      :value="u.id"
                    >
                      [{{ u.textbook_title || u.textbook_id }}] {{ u.title }}
                    </option>
                  </select>
                </td>
                <td>
                  <input
                    :value="item.knowledge_point"
                    class="le-input"
                    @input="examStore.updateSpecItem(idx, { knowledge_point: ($event.target as HTMLInputElement).value })"
                  />
                </td>
                <td>
                  <input
                    :value="item.ability_level"
                    class="le-input ability-input"
                    @input="examStore.updateSpecItem(idx, { ability_level: ($event.target as HTMLInputElement).value })"
                  />
                </td>
                <td>
                  <input
                    type="checkbox"
                    :checked="item.allow_figure"
                    @change="examStore.updateSpecItem(idx, { allow_figure: ($event.target as HTMLInputElement).checked })"
                  />
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </template>
    </section>

    <!-- ==================== 步骤 3：审校与精编工作台 ==================== -->
    <section v-if="activeStep === 3" class="le-card">
      <div class="sec-head">
        <div>
          <h2 class="le-card-title">第三步：试题精编、独立二次验算与大题原子调序</h2>
          <p class="sub-hint">
            支持单题编辑、AI 指令换题、材料/听力题组整组重出与配图上传；材料题组在调序时作为不可分割原子块整体移动
          </p>
        </div>

        <div v-if="examStore.currentExam" class="step-btns">
          <label class="switch-row">
            <input v-model="onlySuspiciousQuestions" type="checkbox" />
            <span>仅看存疑题（标黄 warning / 标红 failed）</span>
          </label>
          <label class="switch-row">
            <input v-model="depositIncludeUnpassed" type="checkbox" />
            <span>沉淀含未过审单题</span>
          </label>
          <button
            type="button"
            class="le-btn le-btn-success"
            :disabled="busyExam || examStore.currentExam.questions.length === 0"
            data-testid="exam-deposit-bank-btn"
            @click="handleDepositToBank"
          >
            一键沉淀至本地题库
          </button>
          <button
            type="button"
            class="le-btn le-btn-warning"
            :disabled="busyExam || examStore.currentExam.questions.length === 0"
            @click="handleRunAudit"
          >
            执行独立二次验算
          </button>
          <button type="button" class="le-btn le-btn-primary" @click="activeStep = 4">
            前往导出试卷 →
          </button>
        </div>
      </div>

      <div v-if="!examStore.currentExam" class="empty-inline">
        请先选择或创建试卷。
      </div>

      <template v-else>
        <!-- 审校汇总条 -->
        <div class="audit-stats-bar">
          <span>当前总分：<strong>{{ examStore.currentExam.total_score }} 分</strong></span>
          <span class="le-badge le-badge-green">通过：{{ auditCounts.passed }}</span>
          <span class="le-badge le-badge-yellow">存疑告警 (warning)：{{ auditCounts.warning }}</span>
          <span class="le-badge le-badge-red">不合格 (failed)：{{ auditCounts.failed }}</span>
          <span class="le-badge">待审校：{{ auditCounts.pending }}</span>
        </div>

        <div v-if="examStore.currentExam.questions.length === 0" class="empty-inline">
          当前试卷尚未完成命题，请先在第二步保存细目表并点击「开始智能命题」。
        </div>

        <!-- 按大题分组展示顶层项 -->
        <div
          v-for="sec in examStore.currentExam.sections"
          :key="sec.section_index"
          class="exam-section-block"
        >
          <h3 class="exam-sec-title">{{ sec.section_title }}</h3>

          <div v-for="(topItem, topIdx) in filterTopItems(sec.items)" :key="`${topItem.kind}:${topItem.id}`">
            <!-- 顶层项 A：普通独立小题 -->
            <div
              v-if="topItem.kind === 'question' && topItem.question"
              class="question-card"
              :class="`audit-${topItem.question.audit_status}`"
            >
              <div class="q-header">
                <div class="q-badges">
                  <strong>第 {{ topItem.question.question_no }} 题</strong>
                  <span class="le-badge">{{ topItem.question.question_type }}</span>
                  <span class="le-badge le-badge-blue">{{ topItem.question.score }} 分</span>
                  <span class="le-badge">{{ formatDifficulty(topItem.question.difficulty) }}</span>
                  <span v-if="topItem.question.source_bank_id" class="le-badge le-badge-blue">题库抽取</span>
                  <span class="le-badge" :class="auditBadgeClass(topItem.question.audit_status)">
                    {{ formatAuditStatus(topItem.question.audit_status) }}
                  </span>
                </div>
                <div class="q-ops">
                  <button
                    type="button"
                    class="le-btn le-btn-sm"
                    :disabled="onlySuspiciousQuestions || topIdx === 0"
                    @click="moveTopItem(sec.section_index, 'question', topItem.id, 'up')"
                  >
                    上移
                  </button>
                  <button
                    type="button"
                    class="le-btn le-btn-sm"
                    :disabled="onlySuspiciousQuestions || topIdx === sec.items.length - 1"
                    @click="moveTopItem(sec.section_index, 'question', topItem.id, 'down')"
                  >
                    下移
                  </button>
                  <button
                    type="button"
                    class="le-btn le-btn-sm"
                    @click="openQuestionEditor(topItem.question)"
                  >
                    编辑本题
                  </button>
                  <button
                    type="button"
                    class="le-btn le-btn-sm"
                    @click="openRegenModal('question', topItem.question.id)"
                  >
                    AI 换题
                  </button>
                </div>
              </div>

              <div v-if="topItem.question.audit_notes" class="audit-note-box">
                审校意见：{{ topItem.question.audit_notes }}
              </div>

              <div class="q-body">
                <MarkdownLatexView :content="topItem.question.stem_md" />
                <ul v-if="topItem.question.options.length > 0" class="q-options">
                  <li v-for="(opt, oIdx) in topItem.question.options" :key="oIdx">
                    <MarkdownLatexView :content="opt" />
                  </li>
                </ul>
              </div>

              <details class="q-answer-details">
                <summary>查看参考答案、解析与评分标准</summary>
                <div class="detail-inner">
                  <div><strong>参考答案：</strong><MarkdownLatexView :content="topItem.question.answer_md" /></div>
                  <div v-if="topItem.question.analysis_md">
                    <strong>详细解析：</strong><MarkdownLatexView :content="topItem.question.analysis_md" />
                  </div>
                  <div v-if="topItem.question.scoring_rubric_md">
                    <strong>评分标准：</strong><MarkdownLatexView :content="topItem.question.scoring_rubric_md" />
                  </div>
                </div>
              </details>

              <FigureUploader
                owner-type="question"
                :owner-id="topItem.question.id"
                :assets="topItem.question.figure_assets"
                :figure-hint="topItem.question.figure_hint"
                :figure-status="topItem.question.figure_status"
                :default-textbook-id="examDefaultTextbookId"
                :textbooks="textbooksStore.textbooks"
                @changed="reloadCurrentExam"
              />
            </div>

            <!-- 顶层项 B：共享材料/听力题组（不可拆分原子容器） -->
            <div v-else-if="topItem.kind === 'group' && topItem.group" class="group-container">
              <div class="group-header">
                <div>
                  <span class="le-badge le-badge-blue">
                    {{ topItem.group.group_type === 'listening' ? '听力题组（原子块）' : '共享材料题组（原子块）' }}
                  </span>
                  <strong class="group-title">{{ topItem.group.title || '共享材料题组' }}</strong>
                </div>
                <div class="q-ops">
                  <button
                    type="button"
                    class="le-btn le-btn-sm"
                    :disabled="onlySuspiciousQuestions || topIdx === 0"
                    @click="moveTopItem(sec.section_index, 'group', topItem.id, 'up')"
                  >
                    整组上移
                  </button>
                  <button
                    type="button"
                    class="le-btn le-btn-sm"
                    :disabled="onlySuspiciousQuestions || topIdx === sec.items.length - 1"
                    @click="moveTopItem(sec.section_index, 'group', topItem.id, 'down')"
                  >
                    整组下移
                  </button>
                  <button
                    type="button"
                    class="le-btn le-btn-sm"
                    @click="openGroupEditor(topItem.group)"
                  >
                    编辑材料/听力稿
                  </button>
                  <button
                    type="button"
                    class="le-btn le-btn-sm"
                    @click="openRegenModal('group', topItem.group.id)"
                  >
                    整组 AI 重出
                  </button>
                </div>
              </div>

              <div v-if="topItem.group.material_md" class="group-material">
                <MarkdownLatexView :content="topItem.group.material_md" />
              </div>

              <details v-if="topItem.group.listening_script_md" class="listening-script">
                <summary>英语听力原文脚本（仅教师解析卷导出）</summary>
                <MarkdownLatexView :content="topItem.group.listening_script_md" />
              </details>

              <FigureUploader
                owner-type="question_group"
                :owner-id="topItem.group.id"
                :assets="topItem.group.figure_assets"
                :default-textbook-id="examDefaultTextbookId"
                :textbooks="textbooksStore.textbooks"
                @changed="reloadCurrentExam"
              />

              <!-- 子题嵌套区（严禁拆出材料组） -->
              <div class="group-children">
                <div
                  v-for="subQ in filterGroupChildren(topItem.questions || topItem.group.questions || [])"
                  :key="subQ.id"
                  class="question-card sub-question"
                  :class="`audit-${subQ.audit_status}`"
                >
                  <div class="q-header">
                    <div class="q-badges">
                      <strong>第 {{ subQ.question_no }} 题（组内子题）</strong>
                      <span class="le-badge le-badge-blue">{{ subQ.score }} 分</span>
                      <span class="le-badge" :class="auditBadgeClass(subQ.audit_status)">
                        {{ formatAuditStatus(subQ.audit_status) }}
                      </span>
                    </div>
                    <div class="q-ops">
                      <button type="button" class="le-btn le-btn-sm" @click="openQuestionEditor(subQ)">
                        编辑子题
                      </button>
                      <button type="button" class="le-btn le-btn-sm" @click="openRegenModal('question', subQ.id)">
                        AI 换题
                      </button>
                    </div>
                  </div>
                  <div v-if="subQ.audit_notes" class="audit-note-box">
                    审校意见：{{ subQ.audit_notes }}
                  </div>
                  <MarkdownLatexView :content="subQ.stem_md" />
                  <ul v-if="subQ.options.length > 0" class="q-options">
                    <li v-for="(opt, oIdx) in subQ.options" :key="oIdx">
                      <MarkdownLatexView :content="opt" />
                    </li>
                  </ul>
                  <details class="q-answer-details">
                    <summary>查看子题答案与解析</summary>
                    <div class="detail-inner">
                      <div><strong>答案：</strong><MarkdownLatexView :content="subQ.answer_md" /></div>
                      <div v-if="subQ.analysis_md"><strong>解析：</strong><MarkdownLatexView :content="subQ.analysis_md" /></div>
                    </div>
                  </details>
                  <FigureUploader
                    owner-type="question"
                    :owner-id="subQ.id"
                    :assets="subQ.figure_assets"
                    :figure-hint="subQ.figure_hint"
                    :figure-status="subQ.figure_status"
                    :default-textbook-id="examDefaultTextbookId"
                    :textbooks="textbooksStore.textbooks"
                    @changed="reloadCurrentExam"
                  />
                </div>
              </div>
            </div>
          </div>
        </div>
      </template>
    </section>

    <!-- ==================== 步骤 4：双版本三格式导出 ==================== -->
    <section v-if="activeStep === 4" class="le-card">
      <h2 class="le-card-title">第四步：一键导出【学生空白卷】与【教师答案解析卷】</h2>

      <div v-if="!examStore.currentExam" class="empty-inline">
        请先在左侧选择或完成一套试卷命题。
      </div>
      <template v-else>
        <div v-if="auditCounts.failed > 0 || missingFigureCount > 0" class="le-alert le-alert-warning">
          导出前提醒：当前存在 {{ auditCounts.failed }} 道审校不通过题、{{ missingFigureCount }} 道待补配图题，建议先在第三步处理或人工确认。
        </div>

        <div class="le-grid-2">
          <div class="export-card">
            <h3>学生空白卷（Student Edition）</h3>
            <p class="export-desc">
              自动严格剥离全部参考答案、解析、评分细则及英语听力原文脚本，按主观题型预留作答空间，适合直接打印发卷。
            </p>
            <div class="export-btns">
              <a
                :href="apiClient.getExamExportUrl(examStore.currentExam.id, 'pdf', 'student')"
                class="le-btn le-btn-primary"
              >
                下载学生版 PDF
              </a>
              <a
                :href="apiClient.getExamExportUrl(examStore.currentExam.id, 'pdf', 'student', 'a3_double')"
                class="le-btn"
                data-testid="export-a3-student"
              >
                下载学生版 A3 横向双栏 PDF
              </a>
              <a
                :href="apiClient.getExamExportUrl(examStore.currentExam.id, 'pdf', 'answer_sheet', 'a4')"
                class="le-btn le-btn-success"
                data-testid="export-answer-sheet"
              >
                下载 A4 配套答题卡 PDF
              </a>
              <a
                :href="apiClient.getExamExportUrl(examStore.currentExam.id, 'docx', 'student')"
                class="le-btn"
              >
                下载学生版 Word (.docx)
              </a>
              <a
                :href="apiClient.getExamExportUrl(examStore.currentExam.id, 'md', 'student')"
                class="le-btn"
              >
                下载学生版 Markdown
              </a>
            </div>
          </div>

          <div class="export-card">
            <h3>教师答案解析卷（Teacher Edition）</h3>
            <p class="export-desc">
              完整包含参考答案、分步解析、采分评分细则、知识考点标签与英语听力原文脚本，适合教研备课与批阅讲评。
            </p>
            <div class="export-btns">
              <a
                :href="apiClient.getExamExportUrl(examStore.currentExam.id, 'pdf', 'teacher')"
                class="le-btn le-btn-primary"
              >
                下载教师版 PDF
              </a>
              <a
                :href="apiClient.getExamExportUrl(examStore.currentExam.id, 'pdf', 'teacher', 'a3_double')"
                class="le-btn"
                data-testid="export-a3-teacher"
              >
                下载教师版 A3 横向双栏 PDF
              </a>
              <a
                :href="apiClient.getExamExportUrl(examStore.currentExam.id, 'docx', 'teacher')"
                class="le-btn"
              >
                下载教师版 Word (.docx)
              </a>
              <a
                :href="apiClient.getExamExportUrl(examStore.currentExam.id, 'md', 'teacher')"
                class="le-btn"
              >
                下载教师版 Markdown
              </a>
            </div>
          </div>
        </div>
      </template>
    </section>

    <!-- 模态框 1：前置缺页与缺讲义确认弹窗 -->
    <div v-if="prepConfirmOpen && examStore.preflightReport" class="le-modal-mask" @click.self="prepConfirmOpen = false">
      <div class="le-modal">
        <h3>前置依赖盘点确认</h3>
        <div v-if="prepModalError" class="le-alert le-alert-danger">{{ prepModalError }}</div>
        <div v-if="examStore.preflightReport.needs_preparation" class="le-alert le-alert-warning">
          检测到所选跨册范围内存在尚未完成解析的页面或未生成的知识点讲义，需一键自动补齐后再生成双向细目表：
        </div>
        <div v-else class="le-alert le-alert-success">
          所选范围页面与知识点讲义已全部就绪，可直接创建试卷并生成双向细目表。
        </div>

        <ul class="prep-metrics">
          <li>待解析纯文本页数：<strong>{{ examStore.preflightReport.missing_text_pages }}</strong> 页</li>
          <li>待视觉 VLM 解析扫描页数：<strong>{{ examStore.preflightReport.missing_vlm_pages }}</strong> 页</li>
          <li>缺失知识点讲义单元数：<strong>{{ examStore.preflightReport.missing_knowledge_unit_ids.length }}</strong> 个</li>
          <li>预计复合执行步骤数：<strong>{{ examStore.preflightReport.estimated_steps }}</strong> 步</li>
        </ul>

        <div class="modal-footer">
          <button type="button" class="le-btn" @click="prepConfirmOpen = false">返回调整范围</button>
          <button type="button" class="le-btn le-btn-primary" :disabled="busyExam" @click="confirmCreateAndPrepare">
            {{ busyExam ? '提交中...' : '确认创建并一键串联执行' }}
          </button>
        </div>
      </div>
    </div>

    <!-- 模态框 2：编辑单道试题 -->
    <div v-if="editingQuestion" class="le-modal-mask" @click.self="editingQuestion = null">
      <div class="le-modal modal-wide">
        <h3>编辑第 {{ editingQuestion.question_no }} 题</h3>
        <div v-if="qEditError" class="le-alert le-alert-danger">{{ qEditError }}</div>
        <div class="le-grid-3 mb-10">
          <div class="le-field">
            <label class="le-field-label">分值</label>
            <input v-model.number="qEditForm.score" type="number" step="0.5" min="0.5" class="le-input" />
          </div>
          <div class="le-field">
            <label class="le-field-label">难度</label>
            <select v-model="qEditForm.difficulty" class="le-select">
              <option value="easy">基础</option>
              <option value="medium">中等</option>
              <option value="hard">拔高</option>
            </select>
          </div>
          <div class="le-field">
            <label class="le-field-label">审校状态</label>
            <select v-model="qEditForm.audit_status" class="le-select">
              <option value="passed">人工确认通过 (passed)</option>
              <option value="warning">存疑待查 (warning)</option>
              <option value="failed">不通过 (failed)</option>
              <option value="pending">待审校 (pending)</option>
            </select>
          </div>
        </div>
        <div class="le-field mb-10">
          <label class="le-field-label">题干（Markdown + LaTeX）</label>
          <textarea v-model="qEditForm.stem_md" rows="4" class="le-textarea"></textarea>
        </div>
        <div class="le-field mb-10">
          <label class="le-field-label">选项（每行一个选项，非选择题留空）</label>
          <textarea v-model="qEditForm.optionsText" rows="4" class="le-textarea"></textarea>
        </div>
        <div class="le-field mb-10">
          <label class="le-field-label">参考答案</label>
          <textarea v-model="qEditForm.answer_md" rows="2" class="le-textarea"></textarea>
        </div>
        <div class="le-field mb-10">
          <label class="le-field-label">详细解析</label>
          <textarea v-model="qEditForm.analysis_md" rows="3" class="le-textarea"></textarea>
        </div>
        <div class="le-field mb-10">
          <label class="le-field-label">评分细则</label>
          <textarea v-model="qEditForm.scoring_rubric_md" rows="2" class="le-textarea"></textarea>
        </div>
        <div class="modal-footer">
          <button type="button" class="le-btn" @click="editingQuestion = null">取消</button>
          <button type="button" class="le-btn le-btn-primary" :disabled="busyExam" @click="saveQuestionEdit">
            保存修改并重算总分
          </button>
        </div>
      </div>
    </div>

    <!-- 模态框 3：编辑共享材料题组 -->
    <div v-if="editingGroup" class="le-modal-mask" @click.self="editingGroup = null">
      <div class="le-modal modal-wide">
        <h3>编辑共享材料 / 听力题组</h3>
        <div v-if="gEditError" class="le-alert le-alert-danger">{{ gEditError }}</div>
        <div class="le-field mb-10">
          <label class="le-field-label">题组标题</label>
          <input v-model="gEditForm.title" class="le-input" />
        </div>
        <div class="le-field mb-10">
          <label class="le-field-label">共享材料正文 / 导语</label>
          <textarea v-model="gEditForm.material_md" rows="6" class="le-textarea"></textarea>
        </div>
        <div class="le-field mb-10">
          <label class="le-field-label">英语听力原文脚本</label>
          <textarea v-model="gEditForm.listening_script_md" rows="5" class="le-textarea"></textarea>
        </div>
        <div class="modal-footer">
          <button type="button" class="le-btn" @click="editingGroup = null">取消</button>
          <button type="button" class="le-btn le-btn-primary" :disabled="busyExam" @click="saveGroupEdit">
            保存题组材料
          </button>
        </div>
      </div>
    </div>

    <!-- 模态框 4：AI 换题 / 整组重出 -->
    <div v-if="regenTarget" class="le-modal-mask" @click.self="regenTarget = null">
      <div class="le-modal">
        <h3>{{ regenTarget.kind === 'question' ? 'AI 重新出题（单题）' : '整组 AI 重出（材料与全部子题）' }}</h3>
        <div v-if="regenError" class="le-alert le-alert-danger">{{ regenError }}</div>
        <div class="le-field mb-10">
          <label class="le-field-label">修改指令（可选，留空则按原考点与审校意见重写）</label>
          <textarea
            v-model="regenInstruction"
            rows="3"
            class="le-textarea"
            placeholder="例如：更换为结合生活实际的应用背景，避免计算量过大"
          ></textarea>
        </div>
        <div class="modal-footer">
          <button type="button" class="le-btn" @click="regenTarget = null">取消</button>
          <button type="button" class="le-btn le-btn-primary" :disabled="busyExam" @click="submitRegenerate">
            {{ busyExam ? 'AI 重出中...' : '确认重出' }}
          </button>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, onUnmounted, reactive, ref, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import {
  apiClient,
  type BankMixOptions,
  type ExamBlueprint,
  type ExamQuestion,
  type ExamQuestionGroup,
  type ExamSectionTopItem,
  type ExamSummary,
  type ExamType,
  type TextbookUnit,
} from '@/api/client';
import FigureUploader from '@/components/FigureUploader.vue';
import MarkdownLatexView from '@/components/MarkdownLatexView.vue';
import { useExamStore } from '@/stores/exams';
import { useSettingsStore } from '@/stores/settings';
import { useTaskStore } from '@/stores/tasks';
import { useTextbooksStore } from '@/stores/textbooks';
import { normalizeOptionalNumber } from '@/utils/number';

const props = defineProps<{
  examId?: string;
}>();

const route = useRoute();
const router = useRouter();
const examStore = useExamStore();
const textbooksStore = useTextbooksStore();
const settingsStore = useSettingsStore();
const taskStore = useTaskStore();

const STEPS = [
  { num: 1, label: '1. 定范围与蓝图' },
  { num: 2, label: '2. 双向细目表确认' },
  { num: 3, label: '3. 审校与精编调序' },
  { num: 4, label: '4. 双版本三格式导出' },
];

const activeStep = ref(1);
const noticeMsg = ref('');
const errorMsg = ref('');
const busyPreflight = ref(false);
const busyExam = ref(false);

// 步骤1表单
const draftTitle = ref('天津单元质量检测卷');
const draftStage = ref<'primary' | 'junior' | 'senior'>('junior');
const draftSubject = ref('数学');
const draftExamType = ref<ExamType>('unit');
const draftGrade = ref('');
const auditEnabled = ref(true);

const activePickerBookId = ref('');
const pickerUnits = ref<TextbookUnit[]>([]);
const selectedBlueprintId = ref('');
const draftBlueprint = ref<ExamBlueprint | null>(null);
const prepConfirmOpen = ref(false);
const prepModalError = ref('');

// 步骤2 二期题库混排选项
const bankMixEnabled = ref(false);
const bankMixForm = reactive<BankMixOptions>({
  bank_mix_ratio: 0.3,
  prefer_real_exam: true,
  avoid_history_duplicates: true,
  inject_style_samples: true,
  max_style_samples: 3,
});

// 步骤3审校筛选与编辑模态框
const onlySuspiciousQuestions = ref(false);
const depositIncludeUnpassed = ref(false);
const editingQuestion = ref<ExamQuestion | null>(null);
const qEditError = ref('');
const qEditForm = reactive({
  score: 2 as number | string,
  difficulty: 'medium',
  audit_status: 'passed',
  stem_md: '',
  optionsText: '',
  answer_md: '',
  analysis_md: '',
  scoring_rubric_md: '',
});

const editingGroup = ref<ExamQuestionGroup | null>(null);
const gEditError = ref('');
const gEditForm = reactive({
  title: '',
  material_md: '',
  listening_script_md: '',
});

const regenTarget = ref<{ kind: 'question' | 'group'; id: string } | null>(null);
const regenError = ref('');
const regenInstruction = ref('');

const availableSubjects = computed(() => {
  const set = new Set<string>();
  for (const v of settingsStore.tianjinVersions) {
    if (v.stage === draftStage.value && v.subject) set.add(v.subject);
  }
  for (const tb of textbooksStore.textbooks) {
    if (tb.stage === draftStage.value && tb.subject) set.add(tb.subject);
  }
  if (set.size === 0) return ['语文', '数学', '英语'];
  return Array.from(set);
});

const matchingTextbooks = computed(() =>
  textbooksStore.textbooks.filter(
    (tb) => tb.stage === draftStage.value && tb.subject === draftSubject.value,
  ),
);

const matchingBlueprints = computed(() => {
  const sameStageSub = settingsStore.tianjinBlueprints.filter(
    (bp) => bp.stage === draftStage.value && bp.subject === draftSubject.value,
  );
  const exact = sameStageSub.filter((bp) => bp.exam_type === draftExamType.value);
  return exact.length > 0 ? exact : sameStageSub;
});

const auditCounts = computed(() => {
  const counts = { passed: 0, warning: 0, failed: 0, pending: 0 };
  for (const q of examStore.currentExam?.questions ?? []) {
    if (q.audit_status === 'passed') counts.passed += 1;
    else if (q.audit_status === 'warning') counts.warning += 1;
    else if (q.audit_status === 'failed') counts.failed += 1;
    else counts.pending += 1;
  }
  return counts;
});

const missingFigureCount = computed(() =>
  (examStore.currentExam?.questions ?? []).filter(
    (q) => q.figure_status === 'needs_manual_image',
  ).length,
);

const examDefaultTextbookId = computed(
  () =>
    examStore.currentExam?.primary_textbook_id ||
    examStore.currentExam?.source_textbook_ids?.[0] ||
    '',
);

function formatExamType(t: string): string {
  if (t === 'unit') return '单元测试';
  if (t === 'monthly') return '月度检测';
  if (t === 'midterm') return '期中检测';
  if (t === 'final') return '期末质量';
  return t;
}

function formatExamStatus(st: string): string {
  const map: Record<string, string> = {
    draft: '草稿',
    spec_ready: '细目表就绪',
    generated: '已命题待审',
    audited: '已完成审校',
  };
  return map[st] || st;
}

function formatDifficulty(d: string): string {
  if (d === 'easy') return '基础';
  if (d === 'medium') return '中等';
  if (d === 'hard') return '拔高';
  return d;
}

function formatAuditStatus(st: string): string {
  if (st === 'passed') return '验算通过';
  if (st === 'warning') return '存疑告警';
  if (st === 'failed') return '验算不通过';
  return '待审校';
}

function auditBadgeClass(st: string): string {
  if (st === 'passed') return 'le-badge-green';
  if (st === 'warning') return 'le-badge-yellow';
  if (st === 'failed') return 'le-badge-red';
  return '';
}

function onScopeMetaChanged() {
  if (!availableSubjects.value.includes(draftSubject.value)) {
    draftSubject.value = availableSubjects.value[0] || '数学';
  }
  examStore.setDraftScopeMeta(draftStage.value, draftSubject.value);
  activePickerBookId.value = '';
  pickerUnits.value = [];
  pickDefaultBlueprint();
}

function onExamTypeChanged() {
  pickDefaultBlueprint();
}

function pickDefaultBlueprint() {
  const list = matchingBlueprints.value;
  if (list.length > 0) {
    selectedBlueprintId.value = list[0].id;
    draftBlueprint.value = JSON.parse(JSON.stringify(list[0])) as ExamBlueprint;
  } else {
    selectedBlueprintId.value = '';
    draftBlueprint.value = null;
  }
}

function applySelectedBlueprint() {
  const found = matchingBlueprints.value.find((bp) => bp.id === selectedBlueprintId.value);
  draftBlueprint.value = found ? (JSON.parse(JSON.stringify(found)) as ExamBlueprint) : null;
}

async function loadPickerBookUnits() {
  pickerUnits.value = [];
  if (!activePickerBookId.value) return;
  errorMsg.value = '';
  try {
    const book = textbooksStore.textbooks.find((tb) => tb.id === activePickerBookId.value);
    const res = await apiClient.listTextbookUnits(activePickerBookId.value);
    pickerUnits.value = res.items.map((u) => ({
      ...u,
      stage: book?.stage || draftStage.value,
      subject: book?.subject || draftSubject.value,
      textbook_title: book?.title || '',
    }));
  } catch (err) {
    errorMsg.value = err instanceof Error ? err.message : '加载教材单元列表失败';
  }
}

async function handleSuggestUnits() {
  if (!activePickerBookId.value) return;
  errorMsg.value = '';
  try {
    const res = await apiClient.suggestDefaultUnits(activePickerBookId.value, draftExamType.value);
    const book = textbooksStore.textbooks.find((tb) => tb.id === activePickerBookId.value);
    const enriched = res.units.map((u) => ({
      ...u,
      stage: book?.stage || draftStage.value,
      subject: book?.subject || draftSubject.value,
      textbook_title: book?.title || '',
    }));
    examStore.setDraftScopeMeta(draftStage.value, draftSubject.value);
    examStore.addSelectedUnits(enriched);
    noticeMsg.value = `已按${formatExamType(draftExamType.value)}规则推荐并加入 ${enriched.length} 个单元。`;
  } catch (err) {
    errorMsg.value = err instanceof Error ? err.message : '推荐默认单元失败';
  }
}

function toggleUnitSelection(unit: TextbookUnit) {
  errorMsg.value = '';
  try {
    examStore.setDraftScopeMeta(draftStage.value, draftSubject.value);
    if (examStore.selectedUnitIds.includes(unit.id)) {
      examStore.removeSelectedUnit(unit.id);
    } else {
      examStore.addSelectedUnits([unit]);
    }
  } catch (err) {
    errorMsg.value = err instanceof Error ? err.message : '选择单元失败';
  }
}

async function handlePreflightAndPrompt() {
  errorMsg.value = '';
  noticeMsg.value = '';
  prepModalError.value = '';
  busyPreflight.value = true;
  try {
    examStore.setDraftScopeMeta(draftStage.value, draftSubject.value);
    await examStore.runPreflight();
    prepConfirmOpen.value = true;
  } catch (err) {
    errorMsg.value = err instanceof Error ? err.message : '前置范围校验失败';
  } finally {
    busyPreflight.value = false;
  }
}

async function confirmCreateAndPrepare() {
  if (!draftBlueprint.value) return;
  busyExam.value = true;
  prepModalError.value = '';
  errorMsg.value = '';
  try {
    const created = await apiClient.createExam({
      title: draftTitle.value.trim() || `${draftSubject.value}智能组卷`,
      stage: draftStage.value,
      grade: draftGrade.value.trim(),
      subject: draftSubject.value,
      exam_type: draftExamType.value,
      unit_ids: examStore.selectedUnitIds,
      blueprint_id: draftBlueprint.value.id,
      blueprint: draftBlueprint.value,
      audit_enabled: auditEnabled.value,
    });
    prepConfirmOpen.value = false;
    await examStore.fetchExams();
    await examStore.loadExamDetail(created.id);
    await router.replace(`/exams/${created.id}`);
    await triggerPrepareAndSpec(created.id);
    activeStep.value = 2;
  } catch (err) {
    const msg = err instanceof Error ? err.message : '创建试卷草稿失败';
    prepModalError.value = msg;
    errorMsg.value = msg;
  } finally {
    busyExam.value = false;
  }
}

async function triggerPrepareAndSpec(examId: string) {
  errorMsg.value = '';
  try {
    const res = await apiClient.startPrepareAndSpec(examId);
    noticeMsg.value = '已提交「自动补齐解析与知识点 + 生成双向细目表」复合任务，请在任务中心查看进度。';
    await taskStore.trackNewTask(res.task_id, true);
  } catch (err) {
    errorMsg.value = err instanceof Error ? err.message : '发起细目表准备任务失败';
  }
}

function onSpecUnitChange(index: number, unitId: string) {
  const unit = examStore.currentExam?.source_units.find((u) => u.id === unitId);
  examStore.updateSpecItem(index, {
    unit_id: unitId,
    textbook_id: unit?.textbook_id || examStore.editableSpecItems[index].textbook_id,
  });
}

async function handleSaveSpec() {
  errorMsg.value = '';
  noticeMsg.value = '';
  busyExam.value = true;
  try {
    await examStore.saveCurrentSpec();
    noticeMsg.value = '双向细目表修改已通过刚性校验并保存。';
  } catch (err) {
    errorMsg.value = err instanceof Error ? err.message : '保存双向细目表失败';
  } finally {
    busyExam.value = false;
  }
}

async function handleStartGeneration() {
  if (!examStore.currentExam) return;
  errorMsg.value = '';
  noticeMsg.value = '';
  busyExam.value = true;
  try {
    await examStore.saveCurrentSpec();
    const useMix = bankMixEnabled.value;
    const res = useMix
      ? await apiClient.startExamGeneration(examStore.currentExam.id, {
          bank_mix: {
            bank_mix_ratio: Math.min(1, Math.max(0, Number(bankMixForm.bank_mix_ratio) || 0)),
            prefer_real_exam: bankMixForm.prefer_real_exam,
            avoid_history_duplicates: bankMixForm.avoid_history_duplicates,
            inject_style_samples: bankMixForm.inject_style_samples,
            max_style_samples: Math.min(
              10,
              Math.max(0, Math.round(Number(bankMixForm.max_style_samples) || 0)),
            ),
          },
        })
      : await apiClient.startExamGeneration(examStore.currentExam.id);
    noticeMsg.value = '已提交按细目表智能命题任务，完成后将自动刷新试题列表。';
    await taskStore.trackNewTask(res.task_id, true);
    activeStep.value = 3;
  } catch (err) {
    errorMsg.value = err instanceof Error ? err.message : '启动命题任务失败';
  } finally {
    busyExam.value = false;
  }
}

async function handleDepositToBank() {
  if (!examStore.currentExam) return;
  errorMsg.value = '';
  noticeMsg.value = '';
  busyExam.value = true;
  try {
    const res = await apiClient.depositExamToBank(examStore.currentExam.id, {
      include_unpassed: depositIncludeUnpassed.value,
    });
    noticeMsg.value = `已沉淀 ${res.deposited} 道题目至本地题库，去重跳过 ${res.duplicates} 道，跳过题组子题或未过审 ${res.skipped} 道。`;
    await reloadCurrentExam();
  } catch (err) {
    errorMsg.value = err instanceof Error ? err.message : '一键沉淀至题库失败';
  } finally {
    busyExam.value = false;
  }
}

async function handleRunAudit() {
  if (!examStore.currentExam) return;
  errorMsg.value = '';
  noticeMsg.value = '';
  busyExam.value = true;
  try {
    const res = await apiClient.startExamAudit(examStore.currentExam.id);
    noticeMsg.value = '已提交独立二次验算与规则审校任务，请稍候查看结果标黄/标红。';
    await taskStore.trackNewTask(res.task_id, true);
  } catch (err) {
    errorMsg.value = err instanceof Error ? err.message : '启动独立二次验算失败';
  } finally {
    busyExam.value = false;
  }
}

function filterTopItems(items: ExamSectionTopItem[]): ExamSectionTopItem[] {
  if (!onlySuspiciousQuestions.value) return items;
  return items.filter((item) => {
    if (item.kind === 'question' && item.question) {
      return item.question.audit_status === 'warning' || item.question.audit_status === 'failed';
    }
    if (item.kind === 'group') {
      const qs = item.questions ?? item.group?.questions ?? [];
      return qs.some((q) => q.audit_status === 'warning' || q.audit_status === 'failed');
    }
    return false;
  });
}

function filterGroupChildren(children: ExamQuestion[]): ExamQuestion[] {
  if (!onlySuspiciousQuestions.value) return children;
  return children.filter((q) => q.audit_status === 'warning' || q.audit_status === 'failed');
}

async function moveTopItem(
  sectionIndex: number,
  kind: 'question' | 'group',
  id: string,
  direction: 'up' | 'down',
) {
  errorMsg.value = '';
  noticeMsg.value = '';
  try {
    await examStore.reorderSectionTopItem(sectionIndex, kind, id, direction);
    noticeMsg.value = '已更新大题排序并重新连续编排全卷题号。';
  } catch (err) {
    errorMsg.value = err instanceof Error ? err.message : '调序失败';
  }
}

function openQuestionEditor(q: ExamQuestion) {
  qEditError.value = '';
  editingQuestion.value = q;
  qEditForm.score = q.score;
  qEditForm.difficulty = q.difficulty;
  qEditForm.audit_status = q.audit_status;
  qEditForm.stem_md = q.stem_md;
  qEditForm.optionsText = (q.options || []).join('\n');
  qEditForm.answer_md = q.answer_md;
  qEditForm.analysis_md = q.analysis_md;
  qEditForm.scoring_rubric_md = q.scoring_rubric_md;
}

async function saveQuestionEdit() {
  if (!editingQuestion.value) return;
  const parsedScore = normalizeOptionalNumber(qEditForm.score);
  if (parsedScore === null || parsedScore <= 0) {
    qEditError.value = '请输入大于 0 的有效试题分值';
    return;
  }
  busyExam.value = true;
  qEditError.value = '';
  errorMsg.value = '';
  try {
    const options = qEditForm.optionsText
      .split('\n')
      .map((s) => s.trim())
      .filter(Boolean);
    await examStore.saveQuestionPatch(editingQuestion.value.id, {
      score: parsedScore,
      difficulty: qEditForm.difficulty,
      audit_status: qEditForm.audit_status,
      stem_md: qEditForm.stem_md,
      options,
      answer_md: qEditForm.answer_md,
      analysis_md: qEditForm.analysis_md,
      scoring_rubric_md: qEditForm.scoring_rubric_md,
    });
    editingQuestion.value = null;
    noticeMsg.value = '试题修订已保存，并实时重算试卷总分。';
  } catch (err) {
    qEditError.value = err instanceof Error ? err.message : '保存试题修改失败';
  } finally {
    busyExam.value = false;
  }
}

function openGroupEditor(g: ExamQuestionGroup) {
  gEditError.value = '';
  editingGroup.value = g;
  gEditForm.title = g.title;
  gEditForm.material_md = g.material_md;
  gEditForm.listening_script_md = g.listening_script_md;
}

async function saveGroupEdit() {
  if (!editingGroup.value) return;
  busyExam.value = true;
  gEditError.value = '';
  errorMsg.value = '';
  try {
    await examStore.saveGroupPatch(editingGroup.value.id, {
      title: gEditForm.title,
      material_md: gEditForm.material_md,
      listening_script_md: gEditForm.listening_script_md,
    });
    editingGroup.value = null;
    noticeMsg.value = '共享材料题组正文已保存。';
  } catch (err) {
    gEditError.value = err instanceof Error ? err.message : '保存题组材料失败';
  } finally {
    busyExam.value = false;
  }
}

function openRegenModal(kind: 'question' | 'group', id: string) {
  regenError.value = '';
  regenTarget.value = { kind, id };
  regenInstruction.value = '';
}

async function submitRegenerate() {
  if (!regenTarget.value) return;
  busyExam.value = true;
  regenError.value = '';
  errorMsg.value = '';
  try {
    if (regenTarget.value.kind === 'question') {
      await examStore.regenerateSingleQuestion(regenTarget.value.id, regenInstruction.value);
      noticeMsg.value = '单题 AI 重出完成，审校状态已重置为待审校。';
    } else {
      await examStore.regenerateGroup(regenTarget.value.id, regenInstruction.value);
      noticeMsg.value = '共享材料题组及全部子题 AI 整组重出完成。';
    }
    regenTarget.value = null;
  } catch (err) {
    regenError.value = err instanceof Error ? err.message : 'AI 重出失败';
  } finally {
    busyExam.value = false;
  }
}

async function reloadCurrentExam() {
  if (!examStore.currentExam) return;
  try {
    await examStore.loadExamDetail(examStore.currentExam.id);
  } catch (err) {
    errorMsg.value = err instanceof Error ? err.message : '刷新试卷详情失败';
  }
}

async function selectExistingExam(id: string) {
  errorMsg.value = '';
  try {
    await examStore.loadExamDetail(id);
    await router.replace(`/exams/${id}`);
    if (examStore.currentExam) {
      if (examStore.currentExam.questions.length > 0) {
        activeStep.value = 3;
      } else if (examStore.currentExam.spec_table.length > 0) {
        activeStep.value = 2;
      } else {
        activeStep.value = 1;
      }
    }
  } catch (err) {
    errorMsg.value = err instanceof Error ? err.message : '加载试卷详情失败';
  }
}

function startNewDraft() {
  examStore.currentExam = null;
  examStore.clearSelectedUnits();
  activeStep.value = 1;
  void router.replace('/exams');
}

async function confirmDeleteExam(item: ExamSummary) {
  if (!window.confirm(`确定要彻底删除试卷《${item.title}》吗？`)) return;
  errorMsg.value = '';
  noticeMsg.value = '';
  try {
    await apiClient.deleteExam(item.id);
    await examStore.fetchExams();
    if (examStore.currentExam?.id === item.id) {
      startNewDraft();
    }
    noticeMsg.value = `已删除试卷《${item.title}》。`;
  } catch (err) {
    errorMsg.value = err instanceof Error ? err.message : '删除试卷失败';
  }
}

let stopTaskListener: (() => void) | null = null;

onMounted(async () => {
  await Promise.all([
    textbooksStore.fetchTextbooks().catch(() => undefined),
    settingsStore.fetchTianjinVersions().catch(() => undefined),
    settingsStore.fetchTianjinBlueprints().catch(() => undefined),
    examStore.fetchExams().catch(() => undefined),
  ]);

  const qTextbookId = typeof route.query.textbookId === 'string' ? route.query.textbookId : '';
  if (qTextbookId) {
    const found = textbooksStore.textbooks.find((tb) => tb.id === qTextbookId);
    if (found) {
      draftStage.value = (found.stage as 'primary' | 'junior' | 'senior') || 'junior';
      draftSubject.value = found.subject || '数学';
      draftGrade.value = found.grade || '';
      examStore.setDraftScopeMeta(draftStage.value, draftSubject.value);
      activePickerBookId.value = found.id;
      await loadPickerBookUnits();
    }
  }
  pickDefaultBlueprint();

  const routeExamId = props.examId || (typeof route.params.examId === 'string' ? route.params.examId : '');
  if (routeExamId) {
    await selectExistingExam(routeExamId);
  }

  stopTaskListener = taskStore.onTaskSettled((task) => {
    if (
      task.status === 'completed' &&
      (task.task_type === 'exam_prepare_and_spec' ||
        task.task_type === 'exam_generate' ||
        task.task_type === 'exam_audit')
    ) {
      void reloadCurrentExam();
      void examStore.fetchExams();
    }
  });
});

onUnmounted(() => {
  stopTaskListener?.();
});

watch(
  () => props.examId,
  (nextId) => {
    if (nextId && nextId !== examStore.currentExam?.id) {
      void selectExistingExam(nextId);
    }
  },
);
</script>

<style scoped>
.exams-bar {
  padding: 12px 16px;
}
.bar-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 10px;
  font-size: 13px;
}
.exam-pills {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
.exam-pill {
  display: inline-flex;
  align-items: center;
  border: 1px solid #cbd5e1;
  border-radius: 8px;
  background: #f8fafc;
  overflow: hidden;
}
.exam-pill.active {
  border-color: #2563eb;
  background: #eff6ff;
}
.pill-main {
  border: none;
  background: transparent;
  padding: 6px 10px;
  display: flex;
  align-items: center;
  gap: 6px;
  cursor: pointer;
  font-size: 12px;
}
.pill-title {
  font-weight: 600;
  color: #0f172a;
}
.pill-del {
  border: none;
  border-left: 1px solid #cbd5e1;
  background: transparent;
  padding: 6px 8px;
  color: #dc2626;
  cursor: pointer;
}
.wizard-steps {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 10px;
  margin-bottom: 16px;
}
@media (max-width: 820px) {
  .wizard-steps {
    grid-template-columns: repeat(2, 1fr);
  }
}
.step-tab {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 10px 14px;
  border: 1px solid #cbd5e1;
  border-radius: 8px;
  background: #ffffff;
  font-size: 13px;
  font-weight: 600;
  color: #475569;
  cursor: pointer;
}
.step-tab.active {
  background: #eff6ff;
  border-color: #2563eb;
  color: #1d4ed8;
}
.step-num {
  width: 22px;
  height: 22px;
  border-radius: 999px;
  background: #e2e8f0;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-size: 12px;
}
.step-tab.active .step-num {
  background: #2563eb;
  color: #ffffff;
}
.mb-14 {
  margin-bottom: 14px;
}
.mb-10 {
  margin-bottom: 10px;
}
.switch-row {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
  color: #334155;
  padding-top: 6px;
}
.scope-box,
.blueprint-box {
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  padding: 12px 14px;
  background: #fbfdff;
  margin-bottom: 14px;
}
.scope-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 10px;
  font-size: 14px;
}
.sub-hint {
  font-size: 12px;
  color: #64748b;
}
.picker-bar {
  display: flex;
  gap: 8px;
  margin-bottom: 10px;
}
.picker-select {
  flex: 1;
}
.unit-picker-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(220px, 1fr));
  gap: 8px;
}
.unit-pick-btn {
  text-align: left;
  padding: 7px 10px;
  border: 1px solid #cbd5e1;
  border-radius: 6px;
  background: #ffffff;
  font-size: 12px;
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 6px;
  cursor: pointer;
}
.unit-pick-btn.selected {
  border-color: #2563eb;
  background: #eff6ff;
  font-weight: 600;
  color: #1d4ed8;
}
.pick-meta {
  font-size: 11px;
  color: #64748b;
}
.selected-units-wrap {
  margin-top: 10px;
}
.selected-label {
  font-size: 12px;
  color: #475569;
  margin-bottom: 6px;
}
.selected-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.unit-chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 3px 9px;
  border-radius: 999px;
  background: #dbeafe;
  color: #1e40af;
  font-size: 12px;
}
.chip-rm {
  border: none;
  background: transparent;
  color: #1e40af;
  font-weight: 700;
  cursor: pointer;
}
.bp-preview {
  margin-top: 10px;
  padding: 10px;
  background: #ffffff;
  border: 1px solid #e2e8f0;
  border-radius: 6px;
  font-size: 12px;
}
.bp-meta-row {
  display: flex;
  flex-wrap: wrap;
  gap: 16px;
  margin-bottom: 8px;
}
.bp-sections-list {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(240px, 1fr));
  gap: 6px;
}
.bp-sec-item {
  padding: 5px 8px;
  background: #f8fafc;
  border-radius: 4px;
}
.step-actions {
  display: flex;
  justify-content: flex-end;
  gap: 10px;
  margin-bottom: 10px;
}
.sec-head {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: flex-start;
  gap: 10px;
  margin-bottom: 12px;
}
.sec-head .le-card-title {
  margin: 0;
}
.step-btns {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
}
.spec-score-bar {
  padding: 10px 14px;
  background: #f8fafc;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  margin-bottom: 12px;
  font-size: 13px;
}
.sec-summaries {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 6px;
}
.spec-table-wrap {
  overflow-x: auto;
}
.spec-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 12px;
}
.spec-table th,
.spec-table td {
  padding: 6px 8px;
  border-bottom: 1px solid #e2e8f0;
  text-align: left;
}
.spec-table th {
  background: #f8fafc;
}
.score-input {
  width: 72px;
}
.ability-input {
  width: 96px;
}
.audit-stats-bar {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  align-items: center;
  padding: 10px 12px;
  background: #f8fafc;
  border-radius: 8px;
  margin-bottom: 14px;
  font-size: 13px;
}
.exam-section-block {
  margin-bottom: 18px;
}
.exam-sec-title {
  margin: 0 0 10px;
  padding-bottom: 6px;
  border-bottom: 2px solid #e2e8f0;
  font-size: 16px;
  color: #0f172a;
}
.question-card {
  border: 1px solid #e2e8f0;
  border-left: 4px solid #cbd5e1;
  border-radius: 8px;
  padding: 12px 14px;
  background: #ffffff;
  margin-bottom: 10px;
}
.question-card.audit-passed {
  border-left-color: #10b981;
}
.question-card.audit-warning {
  border-color: #f59e0b;
  border-left: 5px solid #d97706;
  background: #fffbeb;
}
.question-card.audit-failed {
  border-color: #ef4444;
  border-left: 5px solid #dc2626;
  background: #fef2f2;
}
.q-header {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  margin-bottom: 8px;
}
.q-badges,
.q-ops {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  align-items: center;
}
.audit-note-box {
  padding: 6px 10px;
  margin-bottom: 8px;
  background: rgba(255, 255, 255, 0.8);
  border: 1px solid #fcd34d;
  border-radius: 6px;
  font-size: 12px;
  color: #92400e;
}
.q-options {
  list-style: none;
  padding-left: 0;
  margin: 8px 0;
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(220px, 1fr));
  gap: 6px;
}
.q-answer-details {
  margin-top: 8px;
  font-size: 13px;
}
.q-answer-details summary {
  cursor: pointer;
  color: #2563eb;
  font-weight: 500;
}
.detail-inner {
  margin-top: 8px;
  padding: 8px 10px;
  background: #f8fafc;
  border-radius: 6px;
}
.group-container {
  border: 2px solid #93c5fd;
  border-radius: 10px;
  padding: 14px;
  background: #f8fbff;
  margin-bottom: 12px;
}
.group-header {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  margin-bottom: 10px;
}
.group-title {
  margin-left: 8px;
  font-size: 15px;
}
.group-material {
  background: #ffffff;
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  padding: 10px 12px;
  margin-bottom: 10px;
}
.listening-script {
  margin-bottom: 10px;
  padding: 8px 10px;
  background: #eff6ff;
  border-radius: 6px;
  font-size: 13px;
}
.group-children {
  margin-top: 10px;
  padding-left: 12px;
  border-left: 3px solid #bfdbfe;
}
.export-card {
  border: 1px solid #e2e8f0;
  border-radius: 10px;
  padding: 18px;
  background: #fbfdff;
}
.export-card h3 {
  margin: 0 0 8px;
  font-size: 16px;
}
.export-desc {
  margin: 0 0 14px;
  font-size: 13px;
  color: #475569;
}
.export-btns {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
.prep-metrics {
  padding-left: 20px;
  font-size: 14px;
  line-height: 1.9;
}
.modal-footer {
  margin-top: 14px;
  display: flex;
  justify-content: flex-end;
  gap: 8px;
}
.modal-wide {
  width: min(760px, 96vw);
}
.empty-inline {
  padding: 20px;
  text-align: center;
  color: #64748b;
  font-size: 13px;
}
.bank-mix-box {
  border: 1px solid #bfdbfe;
  border-radius: 8px;
  background: #f8fbff;
  padding: 12px 14px;
  margin-bottom: 14px;
}
.bank-mix-head {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  margin-bottom: 10px;
}
.bank-mix-grid {
  display: grid;
  grid-template-columns: 220px 180px minmax(0, 1fr);
  gap: 12px;
  align-items: center;
}
@media (max-width: 960px) {
  .bank-mix-grid {
    grid-template-columns: 1fr;
  }
}
.bank-mix-flags {
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
  align-items: center;
}
</style>
