<script setup lang="ts">
/**
 * 语义评测（#109）：用 LLM 裁判跑固定 50 题，给出 CP / CR。
 *
 * **它只提示、不阻断**。门禁是另一套确定性口径（ragas ID 匹配、零 LLM、同配置两跑一致），
 * 那一份在 `eval/baseline/` 里；这里的分数有裁判随机性，换模型即换尺子，因此不进发布闸门。
 *
 * 为什么从调试台独立出来：它是「整批题库」的评测，与「查一次问题」是两件事。挂在检索页
 * 右栏时，它既被挤进 380px 宽，又和每一次检索的上下文混在一起——而它的结论按「轮」成立，
 * 不按「这一次检索」成立。
 */
import { computed, onMounted, onUnmounted, ref } from 'vue'

import PageHeader from '../components/PageHeader.vue'
import EvalCharts from '../components/EvalCharts.vue'
import { renderMarkdown } from '../utils/markdown'
import { formatPercent } from '../utils/format'
import { errorText } from '../utils/errorText'
import {
  fetchSideEvidence,
  fetchSideEvidenceReport,
  fetchSideEvidenceRuns,
  triggerSideEvidence,
  type SideEvidenceRun,
} from '../services/sideEvidenceService'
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
} from '../services/evalService'

const activeTab = ref<'ladder' | 'side-evidence'>('ladder')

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
const evalRunsError = ref<string | null>(null)
let evalRunTimer: ReturnType<typeof setTimeout> | null = null
let evalListTimer: ReturnType<typeof setTimeout> | null = null

const EVAL_RUN_TERMINAL = new Set(['ok', 'failed'])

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
  try {
    const items = (await fetchEvalRuns(20)).items
    evalRuns.value = items
    evalRunsError.value = null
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
  }
}

async function pollEvalRun(runId: string): Promise<void> {
  try {
    const state = await fetchEvalRun(runId)
    if (activeRun.value && activeRun.value.id !== runId) return
    activeRun.value = state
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
  } catch (error) {
    runError.value = errorText(error)
  } finally {
    runStarting.value = false
  }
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

// ──────────────────────────────────────────────── 双 Run 对比、基线与报告导出（#232）

const compareBaseRunId = ref<string>('')
const compareTargetRunId = ref<string>('')
const compareLoading = ref(false)
const compareError = ref<string | null>(null)
const compareResult = ref<EvalCompareResult | null>(null)
const baselineSubmittingId = ref<string | null>(null)
const resumingRunId = ref<string | null>(null)
const cancellingRunId = ref<string | null>(null)
const reportDownloadingId = ref<string | null>(null)
const detailDialogOpen = ref(false)
const detailRun = ref<EvalRunItem | null>(null)

function openRunDetail(run: EvalRunItem): void {
  detailRun.value = run
  detailDialogOpen.value = true
}

const detailResearchMetrics = computed<StageResearchMetrics | null>(() => {
  const details = detailRun.value?.summary_metrics?.stages_detail ?? []
  for (const item of details) {
    const rm = item.research_metrics ?? item.operational?.research_metrics
    if (rm) return rm
  }
  return null
})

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

async function openEvalReport(runId: string): Promise<void> {
  reportRunId.value = runId
  reportText.value = null
  reportError.value = null
  reportLoading.value = true
  try {
    const payload = await fetchEvalRunReport(runId)
    reportText.value = payload.report
  } catch (error) {
    reportError.value = errorText(error)
  } finally {
    reportLoading.value = false
  }
}

/**
 * 触发一次旁证跑批并轮询状态。
 *
 * 三条约束来自后端契约（`app/api/routes/console_eval.py`）：
 * 1. 触发**只投递任务**、立刻回 `run_id`——跑批是分钟级的，挂在请求上必然超时；
 * 2. `queued` 是正常状态（任务还在队列里），不是「没有这次跑批」；
 * 3. `partial` 也是终态：裁判配额/超时会让部分题没评上，那**不是**检索退化，
 *    所以界面上不把它读成「失败」，只是如实显示已评分/未评分数。
 */
const sideEvidenceRunId = ref<string | null>(null)
const sideEvidenceStatus = ref<string>('')
/**
 * 跑批进度（`{done, total}`）。跑批是分钟级偏上的（一轮上千次裁判请求），没有它界面
 * 只能显示一个没有尽头的「running」。结束/未开始时为 `null`——那时进度条没有意义。
 */
const sideEvidenceProgress = ref<{ done: number; total: number } | null>(null)
const sideEvidenceJudgeModel = ref<string | null>(null)
const sideEvidenceSummary = ref<{
  context_precision?: number | null
  context_recall?: number | null
  count?: number
  scored?: number
  unscored?: number
} | null>(null)
/** 触发/轮询这条路自己出的错（网络、权限、任务投递失败）——「没跑起来」。 */
const sideEvidenceError = ref<string | null>(null)
/** 跑批本身跑完但判了 failed/partial 时，``status.json`` 里写的那个 ``error``——「跑了但没跑好」。 */
const sideEvidenceRunError = ref<string | null>(null)
const sideEvidenceStarting = ref(false)
let sideEvidenceTimer: ReturnType<typeof setTimeout> | null = null

/**
 * 「投递出去多久了」——只为了说出那句「队列里没人消费」。
 *
 * 为什么需要它：触发成功只代表**任务进了队列**，不代表有人跑。只起 API 不起 Worker 时，
 * 状态会永远停在 `queued`，而界面上「正在排队」和「根本没人跑」长得一模一样。前端无法
 * 直接问「有没有 Worker」，但可以按时间说：`queued` 超过 45 秒，基本就不是排队了。
 */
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

/** 历史跑批：刷新页面后仍能看到「上次那轮」的结果，而不是只剩一片空白。 */
const sideEvidenceRuns = ref<SideEvidenceRun[]>([])
const sideEvidenceRunsError = ref<string | null>(null)

async function loadSideEvidenceRuns(): Promise<void> {
  try {
    sideEvidenceRuns.value = (await fetchSideEvidenceRuns(10)).items
    sideEvidenceRunsError.value = null
  } catch (error) {
    sideEvidenceRunsError.value = errorText(error)
  }
}

/** 报告弹窗：内容由后端按 `run_id` 读出来，前端不拼文件路径。 */
const reportRunId = ref<string | null>(null)
const reportText = ref<string | null>(null)
const reportLoading = ref(false)
const reportError = ref<string | null>(null)

async function openReport(runId: string): Promise<void> {
  reportRunId.value = runId
  reportText.value = null
  reportError.value = null
  reportLoading.value = true
  try {
    const payload = await fetchSideEvidenceReport(runId)
    reportText.value = payload.report
  } catch (error) {
    reportError.value = errorText(error)
  } finally {
    reportLoading.value = false
  }
}

function closeReport(): void {
  reportRunId.value = null
  reportText.value = null
  reportError.value = null
}

/**
 * 报告正文渲染成 HTML。渲染器关掉了原始 HTML（`html: false`），所以 `v-html` 不需要
 * 再来一层 sanitizer——这条前提有测试钉着（`utils/__tests__/markdown.test.ts`）。
 */
const renderedReport = computed(() => renderMarkdown(reportText.value))

const SIDE_EVIDENCE_TERMINAL = new Set(['ok', 'partial', 'failed'])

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
      // 跑完就刷一次历史：刚这轮应当立刻出现在列表里，不需要用户手动刷新。
      void loadSideEvidenceRuns()
      return
    }
  } catch (error) {
    sideEvidenceError.value = errorText(error)
    stopSideEvidencePolling()
    return
  }
  // 3 秒一轮：跑批本身是分钟级，再密只是白打接口；页面离开时由 onUnmounted 收尾。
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
    // 记下投递时刻：`queued` 停留过久时要能说出「队列里没人消费」。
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
  // 每秒推进一次「已排队多久」：只在 queued 时才有人读它，但计时器本身开销可以忽略，
  // 比「按需启停」少一条要维护的状态。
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
  <section class="space-y-6">
    <PageHeader title="评测中心">
      <template #actions>
        <template v-if="activeTab === 'ladder'">
          <el-button @click="feedbackDialogOpen = true">导出低分反馈草稿</el-button>
          <el-button @click="importDialogOpen = true">导入评测集</el-button>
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
      <el-tab-pane label="阶梯评测与数据集" name="ladder">
        <div class="space-y-6">
          <!-- 数据集列表 -->
          <section class="card card-body">
            <div class="flex items-baseline justify-between gap-2">
              <h2 class="section-title">评测数据集</h2>
              <el-button link size="small" :loading="datasetsLoading" @click="loadDatasets">刷新</el-button>
            </div>
            <p v-if="datasetsError" class="mt-2 text-xs text-red-700">{{ datasetsError }}</p>
            <p v-else-if="datasets.length === 0" class="mt-2 text-sm text-muted">
              暂无已导入的数据集，请先点击右上角「导入评测集」。
            </p>
            <el-table v-else :data="datasets" size="small" class="mt-3">
              <el-table-column prop="id" label="ID" width="140" />
              <el-table-column prop="name" label="名称" min-width="140" />
              <el-table-column prop="version" label="版本" width="80" />
              <el-table-column prop="question_count" label="题数" width="80" />
              <el-table-column prop="k" label="Top-K" width="80" />
              <el-table-column prop="corpus_hash" label="语料哈希" width="130" />
              <el-table-column prop="source" label="来源" width="100" />
            </el-table>
          </section>

          <!-- 阶段 / 阶梯触发与实时进度 -->
          <section class="card card-body space-y-4">
            <h2 class="section-title">阶梯跑批触发器</h2>
            <div class="flex flex-wrap items-center gap-3">
              <el-select v-model="selectedDatasetId" placeholder="选择数据集" class="w-56">
                <el-option
                  v-for="ds in datasets"
                  :key="ds.id"
                  :label="`${ds.name} (${ds.question_count}题)`"
                  :value="ds.id"
                />
              </el-select>
              <el-select v-model="selectedStage" placeholder="选择阶段" class="w-72">
                <el-option
                  v-for="opt in stageOptions"
                  :key="opt.value"
                  :label="opt.label"
                  :value="opt.value"
                />
              </el-select>
              <el-checkbox v-model="rebuildIndex">强制重建隔离索引</el-checkbox>
              <el-button
                type="primary"
                :loading="runStarting"
                :disabled="!selectedDatasetId || (activeRun !== null && !EVAL_RUN_TERMINAL.has(activeRun.status))"
                @click="startEvalWithEstimate"
              >
                预估并运行
              </el-button>
            </div>
            <p v-if="runError" class="rounded-control border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-700">
              {{ runError }}
            </p>

            <div v-if="activeRun" class="space-y-3 border-t border-line pt-4">
              <div class="flex flex-wrap items-center justify-between gap-3 text-sm">
                <div class="flex flex-wrap items-center gap-3">
                  <span class="font-mono text-muted">{{ activeRun.id }}</span>
                  <el-tag size="small" :type="activeRun.status === 'ok' ? 'success' : activeRun.status === 'failed' ? 'danger' : 'info'">
                    {{ activeRun.status }}
                  </el-tag>
                  <span v-if="activeRun.progress?.current_stage" class="text-muted">
                    当前阶段: <span class="font-mono text-ink">{{ activeRun.progress.current_stage }}</span>
                  </span>
                </div>
                <div class="flex items-center gap-2">
                  <el-button
                    v-if="!EVAL_RUN_TERMINAL.has(activeRun.status)"
                    size="small"
                    type="danger"
                    plain
                    :loading="cancellingRunId === activeRun.id"
                    @click="handleCancelRun(activeRun.id)"
                  >
                    中断
                  </el-button>
                  <el-button
                    v-if="activeRun.summary_metrics?.stages_detail?.length || activeRun.summary_metrics?.summary"
                    size="small"
                    plain
                    @click="openRunDetail(activeRun)"
                  >
                    查看详情与图表
                  </el-button>
                </div>
              </div>
              <div v-if="activeRun.progress && !EVAL_RUN_TERMINAL.has(activeRun.status)" class="space-y-1">
                <p class="text-xs text-muted">
                  进度 {{ activeRun.progress.done }} / {{ activeRun.progress.total }}
                </p>
                <el-progress
                  :percentage="Math.round((activeRun.progress.done / Math.max(1, activeRun.progress.total)) * 100)"
                  :stroke-width="6"
                  :show-text="false"
                />
              </div>
              <p v-if="activeRun.error" class="rounded-control border border-red-500/30 bg-red-500/10 px-3 py-2 text-xs text-red-600">
                {{ activeRun.error }}
              </p>
            </div>
          </section>

          <!-- 历史跑批 -->
          <section class="card card-body space-y-4">
            <div class="flex flex-wrap items-baseline justify-between gap-2">
              <h2 class="section-title">阶梯跑批历史与 Side-by-Side 对比</h2>
              <el-button link size="small" @click="loadEvalRuns">刷新</el-button>
            </div>
            <p v-if="evalRunsError" class="text-xs text-red-700">{{ evalRunsError }}</p>
            <p v-else-if="evalRuns.length === 0" class="text-sm text-muted">还没有跑批记录。</p>
            <template v-else>
              <div class="flex flex-wrap items-center gap-3 rounded-control border border-line bg-surface p-3">
                <el-select v-model="compareBaseRunId" placeholder="选择基线 Run (Base)" class="w-60" size="small">
                  <el-option
                    v-for="run in evalRuns"
                    :key="`base-${run.id}`"
                    :label="`${run.id} (${run.dataset_id}${run.is_baseline ? ' · 基线' : ''})`"
                    :value="run.id"
                  />
                </el-select>
                <span class="text-xs text-muted">vs</span>
                <el-select v-model="compareTargetRunId" placeholder="选择目标 Run (Target)" class="w-60" size="small">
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
                  Side-by-Side 对比
                </el-button>
              </div>

              <p v-if="compareError" class="rounded-control border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-700">
                {{ compareError }}
              </p>

              <!-- 不可比阻断提示 -->
              <div
                v-if="compareResult && !compareResult.comparable"
                class="rounded-control border border-amber-300 bg-amber-50 px-4 py-3 text-sm text-amber-900"
              >
                <p class="font-medium">不可比：已阻断指标 Δ 计算</p>
                <ul class="mt-1 list-disc pl-5 text-xs">
                  <li v-for="reason in compareResult.reasons" :key="reason">{{ reason }}</li>
                </ul>
              </div>

              <!-- 可比 Side-by-Side 总体与分题型 Δ -->
              <div v-if="compareResult && compareResult.comparable" class="space-y-4">
                <el-table :data="compareOverallRows" size="small">
                  <el-table-column prop="metric" label="指标" width="180" />
                  <el-table-column label="Base" width="120">
                    <template #default="{ row }">{{ fmtMetric(row.base, 4) }}</template>
                  </el-table-column>
                  <el-table-column label="Target" width="120">
                    <template #default="{ row }">{{ fmtMetric(row.target, 4) }}</template>
                  </el-table-column>
                  <el-table-column label="Δ (Target - Base)" width="150">
                    <template #default="{ row }">
                      <span class="font-mono font-medium">{{ fmtDelta(row.delta, 4) }}</span>
                    </template>
                  </el-table-column>
                </el-table>

                <div v-if="compareByTypeRows.length > 0" class="space-y-2">
                  <h3 class="text-xs font-medium text-muted">分题型指标 Δ</h3>
                  <el-table :data="compareByTypeRows" size="small">
                    <el-table-column prop="type" label="题型" width="120" />
                    <el-table-column label="Δ hit@1" width="100">
                      <template #default="{ row }">{{ fmtDelta(row.hit_at_1) }}</template>
                    </el-table-column>
                    <el-table-column label="Δ MRR" width="100">
                      <template #default="{ row }">{{ fmtDelta(row.mrr) }}</template>
                    </el-table-column>
                    <el-table-column label="Δ R@K" width="100">
                      <template #default="{ row }">{{ fmtDelta(row.recall_at_k) }}</template>
                    </el-table-column>
                    <el-table-column label="Δ CP@K" width="100">
                      <template #default="{ row }">{{ fmtDelta(row.cp_at_k) }}</template>
                    </el-table-column>
                    <el-table-column label="Δ CR@K" width="100">
                      <template #default="{ row }">{{ fmtDelta(row.cr_at_k) }}</template>
                    </el-table-column>
                    <el-table-column label="Δ 字符" width="100">
                      <template #default="{ row }">{{ fmtDelta(row.avg_delivered_chars, 1) }}</template>
                    </el-table-column>
                    <el-table-column label="Δ Token" width="100">
                      <template #default="{ row }">{{ fmtDelta(row.avg_delivered_tokens, 1) }}</template>
                    </el-table-column>
                  </el-table>
                </div>
              </div>

              <el-table :data="evalRuns" size="small">
                <el-table-column label="Run ID" min-width="195">
                  <template #default="{ row }">
                    <div class="flex items-center gap-2">
                      <span class="font-mono text-xs text-muted">{{ row.id }}</span>
                      <el-tag v-if="row.is_baseline" size="small" type="success">当前基线</el-tag>
                    </div>
                  </template>
                </el-table-column>
                <el-table-column prop="dataset_id" label="评测集" width="110" />
                <el-table-column label="阶段" min-width="160" show-overflow-tooltip>
                  <template #default="{ row }">
                    <span class="text-xs text-muted">{{ row.stages.join(', ') }}</span>
                  </template>
                </el-table-column>
                <el-table-column label="状态 / 进度" width="160">
                  <template #default="{ row }">
                    <span class="text-xs font-medium">{{ row.status }}</span>
                    <span v-if="row.progress" class="ml-1.5 text-xs text-muted">
                      ({{ row.progress.done }}/{{ row.progress.total }})
                    </span>
                  </template>
                </el-table-column>
                <el-table-column label="操作" width="260" align="right">
                  <template #default="{ row }">
                    <div class="flex items-center justify-end gap-2">
                      <el-button link size="small" type="primary" @click="openRunDetail(row as EvalRunItem)">查看</el-button>
                      <el-button
                        v-if="row.status === 'queued' || row.status === 'running'"
                        link
                        size="small"
                        type="danger"
                        :loading="cancellingRunId === row.id"
                        @click="handleCancelRun(row.id)"
                      >
                        中断
                      </el-button>
                      <el-button
                        v-if="row.status === 'failed'"
                        link
                        size="small"
                        type="warning"
                        :loading="resumingRunId === row.id"
                        @click="handleResumeRun(row.id)"
                      >
                        续跑
                      </el-button>
                      <el-button
                        link
                        size="small"
                        :disabled="row.is_baseline || row.status !== 'ok'"
                        :loading="baselineSubmittingId === row.id"
                        @click="handleSetBaseline(row.id)"
                      >
                        设为基线
                      </el-button>
                      <el-button
                        link
                        size="small"
                        :disabled="row.status !== 'ok' && row.status !== 'failed'"
                        @click="openEvalReport(row.id)"
                      >
                        看报告
                      </el-button>
                      <el-button
                        link
                        size="small"
                        type="primary"
                        :disabled="row.status !== 'ok' && row.status !== 'failed'"
                        :loading="reportDownloadingId === row.id"
                        @click="handleDownloadEvalReport(row.id)"
                      >
                        下载
                      </el-button>
                    </div>
                  </template>
                </el-table-column>
              </el-table>
            </template>
          </section>
        </div>
      </el-tab-pane>

      <el-tab-pane label="语义旁证 (LLM)" name="side-evidence">
    <div class="grid items-start gap-6 lg:grid-cols-[minmax(0,1fr)_400px]">
      <!-- 当前这一轮 -->
      <section class="card card-body">
        <h2 class="section-title">当前这一轮</h2>

        <p v-if="sideEvidenceError !== null" class="mt-3 rounded-control border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-700">
          {{ sideEvidenceError }}
        </p>

        <p v-else-if="sideEvidenceRunId === null" class="mt-3 text-sm text-muted">
          还没有触发过。
        </p>

        <div v-else class="mt-3 space-y-3">
          <div class="flex flex-wrap items-baseline gap-x-5 gap-y-1 text-sm">
            <span class="font-mono text-muted">{{ sideEvidenceRunId }}</span>
            <span class="font-medium text-ink">{{ sideEvidenceStatus }}</span>
            <el-button
              v-if="SIDE_EVIDENCE_TERMINAL.has(sideEvidenceStatus)"
              link
              type="primary"
              size="small"
              @click="openReport(sideEvidenceRunId!)"
            >
              看报告
            </el-button>
          </div>

          <p v-if="sideEvidenceJudgeModel" class="text-sm text-muted">
            裁判模型 <span class="font-mono text-ink">{{ sideEvidenceJudgeModel }}</span>
          </p>

          <div v-if="sideEvidenceStatus === 'running' && sideEvidenceProgress !== null" class="space-y-1.5">
            <p class="text-sm text-muted">
              已完成 {{ sideEvidenceProgress.done }} / {{ sideEvidenceProgress.total }} 题
            </p>
            <el-progress
              :percentage="Math.round((sideEvidenceProgress.done / Math.max(1, sideEvidenceProgress.total)) * 100)"
              :stroke-width="6"
              :show-text="false"
            />
          </div>

          <!-- 分数块：数字放大，分母写在旁边 -->
          <div v-if="sideEvidenceSummary" class="grid grid-cols-2 gap-4 sm:grid-cols-4">
            <div>
              <p class="metric-value">{{ formatPercent(sideEvidenceSummary.context_precision) }}</p>
              <p class="metric-label">CP 上下文精确率</p>
            </div>
            <div>
              <p class="metric-value">{{ formatPercent(sideEvidenceSummary.context_recall) }}</p>
              <p class="metric-label">CR 上下文召回率</p>
            </div>
            <div>
              <p class="metric-value">{{ sideEvidenceSummary.scored ?? '—' }}</p>
              <p class="metric-label">已评分</p>
            </div>
            <div>
              <p class="metric-value">{{ sideEvidenceSummary.unscored ?? '—' }}</p>
              <p class="metric-label">未评分</p>
            </div>
          </div>
          <p v-if="sideEvidenceRunError" class="rounded-control border border-[#f0dfae] bg-[#fff8e6] px-3 py-2 text-xs text-[#7a5b00]">
            {{ sideEvidenceRunError }}
          </p>
          <p v-if="sideEvidenceQueueHint" class="text-xs text-[#7a5b00]">{{ sideEvidenceQueueHint }}</p>
        </div>
      </section>

      <!-- 最近几轮 -->
      <section class="card card-body">
        <div class="flex items-baseline justify-between gap-2">
          <h2 class="section-title">最近几轮</h2>
          <el-button link size="small" @click="loadSideEvidenceRuns">刷新</el-button>
        </div>

        <p v-if="sideEvidenceRunsError !== null" class="mt-2 text-xs text-red-700">
          {{ sideEvidenceRunsError }}
        </p>
        <p v-else-if="sideEvidenceRuns.length === 0" class="mt-2 text-sm text-muted">
          还没有跑批记录。
        </p>
        <ul v-else class="mt-3 divide-y divide-line">
          <li v-for="run in sideEvidenceRuns" :key="run.run_id" class="py-2.5">
            <div class="flex flex-wrap items-baseline justify-between gap-2">
              <span class="font-mono text-xs text-muted">{{ run.run_id }}</span>
              <span class="text-xs font-medium text-ink">{{ run.status }}</span>
            </div>
            <div class="mt-1 flex flex-wrap items-baseline justify-between gap-2">
              <span v-if="run.summary" class="text-xs text-muted">
                CP {{ formatPercent(run.summary.context_precision) }} ·
                CR {{ formatPercent(run.summary.context_recall) }} ·
                {{ run.summary.scored }}/{{ run.summary.unscored }}
              </span>
              <span v-else class="text-xs text-muted">无分数</span>
              <el-button v-if="run.has_report" link size="small" @click="openReport(run.run_id)">
                看报告
              </el-button>
            </div>
          </li>
        </ul>
      </section>
    </div>
      </el-tab-pane>
    </el-tabs>

    <!-- 导入评测集弹窗 -->
    <el-dialog append-to-body v-model="importDialogOpen" title="导入评测集 JSON" width="640px">
      <div class="space-y-3">
        <el-input v-model="importId" placeholder="数据集 ID（如 custom-v1）" />
        <el-input v-model="importName" placeholder="数据集名称" />
        <el-input v-model="importVersion" placeholder="版本号（如 v1）" />
        <el-input
          v-model="importJsonText"
          type="textarea"
          :rows="8"
          placeholder='粘贴评测集 JSON，如 {"k": 5, "questions": [...]}'
        />
        <p v-if="importError" class="text-xs text-red-700">{{ importError }}</p>
      </div>
      <template #footer>
        <el-button @click="importDialogOpen = false">取消</el-button>
        <el-button type="primary" :loading="importSubmitting" @click="handleImportDataset">校验并导入</el-button>
      </template>
    </el-dialog>

    <!-- 导出低分反馈草稿弹窗 -->
    <el-dialog append-to-body v-model="feedbackDialogOpen" title="从低分反馈导出待标注草稿" width="640px">
      <div class="space-y-3">
        <div class="flex flex-wrap items-center gap-3">
          <span class="text-xs text-muted">最高分 ≤</span>
          <el-input-number v-model="feedbackMaxScore" :min="1" :max="5" size="small" />
          <span class="text-xs text-muted">最近天数</span>
          <el-input-number v-model="feedbackDays" :min="1" :max="365" size="small" />
          <span class="text-xs text-muted">条数上限</span>
          <el-input-number v-model="feedbackLimit" :min="1" :max="500" size="small" />
          <el-button type="primary" size="small" :loading="feedbackLoading" @click="handleExportFeedback">生成草稿</el-button>
        </div>
        <p v-if="feedbackError" class="text-xs text-red-700">{{ feedbackError }}</p>
        <el-input v-if="feedbackDraftJson" v-model="feedbackDraftJson" type="textarea" :rows="10" readonly />
      </div>
    </el-dialog>

    <!-- 预算超限确认弹窗 -->
    <el-dialog append-to-body v-model="budgetDialogOpen" title="跑前预算确认" width="520px">
      <div v-if="pendingBudget" class="space-y-2 text-sm">
        <p class="text-amber-700">本次跑批超出默认预算阈值，请确认后继续：</p>
        <ul class="list-disc pl-5 text-xs text-muted">
          <li v-for="r in pendingBudget.exceeded_reasons" :key="r">{{ r }}</li>
        </ul>
        <p class="text-xs">
          预估调用：Embedding {{ pendingBudget.total_embedding_calls }} /
          Rerank {{ pendingBudget.total_rerank_calls }} /
          LLM {{ pendingBudget.total_llm_calls }}，
          预估费用 ${{ pendingBudget.estimated_cost_usd.toFixed(4) }}
        </p>
      </div>
      <template #footer>
        <el-button @click="budgetDialogOpen = false">取消</el-button>
        <el-button type="primary" :loading="runStarting" @click="dispatchEvalRun(true)">确认并触发</el-button>
      </template>
    </el-dialog>

    <!-- 报告弹窗 -->
    <el-dialog
      append-to-body
      :model-value="reportRunId !== null"
      title="评测报告"
      width="880px"
      @update:model-value="closeReport"
    >
      <p v-if="reportRunId !== null" class="mb-2 font-mono text-xs text-muted">
        run {{ reportRunId }}
      </p>
      <p v-if="reportError !== null" class="text-sm text-red-700">{{ reportError }}</p>
      <p v-else-if="reportLoading" class="text-sm text-muted">读取中…</p>
      <p v-else-if="reportText === null" class="text-sm text-muted">
        这一轮没有报告文件。
      </p>
      <div v-else class="max-h-[60vh] overflow-auto rounded-control bg-surface px-4 py-3" v-html="renderedReport" />
    </el-dialog>

    <!-- 评测详情弹窗（KPI + ECharts + 阶段指标表） -->
    <el-dialog
      v-model="detailDialogOpen"
      append-to-body
      :title="detailRun ? `评测详情 · ${detailRun.id}` : '评测详情'"
      width="min(1080px, 94vw)"
    >
      <div v-if="detailRun" class="space-y-5">
        <div class="flex flex-wrap items-center justify-between gap-3 border-b border-line pb-3 text-sm">
          <div class="flex flex-wrap items-center gap-3">
            <span class="font-mono text-xs text-muted">{{ detailRun.dataset_id }}</span>
            <el-tag size="small" :type="detailRun.status === 'ok' ? 'success' : detailRun.status === 'failed' ? 'danger' : 'info'">
              {{ detailRun.status }}
            </el-tag>
            <el-tag v-if="detailRun.is_baseline" size="small" type="success">当前基线</el-tag>
            <span v-if="detailRun.progress" class="text-xs text-muted">
              进度 {{ detailRun.progress.done }} / {{ detailRun.progress.total }}
            </span>
          </div>
          <div class="flex items-center gap-2">
            <el-button
              v-if="detailRun.status === 'failed'"
              size="small"
              type="warning"
              plain
              :loading="resumingRunId === detailRun.id"
              @click="handleResumeRun(detailRun.id); detailDialogOpen = false"
            >
              续跑
            </el-button>
            <el-button
              size="small"
              plain
              :disabled="detailRun.status !== 'ok' && detailRun.status !== 'failed'"
              @click="openEvalReport(detailRun.id)"
            >
              Markdown 报告
            </el-button>
            <el-button
              size="small"
              type="primary"
              plain
              :disabled="detailRun.status !== 'ok' && detailRun.status !== 'failed'"
              :loading="reportDownloadingId === detailRun.id"
              @click="handleDownloadEvalReport(detailRun.id)"
            >
              下载报告
            </el-button>
          </div>
        </div>

        <p v-if="detailRun.error" class="rounded-control border border-red-500/30 bg-red-500/10 px-3 py-2 text-xs text-red-600">
          {{ detailRun.error }}
        </p>

        <EvalCharts
          v-if="detailRun.summary_metrics?.stages_detail?.length"
          :stages="detailRun.summary_metrics.stages_detail"
          :partial="Boolean(detailRun.summary_metrics?.partial) || detailRun.status === 'failed'"
          :planned-count="detailRun.stages?.length"
        />

        <!-- Suite R 汇总指标 -->
        <div
          v-if="detailRun.run_type === 'suite_r' && detailRun.summary_metrics?.summary"
          class="grid grid-cols-2 gap-4 sm:grid-cols-6"
        >
          <div>
            <p class="metric-value">{{ fmtMetric(detailRun.summary_metrics.summary.false_gap_rate) }}</p>
            <p class="metric-label">假缺口率 (A)</p>
          </div>
          <div>
            <p class="metric-value">{{ fmtMetric(detailRun.summary_metrics.summary.gap_detection_rate) }}</p>
            <p class="metric-label">缺口检出率 (B)</p>
          </div>
          <div>
            <p class="metric-value">{{ fmtMetric(detailRun.summary_metrics.summary.noise_robustness_rate) }}</p>
            <p class="metric-label">抗干扰率 (C)</p>
          </div>
          <div>
            <p class="metric-value">{{ fmtMetric(detailRun.summary_metrics.summary.unknown_rate) }}</p>
            <p class="metric-label">unknown 率</p>
          </div>
          <div>
            <p class="metric-value">{{ fmtMetric(detailRun.summary_metrics.summary.invalid_rate) }}</p>
            <p class="metric-label">判定作废率</p>
          </div>
          <div>
            <p class="metric-value">{{ fmtMetric(detailRun.summary_metrics.summary.citation_traceability_rate) }}</p>
            <p class="metric-label">引用回溯率</p>
          </div>
        </div>

        <!-- Stage 7 受控 Research 质量与诚实度指标 -->
        <div
          v-if="detailResearchMetrics"
          class="space-y-3 rounded-control border border-line bg-surface p-3"
        >
          <p class="text-xs font-medium text-ink">Stage 7 受控 Research 质量与诚实度</p>
          <div class="grid grid-cols-2 gap-4 sm:grid-cols-6">
            <div>
              <p class="metric-value">{{ fmtMetric(detailResearchMetrics.citation_traceability_rate) }}</p>
              <p class="metric-label">引用回溯率</p>
            </div>
            <div>
              <p class="metric-value">{{ fmtMetric(detailResearchMetrics.answer_accepted_rate) }}</p>
              <p class="metric-label">答案通过率</p>
            </div>
            <div>
              <p class="metric-value">{{ fmtMetric(detailResearchMetrics.absent_gap_honesty_rate) }}</p>
              <p class="metric-label">缺口诚实度</p>
            </div>
            <div>
              <p class="metric-value">{{ fmtMetric(detailResearchMetrics.avg_searches, 2) }}</p>
              <p class="metric-label">平均子检索</p>
            </div>
            <div>
              <p class="metric-value">{{ fmtMetric(detailResearchMetrics.avg_followup_rounds, 2) }}</p>
              <p class="metric-label">平均补证轮数</p>
            </div>
            <div>
              <p class="metric-value">{{ fmtMetric(detailResearchMetrics.avg_model_calls, 2) }}</p>
              <p class="metric-label">平均模型调用</p>
            </div>
          </div>
          <div
            v-if="Object.keys(detailResearchMetrics.stop_reason_counts ?? {}).length > 0"
            class="flex flex-wrap items-center gap-2 text-xs text-muted"
          >
            <span>停止原因分布:</span>
            <el-tag
              v-for="(count, reason) in detailResearchMetrics.stop_reason_counts"
              :key="reason"
              size="small"
              type="info"
            >
              {{ reason }}: {{ count }}
            </el-tag>
          </div>
        </div>

        <!-- 汇总指标表 -->
        <el-table
          v-if="detailRun.summary_metrics?.stages_detail?.length"
          :data="detailRun.summary_metrics.stages_detail"
          size="small"
        >
          <el-table-column prop="stage" label="阶段" width="80" />
          <el-table-column prop="split_strategy" label="切块" width="90" />
          <el-table-column width="75">
            <template #header>
              <el-tooltip content="首条即命中金标答案单元的题目占比（越高越好）" placement="top">
                <span class="cursor-help border-b border-dashed border-muted/50">hit@1</span>
              </el-tooltip>
            </template>
            <template #default="{ row }">{{ fmtMetric(row.summary.ranking.hit_at_1) }}</template>
          </el-table-column>
          <el-table-column width="75">
            <template #header>
              <el-tooltip content="Top-K 内至少命中 1 个金标答案单元的题目占比（Top-K 命中率）" placement="top">
                <span class="cursor-help border-b border-dashed border-muted/50">hit@K</span>
              </el-tooltip>
            </template>
            <template #default="{ row }">{{ fmtMetric(row.summary.ranking[`hit_at_${row.summary.k}`] ?? row.summary.ranking.hit_at_k) }}</template>
          </el-table-column>
          <el-table-column width="75">
            <template #header>
              <el-tooltip content="首个命中位置的倒数均值（第 1 名=1.0，第 2 名=0.5，越高越好）" placement="top">
                <span class="cursor-help border-b border-dashed border-muted/50">MRR</span>
              </el-tooltip>
            </template>
            <template #default="{ row }">{{ fmtMetric(row.summary.ranking.mrr) }}</template>
          </el-table-column>
          <el-table-column width="75">
            <template #header>
              <el-tooltip content="前 K 条召回的金标答案单元数 / 标注单元总数（答案单元召回率）" placement="top">
                <span class="cursor-help border-b border-dashed border-muted/50">R@K</span>
              </el-tooltip>
            </template>
            <template #default="{ row }">{{ fmtMetric(row.summary.ranking[`recall_at_${row.summary.k}`] ?? row.summary.ranking.recall_at_k) }}</template>
          </el-table-column>
          <el-table-column width="75">
            <template #header>
              <el-tooltip content="集合门禁精确率：命中标注的返回去重片数 / 返回条数（因每题通常仅 1~2 条金标，Top-5 上限约 0.24，请勿与 hit@K 混淆）" placement="top">
                <span class="cursor-help border-b border-dashed border-muted/50">CP@K</span>
              </el-tooltip>
            </template>
            <template #default="{ row }">{{ fmtMetric(row.summary.set_gate[`cp_at_${row.summary.k}`]) }}</template>
          </el-table-column>
          <el-table-column width="75">
            <template #header>
              <el-tooltip content="集合门禁召回率：命中的金标答案单元数 / 标注答案单元总数" placement="top">
                <span class="cursor-help border-b border-dashed border-muted/50">CR@K</span>
              </el-tooltip>
            </template>
            <template #default="{ row }">{{ fmtMetric(row.summary.set_gate[`cr_at_${row.summary.k}`]) }}</template>
          </el-table-column>
          <el-table-column width="130">
            <template #header>
              <el-tooltip content="单次请求最终交付给下游切片的平均总字符数 / 总 Token 数（用于量化 small2big 膨胀代价）" placement="top">
                <span class="cursor-help border-b border-dashed border-muted/50">交付字符/Token</span>
              </el-tooltip>
            </template>
            <template #default="{ row }">
              {{ fmtMetric(row.summary.delivered_volume.avg_delivered_chars, 0) }} /
              {{ fmtMetric(row.summary.delivered_volume.avg_delivered_tokens, 0) }}
            </template>
          </el-table-column>
          <el-table-column width="120">
            <template #header>
              <el-tooltip content="端到端检索耗时第 50 / 第 95 百分位（毫秒）" placement="top">
                <span class="cursor-help border-b border-dashed border-muted/50">P50/P95(ms)</span>
              </el-tooltip>
            </template>
            <template #default="{ row }">
              {{ fmtMetric(row.operational.p50_ms, 1) }} / {{ fmtMetric(row.operational.p95_ms, 1) }}
            </template>
          </el-table-column>
          <el-table-column width="100">
            <template #header>
              <el-tooltip content="本阶段全题库按实际 Embedding / Rerank / LLM 调用次数估算的总费用（美元）" placement="top">
                <span class="cursor-help border-b border-dashed border-muted/50">成本(USD)</span>
              </el-tooltip>
            </template>
            <template #default="{ row }">${{ fmtMetric(row.operational.estimated_cost_usd, 5) }}</template>
          </el-table-column>
        </el-table>

        <p
          v-if="!detailRun.summary_metrics?.stages_detail?.length && !detailRun.summary_metrics?.summary"
          class="text-sm text-muted"
        >
          当前暂无已完成阶段的评测数据。
        </p>
      </div>
    </el-dialog>
  </section>
</template>
