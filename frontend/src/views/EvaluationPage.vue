<script setup lang="ts">
/**
 * 评测中心 Studio（Page 17）：
 * - Tab 1「跑批与分析」：紧凑顶部命令条 + 在跑进度横幅 + 首屏直见的跑批历史表 + 勾选双 Run 并排对比面板
 * - Tab 2「数据集管理」：评测集注册表 + 导入自定义评测集 + 低分反馈草稿导出
 * - Tab 3「语义旁证 (LLM)」：LLM 裁判旁证跑批与历史记录（仅提示、不阻断发布门禁）
 * - 单层全高右侧抽屉（Visualizer | Markdown Report 分段切换），消灭弹窗套弹窗与 11 列截断。
 */
import { computed, onMounted, onUnmounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'

import EvalCharts from '../components/EvalCharts.vue'
import EvalPipelineTrace from '../components/EvalPipelineTrace.vue'
import InfoHint from '../components/InfoHint.vue'
import PageHeader from '../components/PageHeader.vue'
import RagasCharts from '../components/RagasCharts.vue'
import RagasJudgeBreakdown from '../components/RagasJudgeBreakdown.vue'
import {
  ALL_LADDER_STAGE_VALUES,
  EVAL_LADDER_PRESETS,
  EVAL_LADDER_STAGE_OPTIONS,
  addEvalDatasetQuestion,
  cancelEvalRun,
  compareEvalRuns,
  deleteEvalDatasetQuestion,
  deleteEvalRun,
  estimateEvalRun,
  exportFeedbackDraft,
  fetchEvalDatasetDetail,
  fetchEvalDatasets,
  fetchEvalRun,
  fetchEvalRunCaseDetail,
  fetchEvalRunCases,
  fetchEvalRunReport,
  fetchEvalRuns,
  formatStageSelectionSummary,
  importEvalDataset,
  rerunEvalRunStages,
  resumeEvalRun,
  setEvalRunBaseline,
  sortLadderStages,
  triggerEvalRun,
  updateEvalDatasetQuestion,
  type BudgetEstimate,
  type EvalCaseItem,
  type EvalCompareResult,
  type EvalCrossStageScoreRow,
  type EvalDatasetDetail,
  type EvalDatasetItem,
  type EvalDatasetQuestion,
  type EvalRunItem,
  type StageIntentGateReport,
  type StageResearchMetrics,
  type StageSliceMetrics,
  type StageSummaryDetail,
} from '../services/evalService'
import {
  deleteSideEvidenceRun,
  fetchSideEvidence,
  fetchSideEvidenceCaseDetail,
  fetchSideEvidenceCases,
  fetchSideEvidenceReport,
  fetchSideEvidenceRuns,
  triggerSideEvidence,
  type RagasEndpoint,
  type SideEvidenceCaseResult,
  type SideEvidenceCrossEndpointScoreRow,
  type SideEvidenceEndpointDetail,
  type SideEvidenceRun,
  type SideEvidenceSummary,
} from '../services/sideEvidenceService'
import { fetchModelConfigs } from '../services/consoleModels'
import { errorText } from '../utils/errorText'
import { formatPercent } from '../utils/format'
import { renderMarkdown } from '../utils/markdown'

type StudioTab = 'runs' | 'datasets' | 'side-evidence'
const props = withDefaults(defineProps<{ section?: StudioTab }>(), {
  section: 'runs',
})
const activeTab = computed<StudioTab>(() => props.section)

const pageMeta = computed(() => {
  if (activeTab.value === 'side-evidence') {
    return {
      title: 'RAGAS 语义评测',
      subtitle: '独立复杂题库 + 离线固定参考生成，输出四维端到端语义体检（非阻断发版门禁）。',
    }
  }
  if (activeTab.value === 'datasets') {
    return {
      title: '评测集管理',
      subtitle: '统一管理标准指标题库与 RAGAS 复杂题库，在线增删改题并自动维护版本指纹。',
    }
  }
  return {
    title: '标准指标评测',
    subtitle: '确定性检索阶梯基准（S0–S7 / Suite R）、退步题置顶对比与配对显著性检验。',
  }
})

// ──────────────────────────────────────────────── 通用状态胶囊与格式化

interface StatusPillMeta {
  label: string
  cls: string
}

function statusPillMeta(status: string, partial?: boolean): StatusPillMeta {
  if (status === 'ok' && partial) {
    return { label: '部分完成', cls: 'bg-indexing-bg text-indexing border-indexing-border' }
  }
  switch (status) {
    case 'ok':
      return { label: '已完成', cls: 'bg-ok-bg text-ok border-ok-border' }
    case 'running':
      return { label: '运行中', cls: 'bg-indexing-bg text-indexing border-indexing-border' }
    case 'queued':
      return { label: '排队中', cls: 'bg-queued-bg text-queued border-queued-border' }
    case 'partial':
      return { label: '部分完成', cls: 'bg-indexing-bg text-indexing border-indexing-border' }
    case 'failed':
      return { label: '失败', cls: 'bg-fail-bg text-fail border-fail-border' }
    case 'cancelled':
    case 'canceled':
    case 'aborted':
      return { label: '已中断', cls: 'bg-unknown-bg text-unknown border-unknown-border' }
    default:
      return { label: status || '未知', cls: 'bg-unknown-bg text-unknown border-unknown-border' }
  }
}

function shortStageToken(stage: string): string {
  const m = /^stage(\d+)$/i.exec(stage.trim())
  if (m) return `S${m[1]}`
  if (stage === 'suite_r') return 'Suite R'
  return stage
}

function formatStageSummary(stages: string[] | undefined, runType?: string): string {
  if (runType === 'suite_r' && (!stages || stages.length === 0)) return 'Suite R'
  if (!stages || stages.length === 0) return '—'
  if (stages.length === 1) return shortStageToken(stages[0])
  const nums = stages.map((s) => {
    const m = /^stage(\d+)$/i.exec(s.trim())
    return m ? Number(m[1]) : null
  })
  const allSequential =
    nums.every((n): n is number => n !== null) &&
    nums.every((n, i) => i === 0 || n === nums[i - 1] + 1)
  if (allSequential && nums.length >= 3) {
    return `S${nums[0]}–S${nums[nums.length - 1]} (${nums.length}项)`
  }
  if (stages.length <= 3) {
    return stages.map(shortStageToken).join(', ')
  }
  return `${stages.slice(0, 3).map(shortStageToken).join(', ')} +${stages.length - 3}`
}

function fmtMetric(val: number | null | undefined, digits = 3): string {
  if (val === null || val === undefined || Number.isNaN(val)) return '—'
  return val.toFixed(digits)
}

function fmtDelta(val: number | null | undefined, digits = 4): string {
  if (val === null || val === undefined || Number.isNaN(val)) return '—'
  const sign = val > 0 ? '+' : ''
  return `${sign}${val.toFixed(digits)}`
}

function isLowerBetterMetric(metricKey: string): boolean {
  return /ms|latency|cost|usd|chars|tokens|degraded|false_gap|false_positive|false_refusal|trap|error|unknown|invalid/i.test(
    metricKey,
  )
}

const SLICE_LABELS: Record<string, string> = {
  overall: '全量有效题 (overall)',
  rewrite_target: '查询改写专项 (rewrite_target)',
  decompose_target: '问题分解专项 (decompose_target)',
  sequential_multihop: '多跳补证专项 (sequential_multihop)',
  negative_guard: '负例防御专项 (negative_guard)',
  rerank_target: '重排专项 (rerank_target)',
  table_target: '表格专项 (table_target)',
  section_target: '章节展开专项 (section_target)',
}

function formatSliceLabel(key: string): string {
  return SLICE_LABELS[key] ?? key
}

function deltaBadgeClass(val: number | null | undefined, metricKey: string): string {
  if (val === null || val === undefined || Number.isNaN(val) || Math.abs(val) < 1e-9) {
    return 'bg-unknown-bg text-muted border-line'
  }
  const improved = isLowerBetterMetric(metricKey) ? val < 0 : val > 0
  return improved
    ? 'bg-ok-bg text-ok border-ok-border'
    : 'bg-fail-bg text-fail border-fail-border'
}

function isRunReportAvailable(status: string): boolean {
  return status === 'ok' || status === 'failed' || status === 'partial'
}

function isRunResumable(status: string): boolean {
  return status === 'failed' || status === 'partial' || status === 'cancelled' || status === 'canceled'
}

function isRunActive(status: string): boolean {
  return status === 'running' || status === 'queued'
}

// ──────────────────────────────────────────────── 评测子系统：数据集与阶梯跑批（#231）

const datasets = ref<EvalDatasetItem[]>([])
const datasetsLoading = ref(false)
const datasetsError = ref<string | null>(null)

type EvalRunMode = 'ladder' | 'suite_r'

const selectedDatasetId = ref<string>('')
const evalMode = ref<EvalRunMode>('ladder')
const selectedStages = ref<string[]>([...ALL_LADDER_STAGE_VALUES])
const stagePopoverOpen = ref(false)
const rebuildIndex = ref(false)
const ladderStageOptions = EVAL_LADDER_STAGE_OPTIONS
const ladderPresets = EVAL_LADDER_PRESETS

const stageSelectionLabel = computed(() => formatStageSelectionSummary(selectedStages.value))
const canStartEval = computed(
  () =>
    Boolean(selectedDatasetId.value) &&
    !hasLiveEvalRun.value &&
    (evalMode.value === 'suite_r' || selectedStages.value.length > 0),
)

function toggleLadderStage(stageValue: string): void {
  if (selectedStages.value.includes(stageValue)) {
    selectedStages.value = selectedStages.value.filter((s) => s !== stageValue)
  } else {
    selectedStages.value = sortLadderStages([...selectedStages.value, stageValue])
  }
}

function applyLadderPreset(stages: readonly string[]): void {
  selectedStages.value = sortLadderStages(stages)
}

function clearLadderStages(): void {
  selectedStages.value = []
}

function isPresetActive(stages: readonly string[]): boolean {
  const ordered = sortLadderStages(stages)
  return (
    ordered.length === selectedStages.value.length &&
    ordered.every((s, idx) => selectedStages.value[idx] === s)
  )
}

// 导入自定义评测集弹窗
const importDialogOpen = ref(false)
const importId = ref('')
const importName = ref('')
const importVersion = ref('v1')
const importJsonText = ref('')
const importSubmitting = ref(false)
const importError = ref<string | null>(null)

// 低分反馈导出草稿弹窗
const feedbackDialogOpen = ref(false)
const feedbackMaxScore = ref(2)
const feedbackDays = ref(30)
const feedbackLimit = ref(50)
const feedbackLoading = ref(false)
const feedbackError = ref<string | null>(null)
const feedbackDraftJson = ref<string | null>(null)

// 预算预估确认弹窗
const budgetDialogOpen = ref(false)
const pendingBudget = ref<BudgetEstimate | null>(null)
const runStarting = ref(false)
const runError = ref<string | null>(null)

// 阶梯跑批状态与轮询
const activeRun = ref<EvalRunItem | null>(null)
const evalRuns = ref<EvalRunItem[]>([])
const evalRunsLoading = ref(false)
const evalRunsError = ref<string | null>(null)
let evalRunTimer: ReturnType<typeof setTimeout> | null = null
let evalListTimer: ReturnType<typeof setTimeout> | null = null

const EVAL_RUN_TERMINAL = new Set(['ok', 'failed', 'partial', 'cancelled', 'canceled', 'aborted'])

const hasLiveEvalRun = computed(
  () => activeRun.value !== null && !EVAL_RUN_TERMINAL.has(activeRun.value.status),
)

const activeRunPercentage = computed(() => {
  const prog = activeRun.value?.progress
  if (!prog) return 0
  return Math.min(100, Math.max(0, Math.round((prog.done / Math.max(1, prog.total)) * 100)))
})

function stopEvalRunPolling(): void {
  if (evalRunTimer !== null) {
    clearTimeout(evalRunTimer)
    evalRunTimer = null
  }
  if (evalListTimer !== null) {
    clearTimeout(evalListTimer)
    evalListTimer = null
  }
}

const standardDatasets = computed(() => datasets.value.filter((d) => d.track !== 'ragas'))
const ragasDatasets = computed(() => datasets.value.filter((d) => d.track === 'ragas'))
const selectedRagasDatasetId = ref<string>('ragas-complex-v1')

const RAGAS_ENDPOINT_OPTIONS: ReadonlyArray<{
  value: RagasEndpoint
  label: string
  path: string
  desc: string
}> = [
  { value: 'retrieve', label: '普通检索', path: '/rag/retrieve', desc: '原句混合检索 + 重排（基线）' },
  { value: 'rewrite', label: '改写检索', path: '/rag/rewrite-retrieve', desc: 'LLM 查询改写后检索' },
  { value: 'decompose', label: '拆解检索', path: '/rag/decompose', desc: '单问直查或多子查询并行拆解' },
  { value: 'research', label: '深度研究', path: '/rag/research', desc: '多轮规划 + 覆盖判定 + 定向补证' },
]

const RAGAS_ENDPOINT_ORDER: RagasEndpoint[] = ['retrieve', 'rewrite', 'decompose', 'research']

const RAGAS_ENDPOINT_PRESETS: ReadonlyArray<{ label: string; endpoints: RagasEndpoint[] }> = [
  { label: '全选 4 接口', endpoints: ['retrieve', 'rewrite', 'decompose', 'research'] },
  { label: '基础 2 路', endpoints: ['retrieve', 'rewrite'] },
  { label: '高阶 2 路', endpoints: ['decompose', 'research'] },
]

const RAGAS_ENDPOINT_LABEL_MAP: Record<string, string> = {
  retrieve: '普通检索',
  direct: '普通检索',
  rewrite: '改写检索',
  decompose: '拆解检索',
  research: '深度研究',
}

const RAGAS_TYPE_LABEL_MAP: Record<string, string> = {
  multi_hop: '多跳推理',
  comparison: '横向对比',
  troubleshooting: '故障排查',
  policy: '条款规则',
  integration: '系统集成',
  factual: '事实单点',
  unanswerable: '无解拒答',
}

const RAGAS_METRIC_HINTS = {
  context_precision:
    'Context Precision（上下文精确率）：召回片段中真正支撑标准参考答案的有效片段占比与排序靠前程度，越高说明噪点越少、排序越准。',
  context_recall:
    'Context Recall（上下文召回率）：标准参考答案里的关键事实被召回片段覆盖的比例，越高说明漏召越少。',
  faithfulness:
    'Faithfulness（回答忠实度）：离线固定参考生成的回答中，每一条事实陈述能被召回上下文直接印证的比例，越高说明幻觉越少。',
  answer_relevancy:
    'Answer Relevancy（答案相关性）：离线参考回答与用户原问题的语义切题程度，越高说明回答越紧扣问题核心。',
} as const

const selectedRagasEndpoints = ref<RagasEndpoint[]>(['retrieve', 'rewrite'])
const ragasEndpointPopoverOpen = ref(false)

function toggleRagasEndpoint(ep: RagasEndpoint): void {
  const cur = new Set(selectedRagasEndpoints.value)
  if (cur.has(ep)) {
    if (cur.size <= 1) return
    cur.delete(ep)
  } else {
    cur.add(ep)
  }
  selectedRagasEndpoints.value = RAGAS_ENDPOINT_ORDER.filter((item) => cur.has(item))
}

function applyRagasEndpointPreset(eps: RagasEndpoint[]): void {
  selectedRagasEndpoints.value = [...eps]
}

const RAGAS_ENDPOINT_SHORT_MAP: Record<string, string> = {
  retrieve: '普通',
  rewrite: '改写',
  decompose: '拆解',
  research: '研究',
}

function formatRagasEndpointsLabel(eps: string[] | null | undefined, fallbackVariant?: string | null): string {
  const list =
    eps && eps.length > 0
      ? eps
      : [fallbackVariant === 'direct' ? 'retrieve' : 'rewrite']
  if (list.length === 4) return '全选 4 接口'
  if (list.length === 1) return RAGAS_ENDPOINT_LABEL_MAP[list[0]] ?? list[0]
  return list.map((ep) => RAGAS_ENDPOINT_SHORT_MAP[ep] ?? RAGAS_ENDPOINT_LABEL_MAP[ep] ?? ep).join(' · ')
}

const activeRagasRoute = ref<{
  effective_role: string
  provider: string
  model: string
  config_label: string
} | null>(null)

async function loadActiveRagasRoute(): Promise<void> {
  try {
    const res = await fetchModelConfigs()
    const matched = res.scenes?.find((s) => s.scene === 'ragas_eval')
    if (matched) {
      activeRagasRoute.value = {
        effective_role: matched.effective_role,
        provider: matched.provider,
        model: matched.model,
        config_label: matched.config_label,
      }
    }
  } catch {
    // 路由预览失败不阻断评测页使用
  }
}

function isRagasRunOutdated(run: SideEvidenceRun | null | undefined): boolean {
  if (!run?.dataset_id) return false
  const latest = datasets.value.find((d) => d.id === run.dataset_id)
  if (!latest) return false
  if (latest.dataset_fingerprint && run.dataset_fingerprint) {
    return latest.dataset_fingerprint !== run.dataset_fingerprint
  }
  if (latest.version && run.dataset_version) {
    return latest.version !== run.dataset_version
  }
  return false
}

function latestDatasetFor(datasetId: string | null | undefined): EvalDatasetItem | undefined {
  if (!datasetId) return undefined
  return datasets.value.find((d) => d.id === datasetId)
}

async function loadDatasets(): Promise<void> {
  datasetsLoading.value = true
  try {
    const res = await fetchEvalDatasets()
    datasets.value = res.items
    datasetsError.value = null
    const stdList = res.items.filter((d) => d.track !== 'ragas')
    if (!selectedDatasetId.value && stdList.length > 0) {
      const golden = stdList.find((d) => d.id === 'golden-v1')
      selectedDatasetId.value = golden ? golden.id : stdList[0].id
    }
    const rList = res.items.filter((d) => d.track === 'ragas')
    if (rList.length > 0 && !rList.some((d) => d.id === selectedRagasDatasetId.value)) {
      selectedRagasDatasetId.value = rList[0].id
    }
  } catch (error) {
    datasetsError.value = errorText(error)
  } finally {
    datasetsLoading.value = false
  }
}

async function loadEvalRuns(): Promise<void> {
  if (evalListTimer !== null) {
    clearTimeout(evalListTimer)
    evalListTimer = null
  }
  evalRunsLoading.value = true
  try {
    const items = (await fetchEvalRuns(20)).items
    evalRuns.value = items
    evalRunsError.value = null
    runError.value = null
    // 同步抽屉中正在查看的 Run 最新数据
    if (drawerSource.value === 'eval' && detailRun.value) {
      const updated = items.find((r) => r.id === detailRun.value?.id)
      if (updated) detailRun.value = updated
    }
    const firstActive = items.find((r) => !EVAL_RUN_TERMINAL.has(r.status))
    if (firstActive && activeRun.value === null) {
      activeRun.value = firstActive
      if (evalRunTimer === null) {
        void pollEvalRun(firstActive.id)
      }
    }
    if (firstActive) {
      evalListTimer = setTimeout(() => void loadEvalRuns(), 4000)
    }
  } catch (error) {
    evalRunsError.value = errorText(error)
  } finally {
    evalRunsLoading.value = false
  }
}

async function pollEvalRun(runId: string): Promise<void> {
  try {
    const state = await fetchEvalRun(runId)
    runError.value = null
    if (activeRun.value && activeRun.value.id !== runId) return
    activeRun.value = state
    if (drawerSource.value === 'eval' && detailRun.value?.id === runId) {
      const prevDone = detailRun.value.progress?.done ?? 0
      const nextDone = state.progress?.done ?? 0
      const prevStagesLen = detailRun.value.summary_metrics?.stages_detail?.length ?? 0
      const nextStagesLen = state.summary_metrics?.stages_detail?.length ?? 0
      detailRun.value = state
      if (
        drawerOpen.value &&
        drawerMode.value === 'cases' &&
        (nextDone > prevDone || nextStagesLen > prevStagesLen || EVAL_RUN_TERMINAL.has(state.status))
      ) {
        void loadEvalCasesPage(runId, { silent: true })
      }
    }
    if (EVAL_RUN_TERMINAL.has(state.status)) {
      stopEvalRunPolling()
      void loadEvalRuns()
      return
    }
  } catch (error) {
    runError.value = errorText(error)
    stopEvalRunPolling()
    return
  }
  evalRunTimer = setTimeout(() => void pollEvalRun(runId), 2500)
}

async function handleImportDataset(): Promise<void> {
  if (importSubmitting.value) return
  importError.value = null
  let parsed: Record<string, unknown>
  try {
    parsed = JSON.parse(importJsonText.value)
  } catch {
    importError.value = 'JSON 格式不合法，请检查后重试'
    return
  }
  importSubmitting.value = true
  try {
    const res = await importEvalDataset({
      id: importId.value.trim(),
      name: importName.value.trim(),
      version: importVersion.value.trim() || 'v1',
      payload: parsed,
    })
    importDialogOpen.value = false
    selectedDatasetId.value = res.dataset.id
    await loadDatasets()
  } catch (error) {
    importError.value = errorText(error)
  } finally {
    importSubmitting.value = false
  }
}

async function handleExportFeedback(): Promise<void> {
  if (feedbackLoading.value) return
  feedbackLoading.value = true
  feedbackError.value = null
  try {
    const res = await exportFeedbackDraft({
      max_score: feedbackMaxScore.value,
      days: feedbackDays.value,
      limit: feedbackLimit.value,
    })
    feedbackDraftJson.value = JSON.stringify(res.draft, null, 2)
  } catch (error) {
    feedbackError.value = errorText(error)
  } finally {
    feedbackLoading.value = false
  }
}

async function startEvalWithEstimate(): Promise<void> {
  if (!canStartEval.value || runStarting.value) return
  runError.value = null
  runStarting.value = true
  try {
    const isSuiteR = evalMode.value === 'suite_r'
    const orderedStages = sortLadderStages(selectedStages.value)
    const est = await estimateEvalRun(
      isSuiteR
        ? { dataset_id: selectedDatasetId.value, run_type: 'suite_r' }
        : { dataset_id: selectedDatasetId.value, select: orderedStages },
    )
    if (est.requires_confirmation) {
      pendingBudget.value = est
      budgetDialogOpen.value = true
      return
    }
    await dispatchEvalRun(false)
  } catch (error) {
    runError.value = errorText(error)
  } finally {
    runStarting.value = false
  }
}

async function dispatchEvalRun(confirmBudget: boolean): Promise<void> {
  if (!selectedDatasetId.value) return
  const isSuiteR = evalMode.value === 'suite_r'
  const orderedStages = sortLadderStages(selectedStages.value)
  if (!isSuiteR && orderedStages.length === 0) return
  runStarting.value = true
  runError.value = null
  budgetDialogOpen.value = false
  stopEvalRunPolling()
  try {
    const created = await triggerEvalRun(
      isSuiteR
        ? {
            dataset_id: selectedDatasetId.value,
            run_type: 'suite_r',
            confirm_budget: confirmBudget,
          }
        : {
            dataset_id: selectedDatasetId.value,
            select: orderedStages,
            rebuild: rebuildIndex.value,
            confirm_budget: confirmBudget,
          },
    )
    activeRun.value = created
    void pollEvalRun(created.id)
    void loadEvalRuns()
  } catch (error) {
    runError.value = errorText(error)
  } finally {
    runStarting.value = false
  }
}

// ──────────────────────────────────────────────── 双 Run 对比、基线与报告（#232）

const selectedCompareIds = ref<string[]>([])
const comparePanelOpen = ref(false)
const compareBaseRunId = ref<string>('')
const compareTargetRunId = ref<string>('')
const compareLoading = ref(false)
const compareError = ref<string | null>(null)
const compareResult = ref<EvalCompareResult | null>(null)

const baselineSubmittingId = ref<string | null>(null)
const resumingRunId = ref<string | null>(null)
const cancellingRunId = ref<string | null>(null)
const reportDownloadingId = ref<string | null>(null)

function isCompareChecked(runId: string): boolean {
  return selectedCompareIds.value.includes(runId)
}

function toggleCompareRun(runId: string): void {
  const idx = selectedCompareIds.value.indexOf(runId)
  if (idx >= 0) {
    selectedCompareIds.value = selectedCompareIds.value.filter((id) => id !== runId)
  } else if (selectedCompareIds.value.length < 2) {
    selectedCompareIds.value = [...selectedCompareIds.value, runId]
  } else {
    return
  }

  compareBaseRunId.value = selectedCompareIds.value[0] ?? ''
  compareTargetRunId.value = selectedCompareIds.value[1] ?? ''
  if (selectedCompareIds.value.length === 2) {
    comparePanelOpen.value = true
    void handleCompareRuns()
  } else if (selectedCompareIds.value.length === 0) {
    compareResult.value = null
    compareError.value = null
  }
}

function syncCompareSelectionFromDropdowns(): void {
  const ids = [compareBaseRunId.value, compareTargetRunId.value].filter(Boolean)
  selectedCompareIds.value = Array.from(new Set(ids)).slice(0, 2)
}

function swapCompareRuns(): void {
  const prevBase = compareBaseRunId.value
  compareBaseRunId.value = compareTargetRunId.value
  compareTargetRunId.value = prevBase
  syncCompareSelectionFromDropdowns()
  if (compareBaseRunId.value && compareTargetRunId.value) {
    void handleCompareRuns()
  }
}

function clearCompareSelection(): void {
  selectedCompareIds.value = []
  compareBaseRunId.value = ''
  compareTargetRunId.value = ''
  compareResult.value = null
  compareError.value = null
  comparePanelOpen.value = false
}

const showComparePanel = computed(
  () =>
    comparePanelOpen.value ||
    selectedCompareIds.value.length === 2 ||
    compareResult.value !== null ||
    compareError.value !== null,
)

const compareOverallRows = computed(() => {
  if (!compareResult.value?.comparable || !compareResult.value.overall_delta) return []
  const baseMetrics = compareResult.value.base_summary?.metrics ?? {}
  const targetMetrics = compareResult.value.target_summary?.metrics ?? {}
  const delta = compareResult.value.overall_delta
  return Object.keys(delta).map((key) => ({
    metric: key,
    base: baseMetrics[key],
    target: targetMetrics[key],
    delta: delta[key],
  }))
})

const compareByTypeRows = computed(() => {
  if (!compareResult.value?.comparable) return []
  const byType = compareResult.value.by_type_delta ?? {}
  return Object.entries(byType).map(([qType, metrics]) => ({
    type: qType,
    ...metrics,
  }))
})

const compareBySliceRows = computed(() => {
  if (!compareResult.value?.comparable) return []
  const bySlice = compareResult.value.by_slice_delta ?? {}
  return Object.entries(bySlice).map(([sliceKey, metrics]) => ({
    slice: sliceKey,
    label: formatSliceLabel(sliceKey),
    ...metrics,
  }))
})

async function handleCompareRuns(): Promise<void> {
  if (!compareBaseRunId.value || !compareTargetRunId.value || compareLoading.value) return
  compareLoading.value = true
  compareError.value = null
  try {
    compareResult.value = await compareEvalRuns(compareBaseRunId.value, compareTargetRunId.value)
  } catch (error) {
    compareError.value = errorText(error)
    compareResult.value = null
  } finally {
    compareLoading.value = false
  }
}

async function handleSetBaseline(runId: string): Promise<void> {
  if (baselineSubmittingId.value) return
  baselineSubmittingId.value = runId
  evalRunsError.value = null
  try {
    await setEvalRunBaseline(runId)
    await loadEvalRuns()
  } catch (error) {
    evalRunsError.value = errorText(error)
  } finally {
    baselineSubmittingId.value = null
  }
}

async function handleResumeRun(runId: string): Promise<void> {
  if (resumingRunId.value) return
  resumingRunId.value = runId
  evalRunsError.value = null
  try {
    const resumed = await resumeEvalRun(runId)
    activeRun.value = resumed
    void pollEvalRun(resumed.id)
    await loadEvalRuns()
  } catch (error) {
    evalRunsError.value = errorText(error)
  } finally {
    resumingRunId.value = null
  }
}

async function handleCancelRun(runId: string): Promise<void> {
  if (cancellingRunId.value) return
  cancellingRunId.value = runId
  evalRunsError.value = null
  try {
    const cancelled = await cancelEvalRun(runId)
    if (activeRun.value?.id === runId) {
      activeRun.value = cancelled
      stopEvalRunPolling()
    }
    await loadEvalRuns()
  } catch (error) {
    evalRunsError.value = errorText(error)
  } finally {
    cancellingRunId.value = null
  }
}

async function handleDownloadEvalReport(runId: string): Promise<void> {
  if (reportDownloadingId.value) return
  reportDownloadingId.value = runId
  evalRunsError.value = null
  try {
    const payload = await fetchEvalRunReport(runId)
    const blob = new Blob([payload.report], { type: 'text/markdown;charset=utf-8' })
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = payload.filename || `eval-report-${runId}.md`
    document.body.appendChild(link)
    link.click()
    document.body.removeChild(link)
    URL.revokeObjectURL(url)
  } catch (error) {
    evalRunsError.value = errorText(error)
  } finally {
    reportDownloadingId.value = null
  }
}

const rerunningRunId = ref<string | null>(null)
const deletingRunId = ref<string | null>(null)
const deletingSideEvidenceId = ref<string | null>(null)
const rerunDialogOpen = ref(false)
const rerunTargetRun = ref<EvalRunItem | null>(null)
const rerunSelectedStages = ref<string[]>([])

function openRerunStagesDialog(run: EvalRunItem): void {
  if (isRunActive(run.status) || run.run_type === 'suite_r') return
  rerunTargetRun.value = run
  const stages = run.stages ?? []
  const abortedStage = run.progress?.current_stage
  if (abortedStage && stages.includes(abortedStage)) {
    rerunSelectedStages.value = [abortedStage]
  } else if (stages.length > 0) {
    rerunSelectedStages.value = [stages[stages.length - 1]]
  } else {
    rerunSelectedStages.value = []
  }
  rerunDialogOpen.value = true
}

function toggleRerunStage(stage: string): void {
  if (rerunSelectedStages.value.includes(stage)) {
    rerunSelectedStages.value = rerunSelectedStages.value.filter((s) => s !== stage)
  } else {
    rerunSelectedStages.value = sortLadderStages([...rerunSelectedStages.value, stage])
  }
}

async function handleRerunStages(
  run: EvalRunItem,
  stages: string[],
  skipConfirm = false,
): Promise<void> {
  if (rerunningRunId.value || stages.length === 0 || isRunActive(run.status)) return
  const ordered = sortLadderStages(stages)
  if (!skipConfirm) {
    const labels = ordered.map((s) => EVAL_STAGE_SHORT_LABELS[s] ?? s).join('、')
    try {
      await ElMessageBox.confirm(
        `将仅清空并重新评测「${labels}」，其余已完成阶段自动复用磁盘缓存，不重复消耗模型额度。是否继续？`,
        `重跑指定阶段 · ${run.id}`,
        {
          confirmButtonText: '确认重跑',
          cancelButtonText: '取消',
          type: 'info',
        },
      )
    } catch {
      return
    }
  }
  rerunningRunId.value = run.id
  evalRunsError.value = null
  try {
    const updated = await rerunEvalRunStages(run.id, ordered)
    if (evalRunCasesRunId.value === run.id) {
      resetEvalCasesState()
    }
    if (reportRunId.value === run.id) {
      reportRunId.value = null
      reportText.value = null
    }
    rerunDialogOpen.value = false
    if (drawerOpen.value && drawerSource.value === 'eval' && detailRun.value?.id === run.id) {
      drawerOpen.value = false
    }
    activeRun.value = updated
    void pollEvalRun(updated.id)
    await loadEvalRuns()
    ElMessage.success(`已提交重跑：${ordered.join(', ')}`)
  } catch (error) {
    evalRunsError.value = errorText(error)
    ElMessage.error(errorText(error))
  } finally {
    rerunningRunId.value = null
  }
}

async function submitRerunStagesDialog(): Promise<void> {
  if (!rerunTargetRun.value || rerunSelectedStages.value.length === 0) return
  await handleRerunStages(rerunTargetRun.value, rerunSelectedStages.value, true)
}

async function handleDeleteEvalRun(run: EvalRunItem): Promise<void> {
  if (deletingRunId.value || isRunActive(run.status)) return
  try {
    await ElMessageBox.confirm(
      `确定永久删除标准评测记录 ${run.id}（${run.dataset_id}）及其全部落盘产物？此操作不可撤销。`,
      '删除评测记录',
      {
        confirmButtonText: '确认删除',
        cancelButtonText: '取消',
        type: 'warning',
      },
    )
  } catch {
    return
  }
  deletingRunId.value = run.id
  evalRunsError.value = null
  try {
    await deleteEvalRun(run.id)
    evalRuns.value = evalRuns.value.filter((item) => item.id !== run.id)
    selectedCompareIds.value = selectedCompareIds.value.filter((id) => id !== run.id)
    if (activeRun.value?.id === run.id) {
      stopEvalRunPolling()
      activeRun.value = null
    }
    if (drawerOpen.value && drawerSource.value === 'eval' && detailRun.value?.id === run.id) {
      drawerOpen.value = false
      detailRun.value = null
    }
    if (evalRunCasesRunId.value === run.id) {
      resetEvalCasesState()
    }
    ElMessage.success('已删除评测记录')
  } catch (error) {
    evalRunsError.value = errorText(error)
    ElMessage.error(errorText(error))
  } finally {
    deletingRunId.value = null
  }
}

type RunMenuCommand = 'baseline' | 'report' | 'download' | 'resume' | 'rerun-stages' | 'cancel' | 'delete'

function handleRunCommand(run: EvalRunItem, cmd: RunMenuCommand): void {
  switch (cmd) {
    case 'baseline':
      void handleSetBaseline(run.id)
      break
    case 'report':
      void openRunDrawer(run, 'report')
      break
    case 'download':
      void handleDownloadEvalReport(run.id)
      break
    case 'resume':
      void handleResumeRun(run.id)
      break
    case 'rerun-stages':
      openRerunStagesDialog(run)
      break
    case 'cancel':
      void handleCancelRun(run.id)
      break
    case 'delete':
      void handleDeleteEvalRun(run)
      break
  }
}

// ──────────────────────────────────────────────── 单层全高右侧抽屉（指标 + Markdown 报告）

const drawerOpen = ref(false)
const drawerSource = ref<'eval' | 'side-evidence'>('eval')
const drawerMode = ref<'metrics' | 'cases' | 'report'>('metrics')
const detailRun = ref<EvalRunItem | null>(null)
const detailSideEvidenceRun = ref<SideEvidenceRun | null>(null)
const metricPerspective = ref<'ranking' | 'delivered'>('ranking')
const selectedBreakdownStage = ref<string>('')
const breakdownPerspective = ref<'slice' | 'type'>('slice')

const reportRunId = ref<string | null>(null)
const reportText = ref<string | null>(null)
const reportLoading = ref(false)
const reportError = ref<string | null>(null)

const renderedReport = computed(() => renderMarkdown(reportText.value))

const detailStages = computed<StageSummaryDetail[]>(() => {
  return detailRun.value?.summary_metrics?.stages_detail ?? []
})

const hasDeliveredPerspective = computed(() =>
  detailStages.value.some((s) => Boolean(s.delivered_summary || s.delivered_metrics)),
)

const detailResearchMetrics = computed<StageResearchMetrics | null>(() => {
  for (const item of detailStages.value) {
    const rm = item.research_metrics ?? item.operational?.research_metrics
    if (rm) return rm
  }
  return null
})

function stageMetricSummary(row: StageSummaryDetail): StageSummaryDetail['summary'] {
  if (metricPerspective.value === 'delivered' && row.delivered_summary) {
    return row.delivered_summary
  }
  return row.summary
}

function stageRowMetric(
  row: StageSummaryDetail,
  field: 'hit1' | 'hitK' | 'mrr' | 'ndcgK' | 'fullHitK' | 'recallK' | 'cpK' | 'crK',
): number | null | undefined {
  const s = stageMetricSummary(row)
  const k = s.k
  const lookup = (key: string): number | null | undefined => {
    if (metricPerspective.value === 'delivered' && row.delivered_metrics && key in row.delivered_metrics) {
      return row.delivered_metrics[key]
    }
    if (key in s.ranking) return s.ranking[key]
    const sg = s.set_gate[key]
    return typeof sg === 'number' ? sg : null
  }
  switch (field) {
    case 'hit1':
      return lookup('hit_at_1')
    case 'hitK':
      return lookup(`hit_at_${k}`) ?? lookup('hit_at_k')
    case 'mrr':
      return lookup('mrr')
    case 'ndcgK':
      return lookup(`ndcg_at_${k}`) ?? lookup('ndcg_at_k')
    case 'fullHitK':
      return lookup(`full_hit_at_${k}`) ?? lookup('full_hit_at_k')
    case 'recallK':
      return lookup(`recall_at_${k}`) ?? lookup('recall_at_k')
    case 'cpK':
      return lookup(`cp_at_${k}`) ?? lookup('cp_at_k')
    case 'crK':
      return lookup(`cr_at_${k}`) ?? lookup('cr_at_k')
  }
}

function stageIntentGate(row: StageSummaryDetail): StageIntentGateReport | null {
  return row.summary?.intent_gate_report ?? row.operational?.intent_gate_report ?? null
}

const hasSafetyReports = computed(() =>
  detailStages.value.some(
    (s) => Boolean(s.summary?.trap_report || s.summary?.absent_report || stageIntentGate(s)),
  ),
)

const activeBreakdownStage = computed<StageSummaryDetail | null>(() => {
  const stages = detailStages.value
  if (!stages.length) return null
  const matched = stages.find((s) => s.stage === selectedBreakdownStage.value)
  return matched ?? stages[stages.length - 1]
})

const hasBreakdownSlices = computed(() => {
  const s = activeBreakdownStage.value
  return Boolean(s && Object.keys(stageMetricSummary(s).by_slice ?? {}).length > 0)
})

const hasBreakdownTypes = computed(() => {
  const s = activeBreakdownStage.value
  return Boolean(s && Object.keys(stageMetricSummary(s).by_type ?? {}).length > 0)
})

const hasAnyBreakdown = computed(() => hasBreakdownSlices.value || hasBreakdownTypes.value)

interface BreakdownDisplayRow extends StageSliceMetrics {
  key: string
  label: string
}

const activeBreakdownRows = computed<BreakdownDisplayRow[]>(() => {
  const s = activeBreakdownStage.value
  if (!s) return []
  const summary = stageMetricSummary(s)
  const useSlice =
    breakdownPerspective.value === 'slice' ? hasBreakdownSlices.value : !hasBreakdownTypes.value
  const source = useSlice ? summary.by_slice ?? {} : summary.by_type ?? {}
  return Object.entries(source).map(([key, metrics]) => ({
    key,
    label: useSlice ? formatSliceLabel(key) : key,
    ...(metrics ?? {}),
  }))
})

interface ParsedSideEvidenceTypeRow {
  type: string
  cp: string
  cr: string
  scored: string
}

/** 从历史旁证 Markdown 报告里解析分题型表格，让抽屉「可视化与指标」视图结构化呈现。 */
const parsedSideEvidenceByType = computed<ParsedSideEvidenceTypeRow[]>(() => {
  if (drawerSource.value !== 'side-evidence' || !reportText.value) return []
  const lines = reportText.value.split(/\r?\n/)
  const rows: ParsedSideEvidenceTypeRow[] = []
  let inTypeSection = false
  for (const raw of lines) {
    const line = raw.trim()
    if (/^##\s+分题型/.test(line)) {
      inTypeSection = true
      continue
    }
    if (inTypeSection && /^##\s+/.test(line)) break
    if (!inTypeSection || !line.startsWith('|')) continue
    const cells = line
      .split('|')
      .map((c) => c.trim())
      .filter((c) => c.length > 0)
    if (cells.length < 4) continue
    if (cells[0] === '题型' || /^[-:]+$/.test(cells[0])) continue
    rows.push({ type: cells[0], cp: cells[1], cr: cells[2], scored: cells[3] })
  }
  return rows
})

const parsedSideEvidenceJudgeFromReport = computed<string | null>(() => {
  if (!reportText.value) return null
  const m = /裁判模型[：:]\s*`([^`]+)`/.exec(reportText.value)
  return m ? m[1] : null
})

async function loadEvalReportInDrawer(runId: string): Promise<void> {
  if (reportRunId.value === runId && reportText.value !== null && reportError.value === null) {
    return
  }
  reportRunId.value = runId
  reportText.value = null
  reportError.value = null
  reportLoading.value = true
  try {
    const payload = await fetchEvalRunReport(runId)
    if (reportRunId.value !== runId) return
    reportText.value = payload.report
  } catch (error) {
    if (reportRunId.value !== runId) return
    reportError.value = errorText(error)
  } finally {
    if (reportRunId.value === runId) {
      reportLoading.value = false
    }
  }
}

async function loadSideEvidenceReportInDrawer(runId: string): Promise<void> {
  if (reportRunId.value === runId && reportText.value !== null && reportError.value === null) {
    return
  }
  reportRunId.value = runId
  reportText.value = null
  reportError.value = null
  reportLoading.value = true
  try {
    const payload = await fetchSideEvidenceReport(runId)
    if (reportRunId.value !== runId) return
    reportText.value = payload.report
  } catch (error) {
    if (reportRunId.value !== runId) return
    reportError.value = errorText(error)
  } finally {
    if (reportRunId.value === runId) {
      reportLoading.value = false
    }
  }
}

function isAbortRequestError(err: unknown): boolean {
  if (!err || typeof err !== 'object') return false
  const rec = err as { name?: unknown; code?: unknown }
  return rec.name === 'CanceledError' || rec.name === 'AbortError' || rec.code === 'ERR_CANCELED'
}

// 标准阶梯评测「题目明细」渐进式工作台状态（L1 分页摘要 → L2 单题展开 → L3 题内切阶段缓存）
const evalRunCasesRunId = ref<string | null>(null)
const evalRunCasesStages = ref<string[]>([])
const evalRunExecutedStages = ref<string[]>([])
const evalCasesItems = ref<EvalCaseItem[]>([])
const evalCasesTotal = ref(0)
const evalCasesFilteredTotal = ref(0)
const evalCasesPage = ref(1)
const evalCasesPageSize = ref(20)
const evalCaseTypeOptions = ref<string[]>([])
const evalCaseDetailCache = ref<Record<string, EvalCaseItem>>({})
const evalCaseDetailLoading = ref<Record<string, boolean>>({})
const evalCaseDetailError = ref<Record<string, string | null>>({})
const evalRunCrossStageScores = ref<Record<string, EvalCrossStageScoreRow[]>>({})
const activeEvalCasesStage = ref<string>('')
const evalRunCasesLoading = ref(false)
const evalRunCasesError = ref<string | null>(null)
const evalCaseSearch = ref('')
const evalCaseTypeFilter = ref<string>('all')
const evalCaseStatusFilter = ref<'all' | 'miss' | 'partial' | 'full' | 'trap' | 'error'>('all')
const evalCaseSort = ref<'default' | 'rr_asc' | 'hit_asc' | 'ndcg_asc' | 'latency_desc' | 'tokens_desc'>('default')
const expandedEvalCaseIds = ref<string[]>([])

let evalCasesAbort: AbortController | null = null
let evalCasesReqSeq = 0
let evalSearchDebounceTimer: ReturnType<typeof setTimeout> | null = null

function clearEvalSearchDebounce(): void {
  if (evalSearchDebounceTimer !== null) {
    clearTimeout(evalSearchDebounceTimer)
    evalSearchDebounceTimer = null
  }
}

function abortEvalCasesRequest(): void {
  if (evalCasesAbort) {
    evalCasesAbort.abort()
    evalCasesAbort = null
  }
}

function resetEvalCasesState(): void {
  clearEvalSearchDebounce()
  abortEvalCasesRequest()
  evalCasesReqSeq += 1
  evalRunCasesRunId.value = null
  evalRunCasesStages.value = []
  evalRunExecutedStages.value = []
  evalCasesItems.value = []
  evalCasesTotal.value = 0
  evalCasesFilteredTotal.value = 0
  evalCasesPage.value = 1
  evalCaseTypeOptions.value = []
  evalCaseDetailCache.value = {}
  evalCaseDetailLoading.value = {}
  evalCaseDetailError.value = {}
  evalRunCrossStageScores.value = {}
  activeEvalCasesStage.value = ''
  evalRunCasesError.value = null
  evalRunCasesLoading.value = false
  expandedEvalCaseIds.value = []
  evalPerCaseStage.value = {}
}

function evalDetailCacheKey(runId: string, caseId: string, stage: string): string {
  return `${runId}:${caseId}:${stage}`
}

function evalCrossScoresKey(runId: string, caseId: string): string {
  return `${runId}:${caseId}`
}

const activeEvalTotalCount = computed<number>(() => {
  if (evalRunCasesRunId.value && evalRunCasesRunId.value === detailRun.value?.id && evalCasesTotal.value > 0) {
    return evalCasesTotal.value
  }
  const stages = detailRun.value?.summary_metrics?.stages_detail ?? []
  const last = stages.length ? stages[stages.length - 1]?.summary : null
  return Number(last?.total_cases ?? last?.count ?? 0)
})

function toggleEvalCaseExpand(caseId: string): void {
  if (expandedEvalCaseIds.value.includes(caseId)) {
    expandedEvalCaseIds.value = expandedEvalCaseIds.value.filter((id) => id !== caseId)
    return
  }
  expandedEvalCaseIds.value = [...expandedEvalCaseIds.value, caseId]
  const targetStage = evalCaseStageOf(caseId)
  if (targetStage) {
    void ensureEvalCaseDetailLoaded(caseId, targetStage)
  }
}

function resetEvalCaseFilters(reload = false): void {
  clearEvalSearchDebounce()
  evalCaseSearch.value = ''
  evalCaseTypeFilter.value = 'all'
  evalCaseStatusFilter.value = 'all'
  evalCaseSort.value = 'default'
  evalCasesPage.value = 1
  if (reload && evalRunCasesRunId.value) {
    void loadEvalCasesPage(evalRunCasesRunId.value)
  }
}

function onEvalCaseSearchInput(): void {
  clearEvalSearchDebounce()
  evalSearchDebounceTimer = setTimeout(() => {
    evalCasesPage.value = 1
    if (detailRun.value) {
      void loadEvalCasesPage(detailRun.value.id)
    }
  }, 250)
}

function onEvalCaseFilterChange(): void {
  evalCasesPage.value = 1
  if (detailRun.value) {
    void loadEvalCasesPage(detailRun.value.id)
  }
}

function onEvalCasesPageChange(nextPage: number): void {
  evalCasesPage.value = nextPage
  expandedEvalCaseIds.value = []
  evalPerCaseStage.value = {}
  if (detailRun.value) {
    void loadEvalCasesPage(detailRun.value.id)
  }
}

function onEvalCasesPageSizeChange(nextSize: number): void {
  evalCasesPageSize.value = nextSize
  evalCasesPage.value = 1
  expandedEvalCaseIds.value = []
  evalPerCaseStage.value = {}
  if (detailRun.value) {
    void loadEvalCasesPage(detailRun.value.id)
  }
}

function crossStageScoresForEvalCase(caseId: string): EvalCrossStageScoreRow[] {
  const runId = evalRunCasesRunId.value
  const precomputed = runId ? evalRunCrossStageScores.value[evalCrossScoresKey(runId, caseId)] : undefined
  if (precomputed && precomputed.length > 0) {
    return precomputed
  }
  const executedSet = new Set(evalRunExecutedStages.value)
  return evalRunCasesStages.value.map((st) => ({
    stage: st,
    executed: executedSet.size > 0 ? executedSet.has(st) : st === activeEvalCasesStage.value,
    hit_at_1: null,
    hit_at_k: null,
    full_hit_at_k: null,
    reciprocal_rank: null,
    ndcg_at_k: null,
    delivered_tokens: null,
    latency_ms: null,
  }))
}

async function loadEvalCasesPage(
  runId: string,
  options: { silent?: boolean; stageOverride?: string } = {},
): Promise<void> {
  abortEvalCasesRequest()
  const controller = new AbortController()
  evalCasesAbort = controller
  const seq = ++evalCasesReqSeq
  evalRunCasesRunId.value = runId
  if (!options.silent) {
    evalRunCasesLoading.value = true
  }
  evalRunCasesError.value = null
  const requestedStage = options.stageOverride ?? (activeEvalCasesStage.value || undefined)
  try {
    const payload = await fetchEvalRunCases(
      runId,
      {
        stage: requestedStage,
        page: evalCasesPage.value,
        page_size: evalCasesPageSize.value,
        q: evalCaseSearch.value.trim() || undefined,
        type: evalCaseTypeFilter.value,
        status: evalCaseStatusFilter.value,
        sort: evalCaseSort.value,
      },
      controller.signal,
    )
    if (seq !== evalCasesReqSeq || evalRunCasesRunId.value !== runId) return
    evalRunCasesStages.value = payload.stages ?? []
    evalRunExecutedStages.value = payload.executed_stages ?? []
    activeEvalCasesStage.value =
      payload.active_stage ??
      (payload.stages?.length ? payload.stages[payload.stages.length - 1] : '')
    evalCasesItems.value = payload.items ?? []
    evalCasesTotal.value = payload.total ?? 0
    evalCasesFilteredTotal.value = payload.filtered_total ?? 0
    evalCasesPage.value = payload.page ?? evalCasesPage.value
    evalCasesPageSize.value = payload.page_size ?? evalCasesPageSize.value
    evalCaseTypeOptions.value = payload.type_options ?? []
  } catch (error) {
    if (isAbortRequestError(error)) return
    if (seq !== evalCasesReqSeq || evalRunCasesRunId.value !== runId) return
    evalRunCasesError.value = errorText(error)
    if (!options.silent) {
      evalCasesItems.value = []
      evalCasesFilteredTotal.value = 0
    }
  } finally {
    if (seq === evalCasesReqSeq && evalRunCasesRunId.value === runId && !options.silent) {
      evalRunCasesLoading.value = false
    }
  }
}

async function ensureEvalCaseDetailLoaded(
  caseId: string,
  stage: string,
  options: { force?: boolean } = {},
): Promise<void> {
  const runId = evalRunCasesRunId.value ?? detailRun.value?.id ?? null
  if (!runId || !caseId || !stage) return
  const key = evalDetailCacheKey(runId, caseId, stage)
  if (!options.force && evalCaseDetailCache.value[key]) {
    return
  }
  if (evalCaseDetailLoading.value[key]) return
  evalCaseDetailLoading.value = { ...evalCaseDetailLoading.value, [key]: true }
  evalCaseDetailError.value = { ...evalCaseDetailError.value, [key]: null }
  const crossKey = evalCrossScoresKey(runId, caseId)
  const hasCross = Boolean(evalRunCrossStageScores.value[crossKey]?.length)
  try {
    const payload = await fetchEvalRunCaseDetail(runId, caseId, stage, {
      includeCrossScores: !hasCross || Boolean(options.force),
    })
    if (evalRunCasesRunId.value !== runId) return
    evalCaseDetailCache.value = {
      ...evalCaseDetailCache.value,
      [key]: payload.case,
    }
    if (Array.isArray(payload.cross_stage_scores)) {
      evalRunCrossStageScores.value = {
        ...evalRunCrossStageScores.value,
        [crossKey]: payload.cross_stage_scores,
      }
    }
  } catch (error) {
    if (evalRunCasesRunId.value !== runId) return
    evalCaseDetailError.value = {
      ...evalCaseDetailError.value,
      [key]: errorText(error),
    }
  } finally {
    if (evalRunCasesRunId.value === runId) {
      evalCaseDetailLoading.value = { ...evalCaseDetailLoading.value, [key]: false }
    }
  }
}

/** 切换顶部列表视角：清空题内局部覆写、自动收起已展开卡片并重置第 1 页（ADR-0012）。 */
function selectActiveEvalCasesStage(stage: string): void {
  if (!stage) return
  activeEvalCasesStage.value = stage
  evalPerCaseStage.value = {}
  expandedEvalCaseIds.value = []
  evalCasesPage.value = 1
  const runId = evalRunCasesRunId.value ?? detailRun.value?.id
  if (runId) {
    void loadEvalCasesPage(runId, { stageOverride: stage })
  }
}

async function loadEvalCasesInDrawer(runId: string): Promise<void> {
  if (evalRunCasesRunId.value === runId && evalRunCasesStages.value.length > 0 && !evalRunCasesError.value) {
    return
  }
  await loadEvalCasesPage(runId)
}

async function openRunDrawer(
  run: EvalRunItem,
  initialMode: 'metrics' | 'cases' | 'report' = 'metrics',
): Promise<void> {
  drawerSource.value = 'eval'
  detailRun.value = run
  detailSideEvidenceRun.value = null
  metricPerspective.value = 'ranking'
  const stages = run.summary_metrics?.stages_detail ?? []
  selectedBreakdownStage.value = stages.length ? stages[stages.length - 1].stage : ''
  const lastSummary = stages.length ? stages[stages.length - 1].summary : null
  breakdownPerspective.value =
    Object.keys(lastSummary?.by_slice ?? {}).length > 0 ? 'slice' : 'type'
  drawerMode.value = initialMode
  if (reportRunId.value !== run.id) {
    reportRunId.value = null
    reportText.value = null
    reportError.value = null
  }
  if (evalRunCasesRunId.value !== run.id) {
    resetEvalCasesState()
    resetEvalCaseFilters(false)
  }
  drawerOpen.value = true
  if (initialMode === 'report') {
    await loadEvalReportInDrawer(run.id)
  } else if (initialMode === 'cases') {
    await loadEvalCasesInDrawer(run.id)
  }
}

// RAGAS 语义评测「题目明细」渐进式工作台状态（L0 总览/轮询 → L1 分页摘要 → L2/L3 单题详情+内联正文）
const detailSideEvidenceEndpoints = ref<SideEvidenceEndpointDetail[]>([])
const ragasCasesRunId = ref<string | null>(null)
const ragasCasesEndpoints = ref<string[]>([])
const ragasExecutedEndpoints = ref<string[]>([])
const ragasCasesItems = ref<SideEvidenceCaseResult[]>([])
const ragasCasesTotal = ref(0)
const ragasCasesFilteredTotal = ref(0)
const ragasCasesPage = ref(1)
const ragasCasesPageSize = ref(20)
const ragasCaseTypeOptions = ref<string[]>([])
const ragasCasesError = ref<string | null>(null)
const activeSideEvidenceEndpoint = ref<string>('rewrite')
const detailSideEvidenceCasesLoading = ref(false)
const ragasCaseDetailCache = ref<Record<string, SideEvidenceCaseResult>>({})
const ragasCaseDetailLoading = ref<Record<string, boolean>>({})
const ragasCaseDetailError = ref<Record<string, string | null>>({})
const ragasCrossEndpointScores = ref<Record<string, SideEvidenceCrossEndpointScoreRow[]>>({})
const ragasSelectedRunIds = ref<string[]>([])

let ragasCasesAbort: AbortController | null = null
let ragasCasesReqSeq = 0
let ragasSearchDebounceTimer: ReturnType<typeof setTimeout> | null = null

function clearRagasSearchDebounce(): void {
  if (ragasSearchDebounceTimer !== null) {
    clearTimeout(ragasSearchDebounceTimer)
    ragasSearchDebounceTimer = null
  }
}

function abortRagasCasesRequest(): void {
  if (ragasCasesAbort) {
    ragasCasesAbort.abort()
    ragasCasesAbort = null
  }
}

function resetRagasCasesState(): void {
  clearRagasSearchDebounce()
  abortRagasCasesRequest()
  ragasCasesReqSeq += 1
  ragasCasesRunId.value = null
  ragasCasesEndpoints.value = []
  ragasExecutedEndpoints.value = []
  ragasCasesItems.value = []
  ragasCasesTotal.value = 0
  ragasCasesFilteredTotal.value = 0
  ragasCasesPage.value = 1
  ragasCaseTypeOptions.value = []
  ragasCasesError.value = null
  detailSideEvidenceCasesLoading.value = false
  ragasCaseDetailCache.value = {}
  ragasCaseDetailLoading.value = {}
  ragasCaseDetailError.value = {}
  ragasCrossEndpointScores.value = {}
  sideEvidenceChunkExcerpts.value = {}
  expandedRagasCaseIds.value = []
  expandedChunkKeys.value = []
  ragasPerCaseEndpoint.value = {}
}

// 题目明细工作台：搜索 / 分类 / 分数桶 / 排序 / 展开状态
const ragasCaseSearch = ref('')
const ragasCaseTypeFilter = ref<string>('all')
const ragasCaseScoreFilter = ref<'all' | 'low' | 'high' | 'error'>('all')
const ragasCaseSort = ref<'default' | 'cp_asc' | 'cr_asc' | 'faith_asc' | 'rel_asc'>('default')
const expandedRagasCaseIds = ref<string[]>([])
const sideEvidenceChunkExcerpts = ref<Record<string, string>>({})
const expandedChunkKeys = ref<string[]>([])
const highlightedChunkKey = ref<string | null>(null)
const ragasPerCaseEndpoint = ref<Record<string, string>>({})
const ragasCaseSectionTab = ref<Record<string, 'all' | 'trace' | 'judge' | 'chunks' | 'answers'>>({})
const evalPerCaseStage = ref<Record<string, string>>({})
const evalCaseSectionTab = ref<Record<string, 'all' | 'trace' | 'expected' | 'chunks'>>({})

function ragasDetailCacheKey(runId: string, caseId: string, ep: string): string {
  return `${runId}:${caseId}:${ep}`
}

function ragasCrossScoresKey(runId: string, caseId: string): string {
  return `${runId}:${caseId}`
}

function ragasCaseEndpointOf(caseId: string): string {
  return ragasPerCaseEndpoint.value[caseId] || activeSideEvidenceEndpoint.value
}

function isRagasCaseOverridden(caseId: string): boolean {
  const custom = ragasPerCaseEndpoint.value[caseId]
  return Boolean(custom && custom !== activeSideEvidenceEndpoint.value)
}

function setRagasCaseEndpoint(caseId: string, ep: string, executed = true): void {
  if (!executed || !ep) return
  if (ep === activeSideEvidenceEndpoint.value) {
    const next = { ...ragasPerCaseEndpoint.value }
    delete next[caseId]
    ragasPerCaseEndpoint.value = next
  } else {
    ragasPerCaseEndpoint.value = { ...ragasPerCaseEndpoint.value, [caseId]: ep }
  }
  void ensureRagasCaseDetailLoaded(caseId, ep)
}

function resetRagasCaseEndpoint(caseId: string): void {
  const next = { ...ragasPerCaseEndpoint.value }
  delete next[caseId]
  ragasPerCaseEndpoint.value = next
  if (activeSideEvidenceEndpoint.value) {
    void ensureRagasCaseDetailLoaded(caseId, activeSideEvidenceEndpoint.value)
  }
}

/** 严格按 (runId, caseId, targetEndpoint) 读缓存；未加载/失败返回 null，绝不静默回退到其他接口。 */
function ragasCaseDetailOf(caseId: string): SideEvidenceCaseResult | null {
  const runId = ragasCasesRunId.value ?? detailSideEvidenceRun.value?.run_id
  if (!runId) return null
  const key = ragasDetailCacheKey(runId, caseId, ragasCaseEndpointOf(caseId))
  return ragasCaseDetailCache.value[key] ?? null
}

function isRagasCaseDetailLoading(caseId: string): boolean {
  const runId = ragasCasesRunId.value ?? detailSideEvidenceRun.value?.run_id
  if (!runId) return false
  return Boolean(ragasCaseDetailLoading.value[ragasDetailCacheKey(runId, caseId, ragasCaseEndpointOf(caseId))])
}

function ragasCaseDetailErrorOf(caseId: string): string | null {
  const runId = ragasCasesRunId.value ?? detailSideEvidenceRun.value?.run_id
  if (!runId) return null
  return ragasCaseDetailError.value[ragasDetailCacheKey(runId, caseId, ragasCaseEndpointOf(caseId))] ?? null
}

function ragasCaseTabOf(caseId: string): 'all' | 'trace' | 'judge' | 'chunks' | 'answers' {
  return ragasCaseSectionTab.value[caseId] ?? 'all'
}

function setRagasCaseTab(
  caseId: string,
  tab: 'all' | 'trace' | 'judge' | 'chunks' | 'answers',
): void {
  ragasCaseSectionTab.value = { ...ragasCaseSectionTab.value, [caseId]: tab }
}

/** 严格依据选定 endpoint 决定链路渲染模式，绝不被残留字段劫持。 */
function ragasTraceModeOf(ep: string): 'retrieve' | 'rewrite' | 'decompose' | 'research' {
  const raw = (ep || 'retrieve').toLowerCase()
  if (raw === 'research' || raw === 'decompose' || raw === 'rewrite') return raw
  return 'retrieve'
}

function cpVerdictForRank(c: SideEvidenceCaseResult, rank: number): 0 | 1 | null {
  const items = c.judge_details?.context_precision
  if (!items || items.length === 0) return null
  const found = items.find((i) => i.rank === rank)
  return found ? found.verdict : null
}

function evalCaseStageOf(caseId: string): string {
  return evalPerCaseStage.value[caseId] || activeEvalCasesStage.value
}

function isEvalCaseOverridden(caseId: string): boolean {
  const custom = evalPerCaseStage.value[caseId]
  return Boolean(custom && custom !== activeEvalCasesStage.value)
}

function setEvalCaseStage(caseId: string, stage: string, executed = true): void {
  if (!executed || !stage) return
  if (stage === activeEvalCasesStage.value) {
    const next = { ...evalPerCaseStage.value }
    delete next[caseId]
    evalPerCaseStage.value = next
  } else {
    evalPerCaseStage.value = { ...evalPerCaseStage.value, [caseId]: stage }
  }
  void ensureEvalCaseDetailLoaded(caseId, stage)
}

function resetEvalCaseStage(caseId: string): void {
  const next = { ...evalPerCaseStage.value }
  delete next[caseId]
  evalPerCaseStage.value = next
  if (activeEvalCasesStage.value) {
    void ensureEvalCaseDetailLoaded(caseId, activeEvalCasesStage.value)
  }
}

/** 严格按 (runId, caseId, targetStage) 读缓存；未加载/失败返回 null，绝不静默回退到 stage7。 */
function evalCaseDetailOf(caseId: string): EvalCaseItem | null {
  const runId = evalRunCasesRunId.value ?? detailRun.value?.id
  if (!runId) return null
  const key = evalDetailCacheKey(runId, caseId, evalCaseStageOf(caseId))
  return evalCaseDetailCache.value[key] ?? null
}

function isEvalCaseDetailLoading(caseId: string): boolean {
  const runId = evalRunCasesRunId.value ?? detailRun.value?.id
  if (!runId) return false
  return Boolean(evalCaseDetailLoading.value[evalDetailCacheKey(runId, caseId, evalCaseStageOf(caseId))])
}

function evalCaseDetailErrorOf(caseId: string): string | null {
  const runId = evalRunCasesRunId.value ?? detailRun.value?.id
  if (!runId) return null
  return evalCaseDetailError.value[evalDetailCacheKey(runId, caseId, evalCaseStageOf(caseId))] ?? null
}

function evalCaseTabOf(caseId: string): 'all' | 'trace' | 'expected' | 'chunks' {
  return evalCaseSectionTab.value[caseId] ?? 'all'
}

function setEvalCaseTab(caseId: string, tab: 'all' | 'trace' | 'expected' | 'chunks'): void {
  evalCaseSectionTab.value = { ...evalCaseSectionTab.value, [caseId]: tab }
}

/** 严格按选定 stage 决定执行链路模式（不再因残留 research 字段误判）。 */
function evalTraceModeOf(stage: string): 'retrieve' | 'rewrite' | 'decompose' | 'research' {
  const norm = (stage || '').toLowerCase()
  if (norm === 'stage7') return 'research'
  if (norm === 'stage6') return 'decompose'
  if (norm === 'stage5') return 'rewrite'
  return 'retrieve'
}

const EVAL_STAGE_SHORT_LABELS: Record<string, string> = {
  stage0: 'S0 固定切块',
  stage1: 'S1 结构切块',
  stage2: 'S2 混合RRF',
  stage3: 'S3 重排',
  stage4: 'S4 父节折叠',
  stage5: 'S5 查询改写',
  stage6: 'S6 问题分解',
  stage7: 'S7 受控研究',
}

function focusEvidenceChunk(key: string): void {
  if (!expandedChunkKeys.value.includes(key)) {
    expandedChunkKeys.value = [...expandedChunkKeys.value, key]
  }
  highlightedChunkKey.value = key
  setTimeout(() => {
    if (highlightedChunkKey.value === key) {
      highlightedChunkKey.value = null
    }
  }, 1800)
}

function toggleChunkExpand(key: string): void {
  if (expandedChunkKeys.value.includes(key)) {
    expandedChunkKeys.value = expandedChunkKeys.value.filter((k) => k !== key)
  } else {
    expandedChunkKeys.value = [...expandedChunkKeys.value, key]
  }
}

function toggleRagasCaseExpand(caseId: string): void {
  if (expandedRagasCaseIds.value.includes(caseId)) {
    expandedRagasCaseIds.value = expandedRagasCaseIds.value.filter((id) => id !== caseId)
    return
  }
  expandedRagasCaseIds.value = [...expandedRagasCaseIds.value, caseId]
  const targetEp = ragasCaseEndpointOf(caseId)
  if (targetEp) {
    void ensureRagasCaseDetailLoaded(caseId, targetEp)
  }
}

function resetRagasCaseFilters(reload = false): void {
  clearRagasSearchDebounce()
  ragasCaseSearch.value = ''
  ragasCaseTypeFilter.value = 'all'
  ragasCaseScoreFilter.value = 'all'
  ragasCaseSort.value = 'default'
  ragasCasesPage.value = 1
  if (reload && detailSideEvidenceRun.value) {
    void loadRagasCasesPage(detailSideEvidenceRun.value.run_id)
  }
}

function onRagasCaseSearchInput(): void {
  clearRagasSearchDebounce()
  ragasSearchDebounceTimer = setTimeout(() => {
    ragasCasesPage.value = 1
    if (detailSideEvidenceRun.value) {
      void loadRagasCasesPage(detailSideEvidenceRun.value.run_id)
    }
  }, 250)
}

function onRagasCaseFilterChange(): void {
  ragasCasesPage.value = 1
  if (detailSideEvidenceRun.value) {
    void loadRagasCasesPage(detailSideEvidenceRun.value.run_id)
  }
}

function onRagasCasesPageChange(nextPage: number): void {
  ragasCasesPage.value = nextPage
  expandedRagasCaseIds.value = []
  ragasPerCaseEndpoint.value = {}
  if (detailSideEvidenceRun.value) {
    void loadRagasCasesPage(detailSideEvidenceRun.value.run_id)
  }
}

function onRagasCasesPageSizeChange(nextSize: number): void {
  ragasCasesPageSize.value = nextSize
  ragasCasesPage.value = 1
  expandedRagasCaseIds.value = []
  ragasPerCaseEndpoint.value = {}
  if (detailSideEvidenceRun.value) {
    void loadRagasCasesPage(detailSideEvidenceRun.value.run_id)
  }
}

/** 切换 RAGAS 顶部列表视角：清空题内局部覆写、自动收起已展开卡片并重置第 1 页（ADR-0012）。 */
function selectActiveSideEvidenceEndpoint(ep: string): void {
  if (!ep) return
  activeSideEvidenceEndpoint.value = ep
  ragasPerCaseEndpoint.value = {}
  expandedRagasCaseIds.value = []
  ragasCasesPage.value = 1
  const runId = detailSideEvidenceRun.value?.run_id
  if (runId && drawerMode.value === 'cases') {
    void loadRagasCasesPage(runId, { endpointOverride: ep })
  } else if (runId && ragasCasesRunId.value === runId) {
    // 若在总览切了接口，标记明细页需在切回明细 Tab 时按新接口拉取
    ragasCasesRunId.value = null
  }
}

const activeSideEvidenceEndpointDetail = computed<SideEvidenceEndpointDetail | null>(() => {
  if (detailSideEvidenceEndpoints.value.length === 0) return null
  return (
    detailSideEvidenceEndpoints.value.find(
      (item) => item.endpoint === activeSideEvidenceEndpoint.value,
    ) ?? detailSideEvidenceEndpoints.value[detailSideEvidenceEndpoints.value.length - 1]
  )
})

const activeSideEvidenceSummary = computed<SideEvidenceSummary | null>(() => {
  return activeSideEvidenceEndpointDetail.value?.summary ?? detailSideEvidenceRun.value?.summary ?? null
})

const ragasEndpointTabList = computed<string[]>(() => {
  if (ragasCasesEndpoints.value.length > 0) return ragasCasesEndpoints.value
  if (detailSideEvidenceEndpoints.value.length > 0) {
    return detailSideEvidenceEndpoints.value.map((e) => String(e.endpoint))
  }
  return detailSideEvidenceRun.value?.endpoints ?? []
})

const activeSideEvidenceTotalCount = computed<number>(() => {
  if (
    ragasCasesRunId.value &&
    ragasCasesRunId.value === detailSideEvidenceRun.value?.run_id &&
    ragasCasesTotal.value > 0
  ) {
    return ragasCasesTotal.value
  }
  return Number(
    activeSideEvidenceEndpointDetail.value?.case_count ??
      activeSideEvidenceSummary.value?.count ??
      0,
  )
})

const structuredSideEvidenceByType = computed(() => {
  const byType = activeSideEvidenceSummary.value?.by_type
  if (byType && Object.keys(byType).length > 0) {
    return Object.entries(byType)
      .sort(([a], [b]) => a.localeCompare(b))
      .map(([type, block]) => ({
        type,
        label: RAGAS_TYPE_LABEL_MAP[type] ?? type,
        cp: block.context_precision ?? null,
        cr: block.context_recall ?? null,
        faithfulness: block.faithfulness ?? null,
        answer_relevancy: block.answer_relevancy ?? null,
        scored: block.scored ?? 0,
        count: block.count ?? block.scored ?? 0,
      }))
  }
  return []
})

async function loadRagasCasesPage(
  runId: string,
  options: { silent?: boolean; endpointOverride?: string } = {},
): Promise<void> {
  abortRagasCasesRequest()
  const controller = new AbortController()
  ragasCasesAbort = controller
  const seq = ++ragasCasesReqSeq
  ragasCasesRunId.value = runId
  if (!options.silent) {
    detailSideEvidenceCasesLoading.value = true
  }
  ragasCasesError.value = null
  const requestedEp = options.endpointOverride ?? (activeSideEvidenceEndpoint.value || undefined)
  try {
    const payload = await fetchSideEvidenceCases(
      runId,
      {
        endpoint: requestedEp,
        page: ragasCasesPage.value,
        page_size: ragasCasesPageSize.value,
        q: ragasCaseSearch.value.trim() || undefined,
        type: ragasCaseTypeFilter.value,
        score: ragasCaseScoreFilter.value,
        sort: ragasCaseSort.value,
      },
      controller.signal,
    )
    if (seq !== ragasCasesReqSeq || detailSideEvidenceRun.value?.run_id !== runId) return
    ragasCasesEndpoints.value = payload.endpoints ?? []
    ragasExecutedEndpoints.value = payload.executed_endpoints ?? []
    if (payload.active_endpoint) {
      activeSideEvidenceEndpoint.value = payload.active_endpoint
    }
    ragasCasesItems.value = payload.items ?? []
    ragasCasesTotal.value = payload.total ?? 0
    ragasCasesFilteredTotal.value = payload.filtered_total ?? 0
    ragasCasesPage.value = payload.page ?? ragasCasesPage.value
    ragasCasesPageSize.value = payload.page_size ?? ragasCasesPageSize.value
    ragasCaseTypeOptions.value = payload.type_options ?? []
  } catch (error) {
    if (isAbortRequestError(error)) return
    if (seq !== ragasCasesReqSeq || detailSideEvidenceRun.value?.run_id !== runId) return
    ragasCasesError.value = errorText(error)
    if (!options.silent) {
      ragasCasesItems.value = []
      ragasCasesFilteredTotal.value = 0
    }
  } finally {
    if (seq === ragasCasesReqSeq && detailSideEvidenceRun.value?.run_id === runId && !options.silent) {
      detailSideEvidenceCasesLoading.value = false
    }
  }
}

async function ensureRagasCaseDetailLoaded(
  caseId: string,
  endpoint: string,
  options: { force?: boolean } = {},
): Promise<void> {
  const runId = detailSideEvidenceRun.value?.run_id ?? ragasCasesRunId.value
  if (!runId || !caseId || !endpoint) return
  const key = ragasDetailCacheKey(runId, caseId, endpoint)
  if (!options.force && ragasCaseDetailCache.value[key]) {
    return
  }
  if (ragasCaseDetailLoading.value[key]) return
  ragasCaseDetailLoading.value = { ...ragasCaseDetailLoading.value, [key]: true }
  ragasCaseDetailError.value = { ...ragasCaseDetailError.value, [key]: null }
  const crossKey = ragasCrossScoresKey(runId, caseId)
  const hasCross = Boolean(ragasCrossEndpointScores.value[crossKey]?.length)
  try {
    const payload = await fetchSideEvidenceCaseDetail(runId, caseId, endpoint, {
      includeCrossScores: !hasCross || Boolean(options.force),
      includeExcerpts: true,
    })
    if (detailSideEvidenceRun.value?.run_id !== runId) return
    ragasCaseDetailCache.value = {
      ...ragasCaseDetailCache.value,
      [key]: payload.case,
    }
    if (Array.isArray(payload.cross_endpoint_scores)) {
      ragasCrossEndpointScores.value = {
        ...ragasCrossEndpointScores.value,
        [crossKey]: payload.cross_endpoint_scores,
      }
    }
    if (payload.excerpts && Object.keys(payload.excerpts).length > 0) {
      sideEvidenceChunkExcerpts.value = {
        ...sideEvidenceChunkExcerpts.value,
        ...payload.excerpts,
      }
    }
  } catch (error) {
    if (detailSideEvidenceRun.value?.run_id !== runId) return
    ragasCaseDetailError.value = {
      ...ragasCaseDetailError.value,
      [key]: errorText(error),
    }
  } finally {
    if (detailSideEvidenceRun.value?.run_id === runId) {
      ragasCaseDetailLoading.value = { ...ragasCaseDetailLoading.value, [key]: false }
    }
  }
}

function crossEndpointScoresForCase(caseId: string) {
  const runId = detailSideEvidenceRun.value?.run_id ?? ragasCasesRunId.value
  const precomputed = runId ? ragasCrossEndpointScores.value[ragasCrossScoresKey(runId, caseId)] : undefined
  if (precomputed && precomputed.length > 0) {
    return precomputed.map((row) => ({
      endpoint: String(row.endpoint),
      label: RAGAS_ENDPOINT_LABEL_MAP[String(row.endpoint)] ?? String(row.endpoint),
      executed: row.executed !== false,
      cp: row.cp ?? null,
      cr: row.cr ?? null,
      faithfulness: row.faithfulness ?? null,
      answer_relevancy: row.answer_relevancy ?? null,
      error: row.error ?? null,
    }))
  }
  const executedSet = new Set(ragasExecutedEndpoints.value)
  return ragasEndpointTabList.value.map((ep) => ({
    endpoint: ep,
    label: RAGAS_ENDPOINT_LABEL_MAP[ep] ?? ep,
    executed: executedSet.size > 0 ? executedSet.has(ep) : ep === activeSideEvidenceEndpoint.value,
    cp: null,
    cr: null,
    faithfulness: null,
    answer_relevancy: null,
    error: null,
  }))
}

function ragasScoreBadgeClass(val: number | null | undefined): string {
  if (typeof val !== 'number' || Number.isNaN(val)) {
    return 'border-line bg-surface-muted text-muted'
  }
  if (val >= 0.8) return 'border-ok-border bg-ok-bg/60 text-ok'
  if (val < 0.6) return 'border-fail-border bg-fail-bg/60 text-fail'
  return 'border-line bg-surface-muted text-ink'
}

function toggleRagasSelect(runId: string): void {
  const idx = ragasSelectedRunIds.value.indexOf(runId)
  if (idx >= 0) {
    ragasSelectedRunIds.value = ragasSelectedRunIds.value.filter((id) => id !== runId)
  } else if (ragasSelectedRunIds.value.length < 2) {
    ragasSelectedRunIds.value = [...ragasSelectedRunIds.value, runId]
  } else {
    ragasSelectedRunIds.value = [ragasSelectedRunIds.value[1], runId]
  }
}

const ragasComparePair = computed(() => {
  if (ragasSelectedRunIds.value.length !== 2) return null
  const base = sideEvidenceRuns.value.find((r) => r.run_id === ragasSelectedRunIds.value[0])
  const target = sideEvidenceRuns.value.find((r) => r.run_id === ragasSelectedRunIds.value[1])
  if (!base || !target) return null
  const warnings: string[] = []
  if ((base.judge_model || '') !== (target.judge_model || '')) {
    warnings.push(
      `裁判模型不一致（Base: ${base.judge_model || '未知'} vs Target: ${target.judge_model || '未知'}），换裁判即换尺子`,
    )
  }
  if (
    base.dataset_fingerprint &&
    target.dataset_fingerprint &&
    base.dataset_fingerprint !== target.dataset_fingerprint
  ) {
    warnings.push(
      `题库指纹不一致（${base.dataset_fingerprint.slice(0, 8)} vs ${target.dataset_fingerprint.slice(0, 8)}），跨版本对比仅供参考`,
    )
  }
  const metrics = [
    {
      key: 'context_precision',
      label: 'Context Precision (CP)',
      group: '检索',
      hint: RAGAS_METRIC_HINTS.context_precision,
    },
    {
      key: 'context_recall',
      label: 'Context Recall (CR)',
      group: '检索',
      hint: RAGAS_METRIC_HINTS.context_recall,
    },
    {
      key: 'faithfulness',
      label: 'Faithfulness（忠实度）',
      group: '生成',
      hint: RAGAS_METRIC_HINTS.faithfulness,
    },
    {
      key: 'answer_relevancy',
      label: 'Answer Relevancy（相关性）',
      group: '生成',
      hint: RAGAS_METRIC_HINTS.answer_relevancy,
    },
  ] as const
  const rows = metrics.map((m) => {
    const bv = base.summary?.[m.key] ?? null
    const tv = target.summary?.[m.key] ?? null
    const delta = bv !== null && tv !== null ? tv - bv : null
    return { ...m, base: bv, target: tv, delta }
  })
  return { base, target, warnings, rows }
})

let sideEvidenceDrawerTimer: ReturnType<typeof setTimeout> | null = null
let sideEvidenceLastDoneCount = -1

function stopSideEvidenceDrawerPolling(): void {
  if (sideEvidenceDrawerTimer !== null) {
    clearTimeout(sideEvidenceDrawerTimer)
    sideEvidenceDrawerTimer = null
  }
}

async function refreshSideEvidenceDrawer(runId: string, initial = false): Promise<void> {
  try {
    const detail = await fetchSideEvidence(runId)
    if (detailSideEvidenceRun.value?.run_id !== runId) return
    const prevRun = detailSideEvidenceRun.value
    const epDetail = detail.endpoints_detail ?? []
    detailSideEvidenceEndpoints.value = epDetail
    const epNames = epDetail.map((e) => String(e.endpoint))
    if (epDetail.length > 0) {
      if (!activeSideEvidenceEndpoint.value || !epNames.includes(activeSideEvidenceEndpoint.value)) {
        activeSideEvidenceEndpoint.value = String(epDetail[epDetail.length - 1].endpoint)
      }
    } else if (!activeSideEvidenceEndpoint.value) {
      activeSideEvidenceEndpoint.value =
        detail.endpoints?.[detail.endpoints.length - 1] ??
        (detail.query_variant === 'direct' ? 'retrieve' : 'rewrite')
    }
    const nextRun: SideEvidenceRun = {
      ...prevRun,
      status: detail.status ?? prevRun.status,
      judge_model: detail.judge_model ?? prevRun.judge_model,
      error: detail.error ?? null,
      progress: detail.progress ?? prevRun.progress,
      summary: detail.summary ?? prevRun.summary,
      endpoints: detail.endpoints?.length ? detail.endpoints : prevRun.endpoints,
      has_report: Boolean(detail.has_report ?? detail.report_path) || prevRun.has_report,
    }
    detailSideEvidenceRun.value = nextRun

    const nextDone = Number(detail.progress?.done ?? 0)
    const progressed = !initial && sideEvidenceLastDoneCount >= 0 && nextDone > sideEvidenceLastDoneCount
    const becameTerminal = !initial && !SIDE_EVIDENCE_TERMINAL.has(prevRun.status) && SIDE_EVIDENCE_TERMINAL.has(nextRun.status)
    sideEvidenceLastDoneCount = nextDone

    if (
      drawerOpen.value &&
      drawerSource.value === 'side-evidence' &&
      drawerMode.value === 'cases' &&
      (progressed || becameTerminal)
    ) {
      void loadRagasCasesPage(runId, { silent: true })
    }

    if (SIDE_EVIDENCE_TERMINAL.has(nextRun.status)) {
      stopSideEvidenceDrawerPolling()
      if (drawerMode.value === 'report' && nextRun.has_report && reportText.value === null) {
        void loadSideEvidenceReportInDrawer(runId)
      }
      if (!initial) {
        void loadSideEvidenceRuns()
      }
    } else if (drawerOpen.value && drawerSource.value === 'side-evidence') {
      stopSideEvidenceDrawerPolling()
      sideEvidenceDrawerTimer = setTimeout(() => void refreshSideEvidenceDrawer(runId, false), 3000)
    }
  } catch {
    if (initial) {
      detailSideEvidenceEndpoints.value = []
    }
  }
}

async function openSideEvidenceDrawer(
  run: SideEvidenceRun,
  initialMode: 'metrics' | 'cases' | 'report' = 'metrics',
): Promise<void> {
  stopSideEvidenceDrawerPolling()
  sideEvidenceLastDoneCount = -1
  drawerSource.value = 'side-evidence'
  detailRun.value = null
  detailSideEvidenceRun.value = { ...run }
  detailSideEvidenceEndpoints.value = []
  activeSideEvidenceEndpoint.value = ''
  resetRagasCasesState()
  resetRagasCaseFilters(false)
  drawerMode.value = initialMode
  if (reportRunId.value !== run.run_id) {
    reportRunId.value = null
    reportText.value = null
    reportError.value = null
  }
  drawerOpen.value = true
  await refreshSideEvidenceDrawer(run.run_id, true)
  if (detailSideEvidenceRun.value?.run_id !== run.run_id) return
  if (initialMode === 'cases') {
    await loadRagasCasesPage(run.run_id)
  } else if (initialMode === 'report' && detailSideEvidenceRun.value?.has_report && reportText.value === null) {
    await loadSideEvidenceReportInDrawer(run.run_id)
  }
}

function switchDrawerMode(mode: 'metrics' | 'cases' | 'report'): void {
  drawerMode.value = mode
  if (mode === 'report' && drawerSource.value === 'eval' && detailRun.value) {
    void loadEvalReportInDrawer(detailRun.value.id)
  } else if (mode === 'cases' && drawerSource.value === 'eval' && detailRun.value) {
    void loadEvalCasesInDrawer(detailRun.value.id)
  } else if (mode === 'cases' && drawerSource.value === 'side-evidence' && detailSideEvidenceRun.value) {
    const rid = detailSideEvidenceRun.value.run_id
    if (ragasCasesRunId.value !== rid || ragasCasesError.value) {
      void loadRagasCasesPage(rid)
    }
  } else if (
    mode === 'report' &&
    drawerSource.value === 'side-evidence' &&
    detailSideEvidenceRun.value?.has_report
  ) {
    void loadSideEvidenceReportInDrawer(detailSideEvidenceRun.value.run_id)
  }
}

async function handleDownloadSideEvidenceReport(runId: string): Promise<void> {
  if (reportDownloadingId.value) return
  reportDownloadingId.value = runId
  sideEvidenceRunsError.value = null
  try {
    const payload = await fetchSideEvidenceReport(runId)
    if (!payload.report) return
    const blob = new Blob([payload.report], { type: 'text/markdown;charset=utf-8' })
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = `side-evidence-${runId}.md`
    document.body.appendChild(link)
    link.click()
    document.body.removeChild(link)
    URL.revokeObjectURL(url)
  } catch (error) {
    sideEvidenceRunsError.value = errorText(error)
  } finally {
    reportDownloadingId.value = null
  }
}

async function handleDeleteSideEvidenceRun(run: SideEvidenceRun): Promise<void> {
  if (deletingSideEvidenceId.value || !SIDE_EVIDENCE_TERMINAL.has(run.status)) return
  try {
    await ElMessageBox.confirm(
      `确定永久删除 RAGAS 语义评测记录 ${run.run_id} 及其报告与逐题明细？此操作不可撤销。`,
      '删除 RAGAS 评测记录',
      {
        confirmButtonText: '确认删除',
        cancelButtonText: '取消',
        type: 'warning',
      },
    )
  } catch {
    return
  }
  deletingSideEvidenceId.value = run.run_id
  sideEvidenceRunsError.value = null
  try {
    await deleteSideEvidenceRun(run.run_id)
    sideEvidenceRuns.value = sideEvidenceRuns.value.filter((item) => item.run_id !== run.run_id)
    ragasSelectedRunIds.value = ragasSelectedRunIds.value.filter((id) => id !== run.run_id)
    if (sideEvidenceRunId.value === run.run_id) {
      stopSideEvidencePolling()
      sideEvidenceRunId.value = null
      sideEvidenceSummary.value = null
    }
    if (
      drawerOpen.value &&
      drawerSource.value === 'side-evidence' &&
      detailSideEvidenceRun.value?.run_id === run.run_id
    ) {
      drawerOpen.value = false
      detailSideEvidenceRun.value = null
    }
    ElMessage.success('已删除 RAGAS 评测记录')
  } catch (error) {
    sideEvidenceRunsError.value = errorText(error)
    ElMessage.error(errorText(error))
  } finally {
    deletingSideEvidenceId.value = null
  }
}

type SideEvidenceMenuCommand = 'report' | 'download' | 'delete'

function handleSideEvidenceCommand(run: SideEvidenceRun, cmd: SideEvidenceMenuCommand): void {
  if (cmd === 'report') {
    void openSideEvidenceDrawer(run, 'report')
  } else if (cmd === 'download') {
    void handleDownloadSideEvidenceReport(run.run_id)
  } else if (cmd === 'delete') {
    void handleDeleteSideEvidenceRun(run)
  }
}

function handleDrawerClosed(): void {
  reportLoading.value = false
  stopSideEvidenceDrawerPolling()
}

// ──────────────────────────────────────────────── 评测集详情与题目 CRUD 抽屉

const datasetDrawerOpen = ref(false)
const datasetDetailLoading = ref(false)
const datasetDetail = ref<EvalDatasetDetail | null>(null)
const datasetQuestionSearch = ref('')
const questionFormMode = ref<'none' | 'create' | 'edit'>('none')
const questionSaving = ref(false)
const editingQuestionId = ref('')
const questionDraft = reactive({
  id: '',
  query: '',
  type: 'factual',
  slice: '',
  note: '',
  reference: '',
})

const filteredDatasetQuestions = computed<EvalDatasetQuestion[]>(() => {
  const list = datasetDetail.value?.questions ?? []
  const q = datasetQuestionSearch.value.trim().toLowerCase()
  if (!q) return list
  return list.filter(
    (item) =>
      item.id.toLowerCase().includes(q) ||
      item.query.toLowerCase().includes(q) ||
      (item.type || '').toLowerCase().includes(q) ||
      (item.slice || '').toLowerCase().includes(q) ||
      (item.reference || '').toLowerCase().includes(q),
  )
})

async function openDatasetDrawer(item: EvalDatasetItem): Promise<void> {
  datasetDrawerOpen.value = true
  datasetDetailLoading.value = true
  questionFormMode.value = 'none'
  datasetQuestionSearch.value = ''
  try {
    datasetDetail.value = await fetchEvalDatasetDetail(item.id)
  } catch (err) {
    ElMessage.error(errorText(err))
    datasetDrawerOpen.value = false
  } finally {
    datasetDetailLoading.value = false
  }
}

function openCreateQuestion(): void {
  editingQuestionId.value = ''
  questionDraft.id = ''
  questionDraft.query = ''
  questionDraft.type = datasetDetail.value?.track === 'ragas' ? 'multi_hop' : 'factual'
  questionDraft.slice = ''
  questionDraft.note = ''
  questionDraft.reference = ''
  questionFormMode.value = 'create'
}

function openEditQuestion(q: EvalDatasetQuestion): void {
  editingQuestionId.value = q.id
  questionDraft.id = q.id
  questionDraft.query = q.query
  questionDraft.type = q.type || 'factual'
  questionDraft.slice = q.slice || ''
  questionDraft.note = q.note || ''
  questionDraft.reference = q.reference || ''
  questionFormMode.value = 'edit'
}

async function submitQuestionForm(): Promise<void> {
  if (!datasetDetail.value) return
  if (!questionDraft.query.trim()) {
    ElMessage.warning('请填写问题内容')
    return
  }
  questionSaving.value = true
  try {
    const res =
      questionFormMode.value === 'create'
        ? await addEvalDatasetQuestion(datasetDetail.value.id, {
            id: questionDraft.id.trim() || undefined,
            query: questionDraft.query.trim(),
            type: questionDraft.type.trim() || 'factual',
            slice: questionDraft.slice.trim(),
            note: questionDraft.note.trim(),
            reference: questionDraft.reference.trim(),
          })
        : await updateEvalDatasetQuestion(datasetDetail.value.id, editingQuestionId.value, {
            query: questionDraft.query.trim(),
            type: questionDraft.type.trim() || 'factual',
            slice: questionDraft.slice.trim(),
            note: questionDraft.note.trim(),
            reference: questionDraft.reference.trim(),
          })
    datasetDetail.value = res.dataset
    questionFormMode.value = 'none'
    const fpShort = (res.dataset.dataset_fingerprint || '').slice(0, 8)
    ElMessage.success(
      `题库已更新至 ${res.dataset.version}（指纹 ${fpShort}）` +
        (res.affected_runs > 0 ? `，${res.affected_runs} 条历史跑批已标为旧版题库` : ''),
    )
    await Promise.all([loadDatasets(), loadEvalRuns()])
  } catch (err) {
    ElMessage.error(errorText(err))
  } finally {
    questionSaving.value = false
  }
}

async function removeQuestion(q: EvalDatasetQuestion): Promise<void> {
  if (!datasetDetail.value) return
  try {
    await ElMessageBox.confirm(
      `确认删除题目「${q.id}」？删除后将递增题库版本并重算版本指纹。`,
      '删除题目',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  try {
    const res = await deleteEvalDatasetQuestion(datasetDetail.value.id, q.id)
    datasetDetail.value = res.dataset
    const fpShort = (res.dataset.dataset_fingerprint || '').slice(0, 8)
    ElMessage.success(
      `已删除题目，题库升至 ${res.dataset.version}（指纹 ${fpShort}）` +
        (res.affected_runs > 0 ? `，${res.affected_runs} 条历史跑批已标为旧版题库` : ''),
    )
    await Promise.all([loadDatasets(), loadEvalRuns()])
  } catch (err) {
    ElMessage.error(errorText(err))
  }
}

// ──────────────────────────────────────────────── 语义旁证（LLM #109）

const sideEvidenceRunId = ref<string | null>(null)
const sideEvidenceStatus = ref<string>('')
const sideEvidenceProgress = ref<{ done: number; total: number; current_endpoint?: string } | null>(null)
const sideEvidenceJudgeModel = ref<string | null>(null)
const sideEvidenceSummary = ref<{
  context_precision?: number | null
  context_recall?: number | null
  count?: number
  scored?: number
  unscored?: number
} | null>(null)
const sideEvidenceError = ref<string | null>(null)
const sideEvidenceRunError = ref<string | null>(null)
const sideEvidenceStarting = ref(false)
let sideEvidenceTimer: ReturnType<typeof setTimeout> | null = null

const sideEvidenceQueuedSince = ref<number | null>(null)
const sideEvidenceNow = ref(Date.now())
let sideEvidenceClock: ReturnType<typeof setInterval> | null = null

const SIDE_EVIDENCE_QUEUE_HINT_SECONDS = 45

const sideEvidenceQueuedFor = computed(() => {
  if (sideEvidenceStatus.value !== 'queued' || sideEvidenceQueuedSince.value === null) return 0
  return Math.max(0, Math.round((sideEvidenceNow.value - sideEvidenceQueuedSince.value) / 1000))
})

const sideEvidenceQueueHint = computed(() => {
  if (sideEvidenceQueuedFor.value < SIDE_EVIDENCE_QUEUE_HINT_SECONDS) return ''
  return `已排队 ${sideEvidenceQueuedFor.value} 秒还没开始跑：多半是队列里没有 Worker 在消费（检查 worker 容器 / celery 进程）。`
})

const sideEvidenceRuns = ref<SideEvidenceRun[]>([])
const sideEvidenceRunsLoading = ref(false)
const sideEvidenceRunsError = ref<string | null>(null)

async function loadSideEvidenceRuns(): Promise<void> {
  sideEvidenceRunsLoading.value = true
  try {
    const items = (await fetchSideEvidenceRuns(10)).items
    sideEvidenceRuns.value = items
    sideEvidenceRunsError.value = null
    const liveRun = items.find((item) => !SIDE_EVIDENCE_TERMINAL.has(item.status))
    if (liveRun && sideEvidenceRunId.value !== liveRun.run_id) {
      sideEvidenceRunId.value = liveRun.run_id
      sideEvidenceStatus.value = liveRun.status
      sideEvidenceSummary.value = liveRun.summary ?? null
      sideEvidenceJudgeModel.value = liveRun.judge_model ?? null
      sideEvidenceRunError.value = liveRun.error ?? null
      stopSideEvidencePolling()
      void pollSideEvidence(liveRun.run_id)
    }
  } catch (error) {
    sideEvidenceRunsError.value = errorText(error)
  } finally {
    sideEvidenceRunsLoading.value = false
  }
}

const SIDE_EVIDENCE_TERMINAL = new Set(['ok', 'partial', 'failed', 'cancelled', 'canceled'])

function stopSideEvidencePolling(): void {
  if (sideEvidenceTimer !== null) {
    clearTimeout(sideEvidenceTimer)
    sideEvidenceTimer = null
  }
}

async function pollSideEvidence(runId: string): Promise<void> {
  try {
    const state = await fetchSideEvidence(runId)
    if (sideEvidenceRunId.value !== runId) return
    sideEvidenceStatus.value = state.status
    const progress = state.progress
    sideEvidenceProgress.value =
      progress && typeof progress.done === 'number' && typeof progress.total === 'number'
        ? {
            done: progress.done,
            total: progress.total,
            current_endpoint: progress.current_endpoint,
          }
        : null
    sideEvidenceJudgeModel.value = state.judge_model ?? null
    sideEvidenceSummary.value = state.summary ?? null
    sideEvidenceRunError.value = state.error ?? null
    // 同步更新历史表对应行的状态与进度，让列表与顶部横幅实时一致
    sideEvidenceRuns.value = sideEvidenceRuns.value.map((row) =>
      row.run_id === runId
        ? {
            ...row,
            status: state.status,
            progress: state.progress ?? row.progress,
            judge_model: state.judge_model ?? row.judge_model,
            summary: state.summary ?? row.summary,
            error: state.error ?? null,
            has_report: Boolean(state.report_path) || row.has_report,
          }
        : row,
    )
    if (SIDE_EVIDENCE_TERMINAL.has(state.status)) {
      stopSideEvidencePolling()
      void loadSideEvidenceRuns()
      return
    }
  } catch (error) {
    sideEvidenceError.value = errorText(error)
    stopSideEvidencePolling()
    return
  }
  sideEvidenceTimer = setTimeout(() => void pollSideEvidence(runId), 3000)
}

async function startSideEvidence(): Promise<void> {
  if (sideEvidenceStarting.value) return
  sideEvidenceStarting.value = true
  sideEvidenceError.value = null
  sideEvidenceRunError.value = null
  stopSideEvidencePolling()
  try {
    const endpointsToRun: RagasEndpoint[] =
      selectedRagasEndpoints.value.length > 0 ? [...selectedRagasEndpoints.value] : ['rewrite']
    const started = await triggerSideEvidence({
      dataset_id: selectedRagasDatasetId.value || 'ragas-complex-v1',
      endpoints: endpointsToRun,
      query_variant: endpointsToRun.length === 1 && endpointsToRun[0] === 'retrieve' ? 'direct' : 'rewrite',
    })
    sideEvidenceRunId.value = started.run_id
    sideEvidenceStatus.value = started.status
    sideEvidenceSummary.value = null
    sideEvidenceJudgeModel.value = null
    sideEvidenceQueuedSince.value = Date.now()
    sideEvidenceNow.value = Date.now()
    void loadSideEvidenceRuns()
    void pollSideEvidence(started.run_id)
  } catch (error) {
    sideEvidenceError.value = errorText(error)
  } finally {
    sideEvidenceStarting.value = false
  }
}

onMounted(() => {
  void loadDatasets()
  void loadEvalRuns()
  void loadSideEvidenceRuns()
  void loadActiveRagasRoute()
  sideEvidenceClock = setInterval(() => {
    sideEvidenceNow.value = Date.now()
  }, 1000)
})

onUnmounted(() => {
  stopEvalRunPolling()
  stopSideEvidencePolling()
  stopSideEvidenceDrawerPolling()
  clearEvalSearchDebounce()
  clearRagasSearchDebounce()
  abortEvalCasesRequest()
  abortRagasCasesRequest()
  if (sideEvidenceClock !== null) {
    clearInterval(sideEvidenceClock)
    sideEvidenceClock = null
  }
})
</script>

<template>
  <section class="space-y-5">
    <PageHeader
      :title="pageMeta.title"
      :subtitle="pageMeta.subtitle"
    >
      <template #actions>
        <template v-if="activeTab === 'runs'">
          <el-button :loading="evalRunsLoading" @click="loadEvalRuns">刷新列表</el-button>
        </template>
        <template v-else-if="activeTab === 'datasets'">
          <el-button @click="feedbackDialogOpen = true">导出低分反馈草稿</el-button>
          <el-button type="primary" @click="importDialogOpen = true">导入评测集</el-button>
        </template>
        <template v-else>
          <el-button :loading="sideEvidenceRunsLoading" @click="loadSideEvidenceRuns">刷新列表</el-button>
        </template>
      </template>
    </PageHeader>

      <!-- ════════════════════════════════ 页面 1: 标准指标评测 ════════════════════════════════ -->
      <div v-if="activeTab === 'runs'">
        <div class="space-y-5">
          <!-- 顶部紧凑命令条 + 在跑进度横幅 -->
          <section class="card px-4 py-3.5 sm:px-5">
            <div class="flex flex-wrap items-center gap-3">
              <el-select
                v-model="selectedDatasetId"
                placeholder="选择数据集"
                class="w-full sm:w-56"
              >
                <el-option
                  v-for="ds in standardDatasets"
                  :key="ds.id"
                  :label="`${ds.name} (${ds.question_count}题)`"
                  :value="ds.id"
                />
              </el-select>

              <!-- 评测模式分段切换：检索阶梯（可多选） | Suite R -->
              <div
                role="radiogroup"
                aria-label="评测类型"
                class="inline-flex items-center gap-0.5 rounded-small border border-line/80 bg-surface-sunken p-0.5 text-xs"
              >
                <button
                  type="button"
                  role="radio"
                  :aria-checked="evalMode === 'ladder'"
                  data-testid="eval-mode-ladder"
                  class="pressable rounded-[6px] px-2.5 py-1 font-medium transition-colors duration-150"
                  :class="
                    evalMode === 'ladder'
                      ? 'bg-surface text-ink shadow-sm'
                      : 'text-muted hover:text-ink'
                  "
                  @click="evalMode = 'ladder'"
                >
                  检索阶梯
                </button>
                <button
                  type="button"
                  role="radio"
                  :aria-checked="evalMode === 'suite_r'"
                  data-testid="eval-mode-suite-r"
                  class="pressable rounded-[6px] px-2.5 py-1 font-medium transition-colors duration-150"
                  :class="
                    evalMode === 'suite_r'
                      ? 'bg-surface text-ink shadow-sm'
                      : 'text-muted hover:text-ink'
                  "
                  @click="evalMode = 'suite_r'"
                >
                  Suite R
                </button>
              </div>

              <!-- 检索阶梯多选器 -->
              <el-popover
                v-if="evalMode === 'ladder'"
                v-model:visible="stagePopoverOpen"
                placement="bottom-start"
                :width="390"
                trigger="click"
                :teleported="true"
              >
                <template #reference>
                  <button
                    type="button"
                    data-testid="eval-stage-multiselect-trigger"
                    class="pressable inline-flex h-8 w-full items-center justify-between gap-2 rounded-control border px-3 text-xs font-medium transition-colors duration-150 sm:w-64"
                    :class="
                      selectedStages.length === 0
                        ? 'border-warn-border bg-warn-bg/50 text-warn'
                        : 'border-line bg-surface text-ink hover:border-line-strong'
                    "
                  >
                    <span class="truncate">{{ stageSelectionLabel }}</span>
                    <span class="shrink-0 text-faint">▾</span>
                  </button>
                </template>

                <div class="space-y-2.5">
                  <div class="flex flex-wrap items-center gap-1.5 border-b border-line/70 pb-2">
                    <button
                      v-for="preset in ladderPresets"
                      :key="preset.key"
                      type="button"
                      :data-testid="`eval-preset-${preset.key}`"
                      class="pressable rounded-pill border px-2 py-0.5 text-[11px] font-medium transition-colors duration-150"
                      :class="
                        isPresetActive(preset.stages)
                          ? 'border-accent/40 bg-accent-soft text-accent'
                          : 'border-line bg-surface-muted/70 text-muted hover:border-line-strong hover:text-ink'
                      "
                      @click="applyLadderPreset(preset.stages)"
                    >
                      {{ preset.label }}
                    </button>
                    <div class="flex-1" />
                    <button
                      type="button"
                      data-testid="eval-preset-clear"
                      class="pressable text-[11px] text-faint transition-colors hover:text-fail"
                      :disabled="selectedStages.length === 0"
                      @click="clearLadderStages"
                    >
                      清空
                    </button>
                  </div>

                  <div class="max-h-72 space-y-1 overflow-y-auto pr-0.5">
                    <label
                      v-for="opt in ladderStageOptions"
                      :key="opt.value"
                      :data-testid="`eval-stage-option-${opt.value}`"
                      class="flex cursor-pointer items-center justify-between gap-2 rounded-small px-2 py-1.5 text-xs transition-colors hover:bg-surface-muted/80"
                      :class="selectedStages.includes(opt.value) ? 'bg-accent-soft/40 text-ink' : 'text-muted'"
                    >
                      <span class="flex min-w-0 items-center gap-2">
                        <input
                          type="checkbox"
                          class="h-3.5 w-3.5 shrink-0 accent-[var(--color-accent)]"
                          :checked="selectedStages.includes(opt.value)"
                          @change="toggleLadderStage(opt.value)"
                        />
                        <span class="truncate">{{ opt.label }}</span>
                      </span>
                      <span v-if="opt.badges.length > 0" class="flex shrink-0 items-center gap-1">
                        <span
                          v-for="badge in opt.badges"
                          :key="badge"
                          class="rounded-pill border border-line/80 bg-surface-muted px-1.5 py-0.5 text-[10px] font-medium text-muted"
                        >
                          {{ badge }}
                        </span>
                      </span>
                    </label>
                  </div>
                </div>
              </el-popover>

              <span
                v-else
                data-testid="eval-suite-r-hint"
                class="inline-flex h-8 items-center rounded-control border border-line/70 bg-surface-muted/60 px-3 text-xs text-muted"
              >
                受控 Research 缺口与引用回溯评测
              </span>

              <el-checkbox
                v-model="rebuildIndex"
                :disabled="evalMode === 'suite_r'"
              >
                强制重建隔离索引
              </el-checkbox>

              <div class="flex-1" />

              <el-button
                type="primary"
                data-testid="eval-start-btn"
                :loading="runStarting"
                :disabled="!canStartEval"
                @click="startEvalWithEstimate"
              >
                预估并运行
              </el-button>
            </div>

            <p v-if="runError" class="callout callout--fail mt-3">
              {{ runError }}
            </p>

            <!-- 在跑 / 排队中的精简实时进度横幅 -->
            <div
              v-if="activeRun && hasLiveEvalRun"
              class="mt-3.5 flex flex-wrap items-center gap-x-4 gap-y-2.5 rounded-control border border-indexing-border bg-indexing-bg/50 px-3.5 py-2.5"
            >
              <div class="flex flex-wrap items-center gap-2.5 text-xs">
                <span
                  class="inline-flex items-center rounded-pill border px-2 py-0.5 text-[11px] font-medium"
                  :class="statusPillMeta(activeRun.status, activeRun.summary_metrics?.partial).cls"
                >
                  {{ statusPillMeta(activeRun.status, activeRun.summary_metrics?.partial).label }}
                </span>
                <span class="font-mono text-ink">{{ activeRun.id }}</span>
                <span v-if="activeRun.progress?.current_stage" class="text-muted">
                  当前阶段 <span class="font-mono font-medium text-ink">{{ activeRun.progress.current_stage }}</span>
                </span>
              </div>

              <div
                v-if="activeRun.progress"
                class="flex min-w-[160px] flex-1 items-center gap-2.5"
              >
                <el-progress
                  class="flex-1"
                  :percentage="activeRunPercentage"
                  :stroke-width="6"
                  :show-text="false"
                />
                <span class="shrink-0 font-mono text-xs tabular-nums text-muted">
                  {{ activeRun.progress.done }} / {{ activeRun.progress.total }}
                </span>
              </div>

              <div class="flex items-center gap-2">
                <el-button
                  v-if="activeRun.summary_metrics?.stages_detail?.length || activeRun.summary_metrics?.summary"
                  size="small"
                  @click="openRunDrawer(activeRun, 'metrics')"
                >
                  实时详情
                </el-button>
                <el-button
                  size="small"
                  type="danger"
                  plain
                  :loading="cancellingRunId === activeRun.id"
                  @click="handleCancelRun(activeRun.id)"
                >
                  中断
                </el-button>
              </div>
            </div>

            <!-- 刚结束且异常的跑批提示 -->
            <div
              v-else-if="activeRun && activeRun.error"
              class="callout callout--fail mt-3 flex flex-wrap items-center justify-between gap-2 text-xs"
            >
              <span>
                <span class="font-mono font-medium">{{ activeRun.id }}</span>：{{ activeRun.error }}
              </span>
              <div class="flex items-center gap-2">
                <el-button size="small" link @click="openRunDrawer(activeRun, 'metrics')">查看详情</el-button>
                <el-button
                  v-if="isRunResumable(activeRun.status)"
                  size="small"
                  link
                  :loading="resumingRunId === activeRun.id"
                  @click="handleResumeRun(activeRun.id)"
                >
                  续跑
                </el-button>
              </div>
            </div>
          </section>

          <!-- 跑批历史表（首屏直见） -->
          <section class="card card-body space-y-3.5">
            <div class="flex flex-wrap items-center justify-between gap-2">
              <div class="flex flex-wrap items-center gap-2.5">
                <h2 class="section-title">跑批历史</h2>
                <span class="chip tabular-nums">{{ evalRuns.length }} 条</span>
                <span class="text-xs text-muted">勾选任意 2 条即可并排对比指标 Δ</span>
              </div>
              <div class="flex items-center gap-2">
                <el-button
                  v-if="!showComparePanel && evalRuns.length >= 2"
                  size="small"
                  @click="comparePanelOpen = true"
                >
                  并排对比
                </el-button>
                <el-button link size="small" :loading="evalRunsLoading" @click="loadEvalRuns">
                  刷新
                </el-button>
              </div>
            </div>

            <!-- 仅勾选 1 条时的轻提示条 -->
            <div
              v-if="selectedCompareIds.length === 1"
              class="callout callout--info flex flex-wrap items-center justify-between gap-2 text-xs"
            >
              <span>
                已选择基线 <span class="font-mono font-medium">{{ selectedCompareIds[0] }}</span>，请再勾选 1 条跑批记录开始对比。
              </span>
              <el-button link size="small" @click="clearCompareSelection">清空选择</el-button>
            </div>

            <p v-if="evalRunsError" class="callout callout--fail text-xs">
              {{ evalRunsError }}
            </p>
            <p v-else-if="evalRuns.length === 0" class="py-6 text-center text-sm text-muted">
              还没有跑批记录，请在上方选择数据集与阶段后点击「预估并运行」。
            </p>

            <el-table v-else :data="evalRuns" size="small" class="eval-history-table w-full">
              <el-table-column width="44" align="center">
                <template #header>
                  <span class="sr-only">选择对比</span>
                </template>
                <template #default="{ row }">
                  <el-checkbox
                    :model-value="isCompareChecked(row.id)"
                    :disabled="!isCompareChecked(row.id) && selectedCompareIds.length >= 2"
                    :aria-label="`选择 ${row.id} 参与对比`"
                    @change="toggleCompareRun(row.id)"
                  />
                </template>
              </el-table-column>

              <el-table-column label="Run ID" min-width="172">
                <template #default="{ row }">
                  <div class="flex flex-nowrap items-center gap-1.5 min-w-0">
                    <button
                      type="button"
                      class="pressable truncate font-mono text-xs text-ink hover:text-accent"
                      @click="openRunDrawer(row as EvalRunItem, 'metrics')"
                    >
                      {{ row.id }}
                    </button>
                    <span
                      v-if="row.is_baseline"
                      class="inline-flex shrink-0 items-center whitespace-nowrap rounded-pill border border-ok-border bg-ok-bg px-1.5 py-0.5 text-[10px] font-medium leading-none text-ok"
                    >
                      基线
                    </span>
                  </div>
                </template>
              </el-table-column>

              <el-table-column prop="dataset_id" label="评测集" min-width="168">
                <template #default="{ row }">
                  <div class="flex flex-nowrap items-center gap-1.5 min-w-0">
                    <span class="truncate font-mono text-xs text-ink" :title="row.dataset_id">{{ row.dataset_id }}</span>
                    <span
                      v-if="row.dataset_version"
                      class="shrink-0 font-mono text-[11px] text-muted"
                    >
                      {{ row.dataset_version }}
                    </span>
                    <el-tooltip
                      v-if="row.dataset_outdated"
                      :content="`当前记录基于旧版题库（${row.dataset_version || '—'} · ${(row.dataset_fingerprint || '').slice(0, 8) || '无指纹'}），最新题库为 ${row.latest_dataset_version || '—'} · ${(row.latest_dataset_fingerprint || '').slice(0, 8)}`"
                      placement="top"
                    >
                      <span
                        class="inline-flex shrink-0 items-center whitespace-nowrap rounded-pill border border-indexing-border bg-indexing-bg px-1.5 py-0.5 text-[10px] font-medium leading-none text-indexing"
                      >
                        旧版题库
                      </span>
                    </el-tooltip>
                  </div>
                </template>
              </el-table-column>

              <el-table-column label="阶段" min-width="108">
                <template #default="{ row }">
                  <el-tooltip
                    :content="row.stages?.length ? row.stages.join(', ') : row.run_type"
                    placement="top"
                    :show-after="200"
                  >
                    <span class="chip inline-flex max-w-full items-center whitespace-nowrap truncate font-mono text-[11px]">
                      {{ formatStageSummary(row.stages, row.run_type) }}
                    </span>
                  </el-tooltip>
                </template>
              </el-table-column>

              <el-table-column label="状态" width="148">
                <template #default="{ row }">
                  <div class="flex flex-nowrap items-center gap-1.5">
                    <span
                      class="inline-flex shrink-0 items-center whitespace-nowrap rounded-pill border px-2 py-0.5 text-[11px] font-medium leading-tight"
                      :class="statusPillMeta(row.status, row.summary_metrics?.partial).cls"
                    >
                      {{ statusPillMeta(row.status, row.summary_metrics?.partial).label }}
                    </span>
                    <span
                      v-if="row.progress && isRunActive(row.status)"
                      class="shrink-0 font-mono text-[11px] tabular-nums text-muted"
                    >
                      {{ row.progress.done }}/{{ row.progress.total }}
                    </span>
                  </div>
                </template>
              </el-table-column>

              <el-table-column label="操作" width="174" fixed="right" align="right">
                <template #default="{ row }">
                  <div class="eval-row-actions inline-flex flex-nowrap items-center justify-end gap-1.5">
                    <el-button
                      size="small"
                      type="primary"
                      plain
                      @click="openRunDrawer(row as EvalRunItem, 'metrics')"
                    >
                      总览
                    </el-button>
                    <el-button
                      size="small"
                      plain
                      @click="openRunDrawer(row as EvalRunItem, 'cases')"
                    >
                      明细
                    </el-button>

                    <el-dropdown
                      trigger="click"
                      placement="bottom-end"
                      @command="(cmd: RunMenuCommand) => handleRunCommand(row as EvalRunItem, cmd)"
                    >
                      <button
                        type="button"
                        class="pressable inline-flex h-7 w-7 items-center justify-center rounded-small border border-line bg-surface-muted text-muted hover:border-line-strong hover:text-ink"
                        :aria-label="`更多操作：${row.id}`"
                      >
                        <svg class="h-4 w-4" viewBox="0 0 20 20" fill="currentColor" aria-hidden="true">
                          <circle cx="4.5" cy="10" r="1.5" />
                          <circle cx="10" cy="10" r="1.5" />
                          <circle cx="15.5" cy="10" r="1.5" />
                        </svg>
                      </button>
                      <template #dropdown>
                        <el-dropdown-menu>
                          <el-dropdown-item
                            command="baseline"
                            :disabled="row.is_baseline || row.status !== 'ok' || baselineSubmittingId === row.id"
                          >
                            设为基线
                          </el-dropdown-item>
                          <el-dropdown-item
                            command="report"
                            :disabled="!isRunReportAvailable(row.status)"
                          >
                            Markdown 报告
                          </el-dropdown-item>
                          <el-dropdown-item
                            command="download"
                            :disabled="!isRunReportAvailable(row.status) || reportDownloadingId === row.id"
                          >
                            下载 .md
                          </el-dropdown-item>
                          <el-dropdown-item
                            v-if="row.run_type !== 'suite_r' && !isRunActive(row.status)"
                            command="rerun-stages"
                            divided
                            :disabled="rerunningRunId === row.id"
                          >
                            重跑指定阶段…
                          </el-dropdown-item>
                          <el-dropdown-item
                            v-if="isRunResumable(row.status)"
                            command="resume"
                            :disabled="resumingRunId === row.id"
                          >
                            续跑
                          </el-dropdown-item>
                          <el-dropdown-item
                            v-if="isRunActive(row.status)"
                            command="cancel"
                            divided
                            :disabled="cancellingRunId === row.id"
                          >
                            <span class="text-fail">中断</span>
                          </el-dropdown-item>
                          <el-dropdown-item
                            command="delete"
                            divided
                            :disabled="isRunActive(row.status) || deletingRunId === row.id"
                          >
                            <span :class="isRunActive(row.status) ? '' : 'text-fail'">
                              {{ isRunActive(row.status) ? '删除（运行中不可删）' : '删除记录' }}
                            </span>
                          </el-dropdown-item>
                        </el-dropdown-menu>
                      </template>
                    </el-dropdown>
                  </div>
                </template>
              </el-table-column>
            </el-table>
          </section>

          <!-- 集成式并排对比面板（勾选 2 条或点击「并排对比」展开） -->
          <section v-if="showComparePanel" class="card card-body space-y-4">
            <div class="flex flex-wrap items-center justify-between gap-2">
              <div class="flex items-center gap-2">
                <h2 class="section-title">Side-by-Side 并排对比</h2>
                <span class="chip">Δ = Target − Base</span>
              </div>
              <el-button link size="small" @click="clearCompareSelection">收起并清空</el-button>
            </div>

            <div class="flex flex-wrap items-center gap-2.5 rounded-control border border-line bg-surface-muted p-3">
              <el-select
                v-model="compareBaseRunId"
                placeholder="选择基线 Run (Base)"
                class="w-full sm:w-60"
                size="small"
                @change="syncCompareSelectionFromDropdowns"
              >
                <el-option
                  v-for="run in evalRuns"
                  :key="`base-${run.id}`"
                  :label="`${run.id} (${run.dataset_id}${run.is_baseline ? ' · 基线' : ''})`"
                  :value="run.id"
                />
              </el-select>

              <button
                type="button"
                class="pressable inline-flex h-7 items-center gap-1 rounded-small border border-line bg-surface px-2 text-xs text-muted hover:text-ink"
                title="对调 Base 与 Target"
                @click="swapCompareRuns"
              >
                ⇄
              </button>

              <el-select
                v-model="compareTargetRunId"
                placeholder="选择目标 Run (Target)"
                class="w-full sm:w-60"
                size="small"
                @change="syncCompareSelectionFromDropdowns"
              >
                <el-option
                  v-for="run in evalRuns"
                  :key="`target-${run.id}`"
                  :label="`${run.id} (${run.dataset_id}${run.is_baseline ? ' · 基线' : ''})`"
                  :value="run.id"
                />
              </el-select>

              <el-button
                type="primary"
                size="small"
                :loading="compareLoading"
                :disabled="!compareBaseRunId || !compareTargetRunId"
                @click="handleCompareRuns"
              >
                计算对比 Δ
              </el-button>
            </div>

            <p v-if="compareError" class="callout callout--fail text-xs">
              {{ compareError }}
            </p>

            <!-- 不可比阻断提示 -->
            <div v-if="compareResult && !compareResult.comparable" class="callout callout--warn">
              <p class="font-medium">不可比：已阻断指标 Δ 计算</p>
              <ul class="mt-1 list-disc pl-5 text-xs">
                <li v-for="reason in compareResult.reasons" :key="reason">{{ reason }}</li>
              </ul>
            </div>

            <!-- 可比总体与分题型 Δ -->
            <div v-if="compareResult && compareResult.comparable" class="space-y-4">
              <!-- 退步题优先展示（Regressions-first） -->
              <div
                v-if="(compareResult.regressions?.length ?? 0) > 0 || (compareResult.improvements?.length ?? 0) > 0"
                class="grid gap-3 md:grid-cols-2"
              >
                <div class="panel p-3.5 space-y-2">
                  <div class="flex items-center justify-between">
                    <span class="text-xs font-semibold text-fail">
                      退步题 Regressions（{{ compareResult.regressions?.length ?? 0 }}）
                    </span>
                    <span class="text-[11px] text-muted">优先排查</span>
                  </div>
                  <div
                    v-if="(compareResult.regressions?.length ?? 0) === 0"
                    class="text-xs text-muted"
                  >
                    无退步题目。
                  </div>
                  <ul v-else class="max-h-44 space-y-1.5 overflow-y-auto text-xs">
                    <li
                      v-for="item in compareResult.regressions"
                      :key="item.id"
                      class="rounded-small border border-fail-border/60 bg-fail-bg/40 px-2.5 py-1.5"
                    >
                      <div class="flex items-center justify-between gap-2">
                        <span class="font-mono font-medium text-ink">{{ item.id }}</span>
                        <span class="font-mono text-[11px] tabular-nums text-fail">
                          FullHit {{ fmtDelta(item.delta_full_hit, 2) }} · MRR {{ fmtDelta(item.delta_mrr, 3) }}
                        </span>
                      </div>
                      <p class="mt-0.5 truncate text-[11px] text-muted" :title="item.query">
                        {{ item.query }}
                      </p>
                    </li>
                  </ul>
                </div>

                <div class="panel p-3.5 space-y-2">
                  <div class="flex items-center justify-between">
                    <span class="text-xs font-semibold text-ok">
                      进步题 Improvements（{{ compareResult.improvements?.length ?? 0 }}）
                    </span>
                    <span class="text-[11px] text-muted">正向增益</span>
                  </div>
                  <div
                    v-if="(compareResult.improvements?.length ?? 0) === 0"
                    class="text-xs text-muted"
                  >
                    无进步题目。
                  </div>
                  <ul v-else class="max-h-44 space-y-1.5 overflow-y-auto text-xs">
                    <li
                      v-for="item in compareResult.improvements"
                      :key="item.id"
                      class="rounded-small border border-ok-border/60 bg-ok-bg/40 px-2.5 py-1.5"
                    >
                      <div class="flex items-center justify-between gap-2">
                        <span class="font-mono font-medium text-ink">{{ item.id }}</span>
                        <span class="font-mono text-[11px] tabular-nums text-ok">
                          FullHit {{ fmtDelta(item.delta_full_hit, 2) }} · MRR {{ fmtDelta(item.delta_mrr, 3) }}
                        </span>
                      </div>
                      <p class="mt-0.5 truncate text-[11px] text-muted" :title="item.query">
                        {{ item.query }}
                      </p>
                    </li>
                  </ul>
                </div>
              </div>

              <el-table :data="compareOverallRows" size="small">
                <el-table-column prop="metric" label="指标" min-width="180">
                  <template #default="{ row }">
                    <span class="font-mono text-xs text-ink">{{ row.metric }}</span>
                    <span
                      v-if="isLowerBetterMetric(row.metric)"
                      class="ml-1.5 text-[11px] text-muted"
                    >
                      (低优)
                    </span>
                  </template>
                </el-table-column>
                <el-table-column label="Base" width="128" align="right">
                  <template #default="{ row }">
                    <span class="font-mono text-xs tabular-nums text-muted">{{ fmtMetric(row.base, 4) }}</span>
                  </template>
                </el-table-column>
                <el-table-column label="Target" width="128" align="right">
                  <template #default="{ row }">
                    <span class="font-mono text-xs tabular-nums text-ink">{{ fmtMetric(row.target, 4) }}</span>
                  </template>
                </el-table-column>
                <el-table-column label="Δ (Target − Base)" width="160" align="right">
                  <template #default="{ row }">
                    <span
                      class="inline-flex items-center rounded-pill border px-2 py-0.5 font-mono text-xs font-medium tabular-nums"
                      :class="deltaBadgeClass(row.delta, row.metric)"
                    >
                      {{ fmtDelta(row.delta, 4) }}
                    </span>
                  </template>
                </el-table-column>
              </el-table>

              <div v-if="compareBySliceRows.length > 0" class="space-y-2">
                <h3 class="text-xs font-medium text-muted">分切片指标 Δ (by_slice)</h3>
                <el-table :data="compareBySliceRows" size="small">
                  <el-table-column prop="label" label="诊断切片" min-width="170" fixed="left" />
                  <el-table-column label="Δ hit@1" width="90" align="right">
                    <template #default="{ row }">
                      <span
                        class="inline-flex rounded-pill border px-1.5 py-0.5 font-mono text-[11px] tabular-nums"
                        :class="deltaBadgeClass(row.hit_at_1, 'hit_at_1')"
                      >
                        {{ fmtDelta(row.hit_at_1) }}
                      </span>
                    </template>
                  </el-table-column>
                  <el-table-column label="Δ MRR" width="90" align="right">
                    <template #default="{ row }">
                      <span
                        class="inline-flex rounded-pill border px-1.5 py-0.5 font-mono text-[11px] tabular-nums"
                        :class="deltaBadgeClass(row.mrr, 'mrr')"
                      >
                        {{ fmtDelta(row.mrr) }}
                      </span>
                    </template>
                  </el-table-column>
                  <el-table-column label="Δ NDCG" width="90" align="right">
                    <template #default="{ row }">
                      <span
                        class="inline-flex rounded-pill border px-1.5 py-0.5 font-mono text-[11px] tabular-nums"
                        :class="deltaBadgeClass(row.ndcg_at_k, 'ndcg_at_k')"
                      >
                        {{ fmtDelta(row.ndcg_at_k) }}
                      </span>
                    </template>
                  </el-table-column>
                  <el-table-column label="Δ Full-Hit" width="96" align="right">
                    <template #default="{ row }">
                      <span
                        class="inline-flex rounded-pill border px-1.5 py-0.5 font-mono text-[11px] tabular-nums"
                        :class="deltaBadgeClass(row.full_hit_at_k, 'full_hit_at_k')"
                      >
                        {{ fmtDelta(row.full_hit_at_k) }}
                      </span>
                    </template>
                  </el-table-column>
                  <el-table-column label="Δ R@K" width="90" align="right">
                    <template #default="{ row }">
                      <span
                        class="inline-flex rounded-pill border px-1.5 py-0.5 font-mono text-[11px] tabular-nums"
                        :class="deltaBadgeClass(row.recall_at_k, 'recall_at_k')"
                      >
                        {{ fmtDelta(row.recall_at_k) }}
                      </span>
                    </template>
                  </el-table-column>
                  <el-table-column label="Δ Token" width="92" align="right">
                    <template #default="{ row }">
                      <span
                        class="inline-flex rounded-pill border px-1.5 py-0.5 font-mono text-[11px] tabular-nums"
                        :class="deltaBadgeClass(row.avg_delivered_tokens, 'avg_delivered_tokens')"
                      >
                        {{ fmtDelta(row.avg_delivered_tokens, 1) }}
                      </span>
                    </template>
                  </el-table-column>
                </el-table>
              </div>

              <div v-if="compareByTypeRows.length > 0" class="space-y-2">
                <h3 class="text-xs font-medium text-muted">分题型指标 Δ (by_type)</h3>
                <el-table :data="compareByTypeRows" size="small">
                  <el-table-column prop="type" label="题型" min-width="120" fixed="left" />
                  <el-table-column label="Δ hit@1" width="90" align="right">
                    <template #default="{ row }">
                      <span
                        class="inline-flex rounded-pill border px-1.5 py-0.5 font-mono text-[11px] tabular-nums"
                        :class="deltaBadgeClass(row.hit_at_1, 'hit_at_1')"
                      >
                        {{ fmtDelta(row.hit_at_1) }}
                      </span>
                    </template>
                  </el-table-column>
                  <el-table-column label="Δ MRR" width="90" align="right">
                    <template #default="{ row }">
                      <span
                        class="inline-flex rounded-pill border px-1.5 py-0.5 font-mono text-[11px] tabular-nums"
                        :class="deltaBadgeClass(row.mrr, 'mrr')"
                      >
                        {{ fmtDelta(row.mrr) }}
                      </span>
                    </template>
                  </el-table-column>
                  <el-table-column label="Δ NDCG" width="90" align="right">
                    <template #default="{ row }">
                      <span
                        class="inline-flex rounded-pill border px-1.5 py-0.5 font-mono text-[11px] tabular-nums"
                        :class="deltaBadgeClass(row.ndcg_at_k, 'ndcg_at_k')"
                      >
                        {{ fmtDelta(row.ndcg_at_k) }}
                      </span>
                    </template>
                  </el-table-column>
                  <el-table-column label="Δ Full-Hit" width="96" align="right">
                    <template #default="{ row }">
                      <span
                        class="inline-flex rounded-pill border px-1.5 py-0.5 font-mono text-[11px] tabular-nums"
                        :class="deltaBadgeClass(row.full_hit_at_k, 'full_hit_at_k')"
                      >
                        {{ fmtDelta(row.full_hit_at_k) }}
                      </span>
                    </template>
                  </el-table-column>
                  <el-table-column label="Δ R@K" width="90" align="right">
                    <template #default="{ row }">
                      <span
                        class="inline-flex rounded-pill border px-1.5 py-0.5 font-mono text-[11px] tabular-nums"
                        :class="deltaBadgeClass(row.recall_at_k, 'recall_at_k')"
                      >
                        {{ fmtDelta(row.recall_at_k) }}
                      </span>
                    </template>
                  </el-table-column>
                  <el-table-column label="Δ CP@K" width="90" align="right">
                    <template #default="{ row }">
                      <span
                        class="inline-flex rounded-pill border px-1.5 py-0.5 font-mono text-[11px] tabular-nums"
                        :class="deltaBadgeClass(row.cp_at_k, 'cp_at_k')"
                      >
                        {{ fmtDelta(row.cp_at_k) }}
                      </span>
                    </template>
                  </el-table-column>
                  <el-table-column label="Δ CR@K" width="90" align="right">
                    <template #default="{ row }">
                      <span
                        class="inline-flex rounded-pill border px-1.5 py-0.5 font-mono text-[11px] tabular-nums"
                        :class="deltaBadgeClass(row.cr_at_k, 'cr_at_k')"
                      >
                        {{ fmtDelta(row.cr_at_k) }}
                      </span>
                    </template>
                  </el-table-column>
                  <el-table-column label="Δ Token" width="92" align="right">
                    <template #default="{ row }">
                      <span
                        class="inline-flex rounded-pill border px-1.5 py-0.5 font-mono text-[11px] tabular-nums"
                        :class="deltaBadgeClass(row.avg_delivered_tokens, 'avg_delivered_tokens')"
                      >
                        {{ fmtDelta(row.avg_delivered_tokens, 1) }}
                      </span>
                    </template>
                  </el-table-column>
                </el-table>
              </div>
            </div>
          </section>
        </div>
      </div>

      <!-- ════════════════════════════════ 页面 2: 评测集管理 ════════════════════════════════ -->
      <div v-else-if="activeTab === 'datasets'">
        <section class="card card-body space-y-4">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <div class="flex items-center gap-2.5">
              <h2 class="section-title">评测数据集注册表</h2>
              <span class="chip tabular-nums">{{ datasets.length }} 个</span>
            </div>
            <div class="flex flex-wrap items-center gap-2">
              <el-button size="small" @click="feedbackDialogOpen = true">导出低分反馈草稿</el-button>
              <el-button size="small" type="primary" @click="importDialogOpen = true">导入评测集</el-button>
              <el-button link size="small" :loading="datasetsLoading" @click="loadDatasets">刷新</el-button>
            </div>
          </div>

          <p v-if="datasetsError" class="callout callout--fail text-xs">
            {{ datasetsError }}
          </p>
          <div
            v-else-if="datasets.length === 0"
            class="flex flex-col items-center justify-center gap-3 rounded-control border border-dashed border-line py-10 text-center"
          >
            <p class="text-sm text-muted">暂无已导入的数据集。</p>
            <el-button size="small" type="primary" @click="importDialogOpen = true">导入评测集</el-button>
          </div>
          <el-table v-else :data="datasets" size="small">
            <el-table-column prop="id" label="ID" width="150">
              <template #default="{ row }">
                <span class="font-mono text-xs text-ink">{{ row.id }}</span>
              </template>
            </el-table-column>
            <el-table-column prop="name" label="名称" min-width="160" />
            <el-table-column label="评测轨" width="110">
              <template #default="{ row }">
                <span
                  class="inline-flex items-center whitespace-nowrap rounded-pill border px-2 py-0.5 text-[11px] font-medium"
                  :class="
                    row.track === 'ragas'
                      ? 'border-queued-border bg-queued-bg text-queued'
                      : 'border-accent/25 bg-accent-soft text-accent'
                  "
                >
                  {{ row.track === 'ragas' ? 'RAGAS 语义' : '标准指标' }}
                </span>
              </template>
            </el-table-column>
            <el-table-column prop="version" label="版本与指纹" width="150">
              <template #default="{ row }">
                <div class="flex items-center gap-1.5">
                  <span class="chip font-mono text-[11px]">{{ row.version }}</span>
                  <span
                    v-if="row.dataset_fingerprint"
                    class="font-mono text-[11px] text-muted"
                    :title="row.dataset_fingerprint"
                  >
                    {{ row.dataset_fingerprint.slice(0, 8) }}
                  </span>
                </div>
              </template>
            </el-table-column>
            <el-table-column prop="question_count" label="题数" width="80" align="right">
              <template #default="{ row }">
                <span class="font-mono text-xs tabular-nums text-ink">{{ row.question_count }}</span>
              </template>
            </el-table-column>
            <el-table-column prop="k" label="Top-K" width="76" align="right">
              <template #default="{ row }">
                <span class="font-mono text-xs tabular-nums text-muted">{{ row.k }}</span>
              </template>
            </el-table-column>
            <el-table-column prop="source" label="来源" width="96" />
            <el-table-column label="操作" width="116" fixed="right" align="right">
              <template #default="{ row }">
                <el-button
                  size="small"
                  type="primary"
                  plain
                  class="pressable"
                  @click="openDatasetDrawer(row as EvalDatasetItem)"
                >
                  管理题目
                </el-button>
              </template>
            </el-table-column>
          </el-table>
        </section>
      </div>

      <!-- ════════════════════════════════ 页面 3: RAGAS 语义评测 ════════════════════════════════ -->
      <div v-else>
        <div class="space-y-5">
          <!-- 与标准指标评测对齐的一等公民顶部命令条 -->
          <section class="card px-4 py-3.5 sm:px-5">
            <div class="flex flex-wrap items-center gap-3">
              <el-select
                v-model="selectedRagasDatasetId"
                placeholder="选择 RAGAS 题库"
                class="w-full sm:w-64"
              >
                <el-option
                  v-for="ds in ragasDatasets"
                  :key="ds.id"
                  :label="`${ds.name} (${ds.question_count}题)`"
                  :value="ds.id"
                />
              </el-select>

              <!-- 多接口对比选择器（对齐标准指标评测的阶梯选择器） -->
              <el-popover
                v-model:visible="ragasEndpointPopoverOpen"
                placement="bottom-start"
                :width="360"
                trigger="click"
              >
                <template #reference>
                  <button
                    type="button"
                    aria-label="选择 RAGAS 对比接口"
                    class="pressable inline-flex h-8 items-center gap-2 rounded-small border border-line bg-surface px-3 text-xs font-medium text-ink transition-colors hover:border-line-strong"
                  >
                    <span class="text-muted">对比接口</span>
                    <span class="font-mono text-ink">
                      {{ formatRagasEndpointsLabel(selectedRagasEndpoints) }}
                    </span>
                    <span class="text-[10px] text-faint">▾</span>
                  </button>
                </template>
                <div class="space-y-3 p-1">
                  <div class="flex items-center justify-between">
                    <span class="text-xs font-semibold text-ink">选择要评测对比的数据面接口</span>
                    <span class="font-mono text-[11px] text-muted">
                      已选 {{ selectedRagasEndpoints.length }} / 4
                    </span>
                  </div>
                  <div class="flex flex-wrap gap-1.5">
                    <button
                      v-for="preset in RAGAS_ENDPOINT_PRESETS"
                      :key="preset.label"
                      type="button"
                      class="pressable rounded-pill border border-line bg-surface-muted px-2.5 py-0.5 text-[11px] text-muted transition-colors hover:border-accent/50 hover:text-ink"
                      @click="applyRagasEndpointPreset(preset.endpoints)"
                    >
                      {{ preset.label }}
                    </button>
                  </div>
                  <div class="space-y-1.5">
                    <label
                      v-for="opt in RAGAS_ENDPOINT_OPTIONS"
                      :key="opt.value"
                      class="flex cursor-pointer items-start gap-2.5 rounded-small border px-2.5 py-2 transition-colors"
                      :class="
                        selectedRagasEndpoints.includes(opt.value)
                          ? 'border-accent/45 bg-accent/5'
                          : 'border-line/70 bg-surface hover:border-line-strong'
                      "
                    >
                      <input
                        type="checkbox"
                        class="mt-0.5 h-3.5 w-3.5 cursor-pointer accent-[var(--color-accent)]"
                        :checked="selectedRagasEndpoints.includes(opt.value)"
                        @change="toggleRagasEndpoint(opt.value)"
                      />
                      <div class="min-w-0 flex-1">
                        <div class="flex items-center gap-1.5">
                          <span class="text-xs font-medium text-ink">{{ opt.label }}</span>
                          <code class="font-mono text-[10px] text-muted">{{ opt.path }}</code>
                        </div>
                        <p class="mt-0.5 text-[11px] text-muted">{{ opt.desc }}</p>
                      </div>
                    </label>
                  </div>
                </div>
              </el-popover>

              <!-- 实时裁判路由预览（点击可跳模型配置页） -->
              <RouterLink
                to="/admin/models"
                class="inline-flex items-center gap-1.5 rounded-pill border border-line bg-surface-muted px-2.5 py-1 text-[11px] text-muted transition-colors hover:border-accent/40 hover:text-ink"
                title="点击前往模型配置修改 ragas_eval 场景路由"
              >
                <span>裁判路由</span>
                <span class="font-mono font-medium text-ink">
                  {{ activeRagasRoute?.model || sideEvidenceJudgeModel || '.env 默认' }}
                </span>
                <span class="text-faint">({{ activeRagasRoute?.effective_role || 'default' }})</span>
              </RouterLink>

              <span class="rounded-pill border border-queued-border bg-queued-bg px-2 py-0.5 text-[11px] text-queued">
                非阻断体检
              </span>

              <div class="flex-1" />

              <el-button
                type="primary"
                class="pressable"
                :loading="sideEvidenceStarting"
                :disabled="sideEvidenceStatus === 'running' || sideEvidenceStatus === 'queued'"
                @click="startSideEvidence"
              >
                开始 RAGAS 评测
              </el-button>
            </div>

            <p v-if="sideEvidenceError !== null" class="callout callout--fail mt-3 text-xs">
              {{ sideEvidenceError }}
            </p>

            <!-- 实时在跑 / 排队横幅（与 Tab 1 视觉完全一致） -->
            <div
              v-if="sideEvidenceRunId !== null && !SIDE_EVIDENCE_TERMINAL.has(sideEvidenceStatus)"
              class="mt-3.5 flex flex-wrap items-center gap-x-4 gap-y-2.5 rounded-control border border-indexing-border bg-indexing-bg/50 px-3.5 py-2.5"
            >
              <div class="flex flex-wrap items-center gap-2.5 text-xs">
                <span
                  class="inline-flex items-center rounded-pill border px-2 py-0.5 text-[11px] font-medium"
                  :class="statusPillMeta(sideEvidenceStatus).cls"
                >
                  {{ statusPillMeta(sideEvidenceStatus).label }}
                </span>
                <span class="font-mono text-ink">{{ sideEvidenceRunId }}</span>
                <span v-if="sideEvidenceJudgeModel" class="text-muted">
                  裁判 <span class="font-mono text-ink">{{ sideEvidenceJudgeModel }}</span>
                </span>
                <span v-if="sideEvidenceProgress?.current_endpoint" class="chip font-mono text-[11px]">
                  当前接口：{{ RAGAS_ENDPOINT_LABEL_MAP[sideEvidenceProgress.current_endpoint] ?? sideEvidenceProgress.current_endpoint }}
                </span>
              </div>

              <div
                v-if="sideEvidenceStatus === 'running' && sideEvidenceProgress !== null"
                class="flex min-w-[160px] flex-1 items-center gap-2.5"
              >
                <el-progress
                  class="flex-1"
                  :percentage="Math.round((sideEvidenceProgress.done / Math.max(1, sideEvidenceProgress.total)) * 100)"
                  :stroke-width="6"
                  :show-text="false"
                />
                <span class="shrink-0 font-mono text-xs tabular-nums text-muted">
                  {{ sideEvidenceProgress.done }} / {{ sideEvidenceProgress.total }}
                </span>
              </div>
            </div>

            <!-- 刚结束且带摘要的紧凑回执条 -->
            <div
              v-else-if="sideEvidenceRunId !== null && sideEvidenceSummary"
              class="mt-3.5 flex flex-wrap items-center justify-between gap-3 rounded-control border border-line bg-surface-muted px-3.5 py-2.5 text-xs"
            >
              <div class="flex flex-wrap items-center gap-3">
                <span
                  class="inline-flex items-center rounded-pill border px-2 py-0.5 text-[11px] font-medium"
                  :class="statusPillMeta(sideEvidenceStatus).cls"
                >
                  {{ statusPillMeta(sideEvidenceStatus).label }}
                </span>
                <span class="font-mono text-ink">{{ sideEvidenceRunId }}</span>
                <span class="font-mono tabular-nums text-muted">
                  CP <strong class="text-ink">{{ formatPercent(sideEvidenceSummary.context_precision) }}</strong> ·
                  CR <strong class="text-ink">{{ formatPercent(sideEvidenceSummary.context_recall) }}</strong> ·
                  已评 {{ sideEvidenceSummary.scored ?? 0 }} / 未评 {{ sideEvidenceSummary.unscored ?? 0 }}
                </span>
              </div>
              <el-button
                size="small"
                type="primary"
                plain
                @click="
                  openSideEvidenceDrawer(
                    {
                      run_id: sideEvidenceRunId,
                      status: sideEvidenceStatus,
                      judge_model: sideEvidenceJudgeModel,
                      error: sideEvidenceRunError,
                      summary: sideEvidenceSummary,
                      has_report: true,
                    },
                    'metrics',
                  )
                "
              >
                查看详情
              </el-button>
            </div>

            <p v-if="sideEvidenceRunError" class="callout callout--warn mt-3 text-xs">
              {{ sideEvidenceRunError }}
            </p>
            <p v-if="sideEvidenceQueueHint" class="callout callout--warn mt-3 text-xs">
              {{ sideEvidenceQueueHint }}
            </p>
          </section>

          <!-- 旁证历史表（与 Tab 1 跑批历史表完全统一风格） -->
          <section class="card card-body space-y-3.5">
            <div class="flex flex-wrap items-center justify-between gap-2">
              <div class="flex flex-wrap items-center gap-2.5">
                <h2 class="section-title">旁证历史</h2>
                <span class="chip tabular-nums">{{ sideEvidenceRuns.length }} 条</span>
                <span class="text-xs text-muted">换裁判等于换尺子，不同裁判模型的分数不可直接横向对比</span>
              </div>
              <el-button link size="small" :loading="sideEvidenceRunsLoading" @click="loadSideEvidenceRuns">
                刷新
              </el-button>
            </div>

            <p v-if="sideEvidenceRunsError !== null" class="callout callout--fail text-xs">
              {{ sideEvidenceRunsError }}
            </p>
            <p v-else-if="sideEvidenceRuns.length === 0" class="py-6 text-center text-sm text-muted">
              还没有旁证跑批记录，可点击上方「触发一次评测」发起一轮 LLM 裁判旁证。
            </p>

            <el-table v-else :data="sideEvidenceRuns" size="small" class="eval-history-table w-full">
              <el-table-column width="40" align="center">
                <template #default="{ row }">
                  <input
                    type="checkbox"
                    class="h-3.5 w-3.5 cursor-pointer accent-[var(--color-accent)]"
                    :checked="ragasSelectedRunIds.includes(row.run_id)"
                    :aria-label="`勾选对比 ${row.run_id}`"
                    @change="toggleRagasSelect(row.run_id)"
                  />
                </template>
              </el-table-column>

              <el-table-column label="Run ID" width="148">
                <template #default="{ row }">
                  <button
                    type="button"
                    class="pressable whitespace-nowrap font-mono text-xs text-ink hover:text-accent"
                    @click="openSideEvidenceDrawer(row as SideEvidenceRun, 'metrics')"
                  >
                    {{ row.run_id }}
                  </button>
                </template>
              </el-table-column>

              <el-table-column label="题库与版本" min-width="196">
                <template #default="{ row }">
                  <div class="flex flex-nowrap items-center gap-1.5 min-w-0">
                    <span class="truncate font-mono text-xs text-ink" :title="row.dataset_id || 'answers_v1'">
                      {{ row.dataset_id || 'answers_v1' }}
                    </span>
                    <span v-if="row.dataset_version" class="shrink-0 font-mono text-[11px] text-muted">
                      {{ row.dataset_version }}
                    </span>
                    <el-tooltip
                      v-if="isRagasRunOutdated(row as SideEvidenceRun)"
                      :content="`历史题库：${row.dataset_version || '—'} (${(row.dataset_fingerprint || '').slice(0, 8)}) · 最新：${latestDatasetFor(row.dataset_id)?.version || '—'} (${(latestDatasetFor(row.dataset_id)?.dataset_fingerprint || '').slice(0, 8)})`"
                      placement="top"
                    >
                      <span
                        class="inline-flex shrink-0 items-center whitespace-nowrap rounded-pill border border-indexing-border bg-indexing-bg px-1.5 py-0.5 text-[10px] font-medium leading-none text-indexing"
                      >
                        旧版题库
                      </span>
                    </el-tooltip>
                  </div>
                </template>
              </el-table-column>

              <el-table-column label="对比接口" width="120">
                <template #default="{ row }">
                  <el-tooltip
                    :content="(row.endpoints && row.endpoints.length ? row.endpoints : [row.query_variant || 'rewrite']).map((e: string) => RAGAS_ENDPOINT_LABEL_MAP[e] || e).join(' · ')"
                    placement="top"
                  >
                    <span class="chip inline-flex max-w-full items-center whitespace-nowrap truncate font-mono text-[11px]">
                      {{ formatRagasEndpointsLabel(row.endpoints, row.query_variant) }}
                    </span>
                  </el-tooltip>
                </template>
              </el-table-column>

              <el-table-column label="状态" width="144">
                <template #default="{ row }">
                  <div class="flex flex-nowrap items-center gap-1.5">
                    <span
                      class="inline-flex shrink-0 items-center whitespace-nowrap rounded-pill border px-2 py-0.5 text-[11px] font-medium leading-tight"
                      :class="statusPillMeta(row.status).cls"
                    >
                      {{ statusPillMeta(row.status).label }}
                    </span>
                    <span
                      v-if="!SIDE_EVIDENCE_TERMINAL.has(row.status) && row.progress && (row.progress.total ?? 0) > 0"
                      class="whitespace-nowrap font-mono text-[11px] tabular-nums text-muted"
                    >
                      {{ row.progress.done ?? 0 }}/{{ row.progress.total }}
                    </span>
                  </div>
                </template>
              </el-table-column>

              <el-table-column width="74" align="right">
                <template #header>
                  <span class="inline-flex items-center justify-end gap-1 whitespace-nowrap">
                    <span>CP</span>
                    <InfoHint :text="RAGAS_METRIC_HINTS.context_precision" label="Context Precision 说明" />
                  </span>
                </template>
                <template #default="{ row }">
                  <span class="whitespace-nowrap font-mono text-xs tabular-nums text-ink">
                    {{ row.summary ? formatPercent(row.summary.context_precision) : '—' }}
                  </span>
                </template>
              </el-table-column>

              <el-table-column width="74" align="right">
                <template #header>
                  <span class="inline-flex items-center justify-end gap-1 whitespace-nowrap">
                    <span>CR</span>
                    <InfoHint :text="RAGAS_METRIC_HINTS.context_recall" label="Context Recall 说明" />
                  </span>
                </template>
                <template #default="{ row }">
                  <span class="whitespace-nowrap font-mono text-xs tabular-nums text-ink">
                    {{ row.summary ? formatPercent(row.summary.context_recall) : '—' }}
                  </span>
                </template>
              </el-table-column>

              <el-table-column width="82" align="right">
                <template #header>
                  <span class="inline-flex items-center justify-end gap-1 whitespace-nowrap">
                    <span>Faith</span>
                    <InfoHint :text="RAGAS_METRIC_HINTS.faithfulness" label="Faithfulness 说明" />
                  </span>
                </template>
                <template #default="{ row }">
                  <span class="whitespace-nowrap font-mono text-xs tabular-nums text-ink">
                    {{
                      row.summary?.faithfulness != null
                        ? formatPercent(row.summary.faithfulness)
                        : '—'
                    }}
                  </span>
                </template>
              </el-table-column>

              <el-table-column width="78" align="right">
                <template #header>
                  <span class="inline-flex items-center justify-end gap-1 whitespace-nowrap">
                    <span>Rel</span>
                    <InfoHint :text="RAGAS_METRIC_HINTS.answer_relevancy" label="Answer Relevancy 说明" />
                  </span>
                </template>
                <template #default="{ row }">
                  <span class="whitespace-nowrap font-mono text-xs tabular-nums text-ink">
                    {{
                      row.summary?.answer_relevancy != null
                        ? formatPercent(row.summary.answer_relevancy)
                        : '—'
                    }}
                  </span>
                </template>
              </el-table-column>

              <el-table-column label="裁判模型" min-width="136" show-overflow-tooltip>
                <template #default="{ row }">
                  <span class="whitespace-nowrap font-mono text-xs text-muted">{{ row.judge_model || '默认裁判' }}</span>
                </template>
              </el-table-column>

              <el-table-column label="操作" width="174" fixed="right" align="right">
                <template #default="{ row }">
                  <div class="eval-row-actions inline-flex flex-nowrap items-center justify-end gap-1.5">
                    <el-button
                      size="small"
                      type="primary"
                      plain
                      @click="openSideEvidenceDrawer(row as SideEvidenceRun, 'metrics')"
                    >
                      总览
                    </el-button>
                    <el-button
                      size="small"
                      plain
                      @click="openSideEvidenceDrawer(row as SideEvidenceRun, 'cases')"
                    >
                      明细
                    </el-button>

                    <el-dropdown
                      trigger="click"
                      placement="bottom-end"
                      @command="(cmd: SideEvidenceMenuCommand) => handleSideEvidenceCommand(row as SideEvidenceRun, cmd)"
                    >
                      <button
                        type="button"
                        class="pressable inline-flex h-7 w-7 items-center justify-center rounded-small border border-line bg-surface-muted text-muted hover:border-line-strong hover:text-ink"
                        :aria-label="`更多操作：${row.run_id}`"
                      >
                        <svg class="h-4 w-4" viewBox="0 0 20 20" fill="currentColor" aria-hidden="true">
                          <circle cx="4.5" cy="10" r="1.5" />
                          <circle cx="10" cy="10" r="1.5" />
                          <circle cx="15.5" cy="10" r="1.5" />
                        </svg>
                      </button>
                      <template #dropdown>
                        <el-dropdown-menu>
                          <el-dropdown-item command="report" :disabled="!row.has_report">
                            Markdown 报告
                          </el-dropdown-item>
                          <el-dropdown-item
                            command="download"
                            :disabled="!row.has_report || reportDownloadingId === row.run_id"
                          >
                            下载 .md
                          </el-dropdown-item>
                          <el-dropdown-item
                            command="delete"
                            divided
                            :disabled="!SIDE_EVIDENCE_TERMINAL.has(row.status) || deletingSideEvidenceId === row.run_id"
                          >
                            <span :class="SIDE_EVIDENCE_TERMINAL.has(row.status) ? 'text-fail' : ''">
                              {{ !SIDE_EVIDENCE_TERMINAL.has(row.status) ? '删除（运行中不可删）' : '删除记录' }}
                            </span>
                          </el-dropdown-item>
                        </el-dropdown-menu>
                      </template>
                    </el-dropdown>
                  </div>
                </template>
              </el-table-column>
            </el-table>
          </section>

          <!-- RAGAS 双 Run 四维 Δ 并排对比卡片 -->
          <section v-if="ragasComparePair" class="card card-body space-y-3">
            <div class="flex flex-wrap items-center justify-between gap-2">
              <div class="flex flex-wrap items-center gap-2">
                <h2 class="section-title">RAGAS 四维并排对比</h2>
                <span class="chip font-mono text-[11px]">
                  Base: {{ ragasComparePair.base.run_id }}
                </span>
                <span class="text-xs text-faint">vs</span>
                <span class="chip font-mono text-[11px]">
                  Target: {{ ragasComparePair.target.run_id }}
                </span>
              </div>
              <el-button link size="small" @click="ragasSelectedRunIds = []">清空对比</el-button>
            </div>

            <div
              v-if="ragasComparePair.warnings.length > 0"
              class="callout callout--warn text-xs space-y-1"
            >
              <p class="font-medium">跨尺子 / 跨版本提示（Δ 仅供参考）：</p>
              <ul class="list-disc pl-4">
                <li v-for="w in ragasComparePair.warnings" :key="w">{{ w }}</li>
              </ul>
            </div>

            <el-table :data="ragasComparePair.rows" size="small">
              <el-table-column prop="group" label="分组" width="76">
                <template #default="{ row }">
                  <span class="chip text-[11px]">{{ row.group }}</span>
                </template>
              </el-table-column>
              <el-table-column prop="label" label="RAGAS 指标" min-width="220">
                <template #default="{ row }">
                  <span class="inline-flex items-center gap-1.5">
                    <span>{{ row.label }}</span>
                    <InfoHint v-if="row.hint" :text="row.hint" :label="`${row.label} 说明`" />
                  </span>
                </template>
              </el-table-column>
              <el-table-column label="Base" width="110" align="right">
                <template #default="{ row }">
                  <span class="font-mono text-xs tabular-nums text-muted">
                    {{ row.base != null ? formatPercent(row.base) : '—' }}
                  </span>
                </template>
              </el-table-column>
              <el-table-column label="Target" width="110" align="right">
                <template #default="{ row }">
                  <span class="font-mono text-xs tabular-nums text-ink">
                    {{ row.target != null ? formatPercent(row.target) : '—' }}
                  </span>
                </template>
              </el-table-column>
              <el-table-column label="Δ (Target − Base)" width="140" align="right">
                <template #default="{ row }">
                  <span
                    class="font-mono text-xs font-medium tabular-nums"
                    :class="
                      row.delta == null
                        ? 'text-muted'
                        : row.delta > 0.0001
                          ? 'text-ok'
                          : row.delta < -0.0001
                            ? 'text-fail'
                            : 'text-muted'
                    "
                  >
                    {{ row.delta != null ? fmtDelta(row.delta, 4) : '—' }}
                  </span>
                </template>
              </el-table-column>
            </el-table>
          </section>
        </div>
      </div>

    <!-- ════════════════════════════════ 单层全高右侧抽屉（详情 + Markdown 报告） ════════════════════════════════ -->
    <el-drawer
      v-model="drawerOpen"
      direction="rtl"
      size="min(1180px, 94vw)"
      :body-class="drawerMode === 'cases' ? '!pt-0' : ''"
      append-to-body
      :show-close="true"
      @closed="handleDrawerClosed"
    >
      <template #header>
        <div class="flex flex-wrap items-center justify-between gap-3 pr-2">
          <!-- 抽屉左侧标题与状态元数据 -->
          <div v-if="drawerSource === 'eval' && detailRun" class="flex min-w-0 flex-wrap items-center gap-2.5">
            <span class="font-mono text-sm font-semibold text-ink">{{ detailRun.id }}</span>
            <span class="chip font-mono text-[11px]">{{ detailRun.dataset_id }}</span>
            <span
              class="inline-flex items-center rounded-pill border px-2 py-0.5 text-[11px] font-medium"
              :class="statusPillMeta(detailRun.status, detailRun.summary_metrics?.partial).cls"
            >
              {{ statusPillMeta(detailRun.status, detailRun.summary_metrics?.partial).label }}
            </span>
            <span
              v-if="detailRun.is_baseline"
              class="inline-flex items-center rounded-pill border border-ok-border bg-ok-bg px-2 py-0.5 text-[11px] font-medium text-ok"
            >
              当前基线
            </span>
            <span
              v-if="detailRun.dataset_outdated"
              class="inline-flex items-center rounded-pill border border-indexing-border bg-indexing-bg px-2 py-0.5 text-[11px] font-medium text-indexing"
              :title="`历史题库：${detailRun.dataset_version || '—'} (${(detailRun.dataset_fingerprint || '').slice(0, 8)}) · 最新题库：${detailRun.latest_dataset_version || '—'} (${(detailRun.latest_dataset_fingerprint || '').slice(0, 8)})`"
            >
              旧版题库 · 与最新不匹配
            </span>
            <span v-if="detailRun.progress && isRunActive(detailRun.status)" class="font-mono text-xs tabular-nums text-muted">
              进度 {{ detailRun.progress.done }} / {{ detailRun.progress.total }}
            </span>
          </div>
          <div v-else-if="detailSideEvidenceRun" class="flex min-w-0 flex-wrap items-center gap-2.5">
            <span class="font-mono text-sm font-semibold text-ink">{{ detailSideEvidenceRun.run_id }}</span>
            <span class="chip text-[11px]">RAGAS 语义评测</span>
            <span
              class="inline-flex items-center rounded-pill border px-2 py-0.5 text-[11px] font-medium"
              :class="statusPillMeta(detailSideEvidenceRun.status).cls"
            >
              {{ statusPillMeta(detailSideEvidenceRun.status).label }}
            </span>
            <span
              v-if="detailSideEvidenceRun.judge_model || parsedSideEvidenceJudgeFromReport"
              class="chip font-mono text-[11px]"
            >
              {{ detailSideEvidenceRun.judge_model || parsedSideEvidenceJudgeFromReport }}
            </span>
          </div>

          <!-- 抽屉右侧：分段视图切换 + 动作（阶梯评测与语义旁证完全统一） -->
          <div v-if="drawerSource === 'eval' && detailRun" class="flex flex-wrap items-center gap-2">
            <div
              class="inline-flex items-center rounded-control border border-line bg-surface-sunken p-0.5"
              role="tablist"
              aria-label="详情视图切换"
            >
              <button
                type="button"
                role="tab"
                :aria-selected="drawerMode === 'metrics'"
                class="pressable rounded-small px-3 py-1 text-xs font-medium transition-colors"
                :class="
                  drawerMode === 'metrics'
                    ? 'bg-surface text-ink shadow-sm'
                    : 'text-muted hover:text-ink'
                "
                @click="switchDrawerMode('metrics')"
              >
                指标总览
              </button>
              <button
                type="button"
                role="tab"
                :aria-selected="drawerMode === 'cases'"
                class="pressable inline-flex items-center gap-1 rounded-small px-3 py-1 text-xs font-medium transition-colors"
                :class="
                  drawerMode === 'cases'
                    ? 'bg-surface text-ink shadow-sm'
                    : 'text-muted hover:text-ink'
                "
                @click="switchDrawerMode('cases')"
              >
                <span>题目明细</span>
                <span
                  v-if="activeEvalTotalCount > 0"
                  class="rounded-pill bg-surface-muted px-1.5 py-0.2 font-mono text-[10px] tabular-nums text-muted"
                >
                  {{ activeEvalTotalCount }}
                </span>
              </button>
              <button
                type="button"
                role="tab"
                :aria-selected="drawerMode === 'report'"
                :disabled="!isRunReportAvailable(detailRun.status)"
                class="pressable rounded-small px-3 py-1 text-xs font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-45"
                :class="
                  drawerMode === 'report'
                    ? 'bg-surface text-ink shadow-sm'
                    : 'text-muted hover:text-ink'
                "
                @click="switchDrawerMode('report')"
              >
                Markdown 报告
              </button>
            </div>

            <el-button
              v-if="isRunResumable(detailRun.status)"
              size="small"
              plain
              :loading="resumingRunId === detailRun.id"
              @click="handleResumeRun(detailRun.id); drawerOpen = false"
            >
              续跑
            </el-button>

            <el-button
              size="small"
              type="primary"
              plain
              :disabled="!isRunReportAvailable(detailRun.status)"
              :loading="reportDownloadingId === detailRun.id"
              @click="handleDownloadEvalReport(detailRun.id)"
            >
              下载 .md
            </el-button>
          </div>

          <div
            v-else-if="drawerSource === 'side-evidence' && detailSideEvidenceRun"
            class="flex flex-wrap items-center gap-2"
          >
            <div
              class="inline-flex items-center rounded-control border border-line bg-surface-sunken p-0.5"
              role="tablist"
              aria-label="RAGAS 评测视图切换"
            >
              <button
                type="button"
                role="tab"
                :aria-selected="drawerMode === 'metrics'"
                class="pressable rounded-small px-3 py-1 text-xs font-medium transition-colors"
                :class="
                  drawerMode === 'metrics'
                    ? 'bg-surface text-ink shadow-sm'
                    : 'text-muted hover:text-ink'
                "
                @click="switchDrawerMode('metrics')"
              >
                指标总览
              </button>
              <button
                type="button"
                role="tab"
                :aria-selected="drawerMode === 'cases'"
                class="pressable inline-flex items-center gap-1 rounded-small px-3 py-1 text-xs font-medium transition-colors"
                :class="
                  drawerMode === 'cases'
                    ? 'bg-surface text-ink shadow-sm'
                    : 'text-muted hover:text-ink'
                "
                @click="switchDrawerMode('cases')"
              >
                <span>题目明细</span>
                <span
                  v-if="activeSideEvidenceTotalCount > 0"
                  class="rounded-pill bg-surface-muted px-1.5 py-0.2 font-mono text-[10px] tabular-nums text-muted"
                >
                  {{ activeSideEvidenceTotalCount }}
                </span>
              </button>
              <button
                type="button"
                role="tab"
                :aria-selected="drawerMode === 'report'"
                :disabled="!detailSideEvidenceRun.has_report"
                class="pressable rounded-small px-3 py-1 text-xs font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-45"
                :class="
                  drawerMode === 'report'
                    ? 'bg-surface text-ink shadow-sm'
                    : 'text-muted hover:text-ink'
                "
                @click="switchDrawerMode('report')"
              >
                Markdown 报告
              </button>
            </div>

            <el-button
              size="small"
              type="primary"
              plain
              :disabled="!detailSideEvidenceRun.has_report"
              :loading="reportDownloadingId === detailSideEvidenceRun.run_id"
              @click="handleDownloadSideEvidenceReport(detailSideEvidenceRun.run_id)"
            >
              下载 .md
            </el-button>
          </div>
        </div>
      </template>

      <!-- 视图 1A：RAGAS 指标总览（KPI + ECharts 图表 + 多接口对比表 + 分题型表） -->
      <div
        v-if="drawerSource === 'side-evidence' && detailSideEvidenceRun && drawerMode === 'metrics'"
        class="space-y-5"
      >
        <!-- 在跑 / 排队中的抽屉实时进度条（每完成一题自动增量刷新，无需关闭抽屉） -->
        <div
          v-if="!SIDE_EVIDENCE_TERMINAL.has(detailSideEvidenceRun.status)"
          class="flex flex-wrap items-center gap-x-4 gap-y-2 rounded-control border border-indexing-border bg-indexing-bg/50 px-3.5 py-2.5 text-xs"
        >
          <div class="flex flex-wrap items-center gap-2">
            <span
              class="inline-flex items-center rounded-pill border px-2 py-0.5 text-[11px] font-medium"
              :class="statusPillMeta(detailSideEvidenceRun.status).cls"
            >
              {{ statusPillMeta(detailSideEvidenceRun.status).label }}
            </span>
            <span v-if="detailSideEvidenceRun.progress?.current_endpoint" class="chip font-mono text-[11px]">
              当前接口：{{ RAGAS_ENDPOINT_LABEL_MAP[detailSideEvidenceRun.progress.current_endpoint] ?? detailSideEvidenceRun.progress.current_endpoint }}
            </span>
            <span class="text-muted">每完成一题自动增量刷新总览与明细</span>
          </div>
          <div
            v-if="detailSideEvidenceRun.progress && (detailSideEvidenceRun.progress.total ?? 0) > 0"
            class="flex min-w-[160px] flex-1 items-center gap-2.5"
          >
            <el-progress
              class="flex-1"
              :percentage="Math.round(((detailSideEvidenceRun.progress.done ?? 0) / Math.max(1, detailSideEvidenceRun.progress.total ?? 1)) * 100)"
              :stroke-width="6"
              :show-text="false"
            />
            <span class="shrink-0 font-mono text-xs tabular-nums text-muted">
              {{ detailSideEvidenceRun.progress.done ?? 0 }} / {{ detailSideEvidenceRun.progress.total }}
            </span>
          </div>
        </div>

        <p v-if="detailSideEvidenceRun.error" class="callout callout--fail text-xs">
          {{ detailSideEvidenceRun.error }}
        </p>

        <div
          v-if="isRagasRunOutdated(detailSideEvidenceRun)"
          class="callout callout--warn text-xs"
        >
          当前记录基于旧版题库（{{ detailSideEvidenceRun.dataset_version || '—' }} ·
          {{ (detailSideEvidenceRun.dataset_fingerprint || '').slice(0, 8) || '无指纹' }}），与最新题库版本不匹配。
        </div>

        <div class="callout callout--info text-xs">
          RAGAS 语义评测为非阻断体检；裁判模型为
          <code class="mono-tag mx-0.5">
            {{ detailSideEvidenceRun.judge_model || parsedSideEvidenceJudgeFromReport || '默认模型' }}
          </code>
          ，离线固定参考生成不侵入生产检索边界。
        </div>

        <!-- 多接口视角切换条（当本轮评测覆盖 2 个及以上接口时出现） -->
        <div
          v-if="detailSideEvidenceEndpoints.length > 1"
          class="flex flex-wrap items-center justify-between gap-2 rounded-control border border-line bg-surface-muted/60 px-3.5 py-2"
        >
          <div class="flex items-center gap-1.5 text-xs text-muted">
            <span class="font-medium text-ink">当前查看接口</span>
            <InfoHint text="切换下方四维 KPI 卡与分题型明细的展示视角；多接口横向对比图始终展示全部已跑接口。" />
          </div>
          <div class="inline-flex flex-wrap items-center gap-1">
            <button
              v-for="ep in detailSideEvidenceEndpoints"
              :key="ep.endpoint"
              type="button"
              class="pressable rounded-pill border px-2.5 py-0.5 text-xs font-medium transition-colors"
              :class="
                activeSideEvidenceEndpoint === ep.endpoint
                  ? 'border-accent bg-accent text-white shadow-sm'
                  : 'border-line bg-surface text-muted hover:border-line-strong hover:text-ink'
              "
              @click="selectActiveSideEvidenceEndpoint(String(ep.endpoint))"
            >
              {{ RAGAS_ENDPOINT_LABEL_MAP[ep.endpoint] ?? ep.endpoint }}
            </button>
          </div>
        </div>

        <!-- 2 + 2 对称四维 RAGAS KPI 卡（左：检索质量，右：生成质量，全部带悬停讲解） -->
        <div class="grid gap-3 md:grid-cols-2">
          <div class="panel p-3.5 space-y-2.5">
            <p class="text-[11px] font-semibold uppercase tracking-wide text-muted">检索质量（Retrieval）</p>
            <div class="grid grid-cols-2 gap-3">
              <div class="rounded-control border border-line bg-surface p-3">
                <div class="flex items-center justify-between gap-1">
                  <div class="flex items-center gap-1.5">
                    <span class="h-1.5 w-1.5 rounded-full bg-accent" />
                    <p class="text-[11px] text-muted">Context Precision</p>
                  </div>
                  <InfoHint :text="RAGAS_METRIC_HINTS.context_precision" label="Context Precision 说明" />
                </div>
                <p class="metric-value mt-1.5">
                  {{ activeSideEvidenceSummary ? formatPercent(activeSideEvidenceSummary.context_precision) : '—' }}
                </p>
                <p class="mt-0.5 text-[11px] text-muted">上下文精确率</p>
              </div>
              <div class="rounded-control border border-line bg-surface p-3">
                <div class="flex items-center justify-between gap-1">
                  <div class="flex items-center gap-1.5">
                    <span class="h-1.5 w-1.5 rounded-full bg-[#30b0c7]" />
                    <p class="text-[11px] text-muted">Context Recall</p>
                  </div>
                  <InfoHint :text="RAGAS_METRIC_HINTS.context_recall" label="Context Recall 说明" />
                </div>
                <p class="metric-value mt-1.5">
                  {{ activeSideEvidenceSummary ? formatPercent(activeSideEvidenceSummary.context_recall) : '—' }}
                </p>
                <p class="mt-0.5 text-[11px] text-muted">上下文召回率</p>
              </div>
            </div>
          </div>

          <div class="panel p-3.5 space-y-2.5">
            <p class="text-[11px] font-semibold uppercase tracking-wide text-muted">生成质量（Generation · 离线参考生成）</p>
            <div class="grid grid-cols-2 gap-3">
              <div class="rounded-control border border-line bg-surface p-3">
                <div class="flex items-center justify-between gap-1">
                  <div class="flex items-center gap-1.5">
                    <span class="h-1.5 w-1.5 rounded-full bg-ok" />
                    <p class="text-[11px] text-muted">Faithfulness</p>
                  </div>
                  <InfoHint :text="RAGAS_METRIC_HINTS.faithfulness" label="Faithfulness 说明" />
                </div>
                <p class="metric-value mt-1.5">
                  {{
                    activeSideEvidenceSummary?.faithfulness != null
                      ? formatPercent(activeSideEvidenceSummary.faithfulness)
                      : '—'
                  }}
                </p>
                <p class="mt-0.5 text-[11px] text-muted">回答忠实度</p>
              </div>
              <div class="rounded-control border border-line bg-surface p-3">
                <div class="flex items-center justify-between gap-1">
                  <div class="flex items-center gap-1.5">
                    <span class="h-1.5 w-1.5 rounded-full bg-indexing" />
                    <p class="text-[11px] text-muted">Answer Relevancy</p>
                  </div>
                  <InfoHint :text="RAGAS_METRIC_HINTS.answer_relevancy" label="Answer Relevancy 说明" />
                </div>
                <p class="metric-value mt-1.5">
                  {{
                    activeSideEvidenceSummary?.answer_relevancy != null
                      ? formatPercent(activeSideEvidenceSummary.answer_relevancy)
                      : '—'
                  }}
                </p>
                <p class="mt-0.5 text-[11px] text-muted">答案相关性</p>
              </div>
            </div>
          </div>
        </div>

        <div class="flex flex-wrap items-center justify-between gap-3 text-xs text-muted">
          <div class="flex flex-wrap items-center gap-3">
            <span>
              已评分：<strong class="font-mono tabular-nums text-ok">{{ activeSideEvidenceSummary?.scored ?? 0 }}</strong>
            </span>
            <span>
              未评分（已排除分母）：<strong class="font-mono tabular-nums text-indexing">{{ activeSideEvidenceSummary?.unscored ?? 0 }}</strong>
            </span>
            <span v-if="detailSideEvidenceRun.dataset_id" class="font-mono">
              题库：{{ detailSideEvidenceRun.dataset_id }} {{ detailSideEvidenceRun.dataset_version || '' }}
            </span>
          </div>
          <el-button
            size="small"
            type="primary"
            link
            @click="switchDrawerMode('cases')"
          >
            查看 {{ activeSideEvidenceTotalCount }} 道题目明细 →
          </el-button>
        </div>

        <!-- ECharts 可视化看板（多接口四维对比 + 分题型表现） -->
        <RagasCharts
          v-if="detailSideEvidenceEndpoints.length > 0 || activeSideEvidenceSummary"
          :endpoints-detail="detailSideEvidenceEndpoints"
          :active-endpoint="activeSideEvidenceEndpoint"
          :active-summary="activeSideEvidenceSummary"
        />

        <!-- 多接口四维横向对比表（当评测多个接口时展示） -->
        <div v-if="detailSideEvidenceEndpoints.length > 1" class="space-y-2.5">
          <div class="flex items-center gap-1.5">
            <h3 class="text-xs font-semibold text-ink">多接口四维横向对比</h3>
            <InfoHint text="点击任意接口行可快速切换上方 KPI 与分题型视角。" />
          </div>
          <el-table :data="detailSideEvidenceEndpoints" size="small" class="w-full">
            <el-table-column label="接口" min-width="150">
              <template #default="{ row }">
                <button
                  type="button"
                  class="pressable inline-flex items-center gap-1.5 text-left font-medium"
                  :class="activeSideEvidenceEndpoint === row.endpoint ? 'text-accent' : 'text-ink hover:text-accent'"
                  @click="activeSideEvidenceEndpoint = row.endpoint"
                >
                  <span>{{ RAGAS_ENDPOINT_LABEL_MAP[row.endpoint] ?? row.endpoint }}</span>
                  <code class="font-mono text-[11px] text-muted">{{ row.endpoint }}</code>
                </button>
              </template>
            </el-table-column>
            <el-table-column width="96" align="right">
              <template #header>
                <span class="inline-flex items-center justify-end gap-1">
                  <span>CP</span>
                  <InfoHint :text="RAGAS_METRIC_HINTS.context_precision" />
                </span>
              </template>
              <template #default="{ row }">
                <span class="font-mono text-xs tabular-nums text-ink">
                  {{ row.summary ? formatPercent(row.summary.context_precision) : '—' }}
                </span>
              </template>
            </el-table-column>
            <el-table-column width="96" align="right">
              <template #header>
                <span class="inline-flex items-center justify-end gap-1">
                  <span>CR</span>
                  <InfoHint :text="RAGAS_METRIC_HINTS.context_recall" />
                </span>
              </template>
              <template #default="{ row }">
                <span class="font-mono text-xs tabular-nums text-ink">
                  {{ row.summary ? formatPercent(row.summary.context_recall) : '—' }}
                </span>
              </template>
            </el-table-column>
            <el-table-column width="112" align="right">
              <template #header>
                <span class="inline-flex items-center justify-end gap-1">
                  <span>Faithfulness</span>
                  <InfoHint :text="RAGAS_METRIC_HINTS.faithfulness" />
                </span>
              </template>
              <template #default="{ row }">
                <span class="font-mono text-xs tabular-nums text-ink">
                  {{ row.summary?.faithfulness != null ? formatPercent(row.summary.faithfulness) : '—' }}
                </span>
              </template>
            </el-table-column>
            <el-table-column width="110" align="right">
              <template #header>
                <span class="inline-flex items-center justify-end gap-1">
                  <span>Relevancy</span>
                  <InfoHint :text="RAGAS_METRIC_HINTS.answer_relevancy" />
                </span>
              </template>
              <template #default="{ row }">
                <span class="font-mono text-xs tabular-nums text-ink">
                  {{ row.summary?.answer_relevancy != null ? formatPercent(row.summary.answer_relevancy) : '—' }}
                </span>
              </template>
            </el-table-column>
            <el-table-column label="已评" width="84" align="right">
              <template #default="{ row }">
                <span class="font-mono text-xs tabular-nums text-muted">
                  {{ row.summary?.scored ?? 0 }} / {{ row.summary?.count ?? 0 }}
                </span>
              </template>
            </el-table-column>
          </el-table>
        </div>

        <!-- 结构化分题型四维明细 -->
        <div class="space-y-2.5">
          <div class="flex items-center justify-between gap-2">
            <h3 class="text-xs font-semibold text-ink">分题型四维指标</h3>
            <span v-if="detailSideEvidenceCasesLoading" class="text-xs text-muted">正在加载明细…</span>
          </div>

          <el-table
            v-if="structuredSideEvidenceByType.length > 0"
            :data="structuredSideEvidenceByType"
            size="small"
            class="w-full"
          >
            <el-table-column label="题型" min-width="150">
              <template #default="{ row }">
                <span class="text-xs font-medium text-ink">{{ row.label }}</span>
                <code class="ml-1.5 font-mono text-[11px] text-muted">{{ row.type }}</code>
              </template>
            </el-table-column>
            <el-table-column width="96" align="right">
              <template #header>
                <span class="inline-flex items-center justify-end gap-1">
                  <span>CP</span>
                  <InfoHint :text="RAGAS_METRIC_HINTS.context_precision" />
                </span>
              </template>
              <template #default="{ row }">
                <span class="font-mono text-xs tabular-nums text-ink">
                  {{ row.cp != null ? formatPercent(row.cp) : '—' }}
                </span>
              </template>
            </el-table-column>
            <el-table-column width="96" align="right">
              <template #header>
                <span class="inline-flex items-center justify-end gap-1">
                  <span>CR</span>
                  <InfoHint :text="RAGAS_METRIC_HINTS.context_recall" />
                </span>
              </template>
              <template #default="{ row }">
                <span class="font-mono text-xs tabular-nums text-ink">
                  {{ row.cr != null ? formatPercent(row.cr) : '—' }}
                </span>
              </template>
            </el-table-column>
            <el-table-column width="112" align="right">
              <template #header>
                <span class="inline-flex items-center justify-end gap-1">
                  <span>Faithfulness</span>
                  <InfoHint :text="RAGAS_METRIC_HINTS.faithfulness" />
                </span>
              </template>
              <template #default="{ row }">
                <span class="font-mono text-xs tabular-nums text-ink">
                  {{ row.faithfulness != null ? formatPercent(row.faithfulness) : '—' }}
                </span>
              </template>
            </el-table-column>
            <el-table-column width="110" align="right">
              <template #header>
                <span class="inline-flex items-center justify-end gap-1">
                  <span>Relevancy</span>
                  <InfoHint :text="RAGAS_METRIC_HINTS.answer_relevancy" />
                </span>
              </template>
              <template #default="{ row }">
                <span class="font-mono text-xs tabular-nums text-ink">
                  {{ row.answer_relevancy != null ? formatPercent(row.answer_relevancy) : '—' }}
                </span>
              </template>
            </el-table-column>
            <el-table-column label="已评分" width="84" align="right">
              <template #default="{ row }">
                <span class="font-mono text-xs tabular-nums text-muted">
                  {{ row.scored }} / {{ row.count }}
                </span>
              </template>
            </el-table-column>
          </el-table>
          <el-table
            v-else-if="parsedSideEvidenceByType.length > 0"
            :data="parsedSideEvidenceByType"
            size="small"
            class="w-full"
          >
            <el-table-column prop="type" label="题型" min-width="160">
              <template #default="{ row }">
                <span class="font-mono text-xs text-ink">{{ row.type }}</span>
              </template>
            </el-table-column>
            <el-table-column prop="cp" label="CP" width="120" align="right" />
            <el-table-column prop="cr" label="CR" width="120" align="right" />
            <el-table-column prop="scored" label="已评分" width="100" align="right" />
          </el-table>
          <p v-else class="rounded-control border border-dashed border-line py-6 text-center text-xs text-muted">
            {{
              !SIDE_EVIDENCE_TERMINAL.has(detailSideEvidenceRun.status)
                ? '评测任务正在进行中，首题评分完成后将自动实时呈现四维指标与分题型明细…'
                : '本轮暂无分题型统计明细，可切换至「Markdown 报告」查看完整原始输出。'
            }}
          </p>
        </div>
      </div>

      <!-- 视图 1A-2：RAGAS 题目明细工作台（毛玻璃吸顶筛选 + 单题原地跨接口对比 + 执行链路 + 四维裁判理由） -->
      <div
        v-else-if="drawerSource === 'side-evidence' && detailSideEvidenceRun && drawerMode === 'cases'"
        class="space-y-4"
      >
        <div
          v-if="!SIDE_EVIDENCE_TERMINAL.has(detailSideEvidenceRun.status)"
          class="mt-4 flex flex-wrap items-center gap-x-4 gap-y-2 rounded-control border border-indexing-border bg-indexing-bg/50 px-3.5 py-2.5 text-xs"
        >
          <div class="flex flex-wrap items-center gap-2">
            <span
              class="inline-flex items-center rounded-pill border px-2 py-0.5 text-[11px] font-medium"
              :class="statusPillMeta(detailSideEvidenceRun.status).cls"
            >
              {{ statusPillMeta(detailSideEvidenceRun.status).label }}
            </span>
            <span v-if="detailSideEvidenceRun.progress?.current_endpoint" class="chip font-mono text-[11px]">
              当前接口：{{ RAGAS_ENDPOINT_LABEL_MAP[detailSideEvidenceRun.progress.current_endpoint] ?? detailSideEvidenceRun.progress.current_endpoint }}
            </span>
            <span class="text-muted">已完成题目实时增量写入，无需关闭抽屉</span>
          </div>
          <div
            v-if="detailSideEvidenceRun.progress && (detailSideEvidenceRun.progress.total ?? 0) > 0"
            class="flex min-w-[160px] flex-1 items-center gap-2.5"
          >
            <el-progress
              class="flex-1"
              :percentage="Math.round(((detailSideEvidenceRun.progress.done ?? 0) / Math.max(1, detailSideEvidenceRun.progress.total ?? 1)) * 100)"
              :stroke-width="6"
              :show-text="false"
            />
            <span class="shrink-0 font-mono text-xs tabular-nums text-muted">
              {{ detailSideEvidenceRun.progress.done ?? 0 }} / {{ detailSideEvidenceRun.progress.total }}
            </span>
          </div>
        </div>

        <!-- 不透明实色吸顶控制栏（外层托盘贴齐抽屉标题栏底边，避免顶部留缝透字） -->
        <div class="workbench-sticky-shell">
          <div class="workbench-sticky-bar space-y-3 rounded-control border border-line px-4 py-3">
          <!-- 接口分段切换（多接口时直接显式露出，一步切换列表视角） -->
          <div v-if="ragasEndpointTabList.length > 1" class="flex flex-wrap items-center justify-between gap-2">
            <div
              role="tablist"
              aria-label="切换评测接口视角"
              class="inline-flex flex-wrap items-center gap-0.5 rounded-small border border-line/80 bg-surface-sunken p-0.5"
            >
              <button
                v-for="epName in ragasEndpointTabList"
                :key="epName"
                type="button"
                role="tab"
                :aria-selected="activeSideEvidenceEndpoint === epName"
                class="wb-seg-btn rounded-[6px] px-3 py-1 text-xs font-medium"
                :class="
                  activeSideEvidenceEndpoint === epName
                    ? 'bg-surface text-ink shadow-sm'
                    : 'text-muted hover:text-ink'
                "
                @click="selectActiveSideEvidenceEndpoint(epName)"
              >
                {{ RAGAS_ENDPOINT_LABEL_MAP[epName] ?? epName }}
              </button>
            </div>
            <span class="text-[11px] text-muted">
              切换顶部接口将收起已展开卡片并复位题内对照视角
            </span>
          </div>

          <div class="flex flex-wrap items-center gap-2">
            <el-input
              v-model="ragasCaseSearch"
              placeholder="搜索题号、题型或问题…"
              clearable
              size="small"
              class="min-w-[220px] flex-1"
              @input="onRagasCaseSearchInput"
              @clear="onRagasCaseFilterChange"
            />

            <el-select
              v-model="ragasCaseTypeFilter"
              size="small"
              class="w-36"
              aria-label="按题型筛选"
              @change="onRagasCaseFilterChange"
            >
              <el-option label="全部题型" value="all" />
              <el-option
                v-for="t in ragasCaseTypeOptions"
                :key="t"
                :label="RAGAS_TYPE_LABEL_MAP[t] ? `${RAGAS_TYPE_LABEL_MAP[t]} (${t})` : t"
                :value="t"
              />
            </el-select>

            <el-select
              v-model="ragasCaseScoreFilter"
              size="small"
              class="w-40"
              aria-label="按得分状态筛选"
              @change="onRagasCaseFilterChange"
            >
              <el-option label="全部得分状态" value="all" />
              <el-option label="低分待优化 (<60%)" value="low" />
              <el-option label="高分优秀 (≥80%)" value="high" />
              <el-option label="裁判异常 / 未评" value="error" />
            </el-select>

            <el-select
              v-model="ragasCaseSort"
              size="small"
              class="w-44"
              aria-label="排序方式"
              @change="onRagasCaseFilterChange"
            >
              <el-option label="默认题号顺序" value="default" />
              <el-option label="CP 从低到高" value="cp_asc" />
              <el-option label="CR 从低到高" value="cr_asc" />
              <el-option label="Faithfulness 从低到高" value="faith_asc" />
              <el-option label="Relevancy 从低到高" value="rel_asc" />
            </el-select>
          </div>

          <div class="flex flex-wrap items-center justify-between gap-2 text-xs text-muted">
            <div class="flex items-center gap-2">
              <span class="tabular-nums">
                匹配 <strong class="font-mono text-ink">{{ ragasCasesFilteredTotal }}</strong>
                / {{ ragasCasesTotal }} 题
              </span>
              <span class="chip font-mono text-[11px]">
                列表视角：{{ RAGAS_ENDPOINT_LABEL_MAP[activeSideEvidenceEndpoint] ?? activeSideEvidenceEndpoint }}
              </span>
            </div>
            <el-button
              v-if="ragasCaseSearch || ragasCaseTypeFilter !== 'all' || ragasCaseScoreFilter !== 'all' || ragasCaseSort !== 'default'"
              link
              size="small"
              type="primary"
              @click="resetRagasCaseFilters(true)"
            >
              重置筛选
            </el-button>
          </div>
          </div>
        </div>

        <p v-if="ragasCasesError" class="callout callout--fail flex items-center justify-between gap-2 text-xs">
          <span>{{ ragasCasesError }}</span>
          <el-button size="small" link type="primary" @click="loadRagasCasesPage(detailSideEvidenceRun.run_id)">
            重试
          </el-button>
        </p>

        <el-skeleton v-else-if="detailSideEvidenceCasesLoading" :rows="5" animated />

        <p
          v-else-if="ragasCasesItems.length === 0"
          class="rounded-control border border-dashed border-line py-10 text-center text-xs text-muted"
        >
          {{
            ragasCasesTotal === 0 && !SIDE_EVIDENCE_TERMINAL.has(detailSideEvidenceRun.status)
              ? '评测任务正在执行中，首个题目评分完成后将自动出现在下方列表…'
              : ragasCasesTotal === 0
                ? '该跑批在当前接口下暂无已入库的逐题明细。'
                : '没有符合当前搜索或分类条件的题目。'
          }}
        </p>

        <div v-else class="space-y-3">
          <div
            v-for="c in ragasCasesItems"
            :key="`${activeSideEvidenceEndpoint}-${c.id}`"
            class="wb-case-card overflow-hidden rounded-control border border-line/90 bg-surface"
          >
            <!-- 紧凑单题摘要头（分数始终保持顶部列表视角口径） -->
            <button
              type="button"
              class="wb-case-header flex w-full flex-col gap-2 px-4 py-3.5 text-left"
              @click="toggleRagasCaseExpand(c.id)"
            >
              <div class="flex flex-wrap items-center justify-between gap-2">
                <div class="flex flex-wrap items-center gap-2">
                  <span class="font-mono text-xs font-semibold tracking-[-0.01em] text-ink">{{ c.id }}</span>
                  <span class="chip text-[11px]">
                    {{ RAGAS_TYPE_LABEL_MAP[c.type] ?? c.type }}
                  </span>
                  <span
                    v-if="isRagasCaseOverridden(c.id)"
                    role="button"
                    tabindex="0"
                    title="点击复位到当前列表视角"
                    class="inline-flex cursor-pointer items-center gap-1 rounded-pill border border-accent/35 bg-accent-soft px-2 py-0.5 text-[10px] font-medium text-accent hover:bg-accent/20"
                    @click.stop="resetRagasCaseEndpoint(c.id)"
                    @keydown.enter.stop.prevent="resetRagasCaseEndpoint(c.id)"
                  >
                    <span>正对照 {{ RAGAS_ENDPOINT_LABEL_MAP[ragasCaseEndpointOf(c.id)] ?? ragasCaseEndpointOf(c.id) }}</span>
                    <span aria-hidden="true">×</span>
                  </span>
                  <span
                    v-if="c.error"
                    class="rounded-pill border border-fail-border bg-fail-bg px-2 py-0.5 text-[10px] font-medium text-fail"
                  >
                    {{ c.error.startsWith('[retrieval]') ? '检索异常' : '裁判异常' }}
                  </span>
                </div>
                <div class="flex flex-wrap items-center gap-1.5 font-mono text-[11px] tabular-nums">
                  <span class="rounded-[6px] border px-2 py-0.5" :class="ragasScoreBadgeClass(c.cp)">
                    CP {{ c.cp != null ? formatPercent(c.cp) : '—' }}
                  </span>
                  <span class="rounded-[6px] border px-2 py-0.5" :class="ragasScoreBadgeClass(c.cr)">
                    CR {{ c.cr != null ? formatPercent(c.cr) : '—' }}
                  </span>
                  <span class="rounded-[6px] border px-2 py-0.5" :class="ragasScoreBadgeClass(c.faithfulness)">
                    Faith {{ c.faithfulness != null ? formatPercent(c.faithfulness) : '—' }}
                  </span>
                  <span class="rounded-[6px] border px-2 py-0.5" :class="ragasScoreBadgeClass(c.answer_relevancy)">
                    Rel {{ c.answer_relevancy != null ? formatPercent(c.answer_relevancy) : '—' }}
                  </span>
                  <span class="ml-1 inline-flex items-center gap-1 text-[11px] font-sans text-muted">
                    <span>{{ expandedRagasCaseIds.includes(c.id) ? '收起' : '展开详情' }}</span>
                    <svg
                      class="h-3.5 w-3.5 transition-transform duration-150"
                      :class="expandedRagasCaseIds.includes(c.id) ? 'rotate-180' : 'rotate-0'"
                      viewBox="0 0 16 16"
                      fill="none"
                      stroke="currentColor"
                      stroke-width="1.6"
                    >
                      <path d="M4 6l4 4 4-4" stroke-linecap="round" stroke-linejoin="round" />
                    </svg>
                  </span>
                </div>
              </div>
              <p class="text-[13px] font-medium leading-relaxed text-ink">{{ c.question }}</p>
            </button>

            <!-- 展开后的单题全链路工作台 -->
            <div
              v-if="expandedRagasCaseIds.includes(c.id)"
              class="space-y-4 border-t border-line/80 bg-surface-muted/45 px-4 py-4"
            >
              <!-- 题内跨接口横向对比与原地切换（未执行接口置灰不可点；绝不静默回退） -->
              <div v-if="ragasEndpointTabList.length > 1" class="space-y-2">
                <div class="flex flex-wrap items-center justify-between gap-2">
                  <p class="text-[11px] font-semibold text-muted">
                    同题多接口对比（点击已执行行按需加载并切换该接口的链路、片段与裁判理由）
                  </p>
                  <div class="flex items-center gap-1.5">
                    <span class="chip font-mono text-[10px]">
                      正在查看：{{ RAGAS_ENDPOINT_LABEL_MAP[ragasCaseEndpointOf(c.id)] ?? ragasCaseEndpointOf(c.id) }}
                    </span>
                    <el-button
                      v-if="isRagasCaseOverridden(c.id)"
                      size="small"
                      link
                      type="primary"
                      @click="resetRagasCaseEndpoint(c.id)"
                    >
                      回到列表视角
                    </el-button>
                  </div>
                </div>
                <div class="overflow-x-auto rounded-small border border-line/85 bg-surface">
                  <table class="w-full text-left text-[11px]">
                    <thead class="border-b border-line/80 bg-surface-muted/70 text-muted">
                      <tr>
                        <th class="px-3 py-2 font-medium">接口策略</th>
                        <th class="px-3 py-2 text-right font-medium">CP</th>
                        <th class="px-3 py-2 text-right font-medium">CR</th>
                        <th class="px-3 py-2 text-right font-medium">Faithfulness</th>
                        <th class="px-3 py-2 text-right font-medium">Relevancy</th>
                      </tr>
                    </thead>
                    <tbody class="divide-y divide-line/60 font-mono tabular-nums">
                      <tr
                        v-for="epRow in crossEndpointScoresForCase(c.id)"
                        :key="epRow.endpoint"
                        :aria-disabled="!epRow.executed"
                        :class="[
                          epRow.executed ? 'wb-clickable-row cursor-pointer' : 'cursor-not-allowed opacity-55',
                          epRow.endpoint === ragasCaseEndpointOf(c.id) ? 'bg-accent-soft/45' : '',
                        ]"
                        @click="setRagasCaseEndpoint(c.id, epRow.endpoint, epRow.executed)"
                      >
                        <td class="px-3 py-2 font-sans text-ink">
                          <span class="font-medium">{{ epRow.label }}</span>
                          <span
                            v-if="!epRow.executed"
                            class="ml-1.5 rounded-pill border border-line bg-surface-muted px-1.5 py-0.2 text-[10px] text-muted"
                          >
                            未执行
                          </span>
                          <span
                            v-else-if="epRow.endpoint === ragasCaseEndpointOf(c.id)"
                            class="ml-1.5 rounded-pill bg-accent/15 px-1.5 py-0.2 text-[10px] font-medium text-accent"
                          >
                            当前查看
                          </span>
                        </td>
                        <td class="px-3 py-2 text-right">{{ epRow.cp != null ? formatPercent(epRow.cp) : '—' }}</td>
                        <td class="px-3 py-2 text-right">{{ epRow.cr != null ? formatPercent(epRow.cr) : '—' }}</td>
                        <td class="px-3 py-2 text-right">{{ epRow.faithfulness != null ? formatPercent(epRow.faithfulness) : '—' }}</td>
                        <td class="px-3 py-2 text-right">{{ epRow.answer_relevancy != null ? formatPercent(epRow.answer_relevancy) : '—' }}</td>
                      </tr>
                    </tbody>
                  </table>
                </div>
              </div>

              <div
                v-if="isRagasCaseDetailLoading(c.id)"
                class="rounded-control border border-line/80 bg-surface p-4"
              >
                <p class="mb-2 text-xs text-muted">
                  正在按需加载 {{ RAGAS_ENDPOINT_LABEL_MAP[ragasCaseEndpointOf(c.id)] ?? ragasCaseEndpointOf(c.id) }} 单题详情与正文预览…
                </p>
                <el-skeleton :rows="3" animated />
              </div>

              <div
                v-else-if="ragasCaseDetailErrorOf(c.id)"
                class="callout callout--fail flex flex-wrap items-center justify-between gap-2 py-2.5 text-xs"
              >
                <span>
                  {{ RAGAS_ENDPOINT_LABEL_MAP[ragasCaseEndpointOf(c.id)] ?? ragasCaseEndpointOf(c.id) }} 详情加载失败：{{ ragasCaseDetailErrorOf(c.id) }}
                </span>
                <el-button
                  size="small"
                  type="primary"
                  plain
                  @click="ensureRagasCaseDetailLoaded(c.id, ragasCaseEndpointOf(c.id), { force: true })"
                >
                  重试
                </el-button>
              </div>

              <div
                v-else-if="!ragasCaseDetailOf(c.id)"
                class="flex flex-wrap items-center justify-between gap-2 rounded-control border border-dashed border-line bg-surface px-4 py-3 text-xs text-muted"
              >
                <span>该题在 {{ RAGAS_ENDPOINT_LABEL_MAP[ragasCaseEndpointOf(c.id)] ?? ragasCaseEndpointOf(c.id) }} 下暂无已加载明细。</span>
                <el-button
                  size="small"
                  link
                  type="primary"
                  @click="ensureRagasCaseDetailLoaded(c.id, ragasCaseEndpointOf(c.id), { force: true })"
                >
                  重新加载
                </el-button>
              </div>

              <!-- 绑定当前选定接口视角下的题目实例（严禁静默回退到其他接口） -->
              <template v-else>
                <template
                  v-for="activeCase in [ragasCaseDetailOf(c.id)!]"
                  :key="`${c.id}-${ragasCaseEndpointOf(c.id)}`"
                >
                <p v-if="activeCase.error" class="callout callout--fail py-2 text-xs">
                  异常详情：{{ activeCase.error }}
                </p>

                <!-- 题内视角分段器：默认全景展开，也可聚焦某一板块 -->
                <div class="flex flex-wrap items-center justify-between gap-2">
                  <div
                    role="tablist"
                    class="inline-flex flex-wrap items-center gap-0.5 rounded-small border border-line/80 bg-surface-sunken p-0.5"
                  >
                    <button
                      v-for="tab in [
                        { key: 'all', label: '全部全景' },
                        { key: 'trace', label: '执行链路' },
                        { key: 'judge', label: '裁判理由' },
                        { key: 'chunks', label: `召回片段 (${activeCase.retrieved_chunks?.length ?? 0})` },
                        { key: 'answers', label: '回答对照' },
                      ] as const"
                      :key="tab.key"
                      type="button"
                      role="tab"
                      :aria-selected="ragasCaseTabOf(c.id) === tab.key"
                      class="wb-seg-btn rounded-[6px] px-2.5 py-1 text-[11px] font-medium"
                      :class="
                        ragasCaseTabOf(c.id) === tab.key
                          ? 'bg-surface text-ink shadow-sm'
                          : 'text-muted hover:text-ink'
                      "
                      @click="setRagasCaseTab(c.id, tab.key)"
                    >
                      {{ tab.label }}
                    </button>
                  </div>
                </div>

                <!-- ① 执行链路浏览器（改写对照 / 分解逐子问召回 / Research 多跳时间轴） -->
                <EvalPipelineTrace
                  v-if="ragasCaseTabOf(c.id) === 'all' || ragasCaseTabOf(c.id) === 'trace'"
                  :mode="ragasTraceModeOf(ragasCaseEndpointOf(c.id))"
                  :original-query="activeCase.question"
                  :stage-label="RAGAS_ENDPOINT_LABEL_MAP[ragasCaseEndpointOf(c.id)] ?? ragasCaseEndpointOf(c.id)"
                  :retrieve="activeCase.retrieval_trace"
                  :rewrite="activeCase.retrieval_trace"
                  :decompose="activeCase.retrieval_trace"
                  :research="
                    activeCase.retrieval_trace
                      ? {
                          ...activeCase.retrieval_trace,
                          answer: activeCase.retrieval_trace.research_answer,
                        }
                      : null
                  "
                  :excerpts-map="sideEvidenceChunkExcerpts"
                  @focus-evidence="
                    (idx) => {
                      if (ragasCaseTabOf(c.id) === 'trace') setRagasCaseTab(c.id, 'all')
                      focusEvidenceChunk(`ragas-${ragasCaseEndpointOf(c.id)}-${c.id}-${idx}`)
                    }
                  "
                />

                <!-- ② 四维模型裁判判断理由（CP 逐片 / CR 逐句 / Faithfulness 逐论断 / Relevancy 反推问题） -->
                <RagasJudgeBreakdown
                  v-if="ragasCaseTabOf(c.id) === 'all' || ragasCaseTabOf(c.id) === 'judge'"
                  :judge-details="activeCase.judge_details"
                  :cp="activeCase.cp"
                  :cr="activeCase.cr"
                  :faithfulness="activeCase.faithfulness"
                  :answer-relevancy="activeCase.answer_relevancy"
                  :retrieved-chunks="activeCase.retrieved_chunks"
                  :excerpts-map="sideEvidenceChunkExcerpts"
                />

                <!-- ③ 离线参考回答 vs 标准参考答案 并排对照 -->
                <div
                  v-if="ragasCaseTabOf(c.id) === 'all' || ragasCaseTabOf(c.id) === 'answers'"
                  class="grid gap-3 sm:grid-cols-2 text-xs"
                >
                  <div class="rounded-control border border-line/85 bg-surface p-3.5">
                    <p class="text-[11px] font-semibold text-muted">离线参考回答（RAGAS 打分用 Response）</p>
                    <p class="mt-2 whitespace-pre-wrap text-[12px] leading-relaxed text-ink">
                      {{ activeCase.response || '（无生成内容）' }}
                    </p>
                  </div>
                  <div class="rounded-control border border-line/85 bg-surface p-3.5">
                    <p class="text-[11px] font-semibold text-muted">标准参考答案（Gold Reference）</p>
                    <p class="mt-2 whitespace-pre-wrap text-[12px] leading-relaxed text-ink">
                      {{ activeCase.reference || '（未填写参考答案）' }}
                    </p>
                  </div>
                </div>

                <!-- ④ 最终交付的召回 Chunk 证据池（E1..En，联动 CP 裁判结论与 [E1] 跳转高亮） -->
                <div
                  v-if="
                    (ragasCaseTabOf(c.id) === 'all' || ragasCaseTabOf(c.id) === 'chunks') &&
                    activeCase.retrieved_chunks &&
                    activeCase.retrieved_chunks.length > 0
                  "
                  class="space-y-2 rounded-control border border-line/85 bg-surface p-4"
                >
                  <div class="flex items-center justify-between gap-2">
                    <p class="text-[12px] font-semibold tracking-[-0.01em] text-ink">
                      最终交付召回片段（{{ activeCase.retrieved_chunks.length }} 条 · 点击展开全文预览）
                    </p>
                    <span class="text-[11px] text-muted">编号 E1..E{{ activeCase.retrieved_chunks.length }} 与引用块一一对应</span>
                  </div>
                  <div class="space-y-1.5">
                    <div
                      v-for="(ch, ci) in activeCase.retrieved_chunks"
                      :key="`${ragasCaseEndpointOf(c.id)}-${c.id}-ch-${ci}`"
                      class="wb-chunk-item overflow-hidden rounded-small border bg-surface-muted/30"
                      :class="
                        highlightedChunkKey === `ragas-${ragasCaseEndpointOf(c.id)}-${c.id}-${ci}`
                          ? 'border-accent ring-2 ring-accent/25'
                          : cpVerdictForRank(activeCase, ch.rank ?? ci + 1) === 1
                            ? 'border-ok-border/80'
                            : 'border-line/80'
                      "
                    >
                      <button
                        type="button"
                        class="wb-chunk-btn flex w-full flex-wrap items-center justify-between gap-2 px-3 py-2 text-left text-[11px]"
                        @click="toggleChunkExpand(`ragas-${ragasCaseEndpointOf(c.id)}-${c.id}-${ci}`)"
                      >
                        <div class="flex min-w-0 items-center gap-2">
                          <span class="rounded-pill bg-accent-soft px-1.5 py-0.2 font-mono text-[10px] font-semibold text-accent">
                            E{{ ch.rank ?? ci + 1 }}
                          </span>
                          <span
                            v-if="cpVerdictForRank(activeCase, ch.rank ?? ci + 1) !== null"
                            class="rounded-pill border px-1.5 py-0.2 text-[10px] font-medium"
                            :class="
                              cpVerdictForRank(activeCase, ch.rank ?? ci + 1) === 1
                                ? 'border-ok-border bg-ok-bg text-ok'
                                : 'border-fail-border bg-fail-bg text-fail'
                            "
                          >
                            {{ cpVerdictForRank(activeCase, ch.rank ?? ci + 1) === 1 ? 'CP 有效' : 'CP 无关' }}
                          </span>
                          <span class="font-mono font-medium text-ink">{{ ch.document || '未知文档' }}</span>
                          <span v-if="ch.heading_path" class="truncate text-muted">{{ ch.heading_path }}</span>
                        </div>
                        <div class="flex shrink-0 items-center gap-2 font-mono text-[10px] tabular-nums text-muted">
                          <span v-if="ch.score != null">score {{ ch.score.toFixed(3) }}</span>
                          <span v-if="ch.char_len != null">{{ ch.char_len }} 字</span>
                          <span class="font-sans text-accent">
                            {{ expandedChunkKeys.includes(`ragas-${ragasCaseEndpointOf(c.id)}-${c.id}-${ci}`) ? '收起' : '看正文' }}
                          </span>
                        </div>
                      </button>
                      <div
                        v-if="expandedChunkKeys.includes(`ragas-${ragasCaseEndpointOf(c.id)}-${c.id}-${ci}`)"
                        class="border-t border-line/70 bg-surface px-3.5 py-2.5 text-[11px] leading-relaxed text-ink whitespace-pre-wrap"
                      >
                        {{ (ch.chunk_id && sideEvidenceChunkExcerpts[ch.chunk_id]) || '（该 chunk 正文暂不可用或已被重建替换）' }}
                      </div>
                    </div>
                  </div>
                </div>
                </template>
              </template>
            </div>
          </div>

          <div
            v-if="ragasCasesFilteredTotal > 0"
            class="flex flex-wrap items-center justify-end pt-2"
          >
            <el-pagination
              :current-page="ragasCasesPage"
              :page-size="ragasCasesPageSize"
              :page-sizes="[10, 20, 50]"
              :total="ragasCasesFilteredTotal"
              layout="total, sizes, prev, pager, next"
              size="small"
              background
              @current-change="onRagasCasesPageChange"
              @size-change="onRagasCasesPageSizeChange"
            />
          </div>
        </div>
      </div>

      <!-- 视图 1B：阶梯评测可视化与指标 -->
      <div v-else-if="drawerSource === 'eval' && detailRun && drawerMode === 'metrics'" class="space-y-5">
        <p v-if="detailRun.error" class="callout callout--fail text-xs">
          {{ detailRun.error }}
        </p>

        <EvalCharts
          v-if="detailStages.length"
          :stages="detailStages"
          :partial="Boolean(detailRun.summary_metrics?.partial) || detailRun.status === 'failed'"
          :planned-count="detailRun.stages?.length"
        />

        <!-- Suite R 汇总指标 -->
        <div
          v-if="detailRun.run_type === 'suite_r' && detailRun.summary_metrics?.summary"
          class="space-y-2.5 rounded-control border border-line bg-surface-muted p-4"
        >
          <p class="text-xs font-semibold text-ink">Suite R 受控 Research 评测汇总</p>
          <div class="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
            <div class="rounded-small border border-line bg-surface p-2.5">
              <p class="metric-value">{{ fmtMetric(detailRun.summary_metrics.summary.false_gap_rate) }}</p>
              <p class="metric-label mt-0.5">假缺口率 (A)</p>
            </div>
            <div class="rounded-small border border-line bg-surface p-2.5">
              <p class="metric-value">{{ fmtMetric(detailRun.summary_metrics.summary.gap_detection_rate) }}</p>
              <p class="metric-label mt-0.5">缺口检出率 (B)</p>
            </div>
            <div class="rounded-small border border-line bg-surface p-2.5">
              <p class="metric-value">{{ fmtMetric(detailRun.summary_metrics.summary.noise_robustness_rate) }}</p>
              <p class="metric-label mt-0.5">抗干扰率 (C)</p>
            </div>
            <div class="rounded-small border border-line bg-surface p-2.5">
              <p class="metric-value">{{ fmtMetric(detailRun.summary_metrics.summary.unknown_rate) }}</p>
              <p class="metric-label mt-0.5">unknown 率</p>
            </div>
            <div class="rounded-small border border-line bg-surface p-2.5">
              <p class="metric-value">{{ fmtMetric(detailRun.summary_metrics.summary.invalid_rate) }}</p>
              <p class="metric-label mt-0.5">判定作废率</p>
            </div>
            <div class="rounded-small border border-line bg-surface p-2.5">
              <p class="metric-value">{{ fmtMetric(detailRun.summary_metrics.summary.citation_traceability_rate) }}</p>
              <p class="metric-label mt-0.5">引用回溯率</p>
            </div>
          </div>
        </div>

        <!-- Stage 7 受控 Research 质量与诚实度指标 -->
        <div
          v-if="detailResearchMetrics"
          class="space-y-3 rounded-control border border-line bg-surface-muted p-4"
        >
          <p class="text-xs font-semibold text-ink">Stage 7 受控 Research 质量与诚实度</p>
          <div class="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
            <div class="rounded-small border border-line bg-surface p-2.5">
              <p class="metric-value">{{ fmtMetric(detailResearchMetrics.citation_traceability_rate) }}</p>
              <p class="metric-label mt-0.5">引用回溯率</p>
            </div>
            <div class="rounded-small border border-line bg-surface p-2.5">
              <p class="metric-value">{{ fmtMetric(detailResearchMetrics.answer_accepted_rate) }}</p>
              <p class="metric-label mt-0.5">答案通过率</p>
            </div>
            <div class="rounded-small border border-line bg-surface p-2.5">
              <p class="metric-value">{{ fmtMetric(detailResearchMetrics.absent_gap_honesty_rate) }}</p>
              <p class="metric-label mt-0.5">缺口诚实度</p>
            </div>
            <div class="rounded-small border border-line bg-surface p-2.5">
              <p class="metric-value">{{ fmtMetric(detailResearchMetrics.avg_searches, 2) }}</p>
              <p class="metric-label mt-0.5">平均子检索</p>
            </div>
            <div class="rounded-small border border-line bg-surface p-2.5">
              <p class="metric-value">{{ fmtMetric(detailResearchMetrics.avg_followup_rounds, 2) }}</p>
              <p class="metric-label mt-0.5">平均补证轮数</p>
            </div>
            <div class="rounded-small border border-line bg-surface p-2.5">
              <p class="metric-value">{{ fmtMetric(detailResearchMetrics.avg_model_calls, 2) }}</p>
              <p class="metric-label mt-0.5">平均模型调用</p>
            </div>
          </div>
          <div
            v-if="Object.keys(detailResearchMetrics.stop_reason_counts ?? {}).length > 0"
            class="flex flex-wrap items-center gap-2 text-xs text-muted"
          >
            <span>停止原因分布：</span>
            <span
              v-for="(count, reason) in detailResearchMetrics.stop_reason_counts"
              :key="reason"
              class="chip font-mono text-[11px]"
            >
              {{ reason }}: {{ count }}
            </span>
          </div>
        </div>

        <!-- 阶段指标表（834px 零截断紧凑布局） -->
        <div v-if="detailStages.length" class="space-y-2.5">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <h3 class="text-xs font-semibold text-ink">阶段指标明细</h3>
            <div
              v-if="hasDeliveredPerspective"
              class="inline-flex items-center rounded-control border border-line bg-surface-sunken p-0.5"
            >
              <button
                type="button"
                class="pressable rounded-small px-2.5 py-0.5 text-[11px] font-medium"
                :class="
                  metricPerspective === 'ranking'
                    ? 'bg-surface text-ink shadow-sm'
                    : 'text-muted hover:text-ink'
                "
                @click="metricPerspective = 'ranking'"
              >
                排序口径
              </button>
              <button
                type="button"
                class="pressable rounded-small px-2.5 py-0.5 text-[11px] font-medium"
                :class="
                  metricPerspective === 'delivered'
                    ? 'bg-surface text-ink shadow-sm'
                    : 'text-muted hover:text-ink'
                "
                @click="metricPerspective = 'delivered'"
              >
                @delivered 口径
              </button>
            </div>
          </div>

          <el-table :data="detailStages" size="small" class="w-full">
            <el-table-column width="108" fixed="left">
              <template #header>
                <span>阶段 / 切块</span>
              </template>
              <template #default="{ row }">
                <div class="leading-tight" :title="row.stage_name || row.split_strategy">
                  <div class="font-mono text-xs font-semibold text-ink">{{ row.stage }}</div>
                  <div class="mt-0.5 truncate text-[11px] text-muted">{{ row.split_strategy || '—' }}</div>
                </div>
              </template>
            </el-table-column>

            <el-table-column width="66" align="right">
              <template #header>
                <el-tooltip
                  content="首条即命中金标答案单元的题目占比（越高越好）"
                  placement="top"
                  :show-after="200"
                >
                  <span class="cursor-help border-b border-dashed border-muted/50">hit@1</span>
                </el-tooltip>
              </template>
              <template #default="{ row }">
                <span class="font-mono text-xs tabular-nums text-ink">
                  {{ fmtMetric(stageRowMetric(row as StageSummaryDetail, 'hit1')) }}
                </span>
              </template>
            </el-table-column>

            <el-table-column width="66" align="right">
              <template #header>
                <el-tooltip
                  content="Top-K 内至少命中 1 个金标答案单元的题目占比（Top-K 命中率）"
                  placement="top"
                  :show-after="200"
                >
                  <span class="cursor-help border-b border-dashed border-muted/50">hit@K</span>
                </el-tooltip>
              </template>
              <template #default="{ row }">
                <span class="font-mono text-xs tabular-nums text-ink">
                  {{ fmtMetric(stageRowMetric(row as StageSummaryDetail, 'hitK')) }}
                </span>
              </template>
            </el-table-column>

            <el-table-column width="66" align="right">
              <template #header>
                <el-tooltip
                  content="首个命中位置的倒数均值（第 1 名=1.0，第 2 名=0.5，越高越好）"
                  placement="top"
                  :show-after="200"
                >
                  <span class="cursor-help border-b border-dashed border-muted/50">MRR</span>
                </el-tooltip>
              </template>
              <template #default="{ row }">
                <span class="font-mono text-xs tabular-nums text-ink">
                  {{ fmtMetric(stageRowMetric(row as StageSummaryDetail, 'mrr')) }}
                </span>
              </template>
            </el-table-column>

            <el-table-column width="72" align="right">
              <template #header>
                <el-tooltip
                  content="归一化折损累计增益 NDCG@K（兼顾命中的数量与靠前排序质量）"
                  placement="top"
                  :show-after="200"
                >
                  <span class="cursor-help border-b border-dashed border-muted/50">NDCG@K</span>
                </el-tooltip>
              </template>
              <template #default="{ row }">
                <span class="font-mono text-xs tabular-nums text-ink">
                  {{ fmtMetric(stageRowMetric(row as StageSummaryDetail, 'ndcgK')) }}
                </span>
              </template>
            </el-table-column>

            <el-table-column width="80" align="right">
              <template #header>
                <el-tooltip
                  content="Top-K 同时命齐该题全部金标答案单元的题目占比（多跳/多要点完整性关键指标）"
                  placement="top"
                  :show-after="200"
                >
                  <span class="cursor-help border-b border-dashed border-muted/50">Full-Hit@K</span>
                </el-tooltip>
              </template>
              <template #default="{ row }">
                <span class="font-mono text-xs tabular-nums text-ink">
                  {{ fmtMetric(stageRowMetric(row as StageSummaryDetail, 'fullHitK')) }}
                </span>
              </template>
            </el-table-column>

            <el-table-column width="66" align="right">
              <template #header>
                <el-tooltip
                  content="前 K 条召回的金标答案单元数 / 标注单元总数（答案单元召回率）"
                  placement="top"
                  :show-after="200"
                >
                  <span class="cursor-help border-b border-dashed border-muted/50">R@K</span>
                </el-tooltip>
              </template>
              <template #default="{ row }">
                <span class="font-mono text-xs tabular-nums text-ink">
                  {{ fmtMetric(stageRowMetric(row as StageSummaryDetail, 'recallK')) }}
                </span>
              </template>
            </el-table-column>

            <el-table-column width="66" align="right">
              <template #header>
                <el-tooltip
                  content="集合门禁精确率：命中标注的返回去重片数 / 返回条数（因每题通常仅 1~2 条金标，Top-5 上限约 0.24，请勿与 hit@K 混淆）"
                  placement="top"
                  :show-after="200"
                >
                  <span class="cursor-help border-b border-dashed border-muted/50">CP@K</span>
                </el-tooltip>
              </template>
              <template #default="{ row }">
                <span class="font-mono text-xs tabular-nums text-muted">
                  {{ fmtMetric(stageRowMetric(row as StageSummaryDetail, 'cpK')) }}
                </span>
              </template>
            </el-table-column>

            <el-table-column width="66" align="right">
              <template #header>
                <el-tooltip
                  content="集合门禁召回率：命中的金标答案单元数 / 标注答案单元总数"
                  placement="top"
                  :show-after="200"
                >
                  <span class="cursor-help border-b border-dashed border-muted/50">CR@K</span>
                </el-tooltip>
              </template>
              <template #default="{ row }">
                <span class="font-mono text-xs tabular-nums text-muted">
                  {{ fmtMetric(stageRowMetric(row as StageSummaryDetail, 'crK')) }}
                </span>
              </template>
            </el-table-column>

            <el-table-column width="124" align="right">
              <template #header>
                <el-tooltip
                  content="单次请求最终交付的平均字符数 / Token 数，及每千 Token 完整命中效率（Full-Hit / 1k tok）"
                  placement="top"
                  :show-after="200"
                >
                  <span class="cursor-help border-b border-dashed border-muted/50">交付量 & 效率</span>
                </el-tooltip>
              </template>
              <template #default="{ row }">
                <div class="font-mono text-xs leading-tight tabular-nums">
                  <div class="text-ink">
                    {{ fmtMetric(stageMetricSummary(row as StageSummaryDetail).delivered_volume?.avg_delivered_chars, 0) }} 字 ·
                    {{ fmtMetric(stageMetricSummary(row as StageSummaryDetail).delivered_volume?.avg_delivered_tokens, 0) }} tok
                  </div>
                  <div
                    v-if="stageMetricSummary(row as StageSummaryDetail).delivered_volume?.full_hit_per_1k_tokens != null"
                    class="mt-0.5 text-[11px] text-muted"
                  >
                    {{ fmtMetric(stageMetricSummary(row as StageSummaryDetail).delivered_volume?.full_hit_per_1k_tokens, 3) }} /1k tok
                  </div>
                </div>
              </template>
            </el-table-column>

            <el-table-column width="114" align="right">
              <template #header>
                <el-tooltip
                  content="端到端检索耗时 P50 / P95（毫秒），异常时显示降级率与报错数"
                  placement="top"
                  :show-after="200"
                >
                  <span class="cursor-help border-b border-dashed border-muted/50">P50 / P95</span>
                </el-tooltip>
              </template>
              <template #default="{ row }">
                <div class="font-mono text-xs leading-tight tabular-nums">
                  <div class="text-ink">
                    {{ fmtMetric(row.operational?.p50_ms, 1) }} / {{ fmtMetric(row.operational?.p95_ms, 1) }}
                  </div>
                  <div
                    v-if="(row.operational?.degraded_rate ?? 0) > 0 || (row.operational?.error_count ?? 0) > 0"
                    class="mt-0.5 text-[11px] text-indexing"
                  >
                    降级 {{ formatPercent(row.operational?.degraded_rate) }}
                    <span v-if="(row.operational?.error_count ?? 0) > 0">· 错 {{ row.operational?.error_count }}</span>
                  </div>
                  <div v-else class="mt-0.5 text-[11px] text-muted">ms · 0 降级</div>
                </div>
              </template>
            </el-table-column>

            <el-table-column width="118" align="right">
              <template #header>
                <el-tooltip
                  content="按实际 Embedding (E) / Rerank (R) / LLM (L) 调用次数估算的总费用（美元）"
                  placement="top"
                  :show-after="200"
                >
                  <span class="cursor-help border-b border-dashed border-muted/50">调用 & 成本</span>
                </el-tooltip>
              </template>
              <template #default="{ row }">
                <div class="font-mono text-xs leading-tight tabular-nums">
                  <div class="text-ink">${{ fmtMetric(row.operational?.estimated_cost_usd, 5) }}</div>
                  <div v-if="row.operational?.model_calls" class="mt-0.5 text-[11px] text-muted">
                    E{{ row.operational.model_calls.embedding }} · R{{ row.operational.model_calls.rerank }} · L{{ row.operational.model_calls.llm }}
                  </div>
                </div>
              </template>
            </el-table-column>

            <el-table-column
              v-if="detailRun && detailRun.run_type !== 'suite_r' && !isRunActive(detailRun.status)"
              label="操作"
              width="74"
              fixed="right"
              align="right"
            >
              <template #default="{ row }">
                <el-button
                  size="small"
                  link
                  type="primary"
                  :loading="rerunningRunId === detailRun.id"
                  @click="handleRerunStages(detailRun, [row.stage])"
                >
                  重跑
                </el-button>
              </template>
            </el-table-column>
          </el-table>
        </div>

        <!-- 专项风控与鲁棒性明细（对抗陷阱 / 无答案误报 / 意图门禁） -->
        <div v-if="hasSafetyReports" class="space-y-2.5">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <h3 class="text-xs font-semibold text-ink">专项风控与鲁棒性（对抗陷阱 · 无答案拒答 · 意图门禁）</h3>
            <span class="text-[11px] text-muted">Trap@1、无答案误报率与正常问误拒率越低越好</span>
          </div>

          <el-table :data="detailStages" size="small" class="w-full">
            <el-table-column label="阶段" width="96" fixed="left">
              <template #default="{ row }">
                <span class="font-mono text-xs font-semibold text-ink">{{ row.stage }}</span>
              </template>
            </el-table-column>

            <el-table-column label="对抗陷阱 Trap@1" min-width="150" align="right">
              <template #default="{ row }">
                <span v-if="row.summary?.trap_report" class="font-mono text-xs tabular-nums text-ink">
                  {{ formatPercent(row.summary.trap_report.trap_at_1_rate) }}
                  <span class="text-[11px] text-muted">
                    ({{ row.summary.trap_report.trap_at_1_count ?? 0 }} 题 · Top-K {{ row.summary.trap_report.trap_in_top_k_count ?? 0 }})
                  </span>
                </span>
                <span v-else class="text-xs text-muted">—</span>
              </template>
            </el-table-column>

            <el-table-column label="无答案误报率 (FP)" min-width="150" align="right">
              <template #default="{ row }">
                <span v-if="row.summary?.absent_report" class="font-mono text-xs tabular-nums text-ink">
                  {{ formatPercent(row.summary.absent_report.false_positive_rate) }}
                  <span class="text-[11px] text-muted">
                    ({{ row.summary.absent_report.false_positive_count ?? 0 }}/{{ row.summary.absent_report.total ?? 0 }} · 空 {{ row.summary.absent_report.empty_count ?? 0 }})
                  </span>
                </span>
                <span v-else class="text-xs text-muted">—</span>
              </template>
            </el-table-column>

            <el-table-column label="无效问拦截率" min-width="136" align="right">
              <template #default="{ row }">
                <span v-if="stageIntentGate(row as StageSummaryDetail)" class="font-mono text-xs tabular-nums text-ink">
                  {{ formatPercent(stageIntentGate(row as StageSummaryDetail)?.no_content_block_rate) }}
                  <span class="text-[11px] text-muted">
                    ({{ stageIntentGate(row as StageSummaryDetail)?.no_content_blocked ?? 0 }}/{{ stageIntentGate(row as StageSummaryDetail)?.no_content_total ?? 0 }})
                  </span>
                </span>
                <span v-else class="text-xs text-muted">—</span>
              </template>
            </el-table-column>

            <el-table-column label="正常问误拒率" min-width="136" align="right">
              <template #default="{ row }">
                <span v-if="stageIntentGate(row as StageSummaryDetail)" class="font-mono text-xs tabular-nums text-ink">
                  {{ formatPercent(stageIntentGate(row as StageSummaryDetail)?.valid_false_refusal_rate) }}
                  <span class="text-[11px] text-muted">
                    ({{ stageIntentGate(row as StageSummaryDetail)?.valid_false_refusal ?? 0 }}/{{ stageIntentGate(row as StageSummaryDetail)?.valid_total ?? 0 }})
                  </span>
                </span>
                <span v-else class="text-xs text-muted">—</span>
              </template>
            </el-table-column>
          </el-table>
        </div>

        <!-- 分切片 / 分题型深度诊断明细 -->
        <div v-if="hasAnyBreakdown && activeBreakdownStage" class="space-y-2.5">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <div class="flex flex-wrap items-center gap-2">
              <h3 class="text-xs font-semibold text-ink">分切片 / 分题型诊断明细</h3>
              <!-- 阶段切换胶囊 -->
              <div class="inline-flex flex-wrap items-center gap-1">
                <button
                  v-for="s in detailStages"
                  :key="`bd-${s.stage}`"
                  type="button"
                  class="pressable rounded-pill border px-2 py-0.5 font-mono text-[11px] transition-colors"
                  :class="
                    activeBreakdownStage.stage === s.stage
                      ? 'border-accent bg-accent-soft font-medium text-accent'
                      : 'border-line bg-surface-muted text-muted hover:text-ink'
                  "
                  @click="selectedBreakdownStage = s.stage"
                >
                  {{ shortStageToken(s.stage) }}
                </button>
              </div>
            </div>

            <div
              v-if="hasBreakdownSlices && hasBreakdownTypes"
              class="inline-flex items-center rounded-control border border-line bg-surface-sunken p-0.5"
            >
              <button
                type="button"
                class="pressable rounded-small px-2.5 py-0.5 text-[11px] font-medium"
                :class="
                  breakdownPerspective === 'slice'
                    ? 'bg-surface text-ink shadow-sm'
                    : 'text-muted hover:text-ink'
                "
                @click="breakdownPerspective = 'slice'"
              >
                分切片 (by_slice)
              </button>
              <button
                type="button"
                class="pressable rounded-small px-2.5 py-0.5 text-[11px] font-medium"
                :class="
                  breakdownPerspective === 'type'
                    ? 'bg-surface text-ink shadow-sm'
                    : 'text-muted hover:text-ink'
                "
                @click="breakdownPerspective = 'type'"
              >
                分题型 (by_type)
              </button>
            </div>
          </div>

          <el-table :data="activeBreakdownRows" size="small" class="w-full">
            <el-table-column prop="label" label="切片 / 题型" min-width="180" fixed="left">
              <template #default="{ row }">
                <span class="font-mono text-xs text-ink">{{ row.label }}</span>
              </template>
            </el-table-column>
            <el-table-column label="题数" width="60" align="right">
              <template #default="{ row }">
                <span class="font-mono text-xs tabular-nums text-muted">{{ row.count ?? '—' }}</span>
              </template>
            </el-table-column>
            <el-table-column label="hit@1" width="68" align="right">
              <template #default="{ row }">
                <span class="font-mono text-xs tabular-nums text-ink">{{ fmtMetric(row.hit_at_1) }}</span>
              </template>
            </el-table-column>
            <el-table-column label="hit@K" width="68" align="right">
              <template #default="{ row }">
                <span class="font-mono text-xs tabular-nums text-ink">{{ fmtMetric(row.hit_at_k) }}</span>
              </template>
            </el-table-column>
            <el-table-column label="MRR" width="68" align="right">
              <template #default="{ row }">
                <span class="font-mono text-xs tabular-nums text-ink">{{ fmtMetric(row.mrr) }}</span>
              </template>
            </el-table-column>
            <el-table-column label="NDCG@K" width="74" align="right">
              <template #default="{ row }">
                <span class="font-mono text-xs tabular-nums text-ink">{{ fmtMetric(row.ndcg_at_k) }}</span>
              </template>
            </el-table-column>
            <el-table-column label="Full-Hit" width="76" align="right">
              <template #default="{ row }">
                <span class="font-mono text-xs tabular-nums text-ink">{{ fmtMetric(row.full_hit_at_k) }}</span>
              </template>
            </el-table-column>
            <el-table-column label="R@K" width="68" align="right">
              <template #default="{ row }">
                <span class="font-mono text-xs tabular-nums text-ink">{{ fmtMetric(row.recall_at_k) }}</span>
              </template>
            </el-table-column>
            <el-table-column label="CP / CR" width="112" align="right">
              <template #default="{ row }">
                <span class="font-mono text-xs tabular-nums text-muted">
                  {{ fmtMetric(row.cp_at_k) }} / {{ fmtMetric(row.cr_at_k) }}
                </span>
              </template>
            </el-table-column>
            <el-table-column label="交付 Token / 误报" width="124" align="right">
              <template #default="{ row }">
                <div class="font-mono text-xs leading-tight tabular-nums">
                  <div class="text-ink">{{ fmtMetric(row.avg_delivered_tokens, 0) }} tok</div>
                  <div v-if="row.absent_false_positive_rate != null" class="mt-0.5 text-[11px] text-indexing">
                    FP {{ formatPercent(row.absent_false_positive_rate) }}
                  </div>
                </div>
              </template>
            </el-table-column>
          </el-table>
        </div>

        <p
          v-if="!detailStages.length && !detailRun.summary_metrics?.summary"
          class="py-8 text-center text-sm text-muted"
        >
          当前暂无已完成阶段的评测数据。
        </p>
      </div>

      <!-- 视图 1B-2：标准指标评测题目明细工作台（吸顶阶段分段切换 + 题内原地跨阶段对比 + 执行链路 + 金标与召回） -->
      <div
        v-else-if="drawerSource === 'eval' && detailRun && drawerMode === 'cases'"
        class="space-y-4"
      >
        <!-- 不透明实色吸顶控制栏（外层托盘贴齐抽屉标题栏底边，避免顶部留缝透字） -->
        <div class="workbench-sticky-shell">
          <div class="workbench-sticky-bar space-y-3 rounded-control border border-line px-4 py-3">
          <!-- 顶部阶段分段胶囊（一步直达 S5 改写 / S6 分解 / S7 研究） -->
          <div v-if="evalRunCasesStages.length > 0" class="flex flex-wrap items-center justify-between gap-2">
            <div
              role="tablist"
              aria-label="切换标准评测阶段"
              class="inline-flex flex-wrap items-center gap-0.5 rounded-small border border-line/80 bg-surface-sunken p-0.5"
            >
              <button
                v-for="st in evalRunCasesStages"
                :key="st"
                type="button"
                role="tab"
                :aria-selected="activeEvalCasesStage === st"
                class="wb-seg-btn inline-flex items-center gap-1 rounded-[6px] px-2.5 py-1 text-[11px] font-medium"
                :class="
                  activeEvalCasesStage === st
                    ? 'bg-surface text-ink shadow-sm'
                    : 'text-muted hover:text-ink'
                "
                @click="selectActiveEvalCasesStage(st)"
              >
                <span>{{ EVAL_STAGE_SHORT_LABELS[st] ?? st }}</span>
              </button>
            </div>
          </div>

          <div class="flex flex-wrap items-center gap-2">
            <el-input
              v-model="evalCaseSearch"
              placeholder="搜索题号、问句、题型或能力切片…"
              clearable
              size="small"
              class="min-w-[220px] flex-1"
              @input="onEvalCaseSearchInput"
              @clear="onEvalCaseFilterChange"
            />

            <el-select
              v-model="evalCaseTypeFilter"
              size="small"
              class="w-36"
              aria-label="按题型筛选"
              @change="onEvalCaseFilterChange"
            >
              <el-option label="全部题型" value="all" />
              <el-option
                v-for="t in evalCaseTypeOptions"
                :key="t"
                :label="t"
                :value="t"
              />
            </el-select>

            <el-select
              v-model="evalCaseStatusFilter"
              size="small"
              class="w-40"
              aria-label="按命中状态筛选"
              @change="onEvalCaseFilterChange"
            >
              <el-option label="全部命中状态" value="all" />
              <el-option label="未命中 (Hit=0)" value="miss" />
              <el-option label="部分命中 (Full-Hit<1)" value="partial" />
              <el-option label="全命中 (Full-Hit=1)" value="full" />
              <el-option label="踩中干扰陷阱" value="trap" />
              <el-option label="降级或报错" value="error" />
            </el-select>

            <el-select
              v-model="evalCaseSort"
              size="small"
              class="w-40"
              aria-label="排序方式"
              @change="onEvalCaseFilterChange"
            >
              <el-option label="默认题号顺序" value="default" />
              <el-option label="RR 从低到高" value="rr_asc" />
              <el-option label="Hit@K 从低到高" value="hit_asc" />
              <el-option label="NDCG 从低到高" value="ndcg_asc" />
              <el-option label="耗时从高到低" value="latency_desc" />
              <el-option label="交付 Token 降序" value="tokens_desc" />
            </el-select>
          </div>

          <div class="flex flex-wrap items-center justify-between gap-2 text-xs text-muted">
            <div class="flex items-center gap-2">
              <span class="tabular-nums">
                匹配 <strong class="font-mono text-ink">{{ evalCasesFilteredTotal }}</strong>
                / {{ evalCasesTotal }} 题
              </span>
              <span v-if="activeEvalCasesStage" class="chip font-mono text-[11px]">
                列表视角：{{ EVAL_STAGE_SHORT_LABELS[activeEvalCasesStage] ?? activeEvalCasesStage }}
              </span>
            </div>
            <el-button
              v-if="evalCaseSearch || evalCaseTypeFilter !== 'all' || evalCaseStatusFilter !== 'all' || evalCaseSort !== 'default'"
              link
              size="small"
              type="primary"
              @click="resetEvalCaseFilters(true)"
            >
              重置筛选
            </el-button>
          </div>
          </div>
        </div>

        <p v-if="evalRunCasesError" class="callout callout--fail flex items-center justify-between gap-2 text-xs">
          <span>{{ evalRunCasesError }}</span>
          <el-button v-if="detailRun" size="small" link type="primary" @click="loadEvalCasesPage(detailRun.id)">
            重试
          </el-button>
        </p>

        <el-skeleton v-else-if="evalRunCasesLoading" :rows="6" animated />

        <p
          v-else-if="evalCasesItems.length === 0"
          class="rounded-control border border-dashed border-line py-10 text-center text-xs text-muted"
        >
          {{ evalCasesTotal === 0 ? '该跑批在当前阶段暂无已入库的逐题明细。' : '没有符合当前搜索或筛选条件的题目。' }}
        </p>

        <div v-else class="space-y-3">
          <div
            v-for="c in evalCasesItems"
            :key="`${activeEvalCasesStage}-${c.id}`"
            class="wb-case-card overflow-hidden rounded-control border border-line/90 bg-surface"
          >
            <button
              type="button"
              class="wb-case-header flex w-full flex-col gap-2 px-4 py-3.5 text-left"
              @click="toggleEvalCaseExpand(c.id)"
            >
              <div class="flex flex-wrap items-center justify-between gap-2">
                <div class="flex flex-wrap items-center gap-1.5">
                  <span class="font-mono text-xs font-semibold tracking-[-0.01em] text-ink">{{ c.id }}</span>
                  <span v-if="c.type" class="chip font-mono text-[11px]">{{ c.type }}</span>
                  <span v-if="c.slice" class="chip text-[11px]">{{ c.slice }}</span>
                  <span
                    v-if="isEvalCaseOverridden(c.id)"
                    role="button"
                    tabindex="0"
                    title="点击复位到当前列表视角"
                    class="inline-flex cursor-pointer items-center gap-1 rounded-pill border border-accent/35 bg-accent-soft px-2 py-0.5 text-[10px] font-medium text-accent hover:bg-accent/20"
                    @click.stop="resetEvalCaseStage(c.id)"
                    @keydown.enter.stop.prevent="resetEvalCaseStage(c.id)"
                  >
                    <span>正对照 {{ EVAL_STAGE_SHORT_LABELS[evalCaseStageOf(c.id)] ?? evalCaseStageOf(c.id) }}</span>
                    <span aria-hidden="true">×</span>
                  </span>
                  <span
                    v-if="c.trap_at_1"
                    class="rounded-pill border border-fail-border bg-fail-bg px-2 py-0.5 text-[10px] font-medium text-fail"
                  >
                    Top1 陷阱
                  </span>
                  <span
                    v-else-if="c.trap_in_top_k"
                    class="rounded-pill border border-indexing-border bg-indexing-bg px-2 py-0.5 text-[10px] font-medium text-indexing"
                  >
                    含陷阱
                  </span>
                  <span
                    v-if="c.degraded || c.error"
                    class="rounded-pill border border-fail-border bg-fail-bg px-2 py-0.5 text-[10px] font-medium text-fail"
                  >
                    {{ c.error ? '执行异常' : '已降级' }}
                  </span>
                </div>
                <div class="flex flex-wrap items-center gap-1.5 font-mono text-[11px] tabular-nums">
                  <span class="rounded-[6px] border px-2 py-0.5" :class="ragasScoreBadgeClass(c.hit_at_k)">
                    Hit {{ c.hit_at_k != null ? formatPercent(c.hit_at_k) : '—' }}
                  </span>
                  <span class="rounded-[6px] border px-2 py-0.5" :class="ragasScoreBadgeClass(c.full_hit_at_k)">
                    Full {{ c.full_hit_at_k != null ? formatPercent(c.full_hit_at_k) : '—' }}
                  </span>
                  <span class="rounded-[6px] border px-2 py-0.5" :class="ragasScoreBadgeClass(c.reciprocal_rank)">
                    RR {{ c.reciprocal_rank != null ? c.reciprocal_rank.toFixed(2) : '—' }}
                  </span>
                  <span class="rounded-[6px] border border-line bg-surface-muted px-2 py-0.5 text-muted">
                    {{ c.latency_ms != null ? `${Math.round(c.latency_ms)}ms` : '—' }}
                  </span>
                  <span class="ml-1 inline-flex items-center gap-1 font-sans text-[11px] text-muted">
                    <span>{{ expandedEvalCaseIds.includes(c.id) ? '收起' : '展开详情' }}</span>
                    <svg
                      class="h-3.5 w-3.5 transition-transform duration-150"
                      :class="expandedEvalCaseIds.includes(c.id) ? 'rotate-180' : 'rotate-0'"
                      viewBox="0 0 16 16"
                      fill="none"
                      stroke="currentColor"
                      stroke-width="1.6"
                    >
                      <path d="M4 6l4 4 4-4" stroke-linecap="round" stroke-linejoin="round" />
                    </svg>
                  </span>
                </div>
              </div>
              <p v-if="c.query" class="text-[13px] font-medium leading-relaxed text-ink">{{ c.query }}</p>
            </button>

            <div
              v-if="expandedEvalCaseIds.includes(c.id)"
              class="space-y-4 border-t border-line/80 bg-surface-muted/45 px-4 py-4"
            >
              <!-- 跨阶段演进小表（未执行阶段置灰不可点；点击已执行行按需拉取该阶段详情） -->
              <div v-if="evalRunCasesStages.length > 1" class="space-y-2">
                <div class="flex flex-wrap items-center justify-between gap-2">
                  <p class="text-[11px] font-semibold text-muted">
                    该题跨阶段演进（点击已执行阶段行按需加载并切换 S0~S7 详情）
                  </p>
                  <div class="flex items-center gap-1.5">
                    <span class="chip font-mono text-[10px]">
                      正在查看：{{ EVAL_STAGE_SHORT_LABELS[evalCaseStageOf(c.id)] ?? evalCaseStageOf(c.id) }}
                    </span>
                    <el-button
                      v-if="isEvalCaseOverridden(c.id)"
                      size="small"
                      link
                      type="primary"
                      @click="resetEvalCaseStage(c.id)"
                    >
                      回到列表视角
                    </el-button>
                  </div>
                </div>
                <div class="overflow-x-auto rounded-small border border-line/85 bg-surface">
                  <table class="w-full text-left text-[11px]">
                    <thead class="border-b border-line/80 bg-surface-muted/70 text-muted">
                      <tr>
                        <th class="px-3 py-2 font-medium">阶段</th>
                        <th class="px-3 py-2 text-right font-medium">Hit@1</th>
                        <th class="px-3 py-2 text-right font-medium">Hit@K</th>
                        <th class="px-3 py-2 text-right font-medium">Full-Hit</th>
                        <th class="px-3 py-2 text-right font-medium">RR</th>
                        <th class="px-3 py-2 text-right font-medium">NDCG</th>
                        <th class="px-3 py-2 text-right font-medium">Token</th>
                        <th class="px-3 py-2 text-right font-medium">耗时</th>
                      </tr>
                    </thead>
                    <tbody class="divide-y divide-line/60 font-mono tabular-nums">
                      <tr
                        v-for="stRow in crossStageScoresForEvalCase(c.id)"
                        :key="stRow.stage"
                        :aria-disabled="stRow.executed === false"
                        :class="[
                          stRow.executed !== false ? 'wb-clickable-row cursor-pointer' : 'cursor-not-allowed opacity-55',
                          stRow.stage === evalCaseStageOf(c.id) ? 'bg-accent-soft/45' : '',
                        ]"
                        @click="setEvalCaseStage(c.id, stRow.stage, stRow.executed !== false)"
                      >
                        <td class="px-3 py-2 font-sans text-ink whitespace-nowrap">
                          <span class="font-medium">{{ EVAL_STAGE_SHORT_LABELS[stRow.stage] ?? stRow.stage }}</span>
                          <span
                            v-if="stRow.executed === false"
                            class="ml-1.5 inline-flex items-center whitespace-nowrap rounded-pill border border-line bg-surface-muted px-1.5 py-0.2 text-[10px] text-muted"
                          >
                            未执行
                          </span>
                          <span
                            v-else-if="stRow.stage === evalCaseStageOf(c.id)"
                            class="ml-1.5 inline-flex items-center whitespace-nowrap rounded-pill bg-accent/15 px-1.5 py-0.2 text-[10px] font-medium text-accent"
                          >
                            当前查看
                          </span>
                        </td>
                        <td class="px-3 py-2 text-right">{{ stRow.hit_at_1 != null ? formatPercent(stRow.hit_at_1) : '—' }}</td>
                        <td class="px-3 py-2 text-right">{{ stRow.hit_at_k != null ? formatPercent(stRow.hit_at_k) : '—' }}</td>
                        <td class="px-3 py-2 text-right">{{ stRow.full_hit_at_k != null ? formatPercent(stRow.full_hit_at_k) : '—' }}</td>
                        <td class="px-3 py-2 text-right">{{ stRow.reciprocal_rank != null ? stRow.reciprocal_rank.toFixed(2) : '—' }}</td>
                        <td class="px-3 py-2 text-right">{{ stRow.ndcg_at_k != null ? formatPercent(stRow.ndcg_at_k) : '—' }}</td>
                        <td class="px-3 py-2 text-right text-muted">{{ stRow.delivered_tokens ?? '—' }}</td>
                        <td class="px-3 py-2 text-right text-muted">{{ stRow.latency_ms != null ? `${Math.round(stRow.latency_ms)}ms` : '—' }}</td>
                      </tr>
                    </tbody>
                  </table>
                </div>
              </div>

              <div
                v-if="isEvalCaseDetailLoading(c.id)"
                class="rounded-control border border-line/80 bg-surface p-4"
              >
                <p class="mb-2 text-xs text-muted">
                  正在按需加载 {{ EVAL_STAGE_SHORT_LABELS[evalCaseStageOf(c.id)] ?? evalCaseStageOf(c.id) }} 单题详情与动态正文预览…
                </p>
                <el-skeleton :rows="3" animated />
              </div>

              <div
                v-else-if="evalCaseDetailErrorOf(c.id)"
                class="callout callout--fail flex flex-wrap items-center justify-between gap-2 py-2.5 text-xs"
              >
                <span>
                  {{ EVAL_STAGE_SHORT_LABELS[evalCaseStageOf(c.id)] ?? evalCaseStageOf(c.id) }} 详情加载失败：{{ evalCaseDetailErrorOf(c.id) }}
                </span>
                <el-button
                  size="small"
                  type="primary"
                  plain
                  @click="ensureEvalCaseDetailLoaded(c.id, evalCaseStageOf(c.id), { force: true })"
                >
                  重试
                </el-button>
              </div>

              <div
                v-else-if="!evalCaseDetailOf(c.id)"
                class="flex flex-wrap items-center justify-between gap-2 rounded-control border border-dashed border-line bg-surface px-4 py-3 text-xs text-muted"
              >
                <span>该题在 {{ EVAL_STAGE_SHORT_LABELS[evalCaseStageOf(c.id)] ?? evalCaseStageOf(c.id) }} 下暂无已加载明细。</span>
                <el-button
                  size="small"
                  link
                  type="primary"
                  @click="ensureEvalCaseDetailLoaded(c.id, evalCaseStageOf(c.id), { force: true })"
                >
                  重新加载
                </el-button>
              </div>

              <template v-else>
                <template v-for="activeEvalCase in [evalCaseDetailOf(c.id)!]" :key="`${c.id}-${evalCaseStageOf(c.id)}`">
                <p v-if="activeEvalCase.error" class="callout callout--fail py-2 text-xs">
                  执行异常：{{ activeEvalCase.error }}
                </p>

                <!-- 指标胶囊行 + 内部分段切换 -->
                <div class="flex flex-wrap items-center justify-between gap-2.5">
                  <div
                    role="tablist"
                    class="inline-flex flex-wrap items-center gap-0.5 rounded-small border border-line/80 bg-surface-sunken p-0.5"
                  >
                    <button
                      v-for="tab in [
                        { key: 'all', label: '全部全景' },
                        { key: 'trace', label: '执行链路' },
                        { key: 'expected', label: `金标位置 (${activeEvalCase.expected?.length ?? 0})` },
                        { key: 'chunks', label: `交付片段 (${activeEvalCase.returned?.length ?? 0})` },
                      ] as const"
                      :key="tab.key"
                      type="button"
                      role="tab"
                      :aria-selected="evalCaseTabOf(c.id) === tab.key"
                      class="wb-seg-btn rounded-[6px] px-2.5 py-1 text-[11px] font-medium"
                      :class="
                        evalCaseTabOf(c.id) === tab.key
                          ? 'bg-surface text-ink shadow-sm'
                          : 'text-muted hover:text-ink'
                      "
                      @click="setEvalCaseTab(c.id, tab.key)"
                    >
                      {{ tab.label }}
                    </button>
                  </div>

                  <div class="flex flex-wrap items-center gap-2 font-mono text-[11px] tabular-nums text-muted">
                    <span>Hit@1 <strong class="text-ink">{{ activeEvalCase.hit_at_1 != null ? formatPercent(activeEvalCase.hit_at_1) : '—' }}</strong></span>
                    <span>R@{{ activeEvalCase.k ?? 5 }} <strong class="text-ink">{{ activeEvalCase.recall_at_k != null ? formatPercent(activeEvalCase.recall_at_k) : '—' }}</strong></span>
                    <span>NDCG <strong class="text-ink">{{ activeEvalCase.ndcg_at_k != null ? formatPercent(activeEvalCase.ndcg_at_k) : '—' }}</strong></span>
                    <span>{{ activeEvalCase.delivered_tokens ?? '—' }} tok</span>
                  </div>
                </div>

                <!-- ① 执行链路浏览器（S5 改写对照 / S6 逐子问题召回 / S7 多跳研究时间轴） -->
                <EvalPipelineTrace
                  v-if="evalCaseTabOf(c.id) === 'all' || evalCaseTabOf(c.id) === 'trace'"
                  :mode="evalTraceModeOf(evalCaseStageOf(c.id))"
                  :original-query="activeEvalCase.query || ''"
                  :stage-label="EVAL_STAGE_SHORT_LABELS[evalCaseStageOf(c.id)] ?? evalCaseStageOf(c.id)"
                  :retrieve="{ latency_ms: activeEvalCase.latency_ms }"
                  :rewrite="
                    activeEvalCase.query_optimization
                      ? { ...activeEvalCase.query_optimization, latency_ms: activeEvalCase.latency_ms }
                      : null
                  "
                  :decompose="
                    activeEvalCase.decomposition
                      ? {
                          action: activeEvalCase.decomposition.action,
                          rewritten_query: activeEvalCase.decomposition.rewritten_query,
                          sub_queries: activeEvalCase.decomposition.queries,
                          sub_results: activeEvalCase.decomposition.sub_results,
                          latency_ms: activeEvalCase.latency_ms,
                        }
                      : null
                  "
                  :research="
                    activeEvalCase.research
                      ? { ...activeEvalCase.research, latency_ms: activeEvalCase.latency_ms }
                      : null
                  "
                  @focus-evidence="
                    (idx) => {
                      if (evalCaseTabOf(c.id) === 'trace') setEvalCaseTab(c.id, 'all')
                      focusEvidenceChunk(`std-${evalCaseStageOf(c.id)}-${c.id}-${idx}`)
                    }
                  "
                />

                <!-- ② 金标预期位置（Expected Gold Spans） -->
                <div
                  v-if="
                    (evalCaseTabOf(c.id) === 'all' || evalCaseTabOf(c.id) === 'expected') &&
                    activeEvalCase.expected &&
                    activeEvalCase.expected.length > 0
                  "
                  class="space-y-2 rounded-control border border-line/85 bg-surface p-4"
                >
                  <p class="text-[12px] font-semibold tracking-[-0.01em] text-ink">
                    金标预期答案位置（{{ activeEvalCase.expected.length }} 处）
                  </p>
                  <div class="space-y-2">
                    <div
                      v-for="(exp, ei) in activeEvalCase.expected"
                      :key="`${c.id}-exp-${ei}`"
                      class="rounded-small border border-ok-border/75 bg-ok-bg/25 px-3.5 py-2.5 text-[11px]"
                    >
                      <div class="flex flex-wrap items-center justify-between gap-2">
                        <div class="flex items-center gap-2">
                          <span class="rounded-pill border border-ok-border bg-ok-bg px-1.5 py-0.2 text-[10px] font-medium text-ok">
                            金标 #{{ ei + 1 }}
                          </span>
                          <span class="font-mono font-medium text-ink">{{ exp.document || '—' }}</span>
                          <span v-if="exp.heading_path" class="text-muted">{{ exp.heading_path }}</span>
                        </div>
                        <span v-if="exp.start != null" class="font-mono text-[10px] tabular-nums text-muted">
                          [{{ exp.start }}, {{ exp.end }}]
                        </span>
                      </div>
                      <p v-if="exp.preview" class="mt-2 whitespace-pre-wrap leading-relaxed text-ink/90">
                        {{ exp.preview }}
                      </p>
                    </div>
                  </div>
                </div>

                <!-- ③ Top-K 最终交付召回片段（带命中/陷阱标注与正文展开） -->
                <div
                  v-if="
                    (evalCaseTabOf(c.id) === 'all' || evalCaseTabOf(c.id) === 'chunks') &&
                    activeEvalCase.returned &&
                    activeEvalCase.returned.length > 0
                  "
                  class="space-y-2 rounded-control border border-line/85 bg-surface p-4"
                >
                  <p class="text-[12px] font-semibold tracking-[-0.01em] text-ink">
                    Top-{{ activeEvalCase.returned.length }} 最终交付 Chunk（点击展开语料正文）
                  </p>
                  <div class="space-y-1.5">
                    <div
                      v-for="(chunk, idx) in activeEvalCase.returned"
                      :key="`${evalCaseStageOf(c.id)}-${c.id}-ret-${idx}`"
                      class="wb-chunk-item overflow-hidden rounded-small border bg-surface-muted/30"
                      :class="
                        highlightedChunkKey === `std-${evalCaseStageOf(c.id)}-${c.id}-${idx}`
                          ? 'border-accent ring-2 ring-accent/25'
                          : chunk.hit_status === 'hit'
                            ? 'border-ok-border/80'
                            : chunk.hit_status === 'trap'
                              ? 'border-fail-border/80'
                              : 'border-line/75'
                      "
                    >
                      <button
                        type="button"
                        class="wb-chunk-btn flex w-full flex-wrap items-center justify-between gap-2 px-3 py-2 text-left text-[11px]"
                        @click="toggleChunkExpand(`std-${evalCaseStageOf(c.id)}-${c.id}-${idx}`)"
                      >
                        <div class="flex min-w-0 items-center gap-2">
                          <span class="rounded-pill bg-accent-soft px-1.5 py-0.2 font-mono text-[10px] font-semibold text-accent">
                            E{{ idx + 1 }}
                          </span>
                          <span
                            class="rounded-pill border px-1.5 py-0.2 text-[10px] font-medium"
                            :class="
                              chunk.hit_status === 'hit'
                                ? 'border-ok-border bg-ok-bg text-ok'
                                : chunk.hit_status === 'trap'
                                  ? 'border-fail-border bg-fail-bg text-fail'
                                  : 'border-line bg-surface-muted text-muted'
                            "
                          >
                            {{ chunk.hit_status === 'hit' ? '命中金标' : chunk.hit_status === 'trap' ? '干扰陷阱' : '未命中' }}
                          </span>
                          <span class="font-mono font-medium text-ink">{{ chunk.document || '—' }}</span>
                          <span v-if="chunk.heading_path" class="truncate text-muted">{{ chunk.heading_path }}</span>
                        </div>
                        <span class="shrink-0 font-mono text-[10px] tabular-nums text-faint">
                          {{ chunk.chunk_type || 'text' }} · [{{ chunk.start ?? 0 }}, {{ chunk.end ?? 0 }}] ·
                          <span class="font-sans text-accent">
                            {{ expandedChunkKeys.includes(`std-${evalCaseStageOf(c.id)}-${c.id}-${idx}`) ? '收起' : '看正文' }}
                          </span>
                        </span>
                      </button>
                      <div
                        v-if="expandedChunkKeys.includes(`std-${evalCaseStageOf(c.id)}-${c.id}-${idx}`)"
                        class="border-t border-line/70 bg-surface px-3.5 py-2.5 text-[11px] leading-relaxed text-ink whitespace-pre-wrap"
                      >
                        {{ chunk.excerpt || '（无法定位该区间语料正文）' }}
                      </div>
                    </div>
                  </div>
                </div>
                </template>
              </template>
            </div>
          </div>

          <div
            v-if="evalCasesFilteredTotal > 0"
            class="flex flex-wrap items-center justify-end pt-2"
          >
            <el-pagination
              :current-page="evalCasesPage"
              :page-size="evalCasesPageSize"
              :page-sizes="[10, 20, 50]"
              :total="evalCasesFilteredTotal"
              layout="total, sizes, prev, pager, next"
              size="small"
              background
              @current-change="onEvalCasesPageChange"
              @size-change="onEvalCasesPageSizeChange"
            />
          </div>
        </div>
      </div>

      <!-- 视图 2：Markdown 报告 -->
      <div v-else class="space-y-3">
        <p v-if="reportError !== null" class="callout callout--fail">
          {{ reportError }}
        </p>
        <div v-else-if="reportLoading" class="space-y-3 py-4">
          <el-skeleton :rows="8" animated />
        </div>
        <p v-else-if="reportText === null" class="py-8 text-center text-sm text-muted">
          这一轮没有报告文件。
        </p>
        <div
          v-else
          class="rounded-control border border-line bg-surface px-6 py-5 text-ink"
          v-html="renderedReport"
        />
      </div>
    </el-drawer>

    <!-- ════════════════════════════════ 评测集明细与题目 CRUD 单层右侧抽屉 ════════════════════════════════ -->
    <el-drawer
      v-model="datasetDrawerOpen"
      direction="rtl"
      size="min(960px, 94vw)"
      append-to-body
      :show-close="true"
    >
      <template #header>
        <div v-if="datasetDetail" class="flex flex-wrap items-center gap-2.5 pr-2">
          <span class="text-sm font-semibold text-ink">{{ datasetDetail.name }}</span>
          <span
            class="inline-flex items-center rounded-pill border px-2 py-0.5 text-[11px] font-medium"
            :class="
              datasetDetail.track === 'ragas'
                ? 'border-queued-border bg-queued-bg text-queued'
                : 'border-accent/25 bg-accent-soft text-accent'
            "
          >
            {{ datasetDetail.track === 'ragas' ? 'RAGAS 语义题库' : '标准指标题库' }}
          </span>
          <span class="chip font-mono text-[11px] tabular-nums">
            {{ datasetDetail.version }} · {{ (datasetDetail.dataset_fingerprint || '').slice(0, 8) }}
          </span>
          <span class="text-xs text-muted tabular-nums">
            共 {{ datasetDetail.question_count }} 题
          </span>
        </div>
        <span v-else class="text-sm font-semibold text-ink">评测集详情</span>
      </template>

      <div v-if="datasetDetailLoading" class="space-y-3 p-2">
        <div v-for="n in 4" :key="n" class="h-12 animate-pulse rounded-control bg-surface-sunken" />
      </div>

      <div v-else-if="datasetDetail" class="space-y-4">
        <div
          v-if="(datasetDetail.outdated_run_count ?? 0) > 0"
          class="callout callout--warn text-xs"
        >
          当前题库已有 {{ datasetDetail.outdated_run_count }} 条历史跑批记录基于旧版指纹（总计 {{ datasetDetail.run_count ?? 0 }} 条）；每次增删改题目会自动递增版本号并重算版本指纹。
        </div>

        <div class="flex flex-wrap items-center justify-between gap-2">
          <el-input
            v-model="datasetQuestionSearch"
            size="small"
            class="!w-64"
            clearable
            placeholder="搜索题目 ID、问句、题型或参考答案..."
          />
          <el-button type="primary" size="small" class="pressable" @click="openCreateQuestion">
            + 新增题目
          </el-button>
        </div>

        <!-- 内联新增 / 编辑题目表单 -->
        <div
          v-if="questionFormMode !== 'none'"
          class="panel p-4 space-y-3"
        >
          <div class="flex items-center justify-between">
            <h3 class="text-xs font-semibold text-ink">
              {{ questionFormMode === 'create' ? '新增评测题目' : `编辑题目：${editingQuestionId}` }}
            </h3>
            <el-button link size="small" @click="questionFormMode = 'none'">取消</el-button>
          </div>
          <div class="grid gap-3 sm:grid-cols-3">
            <label v-if="questionFormMode === 'create'" class="flex flex-col gap-1">
              <span class="text-[11px] text-muted">题目 ID（留空自动生成）</span>
              <el-input v-model="questionDraft.id" size="small" placeholder="例如：q-custom-01" />
            </label>
            <label class="flex flex-col gap-1">
              <span class="text-[11px] text-muted">题型</span>
              <el-input v-model="questionDraft.type" size="small" placeholder="factual / multi_hop" />
            </label>
            <label class="flex flex-col gap-1">
              <span class="text-[11px] text-muted">分片标签 (slice)</span>
              <el-input v-model="questionDraft.slice" size="small" placeholder="可选，如 rewrite_target" />
            </label>
          </div>
          <label class="flex flex-col gap-1">
            <span class="text-[11px] text-muted">问句 (query)</span>
            <el-input
              v-model="questionDraft.query"
              type="textarea"
              :rows="2"
              placeholder="输入评测问句"
            />
          </label>
          <label class="flex flex-col gap-1">
            <span class="text-[11px] text-muted">
              标准参考答案 Reference（{{ datasetDetail.track === 'ragas' ? 'RAGAS 评测核心字段' : '可选' }}）
            </span>
            <el-input
              v-model="questionDraft.reference"
              type="textarea"
              :rows="2"
              placeholder="输入金标参考答案（RAGAS 语义评测用）"
            />
          </label>
          <label class="flex flex-col gap-1">
            <span class="text-[11px] text-muted">备注</span>
            <el-input v-model="questionDraft.note" size="small" placeholder="可选备注" />
          </label>
          <div class="flex justify-end gap-2">
            <el-button size="small" @click="questionFormMode = 'none'">取消</el-button>
            <el-button
              type="primary"
              size="small"
              :loading="questionSaving"
              @click="submitQuestionForm"
            >
              保存并更新指纹
            </el-button>
          </div>
        </div>

        <el-table :data="filteredDatasetQuestions" size="small" max-height="560">
          <el-table-column prop="id" label="ID" width="110">
            <template #default="{ row }">
              <span class="font-mono text-xs text-ink">{{ row.id }}</span>
            </template>
          </el-table-column>
          <el-table-column prop="type" label="题型" width="136">
            <template #default="{ row }">
              <span class="chip font-mono text-[11px]">{{ row.type }}</span>
            </template>
          </el-table-column>
          <el-table-column label="问句与参考答案" min-width="260">
            <template #default="{ row }">
              <p class="text-xs text-ink">{{ row.query }}</p>
              <p v-if="row.reference" class="mt-1 line-clamp-2 text-[11px] text-muted">
                参考答案：{{ row.reference }}
              </p>
            </template>
          </el-table-column>
          <el-table-column label="操作" width="128" fixed="right" align="right">
            <template #default="{ row }">
              <div class="inline-flex items-center gap-1.5">
                <el-button link size="small" type="primary" @click="openEditQuestion(row as EvalDatasetQuestion)">
                  编辑
                </el-button>
                <el-button link size="small" type="danger" @click="removeQuestion(row as EvalDatasetQuestion)">
                  删除
                </el-button>
              </div>
            </template>
          </el-table-column>
        </el-table>
      </div>
    </el-drawer>

    <!-- ════════════════════════════════ 按阶段单独重跑弹窗 ════════════════════════════════ -->
    <el-dialog
      append-to-body
      v-model="rerunDialogOpen"
      :title="`重跑指定阶段 · ${rerunTargetRun?.id ?? ''}`"
      width="460px"
    >
      <div v-if="rerunTargetRun" class="space-y-3">
        <p class="text-xs leading-relaxed text-muted">
          勾选需要重新评测的阶段（可单选或多选）。未勾选的已完成阶段会自动复用落盘缓存，绝不重复烧额度。
        </p>
        <div class="grid grid-cols-2 gap-2">
          <label
            v-for="st in rerunTargetRun.stages"
            :key="st"
            class="flex cursor-pointer items-center gap-2 rounded-small border px-3 py-2 text-xs transition-colors"
            :class="
              rerunSelectedStages.includes(st)
                ? 'border-accent/45 bg-accent-soft/45 text-ink'
                : 'border-line bg-surface text-muted hover:border-line-strong hover:text-ink'
            "
          >
            <input
              type="checkbox"
              class="h-3.5 w-3.5 shrink-0 accent-[var(--color-accent)]"
              :checked="rerunSelectedStages.includes(st)"
              @change="toggleRerunStage(st)"
            />
            <span class="font-mono text-[11px] font-medium">{{ EVAL_STAGE_SHORT_LABELS[st] ?? st }}</span>
          </label>
        </div>
      </div>
      <template #footer>
        <el-button @click="rerunDialogOpen = false">取消</el-button>
        <el-button
          type="primary"
          :disabled="rerunSelectedStages.length === 0"
          :loading="rerunningRunId === rerunTargetRun?.id"
          @click="submitRerunStagesDialog"
        >
          重跑所选 {{ rerunSelectedStages.length }} 个阶段
        </el-button>
      </template>
    </el-dialog>

    <!-- ════════════════════════════════ 导入评测集弹窗 ════════════════════════════════ -->
    <el-dialog append-to-body v-model="importDialogOpen" title="导入评测集 JSON" width="640px">
      <div class="space-y-3">
        <div class="grid grid-cols-1 gap-3 sm:grid-cols-3">
          <el-input v-model="importId" placeholder="数据集 ID（如 custom-v1）" />
          <el-input v-model="importName" placeholder="数据集名称" />
          <el-input v-model="importVersion" placeholder="版本号（如 v1）" />
        </div>
        <el-input
          v-model="importJsonText"
          type="textarea"
          :rows="8"
          placeholder='粘贴评测集 JSON，如 {"k": 5, "questions": [...]}'
        />
        <p v-if="importError" class="callout callout--fail text-xs">{{ importError }}</p>
      </div>
      <template #footer>
        <el-button @click="importDialogOpen = false">取消</el-button>
        <el-button type="primary" :loading="importSubmitting" @click="handleImportDataset">
          校验并导入
        </el-button>
      </template>
    </el-dialog>

    <!-- ════════════════════════════════ 导出低分反馈草稿弹窗 ════════════════════════════════ -->
    <el-dialog append-to-body v-model="feedbackDialogOpen" title="从低分反馈导出待标注草稿" width="640px">
      <div class="space-y-3">
        <div class="flex flex-wrap items-center gap-3">
          <span class="text-xs text-muted">最高分 ≤</span>
          <el-input-number v-model="feedbackMaxScore" :min="1" :max="5" size="small" />
          <span class="text-xs text-muted">最近天数</span>
          <el-input-number v-model="feedbackDays" :min="1" :max="365" size="small" />
          <span class="text-xs text-muted">条数上限</span>
          <el-input-number v-model="feedbackLimit" :min="1" :max="500" size="small" />
          <el-button type="primary" size="small" :loading="feedbackLoading" @click="handleExportFeedback">
            生成草稿
          </el-button>
        </div>
        <p v-if="feedbackError" class="callout callout--fail text-xs">{{ feedbackError }}</p>
        <el-input v-if="feedbackDraftJson" v-model="feedbackDraftJson" type="textarea" :rows="10" readonly />
      </div>
    </el-dialog>

    <!-- ════════════════════════════════ 预算超限确认弹窗 ════════════════════════════════ -->
    <el-dialog append-to-body v-model="budgetDialogOpen" title="跑前预算确认" width="520px">
      <div v-if="pendingBudget" class="space-y-3 text-sm">
        <div class="callout callout--warn">
          <p class="font-medium">本次跑批超出默认预算阈值，请确认后继续：</p>
          <ul class="mt-1 list-disc pl-5 text-xs">
            <li v-for="r in pendingBudget.exceeded_reasons" :key="r">{{ r }}</li>
          </ul>
        </div>
        <div class="grid grid-cols-2 gap-2.5 rounded-control border border-line bg-surface-muted p-3 text-xs sm:grid-cols-4">
          <div>
            <p class="text-muted">Embedding</p>
            <p class="mt-0.5 font-mono font-semibold tabular-nums text-ink">
              {{ pendingBudget.total_embedding_calls }}
            </p>
          </div>
          <div>
            <p class="text-muted">Rerank</p>
            <p class="mt-0.5 font-mono font-semibold tabular-nums text-ink">
              {{ pendingBudget.total_rerank_calls }}
            </p>
          </div>
          <div>
            <p class="text-muted">LLM</p>
            <p class="mt-0.5 font-mono font-semibold tabular-nums text-ink">
              {{ pendingBudget.total_llm_calls }}
            </p>
          </div>
          <div>
            <p class="text-muted">预估费用</p>
            <p class="mt-0.5 font-mono font-semibold tabular-nums text-ink">
              ${{ pendingBudget.estimated_cost_usd.toFixed(4) }}
            </p>
          </div>
        </div>
      </div>
      <template #footer>
        <el-button @click="budgetDialogOpen = false">取消</el-button>
        <el-button type="primary" :loading="runStarting" @click="dispatchEvalRun(true)">
          确认并触发
        </el-button>
      </template>
    </el-dialog>
  </section>
</template>

<style scoped>
/* 统一历史列表等高（46px 单行齐平）与右侧固定操作列纯色不透底（彻底杜绝滚动渗字） */
.eval-history-table :deep(.el-table__body tr) {
  height: 46px;
}

.eval-history-table :deep(.el-table__body td.el-table__cell) {
  padding-top: 8px;
  padding-bottom: 8px;
}

.eval-history-table :deep(.el-table__body td.el-table__cell .cell) {
  white-space: nowrap;
}

.eval-history-table :deep(.el-table-fixed-column--right) {
  background-color: rgb(var(--c-surface)) !important;
  z-index: 3;
}

.eval-history-table :deep(th.el-table-fixed-column--right) {
  background-color: rgb(var(--c-surface-muted)) !important;
}

.eval-history-table :deep(.el-table__body tr.hover-row > td.el-table-fixed-column--right),
.eval-history-table :deep(.el-table__body tr:hover > td.el-table-fixed-column--right) {
  background-color: rgb(var(--c-surface-muted)) !important;
}

.eval-history-table :deep(.is-scrolling-left .el-table-fixed-column--right.is-first-column),
.eval-history-table :deep(.is-scrolling-middle .el-table-fixed-column--right.is-first-column) {
  box-shadow: -8px 0 14px -10px rgb(0 0 0 / 0.28);
}

.eval-row-actions :deep(.el-button + .el-button) {
  margin-left: 0 !important;
}

/* 吸顶筛选条外层实色托盘：配合抽屉 `!pt-0` 贴齐标题栏底边，遮挡滚动卡片与圆角外缘 */
.workbench-sticky-shell {
  position: sticky;
  top: 0;
  z-index: 12;
  margin-top: 0;
  margin-inline: -2px;
  padding: 16px 2px 6px;
  background: rgb(var(--glass-fill-strong));
}

/* 不透明实色吸顶筛选条：高对比度题目正文滚动经过时不透字（明暗双模跟随设计令牌） */
.workbench-sticky-bar {
  background: rgb(var(--c-surface));
  box-shadow: var(--glass-shadow-nav);
}

.wb-seg-btn {
  transition:
    background-color var(--dur-fast) var(--ease-out),
    color var(--dur-fast) var(--ease-out),
    transform var(--dur-press) var(--ease-out);
}

.wb-seg-btn:active {
  transform: scale(0.97);
}

.wb-case-card {
  transition: border-color var(--dur-fast) var(--ease-out);
}

.wb-case-header,
.wb-chunk-btn,
.wb-clickable-row {
  transition: background-color var(--dur-fast) var(--ease-out);
}

.wb-chunk-item {
  transition:
    border-color var(--dur-panel) var(--ease-out),
    box-shadow var(--dur-panel) var(--ease-out);
}

@media (hover: hover) and (pointer: fine) {
  .wb-case-card:hover {
    border-color: rgb(var(--c-line-strong));
  }
  .wb-case-header:hover,
  .wb-chunk-btn:hover,
  .wb-clickable-row:hover {
    background: rgb(var(--c-surface-muted) / 0.65);
  }
}

@media (prefers-reduced-motion: reduce) {
  .wb-seg-btn,
  .wb-case-card,
  .wb-case-header,
  .wb-chunk-btn,
  .wb-clickable-row,
  .wb-chunk-item {
    transition: opacity 150ms ease;
  }
  .wb-seg-btn:active {
    transform: none;
  }
}
</style>
