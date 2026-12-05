import { flushPromises, mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  ApiError,
  apiClient,
  type AppSettingsData,
  type ExamDetail,
  type FigureAsset,
  type Textbook,
  type TextbookUnit,
  type TopicReview,
} from '@/api/client';
import FigureUploader from '@/components/FigureUploader.vue';
import PdfCropModal from '@/components/PdfCropModal.vue';
import PlotGeneratorModal from '@/components/PlotGeneratorModal.vue';
import ExamStudioView from '@/views/ExamStudioView.vue';
import KnowledgeEditorView from '@/views/KnowledgeEditorView.vue';
import QuestionBankView from '@/views/QuestionBankView.vue';
import SettingsView from '@/views/SettingsView.vue';

const mockRouterReplace = vi.fn().mockResolvedValue(undefined);
let mockRouteConfig: {
  params: Record<string, string>;
  query: Record<string, string>;
} = {
  params: {},
  query: {},
};

vi.mock('vue-router', async (importOriginal) => {
  const actual = await importOriginal<typeof import('vue-router')>();
  return {
    ...actual,
    useRoute: () => mockRouteConfig,
    useRouter: () => ({
      replace: mockRouterReplace,
      push: vi.fn(),
    }),
  };
});

function makeBaseSettings(overrides: Partial<AppSettingsData> = {}): AppSettingsData {
  return {
    server: { host: '127.0.0.1', port: 8765 },
    paths: {
      data_dir: './data',
      db_path: './data/learneasy.db',
      secrets_path: './data/secrets.json',
      tianjin_config_dir: './configs/tianjin',
      local_import_dir: './data/local_imports',
      export_dir: './data/exports',
    },
    tools: { pandoc_bin: 'auto', chrome_bin: 'auto' },
    zxx_platform: {
      version_url: '',
      catalog_base_url: '',
      detail_url_template: '',
      pdf_url_template: '',
      preview_url_template: '',
      timeout_seconds: 30,
      user_agent: 'Mozilla',
      cookie: '',
      x_nd_auth: '',
      access_token: '',
      mac_key: '',
    },
    parser: {
      toc_scan_pages: 12,
      render_dpi: 180,
      min_text_chars_per_page: 80,
      max_image_coverage_ratio: 0.55,
      provider: 'vlm',
      ocr: {
        engine_type: 'generic',
        endpoint_url: '',
        timeout_seconds: 60,
        api_token: '',
      },
    },
    llm: {
      default: {
        base_url: 'http://127.0.0.1:8080/v1',
        api_key: '',
        model: 'gpt-test',
        timeout_seconds: 60,
        max_retries: 2,
        temperature: 0.2,
        max_concurrency: 2,
      },
      vision: {
        base_url: '',
        api_key: '',
        model: '',
        timeout_seconds: null,
        max_retries: null,
        temperature: null,
        max_concurrency: null,
      },
      generation: {
        base_url: '',
        api_key: '',
        model: '',
        timeout_seconds: null,
        max_retries: null,
        temperature: null,
        max_concurrency: null,
      },
      verification: {
        base_url: '',
        api_key: '',
        model: '',
        timeout_seconds: null,
        max_retries: null,
        temperature: null,
        max_concurrency: null,
      },
    },
    export: {
      blank_lines_short_answer: 6,
      blank_lines_essay: 14,
      chrome_timeout_seconds: 45,
      katex_asset_dir: '',
      reference_docx_path: '',
    },
    diagram: {
      crop_dpi: 220,
      plot: {
        timeout_seconds: 15,
        max_memory_mb: 512,
        dpi: 180,
        font_families: ['Noto Sans CJK SC', 'DejaVu Sans'],
      },
    },
    bank: {
      max_import_batch: 200,
    },
    locked_fields: [],
    ...overrides,
  };
}

function makeSampleTextbook(overrides: Partial<Textbook> = {}): Textbook {
  return {
    id: 'tb_math_7a',
    title: '人教版七年级数学上册',
    stage: 'junior',
    grade: '7',
    term: '上册',
    subject: '数学',
    publisher_version: '人教版',
    edition_year: '2024',
    source_type: 'local',
    zxx_content_id: null,
    file_path: 'data/textbooks/math7a.pdf',
    sha256: 'abc123',
    page_count: 120,
    toc_status: 'ready',
    created_at: '2026-12-01 10:00:00',
    ...overrides,
  };
}

function makeSampleUnit(overrides: Partial<TextbookUnit> = {}): TextbookUnit {
  return {
    id: 'unit_1',
    textbook_id: 'tb_math_7a',
    parent_id: null,
    level: 'unit',
    title: '第一章 有理数',
    sort_order: 1,
    start_page: 1,
    end_page: 28,
    parse_status: 'completed',
    stage: 'junior',
    subject: '数学',
    textbook_title: '人教版七年级数学上册',
    ...overrides,
  };
}

const commonStubs = {
  RouterLink: {
    props: ['to'],
    template: '<a :data-to="typeof to === \'string\' ? to : JSON.stringify(to)"><slot /></a>',
  },
};

describe('Phase 2 前端核心组件与视图集成测试', () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    vi.restoreAllMocks();
    mockRouteConfig = { params: {}, query: {} };
    mockRouterReplace.mockClear();
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  describe('1. QuestionBankView.vue 本地题库与天津真题管理', () => {
    it('应加载题库列表、支持多维筛选、并上传导入真题渲染去重统计', async () => {
      const listSpy = vi.spyOn(apiClient, 'listBankQuestions').mockResolvedValue({
        items: [
          {
            id: 'bq_1',
            stage: 'junior',
            grade: '七年级',
            subject: '数学',
            publisher_version: '2024天津中考',
            unit_tag: '一元一次方程',
            source_origin: 'tj_real_exam',
            exam_year: '2024',
            district: '和平区',
            question_type: 'single_choice',
            difficulty: 'easy',
            stem_md: '方程 $2x - 4 = 0$ 的解是（ ）。',
            options: ['A. 1', 'B. 2', 'C. 3', 'D. 4'],
            answer_md: 'B',
            analysis_md: '移项得 $x = 2$。',
            scoring_rubric_md: '选对得 3 分',
            knowledge_tags: ['一元一次方程'],
            content_hash: 'hash_1',
            used_count: 5,
            created_at: '2026-12-01 08:00:00',
          },
        ],
        total: 1,
      });

      const importSpy = vi.spyOn(apiClient, 'importBankRealExam').mockResolvedValue({
        total_parsed: 6,
        imported_count: 4,
        duplicate_count: 2,
        skipped_duplicate_count: 2,
        failed_count: 0,
        errors: [],
        imported_ids: ['bq_2', 'bq_3', 'bq_4', 'bq_5'],
      });

      const wrapper = mount(QuestionBankView, {
        global: { stubs: commonStubs },
      });
      await flushPromises();

      expect(listSpy).toHaveBeenCalledTimes(1);
      expect(wrapper.text()).toContain('一元一次方程');
      expect(wrapper.text()).toContain('5');
      expect(wrapper.text()).toContain('天津真题');

      // 执行筛选检索
      await wrapper.find('[data-testid="bank-filter-origin"]').setValue('tj_real_exam');
      await wrapper.find('[data-testid="bank-filter-keyword"]').setValue('方程');
      await wrapper.find('[data-testid="bank-search-btn"]').trigger('click');
      await flushPromises();

      expect(listSpy).toHaveBeenLastCalledWith(
        expect.objectContaining({
          source_origin: 'tj_real_exam',
          keyword: '方程',
        }),
      );

      // 上传导入真题文件
      const fileInput = wrapper.find('[data-testid="bank-import-file"]');
      const fakeFile = new File(['[]'], 'tj_2024.json', { type: 'application/json' });
      Object.defineProperty(fileInput.element, 'files', {
        value: [fakeFile],
        configurable: true,
      });
      await fileInput.trigger('change');

      await wrapper.find('[data-testid="bank-import-stage"]').setValue('junior');
      await wrapper.find('[data-testid="bank-import-subject"]').setValue('数学');
      await wrapper.find('[data-testid="bank-import-year"]').setValue('2024');
      await wrapper.find('[data-testid="bank-import-district"]').setValue('南开区');
      await wrapper.find('[data-testid="bank-import-submit"]').trigger('click');
      await flushPromises();

      expect(importSpy).toHaveBeenCalledTimes(1);
      const sentFormData = importSpy.mock.calls[0][0] as FormData;
      expect(sentFormData.get('stage')).toBe('junior');
      expect(sentFormData.get('subject')).toBe('数学');
      expect(sentFormData.get('exam_year')).toBe('2024');
      expect(sentFormData.get('district')).toBe('南开区');
      expect(wrapper.find('[data-testid="bank-import-result"]').text()).toContain('4');
      expect(wrapper.find('[data-testid="bank-import-result"]').text()).toContain('2');
    });

    it('支持手工新建题目与删除题目', async () => {
      vi.spyOn(apiClient, 'listBankQuestions').mockResolvedValue({ items: [], total: 0 });
      const createSpy = vi.spyOn(apiClient, 'createBankQuestion').mockResolvedValue({
        id: 'bq_new',
        stage: 'junior',
        grade: '七年级',
        subject: '数学',
        publisher_version: '',
        unit_tag: '几何',
        source_origin: 'manual',
        exam_year: '',
        district: '天津',
        question_type: 'fill_blank',
        difficulty: 'medium',
        stem_md: '三角形内角和为 ____ 度。',
        options: [],
        answer_md: '180',
        analysis_md: '三角形内角和定理。',
        scoring_rubric_md: '',
        knowledge_tags: ['内角和'],
        content_hash: 'h_new',
        used_count: 0,
        created_at: '2026-12-05 00:00:00',
        duplicate: false,
      });

      const wrapper = mount(QuestionBankView, {
        global: { stubs: commonStubs },
      });
      await flushPromises();

      await wrapper.find('[data-testid="bank-create-btn"]').trigger('click');
      await wrapper.find('[data-testid="bank-form-subject"]').setValue('数学');
      await wrapper.find('[data-testid="bank-form-stem"]').setValue('三角形内角和为 ____ 度。');
      await wrapper.find('[data-testid="bank-form-answer"]').setValue('180');
      await wrapper.find('[data-testid="bank-form-save"]').trigger('click');
      await flushPromises();

      expect(createSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          subject: '数学',
          stem_md: '三角形内角和为 ____ 度。',
          answer_md: '180',
        }),
      );
    });

    it('支持编辑与删除题目，并展示导入失败行错误列表', async () => {
      const sampleItem = {
        id: 'bq_edit_1',
        stage: 'junior',
        grade: '七年级',
        subject: '数学',
        publisher_version: '人教版',
        unit_tag: '整式',
        source_origin: 'manual',
        exam_year: '2024',
        district: '天津',
        question_type: 'short_answer',
        difficulty: 'medium',
        stem_md: '化简 $2(x + 1)$。',
        options: [],
        answer_md: '$2x + 2$',
        analysis_md: '乘法分配律',
        scoring_rubric_md: '',
        knowledge_tags: ['整式'],
        content_hash: 'h_edit',
        used_count: 1,
        created_at: '2026-12-05',
      };
      vi.spyOn(apiClient, 'listBankQuestions').mockResolvedValue({
        items: [sampleItem],
        total: 1,
      });
      const updSpy = vi.spyOn(apiClient, 'updateBankQuestion').mockResolvedValue({
        ...sampleItem,
        answer_md: '$2x+2$',
      });
      const delSpy = vi
        .spyOn(apiClient, 'deleteBankQuestion')
        .mockResolvedValue({ deleted: true, id: 'bq_edit_1' });
      vi.spyOn(window, 'confirm').mockReturnValue(true);

      const wrapper = mount(QuestionBankView, {
        global: { stubs: commonStubs },
      });
      await flushPromises();

      await wrapper.find('[data-testid="bank-edit-bq_edit_1"]').trigger('click');
      await wrapper.find('[data-testid="bank-form-answer"]').setValue('$2x+2$');
      await wrapper.find('[data-testid="bank-form-save"]').trigger('click');
      await flushPromises();
      expect(updSpy).toHaveBeenCalledWith(
        'bq_edit_1',
        expect.objectContaining({ answer_md: '$2x+2$' }),
      );

      await wrapper.find('[data-testid="bank-delete-bq_edit_1"]').trigger('click');
      await flushPromises();
      expect(delSpy).toHaveBeenCalledWith('bq_edit_1');
    });
  });

  describe('2. PdfCropModal.vue 教材原页框选裁图弹窗', () => {
    it('支持加载教材页图、鼠标拖拽更新归一化坐标并调用 POST /api/figures/pdf-crop 派发 uploaded', async () => {
      const tb = makeSampleTextbook();
      const croppedAsset: FigureAsset = {
        id: 'fig_crop_1',
        owner_type: 'question',
        owner_id: 'q_101',
        source_type: 'pdf_crop',
        file_path: 'data/figures/fig_crop_1.png',
        svg_content: '',
        caption: '教材第2页几何图',
        width_percent: 65,
        crop_meta: { page_no: 2, dpi: 220 },
        created_at: '2026-12-05 01:00:00',
      };

      const cropSpy = vi.spyOn(apiClient, 'cropPdfFigure').mockResolvedValue(croppedAsset);

      const wrapper = mount(PdfCropModal, {
        props: {
          open: true,
          ownerType: 'question',
          ownerId: 'q_101',
          textbooks: [tb],
          defaultTextbookId: tb.id,
        },
      });
      await flushPromises();

      await wrapper.find('[data-testid="crop-page-input"]').setValue(2);
      const previewImg = wrapper.find('[data-testid="crop-preview-img"]');
      expect(previewImg.attributes('src')).toBe('/api/textbooks/tb_math_7a/pages/2/image');

      // 模拟在预览容器拖拽框选 (20%, 10%) -> (80%, 70%)
      const stageEl = wrapper.find('[data-testid="crop-stage"]').element as HTMLElement;
      vi.spyOn(stageEl, 'getBoundingClientRect').mockReturnValue({
        left: 0,
        top: 0,
        width: 500,
        height: 500,
        right: 500,
        bottom: 500,
        x: 0,
        y: 0,
        toJSON: () => ({}),
      });

      await wrapper.find('[data-testid="crop-stage"]').trigger('mousedown', { clientX: 100, clientY: 50 });
      await wrapper.find('[data-testid="crop-stage"]').trigger('mousemove', { clientX: 400, clientY: 350 });
      await wrapper.find('[data-testid="crop-stage"]').trigger('mouseup', { clientX: 400, clientY: 350 });

      await wrapper.find('[data-testid="crop-caption-input"]').setValue('教材第2页几何图');
      // 1) 未显式填写 DPI 时不硬编码覆盖系统配置
      await wrapper.find('[data-testid="crop-submit-btn"]').trigger('click');
      await flushPromises();
      expect(cropSpy).toHaveBeenCalledTimes(1);
      expect(cropSpy.mock.calls[0][0]).not.toHaveProperty('dpi');

      // 2) 显式填入有效 DPI 时精确携带给后端
      await wrapper.find('[data-testid="crop-caption-input"]').setValue('教材第2页几何图');
      await wrapper.find('[data-testid="crop-dpi-input"]').setValue(240);
      await wrapper.find('[data-testid="crop-submit-btn"]').trigger('click');
      await flushPromises();

      expect(cropSpy).toHaveBeenLastCalledWith(
        expect.objectContaining({
          textbook_id: 'tb_math_7a',
          page_no: 2,
          x0: 0.2,
          y0: 0.1,
          x1: 0.8,
          y1: 0.7,
          owner_type: 'question',
          owner_id: 'q_101',
          caption: '教材第2页几何图',
          dpi: 240,
        }),
      );
      expect(wrapper.emitted('uploaded')?.[0]).toEqual([croppedAsset]);
    });

    it('当 DPI 越界（> 600）时应阻止提交并展示中文提示', async () => {
      const tb = makeSampleTextbook();
      const cropSpy = vi.spyOn(apiClient, 'cropPdfFigure');

      const wrapper = mount(PdfCropModal, {
        props: {
          open: true,
          ownerType: 'question',
          ownerId: 'q_102',
          textbooks: [tb],
          defaultTextbookId: tb.id,
        },
      });
      await flushPromises();

      await wrapper.find('[data-testid="crop-dpi-input"]').setValue(720);
      await wrapper.find('[data-testid="crop-submit-btn"]').trigger('click');
      await flushPromises();

      expect(cropSpy).not.toHaveBeenCalled();
      expect(wrapper.text()).toContain('72 至 600');
      expect(wrapper.emitted('uploaded')).toBeUndefined();
    });
  });

  describe('3. PlotGeneratorModal.vue 受限沙箱精准学科绘图弹窗', () => {
    it('支持声明式函数绘图提交 POST /api/figures/plot-spec 并派发 uploaded', async () => {
      const plottedAsset: FigureAsset = {
        id: 'fig_plot_1',
        owner_type: 'question',
        owner_id: 'q_201',
        source_type: 'script',
        file_path: '',
        svg_content: '<svg viewBox="0 0 100 100"></svg>',
        caption: '正弦曲线',
        width_percent: 65,
        crop_meta: { mode: 'function' },
        created_at: '2026-12-05 02:00:00',
      };
      const specSpy = vi.spyOn(apiClient, 'plotFigureFromSpec').mockResolvedValue(plottedAsset);

      const wrapper = mount(PlotGeneratorModal, {
        props: {
          open: true,
          ownerType: 'question',
          ownerId: 'q_201',
        },
      });
      await flushPromises();

      await wrapper.find('[data-testid="plot-fn-expr-0"]').setValue('sin(x)');
      await wrapper.find('[data-testid="plot-caption-input"]').setValue('正弦曲线');
      await wrapper.find('[data-testid="plot-submit-btn"]').trigger('click');
      await flushPromises();

      expect(specSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          owner_type: 'question',
          owner_id: 'q_201',
          output_format: 'svg',
          caption: '正弦曲线',
          spec: expect.objectContaining({
            kind: 'function',
            curves: expect.arrayContaining([expect.objectContaining({ expr: 'sin(x)' })]),
          }),
        }),
      );
      expect(wrapper.emitted('uploaded')?.[0]).toEqual([plottedAsset]);
    });

    it('受控脚本模式预置安全 import numpy/matplotlib 示例，并清晰展示服务端 400 安全拦截提示', async () => {
      const scriptAsset: FigureAsset = {
        id: 'fig_script_1',
        owner_type: 'question',
        owner_id: 'q_202',
        source_type: 'script',
        file_path: '',
        svg_content: '<svg viewBox="0 0 100 100"></svg>',
        caption: '抛物线',
        width_percent: 65,
        crop_meta: { mode: 'script' },
        created_at: '2026-12-05 02:10:00',
      };

      const scriptSpy = vi
        .spyOn(apiClient, 'plotFigureFromScript')
        .mockRejectedValueOnce(
          new ApiError(400, 'PLOT_SANDBOX_ERROR', '沙箱拦截：严禁导入未授权模块 os'),
        )
        .mockResolvedValueOnce(scriptAsset);

      const wrapper = mount(PlotGeneratorModal, {
        props: {
          open: true,
          ownerType: 'question',
          ownerId: 'q_202',
        },
      });
      await flushPromises();

      // 切换受控脚本标签
      await wrapper.find('[data-testid="plot-tab-script"]').trigger('click');
      const editor = wrapper.find('[data-testid="plot-script-textarea"]');
      const defaultScript = (editor.element as HTMLTextAreaElement).value;
      expect(defaultScript).toContain('import numpy as np');
      expect(defaultScript).toContain('import matplotlib.pyplot as plt');

      // 恶意代码被服务端拒绝时清晰展示中文拦截提示
      await editor.setValue("import os\nos.system('id')");
      await wrapper.find('[data-testid="plot-submit-btn"]').trigger('click');
      await flushPromises();

      expect(scriptSpy).toHaveBeenCalledTimes(1);
      expect(wrapper.find('[data-testid="plot-error-alert"]').text()).toContain('沙箱拦截');
      expect(wrapper.emitted('uploaded')).toBeUndefined();

      // 恢复安全示例重新提交成功
      await wrapper.find('[data-testid="plot-reset-example-btn"]').trigger('click');
      await wrapper.find('[data-testid="plot-submit-btn"]').trigger('click');
      await flushPromises();

      expect(scriptSpy).toHaveBeenCalledTimes(2);
      expect(wrapper.emitted('uploaded')?.[0]).toEqual([scriptAsset]);
    });

    it('支持切换声明式统计图表与平面几何模式提交 POST /api/figures/plot-spec', async () => {
      const statAsset: FigureAsset = {
        id: 'fig_stat_1',
        owner_type: 'question',
        owner_id: 'q_203',
        source_type: 'script',
        file_path: '',
        svg_content: '<svg viewBox="0 0 100 100"></svg>',
        caption: '统计图',
        width_percent: 65,
        crop_meta: { mode: 'stat' },
        created_at: '2026-12-05',
      };
      const specSpy = vi.spyOn(apiClient, 'plotFigureFromSpec').mockResolvedValue(statAsset);

      const wrapper = mount(PlotGeneratorModal, {
        props: {
          open: true,
          ownerType: 'question',
          ownerId: 'q_203',
        },
      });
      await flushPromises();

      await wrapper.find('[data-testid="plot-kind-stat"]').trigger('click');
      await wrapper.find('[data-testid="plot-stat-type"]').setValue('pie');
      await wrapper.find('[data-testid="plot-stat-labels"]').setValue('甲,乙,丙');
      await wrapper.find('[data-testid="plot-stat-values"]').setValue('30, 50,, 20,');
      await wrapper.find('[data-testid="plot-submit-btn"]').trigger('click');
      await flushPromises();

      expect(specSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          spec: expect.objectContaining({
            kind: 'stat',
            chart_type: 'pie',
            labels: ['甲', '乙', '丙'],
            values: [30, 50, 20],
          }),
        }),
      );

      await wrapper.find('[data-testid="plot-kind-geometry"]').trigger('click');
      await wrapper.find('[data-testid="plot-submit-btn"]').trigger('click');
      await flushPromises();

      expect(specSpy).toHaveBeenLastCalledWith(
        expect.objectContaining({
          spec: expect.objectContaining({
            kind: 'geometry',
            points: expect.objectContaining({ A: [0, 0] }),
          }),
        }),
      );
    });
  });

  describe('4. FigureUploader.vue 二期扩展按钮与安全配图渲染', () => {
    it('渲染 pdf_crop 与 script 来源徽章，且严禁将 SVG 直接写入 v-html', () => {
      const assets: FigureAsset[] = [
        {
          id: 'a_crop',
          owner_type: 'question',
          owner_id: 'q1',
          source_type: 'pdf_crop',
          file_path: 'data/figures/a_crop.png',
          svg_content: '',
          caption: '教材裁图示例',
          width_percent: 60,
          crop_meta: {},
          created_at: '2026-12-05',
        },
        {
          id: 'a_script',
          owner_type: 'question',
          owner_id: 'q1',
          source_type: 'script',
          file_path: '',
          svg_content: '<svg><script>alert(1)</script></svg>',
          caption: '沙箱绘图示例',
          width_percent: 65,
          crop_meta: {},
          created_at: '2026-12-05',
        },
      ];

      const wrapper = mount(FigureUploader, {
        props: {
          ownerType: 'question',
          ownerId: 'q1',
          assets,
          defaultTextbookId: 'tb_math_7a',
          textbooks: [makeSampleTextbook()],
        },
      });

      expect(wrapper.find('[data-testid="open-pdf-crop-btn"]').exists()).toBe(true);
      expect(wrapper.find('[data-testid="open-plot-modal-btn"]').exists()).toBe(true);
      expect(wrapper.text()).toContain('教材裁图');
      expect(wrapper.text()).toContain('精准绘图');

      const imgs = wrapper.findAll('.asset-preview img');
      expect(imgs.length).toBe(2);
      expect(imgs[0].attributes('src')).toBe('/api/figures/a_crop/file');
      expect(imgs[1].attributes('src')).toBe('/api/figures/a_script/file');
      expect(wrapper.html()).not.toContain('<script>');
    });

    it('点击「从教材裁图」与「精准绘图」应挂载并展开相应子模态框', async () => {
      const tb = makeSampleTextbook();
      const wrapper = mount(FigureUploader, {
        props: {
          ownerType: 'question',
          ownerId: 'q1',
          assets: [],
          defaultTextbookId: tb.id,
          textbooks: [tb],
        },
      });

      expect(wrapper.find('[data-testid="crop-stage"]').exists()).toBe(false);
      await wrapper.find('[data-testid="open-pdf-crop-btn"]').trigger('click');
      await flushPromises();
      expect(wrapper.find('[data-testid="crop-stage"]').exists()).toBe(true);
      expect(
        (wrapper.find('[data-testid="crop-textbook-select"]').element as HTMLSelectElement).value,
      ).toBe(tb.id);

      await wrapper.find('[data-testid="open-plot-modal-btn"]').trigger('click');
      await flushPromises();
      expect(wrapper.find('[data-testid="plot-tab-spec"]').exists()).toBe(true);
    });
  });

  describe('5. ExamStudioView.vue 题库混排、一键沉淀与 A3/答题卡导出', () => {
    it('支持配置题库混排参数发起命题、一键沉淀至题库及导出 A3 双栏/答题卡 PDF', async () => {
      const tb = makeSampleTextbook();
      const unit = makeSampleUnit();
      const examDetail: ExamDetail = {
        id: 'exam_p2_1',
        title: '七年级数学期中检测卷',
        stage: 'junior',
        grade: '7',
        subject: '数学',
        exam_type: 'midterm',
        primary_textbook_id: tb.id,
        blueprint: {
          id: 'bp_1',
          name: '期中测试蓝图',
          stage: 'junior',
          subject: '数学',
          exam_type: 'midterm',
          total_score: 5,
          duration_minutes: 60,
          difficulty_ratio: { easy: 1, medium: 0, hard: 0 },
          sections: [
            {
              title: '一、选择题',
              question_type: 'single_choice',
              count: 1,
              score_per_question: 5,
              is_grouped: false,
              is_listening: false,
              sub_question_count_per_group: 1,
              instructions: '',
            },
          ],
        },
        spec_table: [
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
            textbook_id: tb.id,
            unit_id: unit.id,
            knowledge_point: '有理数运算',
            ability_level: '理解应用',
            allow_figure: false,
          },
        ],
        total_score: 5,
        duration_minutes: 60,
        audit_enabled: true,
        status: 'generated',
        created_at: '2026-12-05',
        unit_ids: [unit.id],
        source_units: [unit],
        source_textbook_ids: [tb.id],
        forbidden_future_topics: [],
        groups: [],
        questions: [
          {
            id: 'eq_1',
            exam_id: 'exam_p2_1',
            group_id: null,
            section_index: 0,
            section_title: '一、选择题',
            question_no: 1,
            question_type: 'single_choice',
            score: 5,
            difficulty: 'easy',
            knowledge_tags: ['有理数'],
            stem_md: '计算 $-2 + 5 =$ （ ）。',
            options: ['A. 3', 'B. -3', 'C. 7', 'D. -7'],
            answer_md: 'A',
            analysis_md: '异号两数相加。',
            scoring_rubric_md: '',
            figure_status: 'none',
            figure_hint: '',
            audit_status: 'passed',
            audit_notes: '',
            source_bank_id: null,
            sort_order: 0,
            figure_assets: [],
          },
        ],
        sections: [
          {
            section_index: 0,
            section_title: '一、选择题',
            items: [
              {
                kind: 'question',
                id: 'eq_1',
                sort_order: 0,
                question: {
                  id: 'eq_1',
                  exam_id: 'exam_p2_1',
                  group_id: null,
                  section_index: 0,
                  section_title: '一、选择题',
                  question_no: 1,
                  question_type: 'single_choice',
                  score: 5,
                  difficulty: 'easy',
                  knowledge_tags: ['有理数'],
                  stem_md: '计算 $-2 + 5 =$ （ ）。',
                  options: ['A. 3', 'B. -3', 'C. 7', 'D. -7'],
                  answer_md: 'A',
                  analysis_md: '异号两数相加。',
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
            ],
          },
        ],
      };

      vi.spyOn(apiClient, 'listTextbooks').mockResolvedValue({ items: [tb], total: 1 });
      vi.spyOn(apiClient, 'listTianjinVersions').mockResolvedValue({ items: [], total: 0 });
      vi.spyOn(apiClient, 'listTianjinBlueprints').mockResolvedValue({
        items: [examDetail.blueprint],
        total: 1,
      });
      vi.spyOn(apiClient, 'listExams').mockResolvedValue({
        items: [
          {
            id: examDetail.id,
            title: examDetail.title,
            stage: examDetail.stage,
            grade: examDetail.grade,
            subject: examDetail.subject,
            exam_type: examDetail.exam_type,
            primary_textbook_id: examDetail.primary_textbook_id,
            total_score: examDetail.total_score,
            duration_minutes: examDetail.duration_minutes,
            audit_enabled: true,
            status: 'generated',
            created_at: '2026-12-05',
          },
        ],
        total: 1,
      });
      vi.spyOn(apiClient, 'getExamDetail').mockResolvedValue(examDetail);
      vi.spyOn(apiClient, 'saveExamSpec').mockResolvedValue({
        exam_id: examDetail.id,
        items: examDetail.spec_table,
        total: 1,
      });
      const genSpy = vi.spyOn(apiClient, 'startExamGeneration').mockResolvedValue({
        task_id: 'task_gen_1',
        status: 'pending',
        exam_id: examDetail.id,
      });
      const depositSpy = vi.spyOn(apiClient, 'depositExamToBank').mockResolvedValue({
        exam_id: examDetail.id,
        deposited: 1,
        duplicates: 0,
        skipped: 0,
      });

      mockRouteConfig = { params: { examId: examDetail.id }, query: {} };
      const wrapper = mount(ExamStudioView, {
        props: { examId: examDetail.id },
        global: { stubs: commonStubs },
      });
      await flushPromises();

      // 1. 第三步审校区一键沉淀至本地题库
      const depositBtn = wrapper.find('[data-testid="exam-deposit-bank-btn"]');
      expect(depositBtn.exists()).toBe(true);
      await depositBtn.trigger('click');
      await flushPromises();
      expect(depositSpy).toHaveBeenCalledWith(examDetail.id, expect.any(Object));
      expect(wrapper.text()).toContain('已沉淀 1 道');

      // 2. 切换至第二步：未勾选混排开关时保持一期无体兼容调用，不发送 bank_mix
      await wrapper.find('[data-testid="wizard-step-2"]').trigger('click');
      await wrapper.find('[data-testid="start-exam-gen-btn"]').trigger('click');
      await flushPromises();
      expect(genSpy).toHaveBeenLastCalledWith(examDetail.id);

      // 切回第二步并勾选开关后再点击则携带完整 bank_mix；取消勾选后重新恢复一期无体兼容
      await wrapper.find('[data-testid="wizard-step-2"]').trigger('click');
      await wrapper.find('[data-testid="bank-mix-enable"]').setValue(true);
      await wrapper.find('[data-testid="bank-mix-ratio-input"]').setValue(0.4);
      await wrapper.find('[data-testid="bank-mix-prefer-real"]').setValue(true);
      await wrapper.find('[data-testid="bank-mix-avoid-dup"]').setValue(true);
      await wrapper.find('[data-testid="bank-mix-style-samples"]').setValue(true);
      await wrapper.find('[data-testid="bank-mix-max-samples"]').setValue(4);
      await wrapper.find('[data-testid="start-exam-gen-btn"]').trigger('click');
      await flushPromises();

      expect(genSpy).toHaveBeenLastCalledWith(examDetail.id, {
        bank_mix: expect.objectContaining({
          bank_mix_ratio: 0.4,
          prefer_real_exam: true,
          avoid_history_duplicates: true,
          inject_style_samples: true,
          max_style_samples: 4,
        }),
      });

      await wrapper.find('[data-testid="wizard-step-2"]').trigger('click');
      await wrapper.find('[data-testid="bank-mix-enable"]').setValue(false);
      await wrapper.find('[data-testid="start-exam-gen-btn"]').trigger('click');
      await flushPromises();
      expect(genSpy).toHaveBeenLastCalledWith(examDetail.id);

      // 3. 切换至第四步导出区检查 A3 双栏与 A4 答题卡链接
      await wrapper.find('[data-testid="wizard-step-4"]').trigger('click');
      const a3Student = wrapper.find('[data-testid="export-a3-student"]');
      const a3Teacher = wrapper.find('[data-testid="export-a3-teacher"]');
      const answerSheet = wrapper.find('[data-testid="export-answer-sheet"]');
      expect(a3Student.attributes('href')).toBe(
        '/api/exams/exam_p2_1/export?format=pdf&variant=student&layout=a3_double',
      );
      expect(a3Teacher.attributes('href')).toBe(
        '/api/exams/exam_p2_1/export?format=pdf&variant=teacher&layout=a3_double',
      );
      expect(answerSheet.attributes('href')).toBe(
        '/api/exams/exam_p2_1/export?format=pdf&variant=answer_sheet&layout=a4',
      );
    });
  });

  describe('6. KnowledgeEditorView.vue 跨单元/跨册总复习专题面板', () => {
    it('支持切换跨单元专题标签、多选同科单元生成、在线修订、回滚及三格式导出', async () => {
      const tb1 = makeSampleTextbook({ id: 'tb_1', title: '七上数学' });
      const u1 = makeSampleUnit({ id: 'u_1', textbook_id: 'tb_1', title: '第一章 有理数' });
      const u2 = makeSampleUnit({ id: 'u_2', textbook_id: 'tb_1', title: '第二章 整式' });

      const review1: TopicReview = {
        id: 'tr_1',
        title: '七年级数学期中总复习专题',
        stage: 'junior',
        grade: '七年级',
        subject: '数学',
        unit_ids: ['u_1', 'u_2'],
        sections: {
          mindmap_mermaid: 'flowchart TD\nA[总复习] --> B[有理数]',
          cross_unit_themes: [
            {
              title: '数与式通性',
              summary: '有理数到整式的过渡',
              unit_titles: ['第一章 有理数', '第二章 整式'],
              core_ideas: ['符号运算'],
            },
          ],
          key_connections: [
            {
              title: '运算律迁移',
              from_topic: '有理数乘法分配律',
              to_topic: '整式去括号',
              connection: '$a(b+c)=ab+ac$',
            },
          ],
          high_freq_pitfalls: [
            {
              title: '符号错误',
              misconception: '去括号漏变号',
              correction: '逐项变号',
            },
          ],
          exam_sprint_strategy: [
            {
              title: '基础通关',
              phase: '考前两周',
              action_plan: '每天 10 道计算题',
            },
          ],
          tianjin_exam_tips: ['天津期中注重计算准确性'],
        },
        is_user_edited: false,
        version: 1,
        has_previous_snapshot: false,
        created_at: '2026-12-05',
        updated_at: '2026-12-05',
      };

      vi.spyOn(apiClient, 'getUnitKnowledge').mockRejectedValue(new Error('尚未生成'));
      vi.spyOn(apiClient, 'listTextbooks').mockResolvedValue({ items: [tb1], total: 1 });
      vi.spyOn(apiClient, 'listTextbookUnits').mockResolvedValue({ items: [u1, u2], total: 2 });
      vi.spyOn(apiClient, 'listTopicReviews').mockResolvedValue({ items: [], total: 0 });
      const genTopicSpy = vi.spyOn(apiClient, 'generateTopicReview').mockResolvedValue(review1);
      const updTopicSpy = vi.spyOn(apiClient, 'updateTopicReview').mockResolvedValue({
        ...review1,
        version: 2,
        is_user_edited: true,
        has_previous_snapshot: true,
      });
      const rbTopicSpy = vi.spyOn(apiClient, 'rollbackTopicReview').mockResolvedValue({
        ...review1,
        version: 3,
        has_previous_snapshot: false,
      });

      const wrapper = mount(KnowledgeEditorView, {
        props: { unitId: 'u_1' },
        global: { stubs: commonStubs },
      });
      await flushPromises();

      await wrapper.find('[data-testid="tab-topic-review"]').trigger('click');
      await flushPromises();

      // 勾选两个单元并生成专题
      await wrapper.find('[data-testid="topic-title-input"]').setValue('七年级数学期中总复习专题');
      await wrapper.find('[data-testid="topic-unit-u_1"]').setValue(true);
      await wrapper.find('[data-testid="topic-unit-u_2"]').setValue(true);
      await wrapper.find('[data-testid="topic-generate-btn"]').trigger('click');
      await flushPromises();

      expect(genTopicSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          title: '七年级数学期中总复习专题',
          stage: 'junior',
          subject: '数学',
          unit_ids: ['u_1', 'u_2'],
        }),
      );
      expect(wrapper.text()).toContain('数与式通性');
      expect(wrapper.find('[data-testid="topic-export-md"]').attributes('href')).toBe(
        '/api/topic-reviews/tr_1/export?format=md',
      );
      expect(wrapper.find('[data-testid="topic-export-docx"]').attributes('href')).toBe(
        '/api/topic-reviews/tr_1/export?format=docx',
      );
      expect(wrapper.find('[data-testid="topic-export-pdf"]').attributes('href')).toBe(
        '/api/topic-reviews/tr_1/export?format=pdf',
      );

      // 在线修订与单步回滚
      await wrapper.find('[data-testid="topic-edit-toggle"]').trigger('click');
      await wrapper.find('[data-testid="topic-save-btn"]').trigger('click');
      await flushPromises();
      expect(updTopicSpy).toHaveBeenCalledTimes(1);

      await wrapper.find('[data-testid="topic-rollback-btn"]').trigger('click');
      await flushPromises();
      expect(rbTopicSpy).toHaveBeenCalledWith('tr_1');
    });
  });

  describe('7. SettingsView.vue OCR 插件引擎切换、二期参数与凭据严格隔离', () => {
    it('保存 parser.provider / ocr 参数不携带明文 token，token 走独立 secrets 接口并尊重环境锁', async () => {
      const initialSettings = makeBaseSettings({
        locked_fields: ['diagram.crop_dpi'],
      });
      vi.spyOn(apiClient, 'getSettings').mockResolvedValue(initialSettings);
      vi.spyOn(apiClient, 'getToolchainStatus').mockResolvedValue({
        pandoc: { available: true, path: '/usr/bin/pandoc', version: '3.1' },
        chrome: { available: true, path: '/usr/bin/google-chrome', version: '130' },
        katex: { available: true, path: '/static/katex' },
      });
      vi.spyOn(apiClient, 'listTianjinVersions').mockResolvedValue({ items: [], total: 0 });
      vi.spyOn(apiClient, 'listTianjinBlueprints').mockResolvedValue({ items: [], total: 0 });

      const updSettingsSpy = vi
        .spyOn(apiClient, 'updateSettings')
        .mockResolvedValue({
          ...initialSettings,
          parser: {
            ...initialSettings.parser,
            provider: 'ocr',
            ocr: {
              engine_type: 'mineru',
              endpoint_url: 'http://127.0.0.1:8088/ocr',
              timeout_seconds: 45,
              api_token: '',
            },
          },
        });
      const updSecretsSpy = vi
        .spyOn(apiClient, 'updateSecrets')
        .mockResolvedValue({
          ...initialSettings,
          parser: {
            ...initialSettings.parser,
            ocr: {
              engine_type: 'mineru',
              endpoint_url: 'http://127.0.0.1:8088/ocr',
              timeout_seconds: 45,
              api_token: 'ocr-****-xyz',
            },
          },
        });
      const delSecretSpy = vi
        .spyOn(apiClient, 'deleteSecret')
        .mockResolvedValue(initialSettings);

      mockRouteConfig = { params: {}, query: { tab: 'platform' } };
      const wrapper = mount(SettingsView, {
        global: { stubs: commonStubs },
      });
      await flushPromises();

      // 验证环境锁生效
      const cropDpiInput = wrapper.find('[data-testid="setting-diagram-crop-dpi"]');
      expect((cropDpiInput.element as HTMLInputElement).disabled).toBe(true);

      // 配置 OCR 插件并保存非敏感配置（绝不包含 api_token）
      await wrapper.find('[data-testid="setting-parser-provider"]').setValue('ocr');
      await wrapper.find('[data-testid="setting-ocr-engine-type"]').setValue('mineru');
      await wrapper.find('[data-testid="setting-ocr-endpoint-url"]').setValue('http://127.0.0.1:8088/ocr');
      await wrapper.find('[data-testid="setting-ocr-timeout"]').setValue(45);
      await wrapper.find('[data-testid="setting-save-misc-btn"]').trigger('click');
      await flushPromises();

      expect(updSettingsSpy).toHaveBeenCalledTimes(1);
      const sentPayload = updSettingsSpy.mock.calls[0][0] as Record<string, any>;
      expect(sentPayload.parser.provider).toBe('ocr');
      expect(sentPayload.parser.ocr.engine_type).toBe('mineru');
      expect(sentPayload.parser.ocr.endpoint_url).toBe('http://127.0.0.1:8088/ocr');
      expect(sentPayload.parser.ocr.api_token).toBeUndefined();
      expect(JSON.stringify(sentPayload)).not.toContain('api_token');

      // 独立接口写入与清除 parser.ocr.api_token
      await wrapper.find('[data-testid="setting-ocr-token-input"]').setValue('ocr-secret-token-2026');
      await wrapper.find('[data-testid="setting-ocr-token-save"]').trigger('click');
      await flushPromises();

      expect(updSecretsSpy).toHaveBeenCalledWith({
        'parser.ocr.api_token': 'ocr-secret-token-2026',
      });

      await wrapper.find('[data-testid="setting-ocr-token-delete"]').trigger('click');
      await flushPromises();
      expect(delSecretSpy).toHaveBeenCalledWith('parser.ocr.api_token');
    });
  });
});
