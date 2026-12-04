import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createPinia, setActivePinia } from 'pinia';
import { apiClient, type TaskRecord } from '@/api/client';
import { useTaskStore } from '@/stores/tasks';
import { normalizeOptionalNumber } from '@/utils/number';

function makeTaskRecord(overrides: Partial<TaskRecord> & { id: string }): TaskRecord {
  return {
    parent_task_id: null,
    task_type: 'exam_generate',
    target_id: 'exam_1',
    status: 'running',
    stage_name: 'exam_generate',
    total_steps: 4,
    completed_steps: 2,
    progress_percent: 50,
    current_message: '正在生成试题',
    checkpoint: {},
    token_usage: {},
    error_message: '',
    created_at: '2026-01-01T00:00:00Z',
    updated_at: '2026-01-01T00:00:00Z',
    ...overrides,
  };
}

describe('normalizeOptionalNumber 工具函数测试', () => {
  it('空值或非法字符应返回 null，且严格保留 0 与小数', () => {
    expect(normalizeOptionalNumber('')).toBeNull();
    expect(normalizeOptionalNumber('   ')).toBeNull();
    expect(normalizeOptionalNumber(null)).toBeNull();
    expect(normalizeOptionalNumber(undefined)).toBeNull();
    expect(normalizeOptionalNumber(Number.NaN)).toBeNull();
    expect(normalizeOptionalNumber('abc')).toBeNull();

    expect(normalizeOptionalNumber(0)).toBe(0);
    expect(normalizeOptionalNumber(0.0)).toBe(0);
    expect(normalizeOptionalNumber('0')).toBe(0);
    expect(normalizeOptionalNumber(0.7)).toBe(0.7);
    expect(normalizeOptionalNumber(' 12.5 ')).toBe(12.5);
  });
});

describe('useTaskStore SSE 断连回查与定时器清理测试', () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    vi.useFakeTimers();
    vi.restoreAllMocks();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it('SSE 断连后回查任务已达终态时，必须触发一次 onTaskSettled 且不重复触发', async () => {
    const store = useTaskStore();
    const settledSpy = vi.fn();
    store.onTaskSettled(settledSpy);

    let capturedOnError: ((err: Event) => void) | undefined;
    const stopMock = vi.fn();
    vi.spyOn(apiClient, 'subscribeTaskEvents').mockImplementation((_taskId, handlers) => {
      capturedOnError = handlers.onError;
      return stopMock;
    });

    const runningTask = makeTaskRecord({ id: 'task_1', status: 'running' });
    const completedTask = makeTaskRecord({
      id: 'task_1',
      status: 'completed',
      completed_steps: 4,
      progress_percent: 100,
    });

    const getDetailSpy = vi
      .spyOn(apiClient, 'getTaskDetail')
      .mockResolvedValueOnce(runningTask)
      .mockResolvedValueOnce(completedTask);

    await store.trackNewTask('task_1', false);
    expect(settledSpy).not.toHaveBeenCalled();
    expect(capturedOnError).toBeDefined();

    // 模拟 SSE 传输异常断连
    capturedOnError!(new Event('error'));
    await Promise.resolve();
    await Promise.resolve();

    expect(stopMock).toHaveBeenCalledTimes(1);
    expect(getDetailSpy).toHaveBeenCalledTimes(2);
    expect(settledSpy).toHaveBeenCalledTimes(1);
    expect(settledSpy).toHaveBeenCalledWith(completedTask);

    // 若后续再次收到同终态 trackNewTask，不应重复通知同一 (taskId, status)
    getDetailSpy.mockResolvedValueOnce(completedTask);
    await store.trackNewTask('task_1', false);
    expect(settledSpy).toHaveBeenCalledTimes(1);
  });

  it('SSE 断连回查仍处于运行中时调度重连，cleanupAllSubscriptions 必须清理所有重连定时器', async () => {
    const store = useTaskStore();

    let capturedOnError: ((err: Event) => void) | undefined;
    const stopMock = vi.fn();
    const subscribeSpy = vi
      .spyOn(apiClient, 'subscribeTaskEvents')
      .mockImplementation((_taskId, handlers) => {
        capturedOnError = handlers.onError;
        return stopMock;
      });

    const runningTask = makeTaskRecord({ id: 'task_retry', status: 'running' });
    vi.spyOn(apiClient, 'getTaskDetail').mockResolvedValue(runningTask);

    await store.trackNewTask('task_retry', false);
    expect(subscribeSpy).toHaveBeenCalledTimes(1);

    // 触发断连，回查仍为 running，将排入 2 秒重连定时器
    capturedOnError!(new Event('error'));
    await Promise.resolve();
    await Promise.resolve();

    expect(stopMock).toHaveBeenCalledTimes(1);

    // 在 2 秒到达前清理所有订阅，重连定时器必须被取消
    store.cleanupAllSubscriptions();
    await vi.advanceTimersByTimeAsync(5000);

    expect(subscribeSpy).toHaveBeenCalledTimes(1);
  });
});
