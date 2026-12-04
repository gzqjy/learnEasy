<template>
  <div v-if="taskStore.drawerOpen" class="drawer-backdrop" @click.self="taskStore.closeDrawer">
    <aside class="task-drawer" aria-label="实时任务进度中心">
      <header class="drawer-header">
        <div>
          <h3>后台任务与实时进度中心</h3>
          <p class="drawer-subtitle">
            支持 SSE 实时流式推送、断点检查点查看及一键恢复/取消
          </p>
        </div>
        <div class="header-actions">
          <button type="button" class="btn-ghost" @click="taskStore.fetchTasks()">刷新</button>
          <button type="button" class="btn-close" @click="taskStore.closeDrawer">关闭</button>
        </div>
      </header>

      <div v-if="taskStore.errorMessage" class="drawer-error">
        {{ taskStore.errorMessage }}
      </div>

      <div class="drawer-body">
        <div v-if="taskStore.loading && taskStore.tasks.length === 0" class="empty-hint">
          正在同步后台任务记录...
        </div>
        <div v-else-if="taskStore.tasks.length === 0" class="empty-hint">
          暂无异步任务记录。发起单元解析、讲义提炼、智能命题或二次验算后，将在此实时显示进度。
        </div>

        <div v-for="task in taskStore.tasks" :key="task.id" class="task-item">
          <div class="task-top">
            <div>
              <span class="task-type">{{ formatTaskType(task.task_type) }}</span>
              <span v-if="task.stage_name" class="task-stage">· {{ task.stage_name }}</span>
            </div>
            <span class="status-pill" :class="`st-${task.status}`">
              {{ formatStatus(task.status) }}
            </span>
          </div>

          <div class="progress-wrap">
            <div class="progress-bar">
              <div
                class="progress-fill"
                :class="`st-${task.status}`"
                :style="{ width: `${Math.min(100, Math.max(0, task.progress_percent || 0))}%` }"
              ></div>
            </div>
            <span class="progress-text">
              {{ Math.round(task.progress_percent || 0) }}%
              ({{ task.completed_steps }}/{{ task.total_steps || 0 }})
            </span>
          </div>

          <p class="task-message">{{ task.current_message || '等待任务调度...' }}</p>

          <div v-if="task.token_usage && (task.token_usage.total_tokens || 0) > 0" class="token-row">
            Token 消耗：总计 {{ task.token_usage.total_tokens || 0 }}
            （输入 {{ task.token_usage.prompt_tokens || 0 }} / 输出
            {{ task.token_usage.completion_tokens || 0 }}）
          </div>

          <div v-if="task.error_message" class="task-error-box">
            {{ task.error_message }}
          </div>

          <div class="task-actions">
            <button
              type="button"
              class="btn-sm"
              @click="toggleExpand(task.id)"
            >
              {{ expandedId === task.id ? '收起检查点' : '检查点与子阶段' }}
            </button>
            <button
              v-if="task.status === 'paused' || task.status === 'failed'"
              type="button"
              class="btn-primary-sm"
              @click="handleResume(task.id)"
            >
              断点续跑
            </button>
            <button
              v-if="task.status === 'pending' || task.status === 'running'"
              type="button"
              class="btn-danger-sm"
              @click="handleCancel(task.id)"
            >
              取消任务
            </button>
          </div>

          <div
            v-if="expandedId === task.id && taskStore.selectedTaskDetail?.id === task.id"
            class="checkpoint-panel"
          >
            <div class="cp-title">断点检查点数据：</div>
            <pre class="cp-json">{{ JSON.stringify(taskStore.selectedTaskDetail.checkpoint || {}, null, 2) }}</pre>
            <div v-if="taskStore.selectedTaskDetail.children?.length" class="children-list">
              <div class="cp-title">关联子阶段任务：</div>
              <div
                v-for="child in taskStore.selectedTaskDetail.children"
                :key="child.id"
                class="child-row"
              >
                <span>{{ formatTaskType(child.task_type) }}（{{ formatStatus(child.status) }}）</span>
                <span>{{ Math.round(child.progress_percent || 0) }}%</span>
              </div>
            </div>
          </div>
        </div>
      </div>
    </aside>
  </div>
</template>

<script setup lang="ts">
import { ref } from 'vue';
import { useTaskStore } from '@/stores/tasks';
import type { TaskStatus } from '@/api/client';

const taskStore = useTaskStore();
const expandedId = ref<string | null>(null);

const TASK_TYPE_LABELS: Record<string, string> = {
  unit_parse: '单元混合解析',
  knowledge_generate: '知识点讲义生成',
  exam_prepare_and_spec: '试卷自动准备与细目表',
  exam_generate: '智能分大题命题',
  exam_audit: '独立二次验算审校',
  exam_parse_stage: '缺失页面解析阶段',
  exam_knowledge_stage: '缺失讲义提炼阶段',
  exam_spec_stage: '细目表生成阶段',
};

const STATUS_LABELS: Record<TaskStatus, string> = {
  pending: '排队中',
  running: '执行中',
  paused: '已暂停',
  completed: '已完成',
  failed: '执行失败',
  cancelled: '已取消',
};

function formatTaskType(raw: string): string {
  return TASK_TYPE_LABELS[raw] || raw;
}

function formatStatus(st: TaskStatus): string {
  return STATUS_LABELS[st] || st;
}

async function toggleExpand(taskId: string) {
  if (expandedId.value === taskId) {
    expandedId.value = null;
    return;
  }
  expandedId.value = taskId;
  await taskStore.inspectTaskDetail(taskId);
}

async function handleResume(taskId: string) {
  try {
    await taskStore.resumeTask(taskId);
  } catch {
    // 错误已写入 taskStore.errorMessage
  }
}

async function handleCancel(taskId: string) {
  try {
    await taskStore.cancelTask(taskId);
  } catch {
    // 错误已写入 taskStore.errorMessage
  }
}
</script>

<style scoped>
.drawer-backdrop {
  position: fixed;
  inset: 0;
  background: rgba(15, 23, 42, 0.35);
  display: flex;
  justify-content: flex-end;
  z-index: 1000;
}
.task-drawer {
  width: min(460px, 95vw);
  height: 100%;
  background: #ffffff;
  box-shadow: -8px 0 28px rgba(15, 23, 42, 0.14);
  display: flex;
  flex-direction: column;
}
.drawer-header {
  padding: 16px 20px;
  border-bottom: 1px solid #e2e8f0;
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 12px;
}
.drawer-header h3 {
  margin: 0;
  font-size: 16px;
  color: #0f172a;
}
.drawer-subtitle {
  margin: 4px 0 0;
  font-size: 12px;
  color: #64748b;
}
.header-actions {
  display: flex;
  gap: 8px;
}
.btn-ghost,
.btn-close {
  padding: 5px 10px;
  border-radius: 6px;
  border: 1px solid #cbd5e1;
  background: #ffffff;
  font-size: 12px;
  cursor: pointer;
}
.drawer-error {
  margin: 10px 16px 0;
  padding: 8px 12px;
  border-radius: 6px;
  background: #fef2f2;
  border: 1px solid #fecaca;
  color: #b91c1c;
  font-size: 13px;
}
.drawer-body {
  flex: 1;
  overflow-y: auto;
  padding: 16px;
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.empty-hint {
  text-align: center;
  padding: 36px 16px;
  color: #64748b;
  font-size: 13px;
  line-height: 1.7;
}
.task-item {
  border: 1px solid #e2e8f0;
  border-radius: 10px;
  padding: 12px 14px;
  background: #f8fafc;
}
.task-top {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 8px;
}
.task-type {
  font-weight: 600;
  font-size: 14px;
  color: #0f172a;
}
.task-stage {
  font-size: 12px;
  color: #64748b;
}
.status-pill {
  padding: 2px 8px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 600;
}
.status-pill.st-pending {
  background: #e2e8f0;
  color: #475569;
}
.status-pill.st-running {
  background: #dbeafe;
  color: #1d4ed8;
}
.status-pill.st-paused {
  background: #fef3c7;
  color: #b45309;
}
.status-pill.st-completed {
  background: #d1fae5;
  color: #047857;
}
.status-pill.st-failed {
  background: #fee2e2;
  color: #b91c1c;
}
.status-pill.st-cancelled {
  background: #f1f5f9;
  color: #64748b;
}
.progress-wrap {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 6px;
}
.progress-bar {
  flex: 1;
  height: 7px;
  background: #e2e8f0;
  border-radius: 999px;
  overflow: hidden;
}
.progress-fill {
  height: 100%;
  background: #2563eb;
  transition: width 0.2s ease;
}
.progress-fill.st-completed {
  background: #059669;
}
.progress-fill.st-failed {
  background: #dc2626;
}
.progress-fill.st-paused {
  background: #d97706;
}
.progress-text {
  font-size: 12px;
  color: #475569;
  white-space: nowrap;
}
.task-message {
  margin: 0 0 6px;
  font-size: 13px;
  color: #334155;
}
.token-row {
  font-size: 12px;
  color: #64748b;
  margin-bottom: 6px;
}
.task-error-box {
  padding: 6px 10px;
  border-radius: 6px;
  background: #fee2e2;
  color: #991b1b;
  font-size: 12px;
  margin-bottom: 8px;
}
.task-actions {
  display: flex;
  gap: 8px;
  justify-content: flex-end;
}
.btn-sm {
  padding: 4px 10px;
  border-radius: 6px;
  border: 1px solid #cbd5e1;
  background: #ffffff;
  font-size: 12px;
  cursor: pointer;
}
.btn-primary-sm {
  padding: 4px 10px;
  border-radius: 6px;
  border: none;
  background: #2563eb;
  color: #ffffff;
  font-size: 12px;
  cursor: pointer;
}
.btn-danger-sm {
  padding: 4px 10px;
  border-radius: 6px;
  border: 1px solid #fca5a5;
  background: #fef2f2;
  color: #dc2626;
  font-size: 12px;
  cursor: pointer;
}
.checkpoint-panel {
  margin-top: 10px;
  padding-top: 8px;
  border-top: 1px dashed #cbd5e1;
}
.cp-title {
  font-size: 12px;
  font-weight: 600;
  color: #475569;
  margin-bottom: 4px;
}
.cp-json {
  margin: 0 0 8px;
  padding: 8px;
  background: #ffffff;
  border: 1px solid #e2e8f0;
  border-radius: 6px;
  font-size: 11px;
  overflow-x: auto;
}
.child-row {
  display: flex;
  justify-content: space-between;
  font-size: 12px;
  color: #334155;
  padding: 3px 0;
}
</style>
