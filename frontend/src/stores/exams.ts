import { computed, ref } from 'vue';
import { defineStore } from 'pinia';
import {
  apiClient,
  type ExamBlueprint,
  type ExamDetail,
  type ExamQuestion,
  type ExamQuestionGroup,
  type ExamSummary,
  type ReorderEntry,
  type ScopePreflightReport,
  type SpecTableItem,
  type TextbookUnit,
} from '@/api/client';

const SCORE_TOLERANCE = 1e-6;

export interface SectionScoreSummary {
  sectionIndex: number;
  title: string;
  targetCount: number;
  actualCount: number;
  targetScore: number;
  actualScore: number;
  diff: number;
}

export const useExamStore = defineStore('exams', () => {
  const exams = ref<ExamSummary[]>([]);
  const currentExam = ref<ExamDetail | null>(null);

  // 向导第一步：学段/学科/跨册单元集合
  const draftStage = ref<string>('junior');
  const draftSubject = ref<string>('数学');
  const selectedUnits = ref<TextbookUnit[]>([]);
  const preflightReport = ref<ScopePreflightReport | null>(null);

  // 向导第二步：蓝图与可编辑双向细目表
  const editableBlueprint = ref<ExamBlueprint | null>(null);
  const editableSpecItems = ref<SpecTableItem[]>([]);

  const loading = ref(false);
  const saving = ref(false);
  const errorMessage = ref('');

  const selectedUnitIds = computed(() => selectedUnits.value.map((u) => u.id));
  const selectedTextbookIds = computed(() => {
    const seen = new Set<string>();
    const ids: string[] = [];
    for (const unit of selectedUnits.value) {
      if (!seen.has(unit.textbook_id)) {
        seen.add(unit.textbook_id);
        ids.push(unit.textbook_id);
      }
    }
    return ids;
  });

  function setDraftScopeMeta(stage: string, subject: string) {
    const nextStage = stage.trim();
    const nextSubject = subject.trim();
    const changed = nextStage !== draftStage.value || nextSubject !== draftSubject.value;
    draftStage.value = nextStage;
    draftSubject.value = nextSubject;
    if (changed) {
      selectedUnits.value = selectedUnits.value.filter((u) => {
        const stageOk = !u.stage || u.stage === nextStage;
        const subjectOk = !u.subject || u.subject === nextSubject;
        return stageOk && subjectOk;
      });
      preflightReport.value = null;
    }
  }

  /**
   * 添加同科跨册单元并保持顺序去重；严格拒绝任何不同学段或不同学科单元混选。
   */
  function addSelectedUnits(units: TextbookUnit[]) {
    for (const unit of units) {
      if (!unit || !unit.id) {
        throw new Error('选中的单元缺少有效 ID');
      }
      if (unit.stage && draftStage.value && unit.stage !== draftStage.value) {
        throw new Error(
          `单元「${unit.title}」所属学段（${unit.stage}）与当前试卷学段（${draftStage.value}）不一致，严禁跨学段混选`,
        );
      }
      if (unit.subject && draftSubject.value && unit.subject !== draftSubject.value) {
        throw new Error(
          `单元「${unit.title}」所属学科（${unit.subject}）与当前试卷学科（${draftSubject.value}）不一致，严禁跨学科混选`,
        );
      }
    }

    const existingIds = new Set(selectedUnits.value.map((u) => u.id));
    const nextList = [...selectedUnits.value];
    for (const unit of units) {
      if (!existingIds.has(unit.id)) {
        existingIds.add(unit.id);
        nextList.push(unit);
      }
    }
    selectedUnits.value = nextList;
    preflightReport.value = null;
  }

  function removeSelectedUnit(unitId: string) {
    selectedUnits.value = selectedUnits.value.filter((u) => u.id !== unitId);
    preflightReport.value = null;
  }

  function clearSelectedUnits() {
    selectedUnits.value = [];
    preflightReport.value = null;
  }

  function setBlueprintAndSpec(
    blueprint: ExamBlueprint,
    specItems: SpecTableItem[],
    unitIds?: string[],
  ) {
    editableBlueprint.value = JSON.parse(JSON.stringify(blueprint)) as ExamBlueprint;
    editableSpecItems.value = specItems.map((item) => ({ ...item }));
    if (unitIds && unitIds.length > 0 && selectedUnits.value.length === 0) {
      // 如果仅传入 unitIds（如单元测试场景），保留轻量占位以便覆写/覆盖率校验
      selectedUnits.value = unitIds.map((id) => ({
        id,
        textbook_id: specItems.find((s) => s.unit_id === id)?.textbook_id || '',
        parent_id: null,
        level: 'unit',
        title: id,
        sort_order: 0,
        start_page: 1,
        end_page: 1,
        parse_status: 'completed',
        stage: blueprint.stage,
        subject: blueprint.subject,
      }));
    }
  }

  function updateSpecItemScore(index: number, score: number) {
    if (index < 0 || index >= editableSpecItems.value.length) return;
    const numeric = Number(score);
    editableSpecItems.value[index] = {
      ...editableSpecItems.value[index],
      score: Number.isFinite(numeric) ? numeric : 0,
    };
  }

  function updateSpecItem(index: number, patch: Partial<SpecTableItem>) {
    if (index < 0 || index >= editableSpecItems.value.length) return;
    editableSpecItems.value[index] = {
      ...editableSpecItems.value[index],
      ...patch,
    };
  }

  const specTotalScore = computed(() => {
    const sum = editableSpecItems.value.reduce((acc, item) => acc + (Number(item.score) || 0), 0);
    return Math.round(sum * 1000) / 1000;
  });

  const specTargetTotalScore = computed(() => {
    return editableBlueprint.value ? Number(editableBlueprint.value.total_score) : 0;
  });

  const specScoreDiff = computed(() => {
    return Math.round((specTotalScore.value - specTargetTotalScore.value) * 1000) / 1000;
  });

  const sectionScoreSummaries = computed<SectionScoreSummary[]>(() => {
    const bp = editableBlueprint.value;
    if (!bp) return [];
    return bp.sections.map((sec, idx) => {
      const targetScore =
        sec.section_total_score !== undefined && sec.section_total_score !== null
          ? Number(sec.section_total_score)
          : Number(sec.count) * Number(sec.score_per_question || 0);
      const secItems = editableSpecItems.value.filter((item) => item.section_index === idx);
      const actualScore =
        Math.round(secItems.reduce((acc, item) => acc + (Number(item.score) || 0), 0) * 1000) /
        1000;
      return {
        sectionIndex: idx,
        title: sec.title,
        targetCount: sec.count,
        actualCount: secItems.length,
        targetScore,
        actualScore,
        diff: Math.round((actualScore - targetScore) * 1000) / 1000,
      };
    });
  });

  const specValidationErrors = computed<string[]>(() => {
    const errors: string[] = [];
    const bp = editableBlueprint.value;
    const items = editableSpecItems.value;
    if (!bp) return errors;
    if (items.length === 0) {
      errors.push('双向细目表不能为空');
      return errors;
    }

    for (const item of items) {
      if (!Number.isFinite(item.score) || item.score <= 0) {
        errors.push(`第 ${item.item_no} 条目分值必须大于 0`);
      }
      if (!item.knowledge_point.trim()) {
        errors.push(`第 ${item.item_no} 条目考点不能为空`);
      }
    }

    if (Math.abs(specTotalScore.value - bp.total_score) > SCORE_TOLERANCE) {
      errors.push(
        `双向细目表总分（${specTotalScore.value} 分）与蓝图目标总分（${bp.total_score} 分）不一致，差值 ${specScoreDiff.value} 分`,
      );
    }

    for (const summary of sectionScoreSummaries.value) {
      if (summary.actualCount !== summary.targetCount) {
        errors.push(
          `「${summary.title}」要求 ${summary.targetCount} 个条目，当前为 ${summary.actualCount} 个`,
        );
      }
      if (Math.abs(summary.diff) > SCORE_TOLERANCE) {
        errors.push(
          `「${summary.title}」分值合计（${summary.actualScore} 分）与蓝图大题分值（${summary.targetScore} 分）不一致`,
        );
      }
    }

    const activeUnitIds = selectedUnitIds.value;
    if (activeUnitIds.length > 0 && items.length >= activeUnitIds.length) {
      const covered = new Set(items.map((it) => it.unit_id));
      const missing = activeUnitIds.filter((uid) => !covered.has(uid));
      if (missing.length > 0) {
        errors.push(`双向细目表尚未覆盖全部已选单元（遗漏 ${missing.length} 个）`);
      }
    }

    return errors;
  });

  async function fetchExams(filters?: {
    stage?: string;
    subject?: string;
    exam_type?: string;
    status?: string;
  }) {
    loading.value = true;
    errorMessage.value = '';
    try {
      const res = await apiClient.listExams(filters);
      exams.value = res.items;
      return res.items;
    } catch (err) {
      errorMessage.value = err instanceof Error ? err.message : '加载试卷列表失败';
      throw err;
    } finally {
      loading.value = false;
    }
  }

  async function loadExamDetail(examId: string) {
    loading.value = true;
    errorMessage.value = '';
    try {
      const detail = await apiClient.getExamDetail(examId);
      currentExam.value = detail;
      draftStage.value = detail.stage;
      draftSubject.value = detail.subject;
      selectedUnits.value = detail.source_units ?? [];
      editableBlueprint.value = JSON.parse(JSON.stringify(detail.blueprint)) as ExamBlueprint;
      editableSpecItems.value = (detail.spec_table ?? []).map((item) => ({ ...item }));
      return detail;
    } catch (err) {
      errorMessage.value = err instanceof Error ? err.message : '加载试卷详情失败';
      throw err;
    } finally {
      loading.value = false;
    }
  }

  async function runPreflight() {
    if (selectedUnitIds.value.length === 0) {
      throw new Error('请先选择至少一个考查单元');
    }
    const report = await apiClient.preflightExamScope({
      stage: draftStage.value,
      subject: draftSubject.value,
      unit_ids: selectedUnitIds.value,
    });
    preflightReport.value = report;
    return report;
  }

  async function saveCurrentSpec() {
    if (!currentExam.value) {
      throw new Error('当前未选中试卷');
    }
    if (specValidationErrors.value.length > 0) {
      throw new Error(specValidationErrors.value[0]);
    }
    saving.value = true;
    try {
      const res = await apiClient.saveExamSpec(currentExam.value.id, editableSpecItems.value);
      editableSpecItems.value = res.items.map((item) => ({ ...item }));
      currentExam.value = await apiClient.getExamDetail(currentExam.value.id);
      return res;
    } finally {
      saving.value = false;
    }
  }

  /**
   * 收集某张试卷全部隶属于共享材料题组（group_id !== null）的子题 ID 集合。
   */
  function getGroupedChildQuestionIds(): Map<string, string> {
    const childToGroup = new Map<string, string>();
    const exam = currentExam.value;
    if (!exam) return childToGroup;

    for (const sec of exam.sections) {
      for (const item of sec.items) {
        if (item.kind === 'group') {
          const qs = item.questions ?? item.group?.questions ?? [];
          for (const q of qs) {
            childToGroup.set(q.id, q.group_id || item.id);
          }
        }
      }
    }
    for (const q of exam.questions ?? []) {
      if (q.group_id) {
        childToGroup.set(q.id, q.group_id);
      }
    }
    return childToGroup;
  }

  /**
   * 校验大题内顶层项排序队列合法性：严禁将隶属于 group_id 的子题拆离所属材料组单独排序。
   */
  function validateSectionReorderEntries(sectionIndex: number, orderedEntries: ReorderEntry[]) {
    const exam = currentExam.value;
    if (!exam) {
      throw new Error('当前未加载试卷详情，无法调序');
    }
    const section = exam.sections.find((s) => s.section_index === sectionIndex);
    if (!section) {
      throw new Error(`找不到第 ${sectionIndex + 1} 大题`);
    }

    const groupedChildMap = getGroupedChildQuestionIds();
    const expectedKeys = new Set(section.items.map((it) => `${it.kind}:${it.id}`));
    const seenKeys = new Set<string>();

    for (const entry of orderedEntries) {
      if (entry.kind === 'question' && groupedChildMap.has(entry.id)) {
        const gid = groupedChildMap.get(entry.id);
        throw new Error(
          `严禁将隶属于共享材料题组（${gid}）的子题 "${entry.id}" 拆散为独立单题排序，必须整组移动`,
        );
      }
      const key = `${entry.kind}:${entry.id}`;
      if (seenKeys.has(key)) {
        throw new Error(`排序列表存在重复顶层项：${key}`);
      }
      if (!expectedKeys.has(key)) {
        throw new Error(`条目 ${key} 不属于当前大题的顶层项`);
      }
      seenKeys.add(key);
    }

    if (seenKeys.size !== expectedKeys.size) {
      throw new Error('排序列表必须完整覆盖当前大题的全部顶层项，严禁遗漏或拆组');
    }
  }

  function buildReorderedTopEntries(
    sectionIndex: number,
    kind: 'question' | 'group',
    id: string,
    direction: 'up' | 'down',
  ): ReorderEntry[] {
    const exam = currentExam.value;
    if (!exam) {
      throw new Error('当前未加载试卷详情');
    }
    const groupedChildMap = getGroupedChildQuestionIds();
    if (kind === 'question' && groupedChildMap.has(id)) {
      throw new Error(
        `严禁将隶属于共享材料题组（${groupedChildMap.get(id)}）的子题 "${id}" 拆散移动`,
      );
    }

    const section = exam.sections.find((s) => s.section_index === sectionIndex);
    if (!section) {
      throw new Error(`找不到第 ${sectionIndex + 1} 大题`);
    }

    const entries: ReorderEntry[] = section.items.map((it) => ({
      kind: it.kind,
      id: it.id,
    }));
    const idx = entries.findIndex((e) => e.kind === kind && e.id === id);
    if (idx < 0) {
      throw new Error(`在当前大题顶层项中未找到 ${kind}:${id}`);
    }
    const targetIdx = direction === 'up' ? idx - 1 : idx + 1;
    if (targetIdx < 0 || targetIdx >= entries.length) {
      return entries;
    }

    const next = [...entries];
    const [moved] = next.splice(idx, 1);
    next.splice(targetIdx, 0, moved);
    validateSectionReorderEntries(sectionIndex, next);
    return next;
  }

  function rebuildFlatQuestions(exam: ExamDetail): ExamQuestion[] {
    const flat: ExamQuestion[] = [];
    for (const sec of exam.sections) {
      for (const item of sec.items) {
        if (item.kind === 'question' && item.question) {
          flat.push(item.question);
        } else if (item.kind === 'group') {
          const children = item.questions ?? item.group?.questions ?? [];
          flat.push(...children);
        }
      }
    }
    return flat;
  }

  async function reorderSectionTopItem(
    sectionIndex: number,
    kind: 'question' | 'group',
    id: string,
    direction: 'up' | 'down',
  ) {
    if (!currentExam.value) {
      throw new Error('当前未加载试卷详情');
    }
    const nextOrder = buildReorderedTopEntries(sectionIndex, kind, id, direction);
    validateSectionReorderEntries(sectionIndex, nextOrder);

    const res = await apiClient.reorderSectionItems(
      currentExam.value.id,
      sectionIndex,
      nextOrder,
    );
    const secIdx = currentExam.value.sections.findIndex(
      (s) => s.section_index === sectionIndex,
    );
    if (secIdx >= 0) {
      currentExam.value.sections[secIdx] = {
        ...currentExam.value.sections[secIdx],
        items: res.items,
      };
      currentExam.value.questions = rebuildFlatQuestions(currentExam.value);
    }
    return res.items;
  }

  function replaceQuestionInCurrentExam(updated: ExamQuestion) {
    const exam = currentExam.value;
    if (!exam) return;
    if (typeof updated.exam_total_score === 'number') {
      exam.total_score = updated.exam_total_score;
    }
    for (const sec of exam.sections) {
      for (const item of sec.items) {
        if (item.kind === 'question' && item.id === updated.id) {
          item.question = updated;
        } else if (item.kind === 'group') {
          if (item.questions) {
            const qIdx = item.questions.findIndex((q) => q.id === updated.id);
            if (qIdx >= 0) item.questions[qIdx] = updated;
          }
          if (item.group?.questions) {
            const gqIdx = item.group.questions.findIndex((q) => q.id === updated.id);
            if (gqIdx >= 0) item.group.questions[gqIdx] = updated;
          }
        }
      }
    }
    exam.questions = rebuildFlatQuestions(exam);
  }

  function replaceGroupInCurrentExam(updatedGroup: ExamQuestionGroup) {
    const exam = currentExam.value;
    if (!exam) return;
    for (const sec of exam.sections) {
      for (const item of sec.items) {
        if (item.kind === 'group' && item.id === updatedGroup.id) {
          item.group = updatedGroup;
          if (updatedGroup.questions) {
            item.questions = updatedGroup.questions;
          }
        }
      }
    }
    const gIdx = exam.groups.findIndex((g) => g.id === updatedGroup.id);
    if (gIdx >= 0) {
      exam.groups[gIdx] = updatedGroup;
    }
    exam.questions = rebuildFlatQuestions(exam);
  }

  async function saveQuestionPatch(questionId: string, patch: Record<string, unknown>) {
    const updated = await apiClient.updateQuestion(questionId, patch);
    replaceQuestionInCurrentExam(updated);
    return updated;
  }

  async function regenerateSingleQuestion(questionId: string, instruction = '') {
    const updated = await apiClient.regenerateQuestion(questionId, instruction);
    replaceQuestionInCurrentExam(updated);
    return updated;
  }

  async function saveGroupPatch(groupId: string, patch: Record<string, unknown>) {
    const updated = await apiClient.updateQuestionGroup(groupId, patch);
    replaceGroupInCurrentExam(updated);
    return updated;
  }

  async function regenerateGroup(groupId: string, instruction = '') {
    const updated = await apiClient.regenerateQuestionGroup(groupId, instruction);
    replaceGroupInCurrentExam(updated);
    return updated;
  }

  return {
    exams,
    currentExam,
    draftStage,
    draftSubject,
    selectedUnits,
    selectedUnitIds,
    selectedTextbookIds,
    preflightReport,
    editableBlueprint,
    editableSpecItems,
    specTotalScore,
    specTargetTotalScore,
    specScoreDiff,
    sectionScoreSummaries,
    specValidationErrors,
    loading,
    saving,
    errorMessage,
    setDraftScopeMeta,
    addSelectedUnits,
    removeSelectedUnit,
    clearSelectedUnits,
    setBlueprintAndSpec,
    updateSpecItemScore,
    updateSpecItem,
    fetchExams,
    loadExamDetail,
    runPreflight,
    saveCurrentSpec,
    validateSectionReorderEntries,
    buildReorderedTopEntries,
    reorderSectionTopItem,
    saveQuestionPatch,
    regenerateSingleQuestion,
    saveGroupPatch,
    regenerateGroup,
  };
});
