<template>
  <div v-if="open" class="le-modal-mask" @click.self="emit('close')">
    <div class="le-modal plot-modal">
      <div class="modal-head">
        <h3>受限沙箱精准学科绘图</h3>
        <button type="button" class="close-btn" aria-label="关闭" @click="emit('close')">×</button>
      </div>

      <div class="mode-tabs">
        <button
          type="button"
          class="le-btn le-btn-sm"
          :class="{ 'le-btn-primary': activeMode === 'spec' }"
          data-testid="plot-tab-spec"
          @click="activeMode = 'spec'"
        >
          声明式精准绘图
        </button>
        <button
          type="button"
          class="le-btn le-btn-sm"
          :class="{ 'le-btn-primary': activeMode === 'script' }"
          data-testid="plot-tab-script"
          @click="activeMode = 'script'"
        >
          受控脚本绘图（Matplotlib）
        </button>
      </div>

      <div v-if="errorMsg" class="le-alert le-alert-danger" data-testid="plot-error-alert">
        {{ errorMsg }}
      </div>

      <!-- ==================== 模式 1：声明式精准绘图 ==================== -->
      <div v-if="activeMode === 'spec'" class="spec-panel">
        <div class="sub-tabs">
          <button
            type="button"
            class="tab-chip"
            :class="{ active: specKind === 'function' }"
            data-testid="plot-kind-function"
            @click="specKind = 'function'"
          >
            函数图像
          </button>
          <button
            type="button"
            class="tab-chip"
            :class="{ active: specKind === 'stat' }"
            data-testid="plot-kind-stat"
            @click="specKind = 'stat'"
          >
            统计图表
          </button>
          <button
            type="button"
            class="tab-chip"
            :class="{ active: specKind === 'geometry' }"
            data-testid="plot-kind-geometry"
            @click="specKind = 'geometry'"
          >
            平面几何
          </button>
        </div>

        <!-- 1.1 函数图像 -->
        <div v-if="specKind === 'function'" class="spec-form">
          <div class="le-grid-3 mb-10">
            <div class="le-field">
              <label class="le-field-label">图标题</label>
              <input v-model="fnForm.title" class="le-input" placeholder="如：y = sin(x)" />
            </div>
            <div class="le-field">
              <label class="le-field-label">横轴下限 x_min</label>
              <input v-model.number="fnForm.x_min" type="number" step="0.5" class="le-input" />
            </div>
            <div class="le-field">
              <label class="le-field-label">横轴上限 x_max</label>
              <input v-model.number="fnForm.x_max" type="number" step="0.5" class="le-input" />
            </div>
            <div class="le-field">
              <label class="le-field-label">纵轴下限 y_min（留空自适应）</label>
              <input v-model="fnForm.y_min_text" class="le-input" placeholder="可选" />
            </div>
            <div class="le-field">
              <label class="le-field-label">纵轴上限 y_max（留空自适应）</label>
              <input v-model="fnForm.y_max_text" class="le-input" placeholder="可选" />
            </div>
            <div class="le-field">
              <label class="le-field-label">网格线显示</label>
              <label class="switch-inline">
                <input v-model="fnForm.grid" type="checkbox" />
                <span>显示坐标网格线</span>
              </label>
            </div>
          </div>

          <div class="sub-block">
            <div class="sub-block-head">
              <strong>函数曲线列表（支持 + - * / ** sin cos tan sqrt abs log exp 及常量 pi e）</strong>
              <button type="button" class="le-btn le-btn-sm" @click="addCurve">+ 新增曲线</button>
            </div>
            <div v-for="(curve, idx) in fnForm.curves" :key="idx" class="curve-row">
              <input
                v-model="curve.expr"
                class="le-input expr-input"
                placeholder="表达式如 x**2 - 1 或 sin(x)"
                :data-testid="`plot-fn-expr-${idx}`"
              />
              <input v-model="curve.label" class="le-input label-input" placeholder="图例标签（可选）" />
              <input v-model="curve.color" type="color" class="color-picker" title="曲线颜色" />
              <button
                type="button"
                class="le-btn le-btn-danger le-btn-sm"
                :disabled="fnForm.curves.length <= 1"
                @click="fnForm.curves.splice(idx, 1)"
              >
                删
              </button>
            </div>
          </div>

          <div class="sub-block">
            <div class="sub-block-head">
              <strong>关键点标注（可选）</strong>
              <button type="button" class="le-btn le-btn-sm" @click="addFnPoint">+ 新增标注点</button>
            </div>
            <div v-for="(pt, idx) in fnForm.points" :key="idx" class="curve-row">
              <input v-model.number="pt.x" type="number" step="0.5" class="le-input num-xs" placeholder="x" />
              <input v-model.number="pt.y" type="number" step="0.5" class="le-input num-xs" placeholder="y" />
              <input v-model="pt.label" class="le-input label-input" placeholder="点标注如 P(1,0)" />
              <button type="button" class="le-btn le-btn-danger le-btn-sm" @click="fnForm.points.splice(idx, 1)">
                删
              </button>
            </div>
          </div>
        </div>

        <!-- 1.2 统计图表 -->
        <div v-else-if="specKind === 'stat'" class="spec-form">
          <div class="le-grid-2 mb-10">
            <div class="le-field">
              <label class="le-field-label">统计图类型</label>
              <select v-model="statForm.chart_type" class="le-select" data-testid="plot-stat-type">
                <option value="bar">柱状图 (bar)</option>
                <option value="line">折线图 (line)</option>
                <option value="pie">饼图 (pie)</option>
                <option value="hist">频率分布直方图 (hist)</option>
              </select>
            </div>
            <div class="le-field">
              <label class="le-field-label">图表标题</label>
              <input v-model="statForm.title" class="le-input" placeholder="如：某班数学成绩分布" />
            </div>
            <div class="le-field">
              <label class="le-field-label">类别标签（英文或中文逗号分隔）</label>
              <input
                v-model="statForm.labelsText"
                class="le-input"
                placeholder="例如：优秀,良好,及格,待提高"
                data-testid="plot-stat-labels"
              />
            </div>
            <div class="le-field">
              <label class="le-field-label">统计数值（逗号分隔数字）</label>
              <input
                v-model="statForm.valuesText"
                class="le-input"
                placeholder="例如：15,20,10,5"
                data-testid="plot-stat-values"
              />
            </div>
            <div class="le-field">
              <label class="le-field-label">横轴名称</label>
              <input v-model="statForm.x_label" class="le-input" placeholder="可选" />
            </div>
            <div class="le-field">
              <label class="le-field-label">纵轴名称</label>
              <input v-model="statForm.y_label" class="le-input" placeholder="可选" />
            </div>
          </div>
        </div>

        <!-- 1.3 平面几何 -->
        <div v-else class="spec-form">
          <div class="le-grid-2 mb-10">
            <div class="le-field">
              <label class="le-field-label">几何图标题</label>
              <input v-model="geoForm.title" class="le-input" placeholder="如：△ABC 几何示意图" />
            </div>
            <div class="le-field">
              <label class="le-field-label">坐标轴显示</label>
              <label class="switch-inline">
                <input v-model="geoForm.show_axes" type="checkbox" />
                <span>显示坐标轴与刻度</span>
              </label>
            </div>
          </div>

          <div class="sub-block">
            <div class="sub-block-head">
              <strong>顶点坐标列表</strong>
              <button type="button" class="le-btn le-btn-sm" @click="addGeoPoint">+ 新增顶点</button>
            </div>
            <div v-for="(pt, idx) in geoForm.points" :key="idx" class="curve-row">
              <input v-model="pt.name" class="le-input num-xs" placeholder="点名如 A" />
              <input v-model.number="pt.x" type="number" step="0.5" class="le-input num-xs" placeholder="x" />
              <input v-model.number="pt.y" type="number" step="0.5" class="le-input num-xs" placeholder="y" />
              <button type="button" class="le-btn le-btn-danger le-btn-sm" @click="geoForm.points.splice(idx, 1)">
                删
              </button>
            </div>
          </div>

          <div class="le-grid-2 mb-10">
            <div class="le-field">
              <label class="le-field-label">线段连接（每段用横杠，逗号分隔，如 A-B, B-C, C-A）</label>
              <input v-model="geoForm.segmentsText" class="le-input" placeholder="A-B, B-C, C-A" />
            </div>
            <div class="le-field">
              <label class="le-field-label">多边形填充（每行一个多边形，顶点逗号分隔）</label>
              <input v-model="geoForm.polygonsText" class="le-input" placeholder="例如：A,B,C" />
            </div>
          </div>

          <div class="sub-block">
            <div class="sub-block-head">
              <strong>圆定义（可选：填写已有顶点名或数值半径）</strong>
              <button type="button" class="le-btn le-btn-sm" @click="addGeoCircle">+ 新增圆</button>
            </div>
            <div v-for="(circle, idx) in geoForm.circles" :key="idx" class="curve-row">
              <input v-model="circle.center" class="le-input label-input" placeholder="圆心顶点名如 O" />
              <input
                v-model.number="circle.radius"
                type="number"
                step="0.5"
                min="0.1"
                class="le-input num-xs"
                placeholder="半径"
              />
              <button type="button" class="le-btn le-btn-danger le-btn-sm" @click="geoForm.circles.splice(idx, 1)">
                删
              </button>
            </div>
          </div>
        </div>
      </div>

      <!-- ==================== 模式 2：受控脚本绘图 ==================== -->
      <div v-else class="script-panel">
        <div class="sandbox-notice">
          受限沙箱说明：仅允许通过白名单导入 <code>import numpy as np</code> 与
          <code>import matplotlib.pyplot as plt</code>，严禁使用系统调用、网络或文件读写，违规脚本将被安全拦截。
        </div>
        <div class="script-toolbar">
          <button
            type="button"
            class="le-btn le-btn-sm"
            data-testid="plot-reset-example-btn"
            @click="resetSafeScriptExample"
          >
            恢复安全示例脚本
          </button>
        </div>
        <textarea
          v-model="scriptCode"
          rows="10"
          class="le-textarea mono"
          data-testid="plot-script-textarea"
          placeholder="请输入安全的 Matplotlib 绘图脚本..."
        ></textarea>
      </div>

      <!-- 公共输出设置 -->
      <div class="output-row">
        <div class="le-field fmt-field">
          <label class="le-field-label">输出格式</label>
          <select v-model="outputFormat" class="le-select" data-testid="plot-format-select">
            <option value="svg">矢量 SVG（推荐，自动安全消毒）</option>
            <option value="png">高清位图 PNG</option>
          </select>
        </div>
        <div class="le-field cap-field">
          <label class="le-field-label">配图图注</label>
          <input
            v-model="caption"
            class="le-input"
            placeholder="例如：图2 二次函数图像"
            data-testid="plot-caption-input"
          />
        </div>
        <div class="le-field wid-field">
          <label class="le-field-label">宽占比 (%)</label>
          <input
            v-model.number="widthPercent"
            type="number"
            min="10"
            max="100"
            class="le-input"
            data-testid="plot-width-input"
          />
        </div>
      </div>

      <div class="modal-footer">
        <button type="button" class="le-btn" @click="emit('close')">取消</button>
        <button
          type="button"
          class="le-btn le-btn-primary"
          :disabled="busy"
          data-testid="plot-submit-btn"
          @click="submitPlot"
        >
          {{ busy ? '正在沙箱绘图...' : '生成并绑定配图' }}
        </button>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { reactive, ref, watch } from 'vue';
import {
  apiClient,
  type FigureAsset,
  type FigureOwnerType,
  type PlotSpec,
} from '@/api/client';
import { normalizeOptionalNumber } from '@/utils/number';

const SAFE_SCRIPT_EXAMPLE = [
  'import numpy as np',
  'import matplotlib.pyplot as plt',
  '',
  'fig, ax = plt.subplots(figsize=(6, 4))',
  'x = np.linspace(-3, 3, 200)',
  "ax.plot(x, x**2 - 1, color='#2563eb', label='y = x^2 - 1')",
  "ax.axhline(0, color='#64748b', linewidth=0.8)",
  "ax.axvline(0, color='#64748b', linewidth=0.8)",
  "ax.grid(True, linestyle='--', alpha=0.45)",
  'ax.legend()',
  "ax.set_title('二次函数图像')",
].join('\n');

const props = defineProps<{
  open: boolean;
  ownerType: FigureOwnerType;
  ownerId: string;
}>();

const emit = defineEmits<{
  (e: 'close'): void;
  (e: 'uploaded', asset: FigureAsset): void;
}>();

const activeMode = ref<'spec' | 'script'>('spec');
const specKind = ref<'function' | 'stat' | 'geometry'>('function');
const outputFormat = ref<'svg' | 'png'>('svg');
const caption = ref('');
const widthPercent = ref(65);
const busy = ref(false);
const errorMsg = ref('');

const fnForm = reactive({
  title: '函数图像',
  x_min: -5,
  x_max: 5,
  y_min_text: '',
  y_max_text: '',
  grid: true,
  curves: [{ expr: 'x**2 - 2', label: 'y = x^2 - 2', color: '#2563eb' }],
  points: [] as Array<{ x: number; y: number; label: string }>,
});

const statForm = reactive({
  chart_type: 'bar' as 'bar' | 'line' | 'pie' | 'hist',
  title: '统计分布图',
  labelsText: 'A组,B组,C组',
  valuesText: '12,18,10',
  x_label: '类别',
  y_label: '频数',
});

const geoForm = reactive({
  title: '平面几何图形',
  show_axes: true,
  points: [
    { name: 'A', x: 0, y: 0 },
    { name: 'B', x: 4, y: 0 },
    { name: 'C', x: 1.5, y: 3 },
  ],
  segmentsText: 'A-B, B-C, C-A',
  polygonsText: 'A,B,C',
  circles: [] as Array<{ center: string; radius: number }>,
});

const scriptCode = ref(SAFE_SCRIPT_EXAMPLE);

watch(
  () => props.open,
  (isOpen) => {
    if (isOpen) {
      errorMsg.value = '';
    }
  },
);

function addCurve() {
  fnForm.curves.push({ expr: '2*x + 1', label: '', color: '#059669' });
}

function addFnPoint() {
  fnForm.points.push({ x: 0, y: 0, label: 'O' });
}

function addGeoPoint() {
  geoForm.points.push({ name: 'P', x: 2, y: 1 });
}

function addGeoCircle() {
  geoForm.circles.push({ center: geoForm.points[0]?.name || 'A', radius: 1.5 });
}

function resetSafeScriptExample() {
  scriptCode.value = SAFE_SCRIPT_EXAMPLE;
  errorMsg.value = '';
}

function buildDeclarativeSpec(): PlotSpec {
  if (specKind.value === 'function') {
    const curves = fnForm.curves
      .filter((c) => c.expr.trim().length > 0)
      .map((c) => ({
        expr: c.expr.trim(),
        label: c.label.trim(),
        color: c.color || '#2563eb',
      }));
    if (curves.length === 0) {
      throw new Error('请至少提供一条有效函数表达式');
    }
    return {
      kind: 'function',
      title: fnForm.title.trim(),
      x_min: Number(fnForm.x_min),
      x_max: Number(fnForm.x_max),
      y_min: normalizeOptionalNumber(fnForm.y_min_text),
      y_max: normalizeOptionalNumber(fnForm.y_max_text),
      curves,
      points: fnForm.points.map((pt) => ({
        x: Number(pt.x),
        y: Number(pt.y),
        label: pt.label.trim(),
      })),
      grid: fnForm.grid,
    };
  }

  if (specKind.value === 'stat') {
    const labels = statForm.labelsText
      .split(/[,，]/)
      .map((s) => s.trim())
      .filter(Boolean);
    const values = statForm.valuesText
      .split(/[,，]/)
      .map((s) => s.trim())
      .filter(Boolean)
      .map((s) => Number(s))
      .filter((n) => Number.isFinite(n));
    if (values.length === 0) {
      throw new Error('请填写至少一个有效的统计数值');
    }
    return {
      kind: 'stat',
      chart_type: statForm.chart_type,
      title: statForm.title.trim(),
      labels,
      values,
      x_label: statForm.x_label.trim(),
      y_label: statForm.y_label.trim(),
    };
  }

  const points: Record<string, [number, number]> = {};
  for (const pt of geoForm.points) {
    const key = pt.name.trim();
    if (key) {
      points[key] = [Number(pt.x) || 0, Number(pt.y) || 0];
    }
  }
  const segments: Array<[string, string]> = geoForm.segmentsText
    .split(/[,，;\n]+/)
    .map((item) => item.trim())
    .filter(Boolean)
    .map((pair) => pair.split(/[-—–]+/).map((p) => p.trim()))
    .filter((parts) => parts.length === 2 && parts[0] && parts[1])
    .map((parts) => [parts[0], parts[1]]);

  const polygons: string[][] = geoForm.polygonsText
    .split('\n')
    .map((line) =>
      line
        .split(/[,，]+/)
        .map((p) => p.trim())
        .filter(Boolean),
    )
    .filter((poly) => poly.length >= 3);

  const circles = geoForm.circles
    .filter((c) => c.center.trim() && Number(c.radius) > 0)
    .map((c) => ({ center: c.center.trim(), radius: Number(c.radius) }));

  return {
    kind: 'geometry',
    title: geoForm.title.trim(),
    points,
    segments,
    polygons,
    circles,
    show_axes: geoForm.show_axes,
  };
}

async function submitPlot() {
  errorMsg.value = '';
  busy.value = true;
  const safeWidth = Math.min(100, Math.max(10, Math.round(Number(widthPercent.value) || 65)));

  try {
    let asset: FigureAsset;
    if (activeMode.value === 'spec') {
      const spec = buildDeclarativeSpec();
      asset = await apiClient.plotFigureFromSpec({
        owner_type: props.ownerType,
        owner_id: props.ownerId,
        output_format: outputFormat.value,
        caption: caption.value.trim(),
        width_percent: safeWidth,
        spec,
      });
    } else {
      if (!scriptCode.value.trim()) {
        throw new Error('绘图脚本内容不能为空');
      }
      asset = await apiClient.plotFigureFromScript({
        owner_type: props.ownerType,
        owner_id: props.ownerId,
        output_format: outputFormat.value,
        caption: caption.value.trim(),
        width_percent: safeWidth,
        script: scriptCode.value,
      });
    }
    caption.value = '';
    emit('uploaded', asset);
    emit('close');
  } catch (err) {
    errorMsg.value = err instanceof Error ? err.message : '精准绘图失败';
  } finally {
    busy.value = false;
  }
}
</script>

<style scoped>
.plot-modal {
  width: min(820px, 96vw);
}
.modal-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 12px;
}
.modal-head h3 {
  margin: 0;
  font-size: 17px;
}
.close-btn {
  border: none;
  background: transparent;
  font-size: 22px;
  line-height: 1;
  color: #64748b;
  cursor: pointer;
}
.mode-tabs {
  display: flex;
  gap: 8px;
  margin-bottom: 12px;
  padding-bottom: 10px;
  border-bottom: 1px solid #e2e8f0;
}
.sub-tabs {
  display: flex;
  gap: 6px;
  margin-bottom: 12px;
}
.tab-chip {
  padding: 5px 12px;
  border: 1px solid #cbd5e1;
  border-radius: 999px;
  background: #ffffff;
  font-size: 12px;
  cursor: pointer;
}
.tab-chip.active {
  background: #eff6ff;
  border-color: #2563eb;
  color: #1d4ed8;
  font-weight: 600;
}
.mb-10 {
  margin-bottom: 10px;
}
.switch-inline {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  padding-top: 6px;
}
.sub-block {
  border: 1px solid #e2e8f0;
  border-radius: 8px;
  padding: 10px 12px;
  background: #f8fafc;
  margin-bottom: 10px;
}
.sub-block-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  margin-bottom: 8px;
  font-size: 12px;
}
.curve-row {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
  margin-bottom: 6px;
}
.expr-input {
  flex: 2;
  min-width: 180px;
}
.label-input {
  flex: 1;
  min-width: 130px;
}
.num-xs {
  width: 82px;
}
.color-picker {
  width: 36px;
  height: 30px;
  padding: 2px;
  border: 1px solid #cbd5e1;
  border-radius: 4px;
  background: #ffffff;
}
.sandbox-notice {
  background: #eff6ff;
  border: 1px solid #bfdbfe;
  border-radius: 6px;
  padding: 8px 10px;
  font-size: 12px;
  color: #1e40af;
  margin-bottom: 8px;
}
.script-toolbar {
  display: flex;
  justify-content: flex-end;
  margin-bottom: 6px;
}
.mono {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 12px;
}
.output-row {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  margin: 12px 0;
  padding-top: 10px;
  border-top: 1px solid #e2e8f0;
}
.fmt-field {
  width: 220px;
}
.cap-field {
  flex: 1;
  min-width: 200px;
}
.wid-field {
  width: 110px;
}
.modal-footer {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
}
</style>
