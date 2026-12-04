import { beforeEach, describe, expect, it, vi } from 'vitest';
import { createPinia, setActivePinia } from 'pinia';
import { useExamStore } from '../stores/exams';
import type { ExamBlueprint, ExamDetail, SpecTableItem, TextbookUnit } from '../api/client';

function makeUnit(overrides: Partial<TextbookUnit> & { id: string; textbook_id: string; title: string }): TextbookUnit {
  return {
    parent_id: null,
    level: 'unit',
    sort_order: 0,
    start_page: 1,
    end_page: 10,
    parse_status: 'completed',
    stage: 'junior',
    subject: '数学',
    textbook_title: '测试教材',
    ...overrides,
  };
}

function makeBlueprint(): ExamBlueprint {
  return {
    id: 'bp_math_test',
    name: '天津初中数学测试蓝图',
    stage: 'junior',
    subject: '数学',
    exam_type: 'midterm',
    total_score: 20,
    duration_minutes: 60,
    difficulty_ratio: { easy: 0.5, medium: 0.3, hard: 0.2 },
    sections: [
      {
        title: '一、选择题',
        question_type: 'single_choice',
        count: 2,
        score_per_question: 5,
        is_grouped: false,
        is_listening: false,
        sub_question_count_per_group: 1,
        instructions: '',
      },
      {
        title: '二、解答题',
        question_type: 'short_answer',
        count: 1,
        section_total_score: 10,
        is_grouped: false,
        is_listening: false,
        sub_question_count_per_group: 1,
        instructions: '',
      },
    ],
  };
}

describe('useExamStore 核心状态与原子调序测试', () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    vi.restoreAllMocks();
  });

  it('支持同科跨册单元选择去重，并拦截不同学段或不同学科混选', () => {
    const store = useExamStore();
    store.setDraftScopeMeta('junior', '数学');

    const u1 = makeUnit({ id: 'u1', textbook_id: 'tb_7a', title: '第一章 有理数', textbook_title: '七年级上册' });
    const u2 = makeUnit({ id: 'u2', textbook_id: 'tb_7b', title: '第五章 相交线与平行线', textbook_title: '七年级下册' });
    const uOtherSubject = makeUnit({ id: 'u3', textbook_id: 'tb_en', title: 'Unit 1', subject: '英语' });
    const uOtherStage = makeUnit({ id: 'u4', textbook_id: 'tb_sr', title: '集合', stage: 'senior' });

    store.addSelectedUnits([u1, u2, u1]);
    expect(store.selectedUnits.map((u) => u.id)).toEqual(['u1', 'u2']);
    expect(store.selectedUnitIds).toEqual(['u1', 'u2']);
    expect(store.selectedTextbookIds).toEqual(['tb_7a', 'tb_7b']);

    expect(() => store.addSelectedUnits([uOtherSubject])).toThrow(/学科/);
    expect(() => store.addSelectedUnits([uOtherStage])).toThrow(/学段/);
    expect(store.selectedUnitIds).toEqual(['u1', 'u2']);

    store.removeSelectedUnit('u1');
    expect(store.selectedUnitIds).toEqual(['u2']);
  });

  it('编辑细目表分值时应实时计算总分、差值及分大题校验错误', () => {
    const store = useExamStore();
    const bp = makeBlueprint();
    const spec: SpecTableItem[] = [
      {
        item_no: '1',
        section_index: 0,
        section_title: '一、选择题',
        question_type: 'single_choice',
        is_grouped: false,
        is_listening: false,
        sub_question_count: 1,
        score: 5,
        difficulty: 'easy',
        textbook_id: 'tb_7a',
        unit_id: 'u1',
        knowledge_point: '有理数概念',
        ability_level: '理解应用',
        allow_figure: false,
      },
      {
        item_no: '2',
        section_index: 0,
        section_title: '一、选择题',
        question_type: 'single_choice',
        is_grouped: false,
        is_listening: false,
        sub_question_count: 1,
        score: 5,
        difficulty: 'medium',
        textbook_id: 'tb_7b',
        unit_id: 'u2',
        knowledge_point: '平行线判定',
        ability_level: '理解应用',
        allow_figure: false,
      },
      {
        item_no: '3',
        section_index: 1,
        section_title: '二、解答题',
        question_type: 'short_answer',
        is_grouped: false,
        is_listening: false,
        sub_question_count: 1,
        score: 10,
        difficulty: 'hard',
        textbook_id: 'tb_7b',
        unit_id: 'u2',
        knowledge_point: '几何综合证明',
        ability_level: '综合探究',
        allow_figure: true,
      },
    ];

    store.setBlueprintAndSpec(bp, spec, ['u1', 'u2']);
    expect(store.specTotalScore).toBe(20);
    expect(store.specScoreDiff).toBe(0);
    expect(store.specValidationErrors).toEqual([]);

    // 修改第一题分值为 8 分，触发总分与一大题分值差校验
    store.updateSpecItemScore(0, 8);
    expect(store.specTotalScore).toBe(23);
    expect(store.specScoreDiff).toBe(3);
    expect(store.specValidationErrors.length).toBeGreaterThan(0);

    // 改回 5 分恢复一致
    store.updateSpecItemScore(0, 5);
    expect(store.specTotalScore).toBe(20);
    expect(store.specScoreDiff).toBe(0);
    expect(store.specValidationErrors).toEqual([]);
  });

  it('支持大题顶层项（普通单题与共享材料题组）整体原子调序，并严禁将 group_id 子题拆离材料组', async () => {
    const store = useExamStore();
    const bp = makeBlueprint();
    const detail: ExamDetail = {
      id: 'exam_001',
      title: '测试英语/语文混合卷',
      stage: 'junior',
      grade: '7',
      subject: '英语',
      exam_type: 'unit',
      primary_textbook_id: 'tb1',
      blueprint: bp,
      spec_table: [],
      total_score: 20,
      duration_minutes: 60,
      audit_enabled: true,
      status: 'generated',
      created_at: '2026-01-01T00:00:00Z',
      unit_ids: ['u1'],
      source_units: [],
      source_textbook_ids: ['tb1'],
      forbidden_future_topics: [],
      groups: [],
      questions: [],
      sections: [
        {
          section_index: 0,
          section_title: '一、综合阅读与选择',
          items: [
            {
              kind: 'question',
              id: 'q_standalone',
              sort_order: 0,
              question: {
                id: 'q_standalone',
                exam_id: 'exam_001',
                group_id: null,
                section_index: 0,
                section_title: '一、综合阅读与选择',
                question_no: 1,
                question_type: 'single_choice',
                score: 5,
                difficulty: 'easy',
                knowledge_tags: ['词汇'],
                stem_md: '单题题干',
                options: ['A. 1', 'B. 2', 'C. 3', 'D. 4'],
                answer_md: 'A',
                analysis_md: '解析',
                scoring_rubric_md: '',
                figure_status: 'none',
                figure_hint: '',
                audit_status: 'passed',
                audit_notes: '',
                source_bank_id: null,
                sort_order: 0,
                figure_assets: [],
              },
            },
            {
              kind: 'group',
              id: 'grp_1',
              sort_order: 1,
              group: {
                id: 'grp_1',
                exam_id: 'exam_001',
                section_index: 0,
                section_title: '一、综合阅读与选择',
                group_type: 'reading',
                title: '阅读短文 A',
                material_md: '共享阅读材料正文',
                listening_script_md: '',
                sort_order: 1,
                figure_assets: [],
                questions: [],
              },
              questions: [
                {
                  id: 'q_child_1',
                  exam_id: 'exam_001',
                  group_id: 'grp_1',
                  section_index: 0,
                  section_title: '一、综合阅读与选择',
                  question_no: 2,
                  question_type: 'reading_comprehension',
                  score: 5,
                  difficulty: 'easy',
                  knowledge_tags: ['主旨'],
                  stem_md: '子题1',
                  options: ['A. 1', 'B. 2', 'C. 3', 'D. 4'],
                  answer_md: 'B',
                  analysis_md: '',
                  scoring_rubric_md: '',
                  figure_status: 'none',
                  figure_hint: '',
                  audit_status: 'passed',
                  audit_notes: '',
                  source_bank_id: null,
                  sort_order: 0,
                  figure_assets: [],
                },
                {
                  id: 'q_child_2',
                  exam_id: 'exam_001',
                  group_id: 'grp_1',
                  section_index: 0,
                  section_title: '一、综合阅读与选择',
                  question_no: 3,
                  question_type: 'reading_comprehension',
                  score: 5,
                  difficulty: 'medium',
                  knowledge_tags: ['细节'],
                  stem_md: '子题2',
                  options: ['A. 1', 'B. 2', 'C. 3', 'D. 4'],
                  answer_md: 'C',
                  analysis_md: '',
                  scoring_rubric_md: '',
                  figure_status: 'none',
                  figure_hint: '',
                  audit_status: 'passed',
                  audit_notes: '',
                  source_bank_id: null,
                  sort_order: 1,
                  figure_assets: [],
                },
              ],
            },
          ],
        },
      ],
    };

    store.currentExam = detail;

    // 严禁把属于 group_id 的子题作为独立顶层单题传入或拆离所属材料组
    expect(() =>
      store.validateSectionReorderEntries(0, [
        { kind: 'question', id: 'q_child_1' },
        { kind: 'question', id: 'q_standalone' },
        { kind: 'group', id: 'grp_1' },
      ]),
    ).toThrow(/严禁.*子题|拆/);

    // 整体上移共享材料题组（索引 1 -> 0），两道子题保持在 grp_1 内部并重算连续题号
    const nextOrder = store.buildReorderedTopEntries(0, 'group', 'grp_1', 'up');
    expect(nextOrder).toEqual([
      { kind: 'group', id: 'grp_1' },
      { kind: 'question', id: 'q_standalone' },
    ]);

    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({
        exam_id: 'exam_001',
        section_index: 0,
        items: [
          {
            ...detail.sections[0].items[1],
            sort_order: 0,
            questions: [
              { ...detail.sections[0].items[1].questions![0], question_no: 1 },
              { ...detail.sections[0].items[1].questions![1], question_no: 2 },
            ],
          },
          {
            ...detail.sections[0].items[0],
            sort_order: 1,
            question: { ...detail.sections[0].items[0].question!, question_no: 3 },
          },
        ],
      }),
    });
    vi.stubGlobal('fetch', fetchMock);

    await store.reorderSectionTopItem(0, 'group', 'grp_1', 'up');

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const updatedItems = store.currentExam!.sections[0].items;
    expect(updatedItems.map((it) => `${it.kind}:${it.id}`)).toEqual([
      'group:grp_1',
      'question:q_standalone',
    ]);
    expect(updatedItems[0].questions?.map((q) => q.question_no)).toEqual([1, 2]);
    expect(updatedItems[1].question?.question_no).toBe(3);
  });
});
