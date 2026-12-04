import { computed, ref } from 'vue';
import { defineStore } from 'pinia';
import {
  apiClient,
  type AppSettingsData,
  type ExamBlueprint,
  type LLMRole,
  type LLMTestResult,
  type TextbookVersionEntry,
  type TianjinBundle,
  type ToolchainStatus,
} from '@/api/client';

export const useSettingsStore = defineStore('settings', () => {
  const settings = ref<AppSettingsData | null>(null);
  const toolchain = ref<ToolchainStatus | null>(null);
  const tianjinVersions = ref<TextbookVersionEntry[]>([]);
  const tianjinBlueprints = ref<ExamBlueprint[]>([]);
  const llmTestResults = ref<Partial<Record<LLMRole, LLMTestResult>>>({});

  const loading = ref(false);
  const saving = ref(false);
  const errorMessage = ref('');

  const lockedFieldSet = computed(() => new Set(settings.value?.locked_fields ?? []));

  function isFieldLocked(fieldPath: string): boolean {
    return lockedFieldSet.value.has(fieldPath);
  }

  async function fetchSettings() {
    loading.value = true;
    errorMessage.value = '';
    try {
      settings.value = await apiClient.getSettings();
    } catch (err) {
      errorMessage.value = err instanceof Error ? err.message : '加载系统配置失败';
      throw err;
    } finally {
      loading.value = false;
    }
  }

  async function saveNonSecretSettings(payload: Record<string, unknown>) {
    saving.value = true;
    errorMessage.value = '';
    try {
      settings.value = await apiClient.updateSettings(payload);
      return settings.value;
    } catch (err) {
      errorMessage.value = err instanceof Error ? err.message : '保存系统配置失败';
      throw err;
    } finally {
      saving.value = false;
    }
  }

  async function saveSecrets(secrets: Record<string, string>) {
    saving.value = true;
    errorMessage.value = '';
    try {
      settings.value = await apiClient.updateSecrets(secrets);
      return settings.value;
    } catch (err) {
      errorMessage.value = err instanceof Error ? err.message : '保存凭据失败';
      throw err;
    } finally {
      saving.value = false;
    }
  }

  async function removeSecret(key: string) {
    saving.value = true;
    errorMessage.value = '';
    try {
      settings.value = await apiClient.deleteSecret(key);
      return settings.value;
    } catch (err) {
      errorMessage.value = err instanceof Error ? err.message : '删除凭据失败';
      throw err;
    } finally {
      saving.value = false;
    }
  }

  async function testLlmRole(role: LLMRole) {
    errorMessage.value = '';
    try {
      const result = await apiClient.testLlmConnection(role);
      llmTestResults.value = {
        ...llmTestResults.value,
        [role]: result,
      };
      return result;
    } catch (err) {
      const fallback: LLMTestResult = {
        ok: false,
        role,
        model: '',
        base_url: '',
        latency_ms: 0,
        message: err instanceof Error ? err.message : '连通测试失败',
      };
      llmTestResults.value = {
        ...llmTestResults.value,
        [role]: fallback,
      };
      return fallback;
    }
  }

  async function fetchToolchain() {
    try {
      toolchain.value = await apiClient.getToolchainStatus();
    } catch (err) {
      errorMessage.value = err instanceof Error ? err.message : '获取工具链自检状态失败';
    }
  }

  async function fetchTianjinVersions(params?: {
    stage?: string;
    subject?: string;
    district?: string;
  }) {
    const res = await apiClient.listTianjinVersions(params);
    tianjinVersions.value = res.items;
    return res.items;
  }

  async function saveTianjinVersionOverride(entry: TextbookVersionEntry) {
    const saved = await apiClient.upsertTianjinVersionOverride(entry);
    await fetchTianjinVersions();
    return saved;
  }

  async function resetTianjinVersions() {
    const res = await apiClient.resetTianjinVersions();
    await fetchTianjinVersions();
    return res;
  }

  async function fetchTianjinBlueprints(params?: {
    stage?: string;
    subject?: string;
    exam_type?: string;
  }) {
    const res = await apiClient.listTianjinBlueprints(params);
    tianjinBlueprints.value = res.items;
    return res.items;
  }

  async function saveTianjinBlueprint(blueprint: ExamBlueprint) {
    const saved = await apiClient.saveTianjinBlueprint(blueprint);
    await fetchTianjinBlueprints();
    return saved;
  }

  async function resetTianjinBlueprints() {
    const res = await apiClient.resetTianjinBlueprints();
    await fetchTianjinBlueprints();
    return res;
  }

  async function exportTianjinBundle(): Promise<TianjinBundle> {
    return apiClient.exportTianjinBundle();
  }

  async function importTianjinBundle(payload: Record<string, unknown>) {
    const stats = await apiClient.importTianjinBundle(payload);
    await Promise.all([fetchTianjinVersions(), fetchTianjinBlueprints()]);
    return stats;
  }

  return {
    settings,
    toolchain,
    tianjinVersions,
    tianjinBlueprints,
    llmTestResults,
    loading,
    saving,
    errorMessage,
    isFieldLocked,
    fetchSettings,
    saveNonSecretSettings,
    saveSecrets,
    removeSecret,
    testLlmRole,
    fetchToolchain,
    fetchTianjinVersions,
    saveTianjinVersionOverride,
    resetTianjinVersions,
    fetchTianjinBlueprints,
    saveTianjinBlueprint,
    resetTianjinBlueprints,
    exportTianjinBundle,
    importTianjinBundle,
  };
});
