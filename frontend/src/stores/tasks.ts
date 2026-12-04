import { computed, ref } from 'vue';
import { defineStore } from 'pinia';
import {
  apiClient,
  type TaskEventPayload,
  type TaskRecord,
  type TaskStatus,
} from '@/api/client';

const STREAM_END_STATUSES = new Set<TaskStatus>(['completed', 'failed', 'cancelled', 'paused']);

type TaskSettledListener = (task: TaskRecord) => void;

export const useTaskStore = defineStore('tasks', () => {
  const tasks = ref<TaskRecord[]>([]);
  const drawerOpen = ref(false);
  const loading = ref(false);
  const errorMessage = ref('');
  const selectedTaskId = ref<string | null>(null);
  const selectedTaskDetail = ref<TaskRecord | null>(null);

  const subscriptions = new Map<string, () => void>();
  const reconnectTimers = new Map<string, ReturnType<typeof setTimeout>>();
  const lastNotifiedTerminalStatus = new Map<string, TaskStatus>();
  const settledListeners = new Set<TaskSettledListener>();
  let storeEpoch = 0;

  const activeTasks = computed(() =>
    tasks.value.filter((t) => t.status === 'pending' || t.status === 'running'),
  );

  const activeCount = computed(() => activeTasks.value.length);

  const latestActiveTask = computed(() => activeTasks.value[0] ?? null);

  function openDrawer() {
    drawerOpen.value = true;
  }

  function closeDrawer() {
    drawerOpen.value = false;
  }

  function toggleDrawer() {
    drawerOpen.value = !drawerOpen.value;
  }

  function onTaskSettled(listener: TaskSettledListener): () => void {
    settledListeners.add(listener);
    return () => {
      settledListeners.delete(listener);
    };
  }

  function notifySettled(task: TaskRecord) {
    if (STREAM_END_STATUSES.has(task.status)) {
      if (lastNotifiedTerminalStatus.get(task.id) === task.status) {
        return;
      }
      lastNotifiedTerminalStatus.set(task.id, task.status);
    }
    for (const listener of settledListeners) {
      try {
        listener(task);
      } catch {
        // 防止单个页面回调报错影响其他监听者
      }
    }
  }

  function clearReconnectTimer(taskId: string) {
    const timer = reconnectTimers.get(taskId);
    if (timer !== undefined) {
      clearTimeout(timer);
      reconnectTimers.delete(taskId);
    }
  }

  function upsertTaskRecord(record: TaskRecord) {
    if (!STREAM_END_STATUSES.has(record.status)) {
      lastNotifiedTerminalStatus.delete(record.id);
    }
    const idx = tasks.value.findIndex((t) => t.id === record.id);
    if (idx >= 0) {
      tasks.value[idx] = { ...tasks.value[idx], ...record };
    } else {
      tasks.value.unshift(record);
    }
    if (selectedTaskDetail.value?.id === record.id) {
      selectedTaskDetail.value = { ...selectedTaskDetail.value, ...record };
    }
  }

  function applyTaskEvent(event: TaskEventPayload) {
    const existing = tasks.value.find((t) => t.id === event.task_id);
    const updated: TaskRecord = existing
      ? {
          ...existing,
          status: event.status,
          stage_name: event.stage_name || existing.stage_name,
          completed_steps: event.completed_steps,
          total_steps: event.total_steps,
          progress_percent: event.progress_percent,
          current_message: event.current_message,
          token_usage: event.token_usage ?? existing.token_usage,
          error_message: event.error_message ?? '',
        }
      : {
          id: event.task_id,
          parent_task_id: null,
          task_type: event.stage_name || 'task',
          target_id: '',
          status: event.status,
          stage_name: event.stage_name,
          total_steps: event.total_steps,
          completed_steps: event.completed_steps,
          progress_percent: event.progress_percent,
          current_message: event.current_message,
          checkpoint: {},
          token_usage: event.token_usage ?? {},
          error_message: event.error_message ?? '',
          created_at: new Date().toISOString(),
          updated_at: new Date().toISOString(),
        };

    upsertTaskRecord(updated);

    if (STREAM_END_STATUSES.has(event.status)) {
      unsubscribeTask(event.task_id);
      void refreshSingleTaskAndNotify(event.task_id, updated);
    }
  }

  async function refreshSingleTaskAndNotify(taskId: string, fallbackRecord: TaskRecord) {
    try {
      const detail = await apiClient.getTaskDetail(taskId);
      upsertTaskRecord(detail);
      notifySettled(detail);
    } catch {
      notifySettled(fallbackRecord);
    }
  }

  function subscribeTask(taskId: string) {
    if (!taskId || subscriptions.has(taskId)) return;
    clearReconnectTimer(taskId);
    const epochAtSubscribe = storeEpoch;

    const stop = apiClient.subscribeTaskEvents(taskId, {
      onUpdate: (event) => applyTaskEvent(event),
      onError: () => {
        // 发生传输中断时清理当前连接并回查一次权威状态，避免残留僵死流
        unsubscribeTask(taskId);
        void apiClient
          .getTaskDetail(taskId)
          .then((detail) => {
            if (epochAtSubscribe !== storeEpoch) return;
            upsertTaskRecord(detail);
            if (STREAM_END_STATUSES.has(detail.status)) {
              notifySettled(detail);
              return;
            }
            if (!subscriptions.has(taskId) && !reconnectTimers.has(taskId)) {
              const timer = setTimeout(() => {
                reconnectTimers.delete(taskId);
                if (epochAtSubscribe === storeEpoch) {
                  subscribeTask(taskId);
                }
              }, 2000);
              reconnectTimers.set(taskId, timer);
            }
          })
          .catch(() => undefined);
      },
    });
    subscriptions.set(taskId, stop);
  }

  function unsubscribeTask(taskId: string) {
    clearReconnectTimer(taskId);
    const stop = subscriptions.get(taskId);
    if (stop) {
      stop();
      subscriptions.delete(taskId);
    }
  }

  async function fetchTasks(limit = 30) {
    loading.value = true;
    errorMessage.value = '';
    try {
      const res = await apiClient.listTasks({ limit });
      tasks.value = res.items;
      for (const task of res.items) {
        if (!STREAM_END_STATUSES.has(task.status)) {
          subscribeTask(task.id);
        }
      }
    } catch (err) {
      errorMessage.value = err instanceof Error ? err.message : '加载任务列表失败';
    } finally {
      loading.value = false;
    }
  }

  async function trackNewTask(taskId: string, open = true) {
    if (open) {
      drawerOpen.value = true;
    }
    try {
      const detail = await apiClient.getTaskDetail(taskId);
      upsertTaskRecord(detail);
      if (!STREAM_END_STATUSES.has(detail.status)) {
        subscribeTask(taskId);
      } else {
        notifySettled(detail);
      }
    } catch {
      subscribeTask(taskId);
    }
  }

  async function inspectTaskDetail(taskId: string) {
    selectedTaskId.value = taskId;
    try {
      const detail = await apiClient.getTaskDetail(taskId);
      selectedTaskDetail.value = detail;
      upsertTaskRecord(detail);
    } catch (err) {
      errorMessage.value = err instanceof Error ? err.message : '获取任务详情失败';
    }
  }

  async function resumeTask(taskId: string) {
    errorMessage.value = '';
    lastNotifiedTerminalStatus.delete(taskId);
    try {
      await apiClient.resumeTask(taskId);
      await trackNewTask(taskId, true);
    } catch (err) {
      errorMessage.value = err instanceof Error ? err.message : '断点恢复任务失败';
      throw err;
    }
  }

  async function cancelTask(taskId: string) {
    errorMessage.value = '';
    try {
      await apiClient.cancelTask(taskId);
      const detail = await apiClient.getTaskDetail(taskId);
      upsertTaskRecord(detail);
      if (STREAM_END_STATUSES.has(detail.status)) {
        unsubscribeTask(taskId);
        notifySettled(detail);
      }
    } catch (err) {
      errorMessage.value = err instanceof Error ? err.message : '取消任务失败';
      throw err;
    }
  }

  function cleanupAllSubscriptions() {
    storeEpoch += 1;
    for (const timer of reconnectTimers.values()) {
      clearTimeout(timer);
    }
    reconnectTimers.clear();
    for (const stop of subscriptions.values()) {
      stop();
    }
    subscriptions.clear();
  }

  return {
    tasks,
    drawerOpen,
    loading,
    errorMessage,
    selectedTaskId,
    selectedTaskDetail,
    activeTasks,
    activeCount,
    latestActiveTask,
    openDrawer,
    closeDrawer,
    toggleDrawer,
    onTaskSettled,
    fetchTasks,
    trackNewTask,
    inspectTaskDetail,
    resumeTask,
    cancelTask,
    cleanupAllSubscriptions,
  };
});
