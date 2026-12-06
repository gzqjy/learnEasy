<template>
  <div class="tc-wrap">
    <div v-if="errorMsg" class="alert alert-error">{{ errorMsg }}</div>
    <div v-if="toastMsg" class="alert alert-success">{{ toastMsg }}</div>

    <!-- 顶部总览条 -->
    <div class="tc-banner">
      <div class="tc-stats">
        <strong>⚡ 实时并发：{{ rt.active_slots ?? 0 }}/{{ rt.max_slots ?? app.pipelineConcurrency }} 槽位</strong>
        <span v-if="rt.filter_grade" class="badge badge-primary">🎓 {{ rt.filter_grade }}</span>
        <span class="badge" :class="(rt.total_active || 0) > 0 ? 'badge-success' : 'badge-neutral'">
          进行中 {{ rt.total_active || 0 }}
        </span>
        <span class="badge" :class="(rt.total_problem || 0) > 0 ? 'badge-warn' : 'badge-neutral'">
          待处理异常 {{ rt.total_problem || 0 }}
        </span>
        <span class="badge badge-neutral">📚 书本 {{ rt.books_count || 0 }} 本</span>
        <span class="badge badge-neutral">📝 试卷 {{ rt.exams_count || 0 }} 份</span>
      </div>
      <div class="tc-top-actions">
        <button type="button" class="btn btn-sm" :disabled="loading" @click="loadOverview">
          {{ loading ? '刷新中...' : '🔄 刷新' }}
        </button>
        <button
          v-if="app.activePipelineCount > 0"
          type="button"
          class="btn btn-danger btn-sm"
          :disabled="globalBusy"
          @click="cancelAllBooks"
        >
          ⏹ 取消活跃书本任务
        </button>
        <button
          type="button"
          class="btn btn-sm"
          :class="autoHeal.enabled ? 'btn-primary' : ''"
          :disabled="globalBusy"
          title="后台定期自动重试失败/中断书本、失败试卷并修复异常插图（单任务最多 3 次指数退避）"
          @click="toggleAutoHeal"
        >
          {{ autoHeal.enabled ? '🤖 异常自愈：开' : '🤖 异常自愈：关' }}
        </button>
        <button
          type="button"
          class="btn btn-sm"
          :disabled="globalBusy || autoHeal.sweep_in_progress"
          @click="runAutoHealNow"
        >
          {{ autoHeal.sweep_in_progress ? '自愈巡检中...' : '🩺 立即巡检修复' }}
        </button>
        <button
          type="button"
          class="btn btn-sm"
          :disabled="globalBusy"
          title="仅清理当前维度下较早的只读历史记录，始终保留每本书/每份试卷的最新记录"
          @click="clearHistory"
        >
          🧹 清理只读历史
        </button>
      </div>
      <div class="muted tc-sub-meta">
        <span>
          🤖 异常自动修复：<strong>{{ autoHeal.enabled ? '已开启' : '已关闭' }}</strong>（每 {{ Math.round((autoHeal.interval_seconds || 300) / 60) }} 分钟巡检，单任务最多 {{ autoHeal.max_retries || 3 }} 次）
          <template v-if="autoHeal.last_run_ts">
            · 上次 {{ fmtEpoch(autoHeal.last_run_ts) }}（{{ autoHeal.last_summary || '已完成' }}）
          </template>
          <span v-if="(autoHeal.exhausted_count || 0) > 0" style="color:var(--warn);font-weight:600;">
            · ⚠️ {{ autoHeal.exhausted_count }} 项达上限待人工处理
          </span>
        </span>
        <span>
          · 🌐 智慧平台每日巡检：<strong>{{ rt.daily_zxx_checker_active ? '运行中' : '就绪' }}</strong>
          <template v-if="rt.zxx_auto_update?.last_checked_ts">
            · 上次 {{ fmtEpoch(rt.zxx_auto_update.last_checked_ts) }}（巡检 {{ rt.zxx_auto_update.checked || 0 }} 本）
          </template>
        </span>
      </div>
    </div>

    <!-- 双维度独立切换栏 -->
    <div class="tc-dim-bar">
      <button
        type="button"
        class="tc-dim-btn"
        :class="{ active: activeDim === 'books' }"
        @click="activeDim = 'books'"
      >
        <span>📚 书本任务（知识点 / 难点与插图）</span>
        <span class="badge badge-neutral">{{ bookshelfGroups.length }} 本</span>
        <span v-if="(rt.books_problem || 0) > 0" class="badge badge-warn">异常 {{ rt.books_problem }}</span>
      </button>
      <button
        type="button"
        class="tc-dim-btn"
        :class="{ active: activeDim === 'exams' }"
        @click="activeDim = 'exams'"
      >
        <span>📝 试卷任务（组卷与插图修复）</span>
        <span class="badge badge-neutral">{{ examGroups.length }} 份</span>
        <span v-if="(rt.exams_problem || 0) > 0" class="badge badge-warn">异常 {{ rt.exams_problem }}</span>
      </button>
    </div>

    <!-- 状态快筛 -->
    <div class="tc-filter-row">
      <button
        v-for="f in statusFilters"
        :key="f.value"
        type="button"
        class="btn btn-sm"
        :class="{ 'btn-primary': statusFilter === f.value }"
        @click="statusFilter = f.value"
      >
        {{ f.label }}
      </button>
    </div>

    <!-- ========== 维度 1：📚 书本任务（每本书卡片内分上下两区：内容生成 + 本书知识点/难点插图修复） ========== -->
    <div v-if="activeDim === 'books'" class="tc-list">
      <div v-if="filteredBooks.length === 0" class="empty-state">
        <p>当前筛选下暂无书本任务。</p>
      </div>
      <div v-for="g in filteredBooks" :key="g.entity_id" class="p-card tc-card">
        <div class="p-head tc-card-header">
          <div class="tc-title-row">
            <strong>📚 {{ g.entity_title }}</strong>
            <span v-if="g.subject || g.grade" class="badge badge-neutral">{{ g.subject }} {{ g.grade }}</span>
            <span v-if="g.latest" class="badge" :class="statusBadgeClass(g.latest.status)">
              生成：{{ statusLabel(g.latest.status) }}
            </span>
            <span
              v-if="g.figure_summary?.total_figures > 0 || g.figure_summary?.issue_count > 0"
              class="badge"
              :class="g.figure_summary.issue_count > 0 ? 'badge-warn' : 'badge-success'"
            >
              {{
                g.figure_summary.issue_count > 0
                  ? `插图待修 ${g.figure_summary.issue_count}`
                  : `插图正常 (${g.figure_summary.total_figures}图)`
              }}
            </span>
          </div>
        </div>

        <!-- 上区：知识点 / 难点生成（最新 + 只读历史） -->
        <div class="tc-sub-panel">
          <div class="tc-sub-head">
            <div class="tc-title-row">
              <strong style="font-size:13px;">📖 知识点 / 难点生成</strong>
              <span v-if="g.latest" class="badge badge-neutral">最新 · {{ triggerLabel(g.latest.trigger_reason) }}</span>
              <span v-if="g.coverage?.unit_count" class="muted" style="font-size:12px;">
                知识点 {{ g.coverage.knowledge_unit_count || 0 }}/{{ g.coverage.unit_count }} · 难点 {{ g.coverage.breakthrough_unit_count || 0 }}/{{ g.coverage.unit_count }}
              </span>
            </div>
            <div class="tc-actions">
              <template v-if="g.latest">
                <button
                  v-if="g.latest.status === 'queued' || g.latest.status === 'running'"
                  type="button"
                  class="btn btn-sm"
                  :disabled="busyKey === g.entity_id"
                  @click="cancelBookJob(g.latest.id, g.entity_id)"
                >
                  ⏹ 取消
                </button>
                <button
                  v-else-if="g.latest.status === 'failed' || g.latest.status === 'partial_failed'"
                  type="button"
                  class="btn btn-primary btn-sm"
                  :disabled="busyKey === g.entity_id"
                  @click="runBookJob(g.entity_id, 'retry_failed')"
                >
                  🔁 重试失败项
                </button>
                <button
                  v-else-if="g.latest.status === 'interrupted' || g.latest.status === 'cancelled'"
                  type="button"
                  class="btn btn-primary btn-sm"
                  :disabled="busyKey === g.entity_id"
                  @click="runBookJob(g.entity_id, 'incremental')"
                >
                  ▶️ 继续补跑
                </button>
                <button
                  v-else-if="g.book_exists && needsBookBackfill(g)"
                  type="button"
                  class="btn btn-sm"
                  :disabled="busyKey === g.entity_id"
                  @click="runBookJob(g.entity_id, 'incremental')"
                >
                  🔄 增量补齐
                </button>
                <button
                  v-if="g.latest.unit_statuses?.length"
                  type="button"
                  class="btn btn-sm"
                  @click="expandedUnits[g.latest.id] = !expandedUnits[g.latest.id]"
                >
                  {{ expandedUnits[g.latest.id] ? '收起章节' : `章节明细 (${g.latest.unit_statuses.length})` }}
                </button>
              </template>
              <button
                v-if="g.history_count > 0"
                type="button"
                class="btn btn-sm"
                @click="expandedHistory['b:' + g.entity_id] = !expandedHistory['b:' + g.entity_id]"
              >
                {{ expandedHistory['b:' + g.entity_id] ? '收起历史' : `📜 生成历史 (${g.history_count})` }}
              </button>
            </div>
          </div>

          <template v-if="g.latest">
            <div class="muted tc-step-line">{{ g.latest.current_step || '等待中...' }}</div>
            <div v-if="g.latest.total_units > 0 || g.latest.status === 'running'" class="tc-bar-row">
              <div class="pb-track">
                <div
                  class="pb-fill"
                  :class="{
                    active: g.latest.status === 'running' || g.latest.status === 'queued',
                    warn: g.latest.status === 'partial_failed' || g.latest.status === 'interrupted',
                    danger: g.latest.status === 'failed',
                  }"
                  :style="{ width: `${g.latest.progress_percent || 0}%` }"
                ></div>
              </div>
              <span class="muted" style="font-size:11.5px;white-space:nowrap;">
                {{ g.latest.completed_units }}/{{ g.latest.total_units }}（{{ g.latest.progress_percent || 0 }}%）
              </span>
            </div>
            <div class="muted tc-time-row">
              <span>开始：{{ fmtUtcTime(g.latest.created_at) }}</span>
              <span v-if="g.latest.finished_at">完成：{{ fmtUtcTime(g.latest.finished_at) }}</span>
              <span v-else>更新：{{ fmtUtcTime(g.latest.updated_at) }}</span>
              <span v-if="g.latest.failed_units > 0" style="color:var(--danger);">失败章节：{{ g.latest.failed_units }}</span>
            </div>
            <div v-if="g.latest.error_message && g.latest.status !== 'running'" class="tc-err">{{ g.latest.error_message }}</div>

            <div v-if="expandedUnits[g.latest.id] && g.latest.unit_statuses?.length" class="tc-unit-list">
              <div v-for="u in g.latest.unit_statuses" :key="u.id" class="tc-unit-row">
                <span>{{ unitStatusIcon(u.status) }}</span>
                <span style="flex:1;min-width:0;">{{ u.level === 'section' ? '└ ' : '' }}{{ u.title }}</span>
                <span class="muted" style="font-size:11.5px;">{{ u.error || u.step || u.status }}</span>
              </div>
            </div>
          </template>
          <div v-else class="muted" style="font-size:12px;">暂无批量流水线记录（已按需单章生成讲义）。</div>

          <!-- 书本生成历史（严格只读） -->
          <div v-if="expandedHistory['b:' + g.entity_id] && g.history?.length" class="tc-history-box">
            <div class="tc-history-head"><span>📜 历史生成记录（仅查看，不支持操作）</span></div>
            <div v-for="h in g.history" :key="h.id" class="tc-history-row">
              <div class="tc-history-top">
                <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
                  <span class="badge" :class="statusBadgeClass(h.status)">{{ statusLabel(h.status) }}</span>
                  <span class="badge badge-neutral">历史只读</span>
                  <span class="muted" style="font-size:12px;">{{ triggerLabel(h.trigger_reason) }}</span>
                  <span class="muted" style="font-size:11.5px;">{{ fmtUtcTime(h.created_at) }}</span>
                  <span v-if="h.finished_at" class="muted" style="font-size:11.5px;">→ {{ fmtUtcTime(h.finished_at) }}</span>
                </div>
                <button
                  v-if="h.unit_statuses?.length"
                  type="button"
                  class="btn btn-sm"
                  style="padding:2px 8px;font-size:11px;"
                  @click="expandedUnits[h.id] = !expandedUnits[h.id]"
                >
                  {{ expandedUnits[h.id] ? '收起' : `明细 (${h.unit_statuses.length})` }}
                </button>
              </div>
              <div class="muted" style="font-size:12px;margin-top:3px;">
                {{ h.current_step || '-' }}（{{ h.completed_units }}/{{ h.total_units }}）
                <span v-if="h.error_message" style="color:var(--danger);"> · {{ h.error_message }}</span>
              </div>
              <div v-if="expandedUnits[h.id] && h.unit_statuses?.length" class="tc-unit-list">
                <div v-for="u in h.unit_statuses" :key="u.id" class="tc-unit-row">
                  <span>{{ unitStatusIcon(u.status) }}</span>
                  <span style="flex:1;min-width:0;">{{ u.level === 'section' ? '└ ' : '' }}{{ u.title }}</span>
                  <span class="muted" style="font-size:11px;">{{ u.error || u.step || u.status }}</span>
                </div>
              </div>
            </div>
          </div>
        </div>

        <!-- 下区：本书知识点 / 难点插图修复与章节报告 -->
        <div class="tc-sub-panel tc-fig-panel">
          <div class="tc-sub-head">
            <div class="tc-title-row">
              <strong style="font-size:13px;">🎨 本书知识点 / 难点插图</strong>
              <span class="muted" style="font-size:12px;">
                <template v-if="g.figure_summary?.guide_count > 0">
                  知识点 {{ g.figure_summary.knowledge_figures }} 图 · 难点 {{ g.figure_summary.breakthrough_figures }} 图（共 {{ g.figure_summary.guide_count }} 份含图讲义）
                </template>
                <template v-else>
                  当前已生成章节暂未检测到插图
                </template>
              </span>
            </div>
            <div class="tc-actions">
              <button
                v-if="g.book_exists && g.figure_summary?.guide_count > 0"
                type="button"
                class="btn btn-sm"
                :class="g.figure_summary.issue_count > 0 ? 'btn-primary' : ''"
                :disabled="busyKey === 'bookfig:' + g.entity_id"
                @click="repairBookAllFigures(g)"
              >
                {{
                  busyKey === 'bookfig:' + g.entity_id
                    ? '全书视觉检测修复中...'
                    : g.figure_summary.issue_count > 0
                      ? '🔧 一键检测修复本书插图'
                      : '🔍 一键检测修复本书插图'
                }}
              </button>
              <button
                v-if="g.figure_guides?.length > 0"
                type="button"
                class="btn btn-sm"
                @click="expandedBookFigures[g.entity_id] = !expandedBookFigures[g.entity_id]"
              >
                {{
                  expandedBookFigures[g.entity_id]
                    ? '收起章节报告'
                    : `📋 查看章节插图报告 (${g.figure_guides.length}份${g.figure_summary?.issue_count > 0 ? ` · 待修${g.figure_summary.issue_count}` : ''})`
                }}
              </button>
            </div>
          </div>

          <!-- 按章节展示知识点/难点插图修复报告（默认折叠防超长列表，点击展开；最新可重修与单图重绘，历史只读） -->
          <div
            v-if="expandedBookFigures[g.entity_id] && g.figure_guides?.length"
            class="tc-chapter-fig-list"
          >
            <div
              v-for="fg in g.figure_guides"
              :key="fg.entity_type + ':' + fg.entity_id"
              class="tc-chapter-fig-card"
            >
              <div class="tc-sub-head" style="margin-bottom:6px;">
                <div class="tc-title-row">
                  <span class="badge badge-neutral">{{ entityTypeLabel(fg.entity_type) }}</span>
                  <strong style="font-size:12.5px;">{{ fg.chapter_title }}</strong>
                  <span class="badge" :class="fg.has_report_issues ? 'badge-warn' : statusBadgeClass(fg.latest.status)">
                    {{ fg.has_report_issues ? '待修/复核' : statusLabel(fg.latest.status) }}
                  </span>
                  <span class="muted" style="font-size:11.5px;">{{ fmtUtcTime(fg.latest.finished_at || fg.latest.created_at) }}</span>
                </div>
                <div class="tc-actions">
                  <button
                    type="button"
                    class="btn btn-sm"
                    :class="fg.has_report_issues ? 'btn-primary' : ''"
                    style="padding:2px 8px;font-size:11.5px;"
                    :disabled="busyKey === `fig:${fg.entity_type}:${fg.entity_id}`"
                    @click="triggerFigureRepair(fg)"
                  >
                    {{ busyKey === `fig:${fg.entity_type}:${fg.entity_id}` ? '检测修复中...' : '🔍 检测修复此章' }}
                  </button>
                  <button
                    type="button"
                    class="btn btn-sm"
                    style="padding:2px 8px;font-size:11.5px;"
                    @click="openGuideEntity(fg)"
                  >
                    👁️ 打开
                  </button>
                  <button
                    v-if="fg.history_count > 0"
                    type="button"
                    class="btn btn-sm"
                    style="padding:2px 8px;font-size:11.5px;"
                    @click="expandedHistory['fg:' + fg.entity_type + ':' + fg.entity_id] = !expandedHistory['fg:' + fg.entity_type + ':' + fg.entity_id]"
                  >
                    {{ expandedHistory['fg:' + fg.entity_type + ':' + fg.entity_id] ? '收起历史' : `📜 历史 (${fg.history_count})` }}
                  </button>
                </div>
              </div>

              <FigureAuditReport
                v-if="fg.latest.report && Object.keys(fg.latest.report).length"
                :report="{ ...fg.latest.report, finished_at: fg.latest.finished_at || fg.latest.created_at }"
                :title="`${fg.entity_type === 'knowledge_guide' ? '知识点' : '难点'}插图报告`"
                :collapsible="true"
                :default-collapsed="true"
                :show-close="false"
                :allow-item-redraw="fg.latest.status !== 'running'"
                :redrawing-key="redrawingItemKey"
                @redraw-item="(item, hint) => onRedrawReportItem(fg, item, hint)"
              />

              <!-- 该章节的历史修复报告（严格只读） -->
              <div
                v-if="expandedHistory['fg:' + fg.entity_type + ':' + fg.entity_id] && fg.history?.length"
                class="tc-history-box"
              >
                <div class="tc-history-head"><span>📜 历史插图修复报告（仅查看）</span></div>
                <div v-for="h in fg.history" :key="h.id" class="tc-history-row">
                  <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;margin-bottom:5px;">
                    <span class="badge" :class="statusBadgeClass(h.status)">{{ statusLabel(h.status) }}</span>
                    <span class="badge badge-neutral">历史只读</span>
                    <span class="muted" style="font-size:11.5px;">{{ triggerLabel(h.trigger_reason) }} · {{ fmtUtcTime(h.finished_at || h.created_at) }}</span>
                    <span class="muted" style="font-size:12px;">· {{ h.summary }}</span>
                  </div>
                  <FigureAuditReport
                    v-if="h.report && Object.keys(h.report).length"
                    :report="{ ...h.report, finished_at: h.finished_at || h.created_at }"
                    title="历史修复报告"
                    :collapsible="true"
                    :default-collapsed="true"
                    :show-close="false"
                    :allow-item-redraw="false"
                    :is-historical="true"
                  />
                </div>
              </div>
            </div>
          </div>
        </div>
      </div>
    </div>

    <!-- ========== 维度 2：📝 试卷任务（每份试卷卡片内分上下两区：组卷任务 + 本卷插图修复报告） ========== -->
    <div v-if="activeDim === 'exams'" class="tc-list">
      <div v-if="filteredExams.length === 0" class="empty-state">
        <p>当前筛选下暂无试卷任务。</p>
      </div>
      <div v-for="g in filteredExams" :key="g.entity_id" class="p-card tc-card">
        <div class="p-head tc-card-header">
          <div class="tc-title-row">
            <strong>📝 {{ g.entity_title }}</strong>
            <span v-if="g.subject || g.grade" class="badge badge-neutral">{{ g.subject }} {{ g.grade }}</span>
            <span class="badge badge-neutral">{{ g.question_count }} 题 · {{ g.figure_count }} 图</span>
            <span v-if="g.latest" class="badge" :class="statusBadgeClass(g.latest.status)">
              组卷：{{ statusLabel(g.latest.status) }}
            </span>
            <span
              v-if="g.figure_latest"
              class="badge"
              :class="g.has_figure_issues ? 'badge-warn' : statusBadgeClass(g.figure_latest.status)"
            >
              {{ g.has_figure_issues ? '插图待修' : '插图已核验' }}
            </span>
          </div>
        </div>

        <!-- 上区：组卷状态（最新可重建/打开 + 只读历史） -->
        <div class="tc-sub-panel">
          <div class="tc-sub-head">
            <div class="tc-title-row">
              <strong style="font-size:13px;">📄 组卷生成</strong>
              <span v-if="g.latest" class="badge badge-neutral">{{ triggerLabel(g.latest.trigger_reason) }}</span>
              <span v-if="g.latest" class="muted" style="font-size:12px;">{{ g.latest.summary || '已完成组卷' }}</span>
            </div>
            <div class="tc-actions">
              <button
                v-if="g.latest && (g.latest.status === 'failed' || g.latest.status === 'interrupted')"
                type="button"
                class="btn btn-primary btn-sm"
                :disabled="busyKey === g.latest.id"
                @click="retryRun(g.latest.id)"
              >
                {{ busyKey === g.latest.id ? '重新生成中...' : '🔁 重新生成此卷' }}
              </button>
              <template v-else-if="g.exam_exists">
                <button type="button" class="btn btn-primary btn-sm" @click="openExam(g)">👁️ 打开试卷</button>
                <button
                  v-if="g.latest"
                  type="button"
                  class="btn btn-sm"
                  :disabled="busyKey === g.latest.id"
                  @click="retryRun(g.latest.id)"
                >
                  {{ busyKey === g.latest.id ? '生成中...' : '🔄 同范围再出一卷' }}
                </button>
              </template>
              <button
                v-if="g.history_count > 0"
                type="button"
                class="btn btn-sm"
                @click="expandedHistory['eg:' + g.entity_id] = !expandedHistory['eg:' + g.entity_id]"
              >
                {{ expandedHistory['eg:' + g.entity_id] ? '收起历史' : `📜 组卷历史 (${g.history_count})` }}
              </button>
            </div>
          </div>

          <div v-if="g.latest" class="muted tc-time-row" style="margin-top:4px;">
            <span>创建：{{ fmtUtcTime(g.latest.created_at) }}</span>
            <span v-if="g.latest.finished_at">完成：{{ fmtUtcTime(g.latest.finished_at) }}</span>
          </div>
          <div v-if="g.latest?.error_message" class="tc-err">{{ g.latest.error_message }}</div>

          <!-- 组卷历史（严格只读） -->
          <div v-if="expandedHistory['eg:' + g.entity_id] && g.history?.length" class="tc-history-box">
            <div class="tc-history-head"><span>📜 历史组卷记录（仅查看）</span></div>
            <div v-for="h in g.history" :key="h.id" class="tc-history-row">
              <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
                <span class="badge" :class="statusBadgeClass(h.status)">{{ statusLabel(h.status) }}</span>
                <span class="badge badge-neutral">历史只读</span>
                <span class="muted" style="font-size:12px;">{{ triggerLabel(h.trigger_reason) }} · {{ fmtUtcTime(h.created_at) }}</span>
              </div>
              <div class="muted" style="font-size:12px;margin-top:3px;">
                {{ h.summary || '-' }}
                <span v-if="h.error_message" style="color:var(--danger);"> · {{ h.error_message }}</span>
              </div>
            </div>
          </div>
        </div>

        <!-- 下区：本卷插图检测与修复（最新报告卡片 + 可展开只读历史报告） -->
        <div class="tc-sub-panel tc-fig-panel">
          <div class="tc-sub-head" style="margin-bottom:6px;">
            <div class="tc-title-row">
              <strong style="font-size:13px;">🎨 本卷插图检测与修复</strong>
              <span v-if="g.figure_latest" class="muted" style="font-size:12px;">
                {{ triggerLabel(g.figure_latest.trigger_reason) }} · {{ fmtUtcTime(g.figure_latest.finished_at || g.figure_latest.created_at) }}
              </span>
              <span v-else class="muted" style="font-size:12px;">纯文字试卷（暂无插图）</span>
            </div>
            <div class="tc-actions">
              <button
                v-if="g.exam_exists"
                type="button"
                class="btn btn-sm"
                :class="g.has_figure_issues ? 'btn-primary' : ''"
                :disabled="busyKey === `fig:exam:${g.entity_id}`"
                @click="triggerFigureRepair({ entity_type: 'exam', entity_id: g.entity_id, entity_title: g.entity_title })"
              >
                {{
                  busyKey === `fig:exam:${g.entity_id}`
                    ? '视觉检测修复中...'
                    : `🔍 检测修复插图（${g.figure_count || 0}图）`
                }}
              </button>
              <button
                v-if="g.figure_history_count > 0"
                type="button"
                class="btn btn-sm"
                @click="expandedHistory['ef:' + g.entity_id] = !expandedHistory['ef:' + g.entity_id]"
              >
                {{ expandedHistory['ef:' + g.entity_id] ? '收起历史报告' : `📜 历史修复报告 (${g.figure_history_count})` }}
              </button>
            </div>
          </div>

          <div v-if="g.figure_latest?.error_message" class="tc-err" style="margin-bottom:8px;">
            {{ g.figure_latest.error_message }}
          </div>

          <FigureAuditReport
            v-if="g.figure_latest?.report && Object.keys(g.figure_latest.report).length"
            :report="{ ...g.figure_latest.report, finished_at: g.figure_latest.finished_at || g.figure_latest.created_at }"
            title="📋 最新插图修复报告"
            :collapsible="true"
            :default-collapsed="true"
            :show-close="false"
            :allow-item-redraw="g.exam_exists && g.figure_latest.status !== 'running'"
            :redrawing-key="redrawingItemKey"
            @redraw-item="(item, hint) => onRedrawReportItem({ entity_type: 'exam', entity_id: g.entity_id }, item, hint)"
          />

          <!-- 本卷历史修复报告（严格只读） -->
          <div v-if="expandedHistory['ef:' + g.entity_id] && g.figure_history?.length" class="tc-history-box">
            <div class="tc-history-head"><span>📜 历史插图修复记录与报告（严格只读）</span></div>
            <div v-for="h in g.figure_history" :key="h.id" class="tc-history-row">
              <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;margin-bottom:6px;">
                <span class="badge" :class="statusBadgeClass(h.status)">{{ statusLabel(h.status) }}</span>
                <span class="badge badge-neutral">历史只读</span>
                <span class="muted" style="font-size:12px;">{{ triggerLabel(h.trigger_reason) }} · {{ fmtUtcTime(h.finished_at || h.created_at) }}</span>
                <span class="muted" style="font-size:12px;">· {{ h.summary }}</span>
              </div>
              <div v-if="h.error_message" class="tc-err" style="margin-bottom:6px;">{{ h.error_message }}</div>
              <FigureAuditReport
                v-if="h.report && Object.keys(h.report).length"
                :report="{ ...h.report, finished_at: h.finished_at || h.created_at }"
                title="历史修复报告"
                :collapsible="true"
                :default-collapsed="true"
                :show-close="false"
                :allow-item-redraw="false"
                :is-historical="true"
              />
            </div>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, onUnmounted, reactive, ref, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { api, isMcpAppMode } from '@/api/client';
import { useAppStore } from '@/stores/app';
import FigureAuditReport from '@/components/FigureAuditReport.vue';

const route = useRoute();
const router = useRouter();
const app = useAppStore();

const activeDim = ref<'books' | 'exams'>('books');
const statusFilter = ref<'all' | 'active' | 'problem' | 'done'>('all');
const loading = ref(false);
const globalBusy = ref(false);
const busyKey = ref('');
const redrawingItemKey = ref('');
const errorMsg = ref('');
const toastMsg = ref('');

const runtime = ref<any>({});
const bookshelfGroups = ref<any[]>([]);
const examGroups = ref<any[]>([]);

const expandedHistory = reactive<Record<string, boolean>>({});
const expandedUnits = reactive<Record<string, boolean>>({});
const expandedBookFigures = reactive<Record<string, boolean>>({});

const rt = computed(() => runtime.value || {});
const autoHeal = computed(() => rt.value?.auto_heal || {});
const statusFilters: Array<{ value: 'all' | 'active' | 'problem' | 'done'; label: string }> = [
  { value: 'all', label: '全部' },
  { value: 'active', label: '进行中' },
  { value: 'problem', label: '失败 / 中断 / 插图待修' },
  { value: 'done', label: '正常完成' },
];

function matchGroup(g: any): boolean {
  if (statusFilter.value === 'all') return true;
  if (statusFilter.value === 'active') return Boolean(g.is_active);
  if (statusFilter.value === 'problem') return Boolean(g.has_problem);
  return !g.is_active && !g.has_problem;
}

const filteredBooks = computed(() => bookshelfGroups.value.filter(matchGroup));
const filteredExams = computed(() => examGroups.value.filter(matchGroup));

function applyOverview(ov: any) {
  if (!ov) return;
  runtime.value = ov.runtime || {};
  bookshelfGroups.value = ov.bookshelf_groups || [];
  examGroups.value = ov.exam_groups || [];
}

let loadSeq = 0;

function formatLoadError(e: any): string {
  const raw = String(e?.message || e || '加载失败');
  if (isMcpAppMode() && /(404|not found|任务不存在|overview)/i.test(raw)) {
    return `后台任务接口未就绪（${raw}）。当前 Antigravity 中的 LearnEasy MCP 服务进程仍为旧版本，请在「MCP Servers / 插件管理」中重启或重新加载 LearnEasy 插件后再点「🔄 刷新」。`;
  }
  return raw;
}

async function loadOverview() {
  const seq = ++loadSeq;
  loading.value = true;
  errorMsg.value = '';
  try {
    const ov = await api.getTasksOverview(app.activeStudentId || undefined);
    if (seq !== loadSeq) return;
    applyOverview(ov);
    await app.refreshPipelineOverview();
  } catch (e: any) {
    if (seq !== loadSeq) return;
    errorMsg.value = formatLoadError(e);
  } finally {
    if (seq === loadSeq) {
      loading.value = false;
    }
  }
}

function needsBookBackfill(g: any): boolean {
  const cov = g.coverage || {};
  const u = Number(cov.unit_count || 0);
  if (!u) return false;
  return Number(cov.knowledge_unit_count || 0) < u || Number(cov.breakthrough_unit_count || 0) < u;
}

async function runBookJob(bookId: string, mode: 'incremental' | 'retry_failed') {
  busyKey.value = bookId;
  errorMsg.value = '';
  toastMsg.value = '';
  try {
    await api.runTextbookPipeline(bookId, { student_id: app.activeStudentId || undefined, mode });
    toastMsg.value = mode === 'retry_failed' ? '已发起失败章节重试。' : '已加入后台补齐队列。';
    await loadOverview();
  } catch (e: any) {
    errorMsg.value = e.message;
  } finally {
    busyKey.value = '';
  }
}

async function cancelBookJob(jobId: string, bookId: string) {
  busyKey.value = bookId;
  errorMsg.value = '';
  try {
    await app.cancelTextbookPipeline(jobId);
    toastMsg.value = '已请求取消该书本后台任务。';
    await loadOverview();
  } catch (e: any) {
    errorMsg.value = e.message;
  } finally {
    busyKey.value = '';
  }
}

async function cancelAllBooks() {
  globalBusy.value = true;
  errorMsg.value = '';
  try {
    const res = await api.cancelAllPipelineJobs();
    toastMsg.value = `已取消 ${res.cancelled_count} 个活跃书本任务。`;
    await loadOverview();
  } catch (e: any) {
    errorMsg.value = e.message;
  } finally {
    globalBusy.value = false;
  }
}

async function toggleAutoHeal() {
  globalBusy.value = true;
  errorMsg.value = '';
  toastMsg.value = '';
  try {
    const nextEnabled = !autoHeal.value.enabled;
    const res = await api.updateAutoHealConfig({
      enabled: nextEnabled,
      student_id: app.activeStudentId || undefined,
    });
    if (res.overview) applyOverview(res.overview);
    toastMsg.value = nextEnabled ? '已开启任务异常自动修复。' : '已暂停任务异常自动修复。';
  } catch (e: any) {
    errorMsg.value = e.message;
  } finally {
    globalBusy.value = false;
  }
}

async function runAutoHealNow() {
  globalBusy.value = true;
  errorMsg.value = '';
  toastMsg.value = '';
  try {
    const res = await api.runAutoHealNow({
      force: true,
      reset_exhausted: (autoHeal.value.exhausted_count || 0) > 0,
      student_id: app.activeStudentId || undefined,
    });
    if (res.overview) applyOverview(res.overview);
    else await loadOverview();
    toastMsg.value = res.summary || '异常巡检修复已完成。';
  } catch (e: any) {
    errorMsg.value = e.message;
  } finally {
    globalBusy.value = false;
  }
}

async function clearHistory() {
  globalBusy.value = true;
  errorMsg.value = '';
  const cat: 'books' | 'exams' = activeDim.value === 'books' ? 'books' : 'exams';
  try {
    const res = await api.clearTaskHistory(cat, app.activeStudentId || undefined);
    applyOverview(res.overview);
    await app.refreshPipelineOverview();
    toastMsg.value = `已清理 ${res.deleted_count} 条较早的只读历史记录（每项最新记录已保留）。`;
  } catch (e: any) {
    errorMsg.value = e.message;
  } finally {
    globalBusy.value = false;
  }
}

async function repairBookAllFigures(g: any) {
  busyKey.value = 'bookfig:' + g.entity_id;
  errorMsg.value = '';
  toastMsg.value = '';
  try {
    const res = await api.repairBookAllFigures(g.entity_id, app.activeStudentId || undefined);
    if (res.overview) applyOverview(res.overview);
    else await loadOverview();
    toastMsg.value = `《${g.entity_title}》已完成 ${res.total_guides} 份知识点/难点讲义插图检测，共修复 ${res.repaired_count} 张插图！`;
  } catch (e: any) {
    errorMsg.value = e.message;
    await loadOverview();
  } finally {
    busyKey.value = '';
  }
}

async function retryRun(runId: string) {
  busyKey.value = runId;
  errorMsg.value = '';
  toastMsg.value = '';
  try {
    const res = await api.retryTaskRun(runId, app.activeStudentId || undefined);
    if (res.overview) applyOverview(res.overview);
    else await loadOverview();
    toastMsg.value = '试卷重新生成完成！';
  } catch (e: any) {
    errorMsg.value = e.message;
    await loadOverview();
  } finally {
    busyKey.value = '';
  }
}

async function triggerFigureRepair(target: { entity_type: string; entity_id: string; entity_title?: string }) {
  const k = `fig:${target.entity_type}:${target.entity_id}`;
  busyKey.value = k;
  errorMsg.value = '';
  toastMsg.value = '';
  try {
    const res = await api.repairTaskFigures(target.entity_type, target.entity_id, app.activeStudentId || undefined);
    if (res.overview) applyOverview(res.overview);
    else await loadOverview();
    toastMsg.value = `「${target.entity_title || target.entity_id}」插图检测修复完成（已修复 ${res.repaired_count || 0} 图），可展开报告查看明细。`;
  } catch (e: any) {
    errorMsg.value = e.message;
    await loadOverview();
  } finally {
    busyKey.value = '';
  }
}

async function onRedrawReportItem(target: { entity_type: string; entity_id: string }, item: any, hint: string) {
  redrawingItemKey.value = item._key || item.id || '';
  errorMsg.value = '';
  toastMsg.value = '';
  try {
    const res = await api.redrawTaskFigureItem({
      entity_type: target.entity_type,
      entity_id: target.entity_id,
      item_id: String(item.id || ''),
      item_index: Number(item.index ?? 0),
      section: String(item.section || ''),
      user_hint: hint,
      student_id: app.activeStudentId || undefined,
    });
    if (res.overview) applyOverview(res.overview);
    else await loadOverview();
    toastMsg.value = res.report?.issues || `已完成「${item.label}」定向重绘！`;
  } catch (e: any) {
    errorMsg.value = e.message;
    await loadOverview();
  } finally {
    redrawingItemKey.value = '';
  }
}

async function openExam(g: any) {
  if (g.textbook_id && app.activeTextbookId !== g.textbook_id) {
    await app.selectTextbook(g.textbook_id);
  }
  await router.push({ path: '/exams', query: { exam_id: g.entity_id } });
}

async function openGuideEntity(fg: any) {
  if (fg.textbook_id && app.activeTextbookId !== fg.textbook_id) {
    await app.selectTextbook(fg.textbook_id);
  }
  if (fg.chapter_id) {
    app.selectChapter(fg.chapter_id);
  }
  await router.push(fg.entity_type === 'knowledge_guide' ? '/knowledge' : '/breakthrough');
}

function entityTypeLabel(et: string): string {
  if (et === 'knowledge_guide') return '📖 知识点';
  if (et === 'breakthrough_guide') return '🔥 难点';
  return '📝 试卷';
}

function statusLabel(st?: string): string {
  const m: Record<string, string> = {
    queued: '排队中',
    running: '运行中',
    completed: '已完成',
    partial_failed: '部分失败',
    failed: '失败',
    interrupted: '已中断',
    cancelled: '已归档/取消',
  };
  return m[st || ''] || st || '-';
}

function statusBadgeClass(st?: string): string {
  if (st === 'completed') return 'badge-success';
  if (st === 'failed') return 'badge-danger';
  if (st === 'partial_failed' || st === 'interrupted') return 'badge-warn';
  if (st === 'running' || st === 'queued') return 'badge-primary';
  return 'badge-neutral';
}

function triggerLabel(reason?: string): string {
  const m: Record<string, string> = {
    manual: '手动触发',
    batch_shelf: '书架批量',
    book_update: '新版差异同步',
    zxx_download: '平台入库',
    upload: '本地上传',
    toc_ai: '目录识别',
    baseline_backfill: '历史卷基线',
    baseline_audit: '插图基线核验',
    exam_generate_audit: '组卷自动核验',
    manual_repair: '手动全检修复',
    single_redraw: '单图定向重绘',
    book_figure_repair: '全书一键修图',
    task_retry: '任务中心重试',
    task_rebuild: '任务中心重出',
    task_center_repair: '任务中心检测修复',
    task_report_redraw: '报告单题重绘',
    auto_heal: '异常自动修复',
  };
  return m[reason || ''] || reason || '自动任务';
}

function unitStatusIcon(st?: string): string {
  if (st === 'done') return '✅';
  if (st === 'running') return '⚡';
  if (st === 'skipped') return '⏭';
  if (st === 'failed') return '❌';
  if (st === 'cancelled') return '⏹';
  return '⏳';
}

function fmtUtcTime(raw?: string | null): string {
  if (!raw) return '-';
  const iso = raw.includes('T') ? raw : `${raw.replace(' ', 'T')}Z`;
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return raw;
  const p = (n: number) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
}

function fmtEpoch(ts?: number): string {
  if (!ts) return '-';
  const d = new Date(ts * 1000);
  const p = (n: number) => String(n).padStart(2, '0');
  return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
}

let pollTimer: number | null = null;

onMounted(async () => {
  const qDim = route.query.dim;
  if (qDim === 'exams' || qDim === 'figures') {
    activeDim.value = 'exams';
  } else if (qDim === 'books') {
    activeDim.value = 'books';
  }
  if (!app.bootstrapped && !app.activeStudentId) {
    try {
      await app.refreshAll();
    } catch {
      // ignore; loadOverview will surface the connection error
    }
  }
  await loadOverview();
  pollTimer = window.setInterval(() => {
    if ((runtime.value?.total_active || 0) > 0) {
      void loadOverview();
    }
  }, 4000);
});

watch(
  () => [app.activeStudentId, app.activeStudentGrade],
  () => {
    void loadOverview();
  }
);

onUnmounted(() => {
  if (pollTimer !== null) {
    window.clearInterval(pollTimer);
    pollTimer = null;
  }
});
</script>

<style scoped>
.tc-wrap {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.tc-banner {
  padding: 12px 14px;
  border-radius: 10px;
  border: 1px solid var(--border);
  background: #f8fafc;
}
.tc-stats {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
  font-size: 13px;
}
.tc-top-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 8px;
}
.tc-sub-meta {
  font-size: 12px;
  margin-top: 8px;
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
.tc-dim-bar {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}
@media (max-width: 640px) {
  .tc-dim-bar {
    grid-template-columns: 1fr;
  }
}
.tc-dim-btn {
  display: flex;
  align-items: center;
  justify-content: center;
  flex-wrap: wrap;
  gap: 6px;
  padding: 10px 14px;
  border-radius: 10px;
  border: 1.5px solid var(--border);
  background: #ffffff;
  color: var(--text);
  font-size: 13.5px;
  font-weight: 600;
  cursor: pointer;
}
.tc-dim-btn.active {
  border-color: var(--primary);
  background: #eff6ff;
  color: #1d4ed8;
}
.tc-filter-row {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.tc-list {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.tc-card {
  padding: 12px 14px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.tc-card-header {
  padding-bottom: 8px;
  border-bottom: 1px solid #e2e8f0;
}
.tc-sub-panel {
  padding: 10px 12px;
  border-radius: 8px;
  background: #f8fafc;
  border: 1px solid #e2e8f0;
}
.tc-fig-panel {
  background: #f8fbff;
  border-color: #dbeafe;
}
.tc-sub-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}
.tc-title-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  min-width: 0;
}
.tc-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  align-items: center;
}
.tc-step-line {
  font-size: 12.5px;
  margin: 6px 0;
}
.tc-bar-row {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 6px;
}
.tc-time-row {
  font-size: 11.5px;
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
}
.tc-err {
  margin-top: 6px;
  padding: 6px 10px;
  border-radius: 6px;
  background: #fef2f2;
  color: #b91c1c;
  font-size: 12px;
}
.tc-unit-list {
  margin-top: 8px;
  padding: 8px;
  border-radius: 8px;
  background: #ffffff;
  border: 1px solid #e2e8f0;
  display: flex;
  flex-direction: column;
  gap: 4px;
  max-height: 220px;
  overflow-y: auto;
}
.tc-unit-row {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 12px;
}
.tc-chapter-fig-list {
  margin-top: 8px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.tc-chapter-fig-card {
  padding: 8px 10px;
  border-radius: 8px;
  background: #ffffff;
  border: 1px solid #cbd5e1;
}
.tc-history-box {
  margin-top: 8px;
  padding: 8px 10px;
  border-radius: 8px;
  background: #ffffff;
  border: 1px dashed #cbd5e1;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.tc-history-head {
  font-size: 12px;
  font-weight: 600;
  color: #475569;
}
.tc-history-row {
  padding: 7px 9px;
  border-radius: 6px;
  background: #f8fafc;
  border: 1px solid #e2e8f0;
}
.tc-history-top {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}
.badge-primary {
  background: #dbeafe;
  color: #1d4ed8;
}
</style>
