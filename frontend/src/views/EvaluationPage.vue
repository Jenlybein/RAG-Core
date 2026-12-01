<script setup lang="ts">
/**
 * 评测中心 Studio（Page 17）：
 * - Tab 1「跑批与分析」：紧凑顶部命令条 + 在跑进度横幅 + 首屏直见的跑批历史表 + 勾选双 Run 并排对比面板
 * - Tab 2「数据集管理」：评测集注册表 + 导入自定义评测集 + 低分反馈草稿导出
 * - Tab 3「语义旁证 (LLM)」：LLM 裁判旁证跑批与历史记录（仅提示、不阻断发布门禁）
 * - 单层全高右侧抽屉（Visualizer | Markdown Report 分段切换），消灭弹窗套弹窗与 11 列截断。
 */
import { computed, onMounted, onUnmounted, ref } from 'vue'

import EvalCharts from '../components/EvalCharts.vue'
import PageHeader from '../components/PageHeader.vue'
import {
  EVAL_STAGE_OPTIONS,
  cancelEvalRun,
  compareEvalRuns,
  estimateEvalRun,
  exportFeedbackDraft,
  fetchEvalDatasets,
  fetchEvalRun,
  fetchEvalRunReport,
  fetchEvalRuns,
  importEvalDataset,
  resumeEvalRun,
  setEvalRunBaseline,
  triggerEvalRun,
  type BudgetEstimate,
  type EvalCompareResult,
  type EvalDatasetItem,
  type EvalRunItem,
  type StageResearchMetrics,
  type StageSummaryDetail,
} from '../services/evalService'
import {
  fetchSideEvidence,
  fetchSideEvidenceReport,
  fetchSideEvidenceRuns,
  triggerSideEvidence,
  type SideEvidenceRun,
} from '../services/sideEvidenceService'
import { errorText } from '../utils/errorText'
import { formatPercent } from '../utils/format'
import { renderMarkdown } from '../utils/markdown'

type StudioTab = 'runs' | 'datasets' | 'side-evidence'
const activeTab = ref<StudioTab>('runs')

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
  if (stages.length <= 2) {
    return stages.map(shortStageToken).join(', ')
  }
  return `${shortStageToken(stages[0])}…${shortStageToken(stages[stages.length - 1])} (${stages.length}项)`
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
  return /ms|latency|cost|usd|chars|tokens|degraded|false_gap|unknown|invalid/i.test(metricKey)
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

const selectedDatasetId = ref<string>('')
const selectedStage = ref<string>('all')
const rebuildIndex = ref(false)
const stageOptions = EVAL_STAGE_OPTIONS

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

async function loadDatasets(): Promise<void> {
  datasetsLoading.value = true
  try {
    const res = await fetchEvalDatasets()
    datasets.value = res.items
    datasetsError.value = null
    if (!selectedDatasetId.value && res.items.length > 0) {
      const golden = res.items.find((d) => d.id === 'golden-v1')
      selectedDatasetId.value = golden ? golden.id : res.items[0].id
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
    if (activeRun.value && activeRun.value.id !== runId) return
    activeRun.value = state
    if (drawerSource.value === 'eval' && detailRun.value?.id === runId) {
      detailRun.value = state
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
  if (!selectedDatasetId.value || runStarting.value) return
  runError.value = null
  runStarting.value = true
  try {
    const isSuiteR = selectedStage.value === 'suite_r'
    const est = await estimateEvalRun(
      isSuiteR
        ? { dataset_id: selectedDatasetId.value, run_type: 'suite_r' }
        : { dataset_id: selectedDatasetId.value, select: selectedStage.value },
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
  runStarting.value = true
  runError.value = null
  budgetDialogOpen.value = false
  stopEvalRunPolling()
  try {
    const isSuiteR = selectedStage.value === 'suite_r'
    const created = await triggerEvalRun(
      isSuiteR
        ? {
            dataset_id: selectedDatasetId.value,
            run_type: 'suite_r',
            confirm_budget: confirmBudget,
          }
        : {
            dataset_id: selectedDatasetId.value,
            select: selectedStage.value,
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

type RunMenuCommand = 'baseline' | 'report' | 'download' | 'resume' | 'cancel'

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
    case 'cancel':
      void handleCancelRun(run.id)
      break
  }
}

// ──────────────────────────────────────────────── 单层全高右侧抽屉（指标 + Markdown 报告）

const drawerOpen = ref(false)
const drawerSource = ref<'eval' | 'side-evidence'>('eval')
const drawerMode = ref<'metrics' | 'report'>('metrics')
const detailRun = ref<EvalRunItem | null>(null)
const metricPerspective = ref<'ranking' | 'delivered'>('ranking')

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

function stageRowMetric(row: StageSummaryDetail, field: 'hit1' | 'hitK' | 'mrr' | 'recallK' | 'cpK' | 'crK'): number | null | undefined {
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
    case 'recallK':
      return lookup(`recall_at_${k}`) ?? lookup('recall_at_k')
    case 'cpK':
      return lookup(`cp_at_${k}`)
    case 'crK':
      return lookup(`cr_at_${k}`)
  }
}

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

async function openRunDrawer(run: EvalRunItem, initialMode: 'metrics' | 'report' = 'metrics'): Promise<void> {
  drawerSource.value = 'eval'
  detailRun.value = run
  metricPerspective.value = 'ranking'
  drawerMode.value = initialMode
  if (reportRunId.value !== run.id) {
    reportRunId.value = null
    reportText.value = null
    reportError.value = null
  }
  drawerOpen.value = true
  if (initialMode === 'report') {
    await loadEvalReportInDrawer(run.id)
  }
}

function switchDrawerMode(mode: 'metrics' | 'report'): void {
  drawerMode.value = mode
  if (mode === 'report' && drawerSource.value === 'eval' && detailRun.value) {
    void loadEvalReportInDrawer(detailRun.value.id)
  }
}

async function openSideEvidenceReportDrawer(runId: string): Promise<void> {
  drawerSource.value = 'side-evidence'
  detailRun.value = null
  drawerMode.value = 'report'
  reportRunId.value = runId
  reportText.value = null
  reportError.value = null
  reportLoading.value = true
  drawerOpen.value = true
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

function handleDrawerClosed(): void {
  reportLoading.value = false
}

// ──────────────────────────────────────────────── 语义旁证（LLM #109）

const sideEvidenceRunId = ref<string | null>(null)
const sideEvidenceStatus = ref<string>('')
const sideEvidenceProgress = ref<{ done: number; total: number } | null>(null)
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
    sideEvidenceRuns.value = (await fetchSideEvidenceRuns(10)).items
    sideEvidenceRunsError.value = null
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
        ? { done: progress.done, total: progress.total }
        : null
    sideEvidenceJudgeModel.value = state.judge_model ?? null
    sideEvidenceSummary.value = state.summary ?? null
    sideEvidenceRunError.value = state.error ?? null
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
    const started = await triggerSideEvidence()
    sideEvidenceRunId.value = started.run_id
    sideEvidenceStatus.value = started.status
    sideEvidenceSummary.value = null
    sideEvidenceJudgeModel.value = null
    sideEvidenceQueuedSince.value = Date.now()
    sideEvidenceNow.value = Date.now()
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
  sideEvidenceClock = setInterval(() => {
    sideEvidenceNow.value = Date.now()
  }, 1000)
})

onUnmounted(() => {
  stopEvalRunPolling()
  stopSideEvidencePolling()
  if (sideEvidenceClock !== null) {
    clearInterval(sideEvidenceClock)
    sideEvidenceClock = null
  }
})
</script>

<template>
  <section class="space-y-5">
    <PageHeader
      title="评测中心"
      subtitle="阶梯检索基准跑批、双轮指标 Δ 对比、评测集管理与 LLM 语义旁证。"
    >
      <template #actions>
        <template v-if="activeTab === 'runs'">
          <el-button :loading="evalRunsLoading" @click="loadEvalRuns">刷新列表</el-button>
        </template>
        <template v-else-if="activeTab === 'datasets'">
          <el-button @click="feedbackDialogOpen = true">导出低分反馈草稿</el-button>
          <el-button type="primary" @click="importDialogOpen = true">导入评测集</el-button>
        </template>
        <el-button
          v-else
          type="primary"
          :loading="sideEvidenceStarting"
          :disabled="sideEvidenceStatus === 'running' || sideEvidenceStatus === 'queued'"
          @click="startSideEvidence"
        >
          触发一次评测
        </el-button>
      </template>
    </PageHeader>

    <el-tabs v-model="activeTab">
      <!-- ════════════════════════════════ Tab 1: 跑批与分析 ════════════════════════════════ -->
      <el-tab-pane label="跑批与分析" name="runs">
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
                  v-for="ds in datasets"
                  :key="ds.id"
                  :label="`${ds.name} (${ds.question_count}题)`"
                  :value="ds.id"
                />
              </el-select>

              <el-select
                v-model="selectedStage"
                placeholder="选择阶段"
                class="w-full sm:w-72"
              >
                <el-option
                  v-for="opt in stageOptions"
                  :key="opt.value"
                  :label="opt.label"
                  :value="opt.value"
                />
              </el-select>

              <el-checkbox
                v-model="rebuildIndex"
                :disabled="selectedStage === 'suite_r'"
              >
                强制重建隔离索引
              </el-checkbox>

              <div class="flex-1" />

              <el-button
                type="primary"
                :loading="runStarting"
                :disabled="!selectedDatasetId || hasLiveEvalRun"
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

            <el-table v-else :data="evalRuns" size="small" class="w-full">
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

              <el-table-column label="Run ID" min-width="190">
                <template #default="{ row }">
                  <div class="flex flex-wrap items-center gap-1.5">
                    <button
                      type="button"
                      class="pressable font-mono text-xs text-ink hover:text-accent"
                      @click="openRunDrawer(row as EvalRunItem, 'metrics')"
                    >
                      {{ row.id }}
                    </button>
                    <span
                      v-if="row.is_baseline"
                      class="inline-flex items-center rounded-pill border border-ok-border bg-ok-bg px-1.5 py-0.5 text-[11px] font-medium leading-none text-ok"
                    >
                      基线
                    </span>
                  </div>
                </template>
              </el-table-column>

              <el-table-column prop="dataset_id" label="评测集" width="130" show-overflow-tooltip>
                <template #default="{ row }">
                  <span class="font-mono text-xs text-ink">{{ row.dataset_id }}</span>
                </template>
              </el-table-column>

              <el-table-column label="阶段" min-width="130">
                <template #default="{ row }">
                  <el-tooltip
                    :content="row.stages?.length ? row.stages.join(', ') : row.run_type"
                    placement="top"
                    :show-after="200"
                  >
                    <span class="chip font-mono text-[11px]">
                      {{ formatStageSummary(row.stages, row.run_type) }}
                    </span>
                  </el-tooltip>
                </template>
              </el-table-column>

              <el-table-column label="状态" width="124">
                <template #default="{ row }">
                  <div class="flex items-center gap-1.5">
                    <span
                      class="inline-flex items-center whitespace-nowrap rounded-pill border px-2 py-0.5 text-[11px] font-medium leading-tight"
                      :class="statusPillMeta(row.status, row.summary_metrics?.partial).cls"
                    >
                      {{ statusPillMeta(row.status, row.summary_metrics?.partial).label }}
                    </span>
                    <span
                      v-if="row.progress && isRunActive(row.status)"
                      class="font-mono text-[11px] tabular-nums text-muted"
                    >
                      {{ row.progress.done }}/{{ row.progress.total }}
                    </span>
                  </div>
                </template>
              </el-table-column>

              <el-table-column label="操作" width="148" fixed="right" align="right">
                <template #default="{ row }">
                  <div class="inline-flex items-center justify-end gap-1.5">
                    <el-button
                      size="small"
                      type="primary"
                      plain
                      @click="openRunDrawer(row as EvalRunItem, 'metrics')"
                    >
                      详情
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
                            v-if="isRunResumable(row.status)"
                            command="resume"
                            divided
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

              <div v-if="compareByTypeRows.length > 0" class="space-y-2">
                <h3 class="text-xs font-medium text-muted">分题型指标 Δ</h3>
                <el-table :data="compareByTypeRows" size="small">
                  <el-table-column prop="type" label="题型" min-width="110" fixed="left" />
                  <el-table-column label="Δ hit@1" width="96" align="right">
                    <template #default="{ row }">
                      <span
                        class="inline-flex rounded-pill border px-1.5 py-0.5 font-mono text-[11px] tabular-nums"
                        :class="deltaBadgeClass(row.hit_at_1, 'hit_at_1')"
                      >
                        {{ fmtDelta(row.hit_at_1) }}
                      </span>
                    </template>
                  </el-table-column>
                  <el-table-column label="Δ MRR" width="96" align="right">
                    <template #default="{ row }">
                      <span
                        class="inline-flex rounded-pill border px-1.5 py-0.5 font-mono text-[11px] tabular-nums"
                        :class="deltaBadgeClass(row.mrr, 'mrr')"
                      >
                        {{ fmtDelta(row.mrr) }}
                      </span>
                    </template>
                  </el-table-column>
                  <el-table-column label="Δ R@K" width="96" align="right">
                    <template #default="{ row }">
                      <span
                        class="inline-flex rounded-pill border px-1.5 py-0.5 font-mono text-[11px] tabular-nums"
                        :class="deltaBadgeClass(row.recall_at_k, 'recall_at_k')"
                      >
                        {{ fmtDelta(row.recall_at_k) }}
                      </span>
                    </template>
                  </el-table-column>
                  <el-table-column label="Δ CP@K" width="96" align="right">
                    <template #default="{ row }">
                      <span
                        class="inline-flex rounded-pill border px-1.5 py-0.5 font-mono text-[11px] tabular-nums"
                        :class="deltaBadgeClass(row.cp_at_k, 'cp_at_k')"
                      >
                        {{ fmtDelta(row.cp_at_k) }}
                      </span>
                    </template>
                  </el-table-column>
                  <el-table-column label="Δ CR@K" width="96" align="right">
                    <template #default="{ row }">
                      <span
                        class="inline-flex rounded-pill border px-1.5 py-0.5 font-mono text-[11px] tabular-nums"
                        :class="deltaBadgeClass(row.cr_at_k, 'cr_at_k')"
                      >
                        {{ fmtDelta(row.cr_at_k) }}
                      </span>
                    </template>
                  </el-table-column>
                  <el-table-column label="Δ 字符" width="96" align="right">
                    <template #default="{ row }">
                      <span
                        class="inline-flex rounded-pill border px-1.5 py-0.5 font-mono text-[11px] tabular-nums"
                        :class="deltaBadgeClass(row.avg_delivered_chars, 'avg_delivered_chars')"
                      >
                        {{ fmtDelta(row.avg_delivered_chars, 1) }}
                      </span>
                    </template>
                  </el-table-column>
                  <el-table-column label="Δ Token" width="96" align="right">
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
      </el-tab-pane>

      <!-- ════════════════════════════════ Tab 2: 数据集管理 ════════════════════════════════ -->
      <el-tab-pane label="数据集管理" name="datasets">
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
            <el-table-column prop="version" label="版本" width="84">
              <template #default="{ row }">
                <span class="chip font-mono text-[11px]">{{ row.version }}</span>
              </template>
            </el-table-column>
            <el-table-column prop="question_count" label="题数" width="84" align="right">
              <template #default="{ row }">
                <span class="font-mono text-xs tabular-nums text-ink">{{ row.question_count }}</span>
              </template>
            </el-table-column>
            <el-table-column prop="k" label="Top-K" width="84" align="right">
              <template #default="{ row }">
                <span class="font-mono text-xs tabular-nums text-muted">{{ row.k }}</span>
              </template>
            </el-table-column>
            <el-table-column prop="corpus_hash" label="语料哈希" width="140" show-overflow-tooltip>
              <template #default="{ row }">
                <span class="font-mono text-xs text-muted">{{ row.corpus_hash }}</span>
              </template>
            </el-table-column>
            <el-table-column prop="source" label="来源" width="110" />
          </el-table>
        </section>
      </el-tab-pane>

      <!-- ════════════════════════════════ Tab 3: 语义旁证 (LLM) ════════════════════════════════ -->
      <el-tab-pane label="语义旁证 (LLM)" name="side-evidence">
        <div class="grid items-start gap-5 lg:grid-cols-[minmax(0,1fr)_400px]">
          <!-- 当前这一轮 -->
          <section class="card card-body space-y-4">
            <div class="flex flex-wrap items-baseline justify-between gap-2">
              <h2 class="section-title">当前这一轮</h2>
              <span class="text-xs text-muted">LLM 裁判抽检 · 仅提示、不阻断门禁</span>
            </div>

            <p v-if="sideEvidenceError !== null" class="callout callout--fail">
              {{ sideEvidenceError }}
            </p>

            <p v-else-if="sideEvidenceRunId === null" class="text-sm text-muted">
              还没有触发过，可点击右上角「触发一次评测」发起一轮 LLM 裁判旁证。
            </p>

            <div v-else class="space-y-4">
              <div class="flex flex-wrap items-center gap-x-4 gap-y-2 text-sm">
                <span class="font-mono text-xs text-ink">{{ sideEvidenceRunId }}</span>
                <span
                  class="inline-flex items-center rounded-pill border px-2 py-0.5 text-[11px] font-medium"
                  :class="statusPillMeta(sideEvidenceStatus).cls"
                >
                  {{ statusPillMeta(sideEvidenceStatus).label }}
                </span>
                <el-button
                  v-if="SIDE_EVIDENCE_TERMINAL.has(sideEvidenceStatus)"
                  link
                  type="primary"
                  size="small"
                  @click="openSideEvidenceReportDrawer(sideEvidenceRunId!)"
                >
                  查看 Markdown 报告
                </el-button>
              </div>

              <p v-if="sideEvidenceJudgeModel" class="text-xs text-muted">
                裁判模型 <span class="mono-tag ml-1">{{ sideEvidenceJudgeModel }}</span>
              </p>

              <div v-if="sideEvidenceStatus === 'running' && sideEvidenceProgress !== null" class="space-y-1.5">
                <p class="text-xs tabular-nums text-muted">
                  已完成 {{ sideEvidenceProgress.done }} / {{ sideEvidenceProgress.total }} 题
                </p>
                <el-progress
                  :percentage="Math.round((sideEvidenceProgress.done / Math.max(1, sideEvidenceProgress.total)) * 100)"
                  :stroke-width="6"
                  :show-text="false"
                />
              </div>

              <!-- 分数块 -->
              <div v-if="sideEvidenceSummary" class="grid grid-cols-2 gap-3 sm:grid-cols-4">
                <div class="rounded-control border border-line bg-surface-muted p-3">
                  <p class="metric-value">{{ formatPercent(sideEvidenceSummary.context_precision) }}</p>
                  <p class="metric-label mt-1">CP 上下文精确率</p>
                </div>
                <div class="rounded-control border border-line bg-surface-muted p-3">
                  <p class="metric-value">{{ formatPercent(sideEvidenceSummary.context_recall) }}</p>
                  <p class="metric-label mt-1">CR 上下文召回率</p>
                </div>
                <div class="rounded-control border border-line bg-surface-muted p-3">
                  <p class="metric-value">{{ sideEvidenceSummary.scored ?? '—' }}</p>
                  <p class="metric-label mt-1">已评分</p>
                </div>
                <div class="rounded-control border border-line bg-surface-muted p-3">
                  <p class="metric-value">{{ sideEvidenceSummary.unscored ?? '—' }}</p>
                  <p class="metric-label mt-1">未评分</p>
                </div>
              </div>

              <p v-if="sideEvidenceRunError" class="callout callout--warn text-xs">
                {{ sideEvidenceRunError }}
              </p>
              <p v-if="sideEvidenceQueueHint" class="callout callout--warn text-xs">
                {{ sideEvidenceQueueHint }}
              </p>
            </div>
          </section>

          <!-- 最近几轮 -->
          <section class="card card-body space-y-3">
            <div class="flex items-baseline justify-between gap-2">
              <h2 class="section-title">最近几轮</h2>
              <el-button link size="small" :loading="sideEvidenceRunsLoading" @click="loadSideEvidenceRuns">
                刷新
              </el-button>
            </div>

            <p v-if="sideEvidenceRunsError !== null" class="callout callout--fail text-xs">
              {{ sideEvidenceRunsError }}
            </p>
            <p v-else-if="sideEvidenceRuns.length === 0" class="text-sm text-muted">
              还没有跑批记录。
            </p>
            <ul v-else class="divide-y divide-line">
              <li v-for="run in sideEvidenceRuns" :key="run.run_id" class="py-3 first:pt-1 last:pb-0">
                <div class="flex flex-wrap items-center justify-between gap-2">
                  <span class="font-mono text-xs text-ink">{{ run.run_id }}</span>
                  <span
                    class="inline-flex items-center rounded-pill border px-2 py-0.5 text-[11px] font-medium leading-tight"
                    :class="statusPillMeta(run.status).cls"
                  >
                    {{ statusPillMeta(run.status).label }}
                  </span>
                </div>
                <div class="mt-1.5 flex flex-wrap items-center justify-between gap-2">
                  <span v-if="run.summary" class="font-mono text-xs tabular-nums text-muted">
                    CP {{ formatPercent(run.summary.context_precision) }} ·
                    CR {{ formatPercent(run.summary.context_recall) }} ·
                    {{ run.summary.scored }}/{{ run.summary.unscored }}
                  </span>
                  <span v-else class="text-xs text-muted">无分数</span>
                  <el-button
                    v-if="run.has_report"
                    link
                    type="primary"
                    size="small"
                    @click="openSideEvidenceReportDrawer(run.run_id)"
                  >
                    看报告
                  </el-button>
                </div>
              </li>
            </ul>
          </section>
        </div>
      </el-tab-pane>
    </el-tabs>

    <!-- ════════════════════════════════ 单层全高右侧抽屉（详情 + Markdown 报告） ════════════════════════════════ -->
    <el-drawer
      v-model="drawerOpen"
      direction="rtl"
      size="min(1180px, 94vw)"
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
            <span v-if="detailRun.progress && isRunActive(detailRun.status)" class="font-mono text-xs tabular-nums text-muted">
              进度 {{ detailRun.progress.done }} / {{ detailRun.progress.total }}
            </span>
          </div>
          <div v-else class="flex min-w-0 flex-wrap items-center gap-2.5">
            <span class="text-sm font-semibold text-ink">语义旁证报告</span>
            <span v-if="reportRunId" class="chip font-mono text-[11px]">{{ reportRunId }}</span>
          </div>

          <!-- 抽屉右侧：分段视图切换 + 动作 -->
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
                可视化与指标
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
        </div>
      </template>

      <!-- 视图 1：可视化与指标 -->
      <div v-if="drawerSource === 'eval' && detailRun && drawerMode === 'metrics'" class="space-y-5">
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
            <el-table-column width="112" fixed="left">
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

            <el-table-column width="68" align="right">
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

            <el-table-column width="68" align="right">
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

            <el-table-column width="68" align="right">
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

            <el-table-column width="68" align="right">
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

            <el-table-column width="68" align="right">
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

            <el-table-column width="68" align="right">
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

            <el-table-column width="108" align="right">
              <template #header>
                <el-tooltip
                  content="单次请求最终交付给下游切片的平均总字符数 / 总 Token 数（用于量化 small2big 膨胀代价）"
                  placement="top"
                  :show-after="200"
                >
                  <span class="cursor-help border-b border-dashed border-muted/50">交付量</span>
                </el-tooltip>
              </template>
              <template #default="{ row }">
                <div class="font-mono text-xs leading-tight tabular-nums">
                  <div class="text-ink">
                    {{ fmtMetric(stageMetricSummary(row as StageSummaryDetail).delivered_volume?.avg_delivered_chars, 0) }} 字
                  </div>
                  <div class="mt-0.5 text-[11px] text-muted">
                    {{ fmtMetric(stageMetricSummary(row as StageSummaryDetail).delivered_volume?.avg_delivered_tokens, 0) }} tok
                  </div>
                </div>
              </template>
            </el-table-column>

            <el-table-column width="116" align="right">
              <template #header>
                <el-tooltip
                  content="端到端检索耗时第 50 / 第 95 百分位（毫秒）"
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
                  <div class="mt-0.5 text-[11px] text-muted">ms</div>
                </div>
              </template>
            </el-table-column>

            <el-table-column width="90" align="right">
              <template #header>
                <el-tooltip
                  content="本阶段全题库按实际 Embedding / Rerank / LLM 调用次数估算的总费用（美元）"
                  placement="top"
                  :show-after="200"
                >
                  <span class="cursor-help border-b border-dashed border-muted/50">成本</span>
                </el-tooltip>
              </template>
              <template #default="{ row }">
                <span class="font-mono text-xs tabular-nums text-ink">
                  ${{ fmtMetric(row.operational?.estimated_cost_usd, 5) }}
                </span>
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
