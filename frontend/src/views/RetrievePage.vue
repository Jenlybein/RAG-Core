<script setup lang="ts">
/**
 * 检索调试台：顶栏极简状态胶囊 → 一体化命令条 → 双栏工作区（左：四能力专属结果 / 对比 / 数据面接口，右：可折叠吸顶检视器）。
 *
 * 工程边界：
 * 1. 请求体只有 `kb_ids` + `query`；
 * 2. 运行摘要只读响应 `metadata`；
 * 3. 本页不拉 `GET /console/keys`，身份以顶栏 Key 胶囊应用 + 服务端 `GET /api/v1/knowledge-bases` 为准。
 */
import { useMutation, useQuery } from '@tanstack/vue-query'
import { ElMessage } from 'element-plus'
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import ComparePanel from '../components/ComparePanel.vue'
import DataPlanePanel from '../components/DataPlanePanel.vue'
import DecomposeResultView from '../components/DecomposeResultView.vue'
import InfoHint from '../components/InfoHint.vue'
import PageHeader from '../components/PageHeader.vue'
import ResearchResultCard from '../components/ResearchResultCard.vue'
import ResponseFields from '../components/ResponseFields.vue'
import RetrievedChunkCard from '../components/RetrievedChunkCard.vue'
import RunSummary from '../components/RunSummary.vue'
import StageWaterfall from '../components/StageWaterfall.vue'
import { keyIdOf } from '../lib/apiKey'
import {
  clearRetrieveApiKey,
  readRetrieveApiKey,
  writeRetrieveApiKey,
} from '../lib/apiKeySession'
import { ApiError } from '../lib/envelope'
import {
  RETRIEVE_HISTORY_LIMIT,
  clearRetrieveHistory,
  readRetrieveHistory,
  recordRetrieveHistory,
  removeRetrieveHistoryItem,
  writeRetrieveHistory,
  type RetrieveHistoryItem,
  type RetrieveHistoryResponse,
} from '../lib/retrieveHistory'
import { fetchWaterfall, resolveLogId } from '../services/consoleTraces'
import { submitFeedback } from '../services/feedbackService'
import { decomposeRetrieve, research, retrieve, rewriteRetrieve } from '../services/ragService'
import {
  MY_KB_QUERY_KEY,
  fetchMyKnowledgeBases,
  type MyKnowledgeBase,
} from '../services/scopeService'
import { fetchRuntimeInfo, runtimeInfoQueryKey } from '../services/traceService'
import { useRetrieveStore } from '../stores/retrieve'
import type { ResearchData } from '../types/research'
import type { DecomposeData, RetrieveData, RetrieveRequest } from '../types/retrieval'
import type { RetrievalWaterfall } from '../types/traceWaterfall'
import { DATA_PLANE_ENDPOINTS } from '../utils/dataPlaneEndpoints'
import { feedbackErrorCopy, isValidScore } from '../utils/feedback'
import { describeEmptyReason } from '../utils/format'
import {
  pushHistory,
  researchToCompareData,
  type CompareHistoryEntry,
  type RetrieveCapability,
} from '../utils/retrieveCompare'
import { selectedKbSummary } from '../utils/retrieveSelection'
import { extractRewriteSummary, maskApiKey } from '../utils/retrieveView'

const route = useRoute()
const router = useRouter()
const store = useRetrieveStore()

function errorText(error: unknown): string {
  if (error instanceof ApiError) {
    return error.code === -1 ? error.message : `${error.message}（业务码 ${error.code}）`
  }
  return error instanceof Error ? error.message : String(error)
}

function backendErrorText(error: unknown): string {
  if (error instanceof ApiError && error.backendMsg !== '') return error.backendMsg
  return errorText(error)
}

const isMac =
  typeof navigator !== 'undefined' && /Mac|iPhone|iPad|iPod/i.test(navigator.platform || navigator.userAgent)
const shortcutLabel = isMac ? '⌘↵' : 'Ctrl↵'

// —— ① API Key 顶栏胶囊与检索范围 ——

const initialStoredKey = readRetrieveApiKey()
const keyInput = ref(initialStoredKey ?? '')
const keyApplied = ref(false)
const lastAppliedValue = ref<string | null>(null)
const applySerial = ref(0)
const keyPopoverOpen = ref(false)
const pendingClosePopover = ref(false)

function applyKey(options: { silent?: boolean } = {}): void {
  const raw = keyInput.value.trim()
  if (raw === '') {
    ElMessage.warning('先把 Key 粘进来')
    return
  }
  const changed = lastAppliedValue.value !== raw
  const hadSelection = store.selectedCount > 0

  store.selectKey({ keyId: keyIdOf(raw), keyValue: raw, allowedKbIds: [] })
  writeRetrieveApiKey(raw)
  lastAppliedValue.value = raw
  keyApplied.value = true
  applySerial.value += 1

  if (options.silent !== true) {
    pendingClosePopover.value = true
    if (changed || hadSelection) {
      ElMessage.info('Key 已更换，请重新选库')
    }
  }
}

function clearAppliedKey(): void {
  keyInput.value = ''
  keyApplied.value = false
  lastAppliedValue.value = null
  pendingClosePopover.value = false
  store.clearKey()
  store.clear()
  clearRetrieveApiKey()
  keyPopoverOpen.value = false
}

function goToKeysPage(): void {
  keyPopoverOpen.value = false
  void router.push('/keys')
}

if (initialStoredKey !== null) applyKey({ silent: true })

function prefillFromQuery(value: unknown): void {
  const raw = Array.isArray(value) ? value[0] : value
  if (typeof raw !== 'string') return
  store.prefill(raw)
}
prefillFromQuery(route.query.kb_id)
watch(
  () => route.query.kb_id,
  (value) => prefillFromQuery(value),
)

const runtimeQuery = useQuery({
  queryKey: runtimeInfoQueryKey(),
  queryFn: fetchRuntimeInfo,
  retry: false,
})
const authDisabled = computed(() => runtimeQuery.data.value?.auth_enabled === false)

const myKbsQuery = useQuery({
  queryKey: computed(() => [...MY_KB_QUERY_KEY, store.selectedKeyId ?? '', applySerial.value]),
  queryFn: fetchMyKnowledgeBases,
  enabled: computed(() => keyApplied.value),
  retry: false,
})
const myKbs = computed<MyKnowledgeBase[]>(
  () => myKbsQuery.data.value?.knowledge_bases ?? [],
)
const kbs = computed<MyKnowledgeBase[]>(() => myKbs.value)
const treePending = computed<boolean>(() => keyApplied.value && myKbsQuery.isPending.value)
const treeLoaded = computed<boolean>(() => myKbsQuery.isSuccess.value)
const keyApplyError = computed<string>(() => {
  const error = myKbsQuery.error.value
  return error === null ? '' : backendErrorText(error)
})
const keyVerified = computed<boolean>(() => keyApplied.value && myKbsQuery.isSuccess.value)
const keyVerifying = computed<boolean>(() => keyApplied.value && myKbsQuery.isPending.value)
const pickerDisabled = computed<boolean>(() => !keyVerified.value)
const availableKbIds = computed(() => new Set(kbs.value.map((kb) => kb.kb_id)))
const maskedAppliedKey = computed(() =>
  lastAppliedValue.value === null ? '' : maskApiKey(lastAppliedValue.value),
)

watch(
  [keyVerified, pendingClosePopover],
  ([verified, shouldClose]) => {
    if (verified && shouldClose) {
      keyPopoverOpen.value = false
      pendingClosePopover.value = false
    }
  },
)

watch(keyApplyError, (err) => {
  if (err !== '') {
    pendingClosePopover.value = false
  }
})

const firstSelectedKbId = computed<string | null>(() => store.selectedKbIds[0] ?? null)
const trialableCount = computed(
  () => DATA_PLANE_ENDPOINTS.filter((endpoint) => endpoint.trial !== undefined).length,
)

const configDialogOpen = ref(false)
const dialogSelection = ref<string[]>([])

function openKbDialog(): void {
  if (pickerDisabled.value) return
  dialogSelection.value = [...store.selectedKbIds]
  configDialogOpen.value = true
}

function confirmKbDialog(): void {
  store.setSelection(dialogSelection.value)
  configDialogOpen.value = false
}

function dropUnpickable(): void {
  dialogSelection.value = dialogSelection.value.filter((kbId) => availableKbIds.value.has(kbId))
}

watch(
  [myKbs, () => myKbsQuery.isSuccess.value],
  ([rows, loaded]) => {
    if (!loaded) return
    const removed = store.resyncScope(rows.map((kb) => kb.kb_id))
    if (removed.length > 0) {
      ElMessage.warning(`这些库已不在这把 Key 的可用范围内，已移出选择：${removed.join('、')}`)
    }
  },
)

const unpickableSelected = computed(() =>
  dialogSelection.value.filter((kbId) => !availableKbIds.value.has(kbId)),
)

function onSelectionChange(values: Array<string | number | boolean>): void {
  dialogSelection.value = values.filter((value): value is string => typeof value === 'string')
}

// —— ② 能力分段器与提问 ——

type Capability = RetrieveCapability

interface CapabilityOption {
  key: Capability
  label: string
  hint: string
}

const CAPABILITY_OPTIONS: readonly CapabilityOption[] = [
  { key: 'retrieve', label: '检索', hint: '原句直查，零模型调用' },
  { key: 'rewrite', label: '改写', hint: '改写后双路并池召回' },
  { key: 'decompose', label: '分解', hint: '拆子问题并行检索合并' },
  { key: 'research', label: '研究', hint: '多轮补证 + 引用核验' },
]

const runCapability = ref<Capability>('retrieve')
const lastCapability = ref<Capability>('retrieve')

function callCapability(
  capability: Capability,
  payload: RetrieveRequest,
): Promise<RetrieveData | DecomposeData | ResearchData> {
  switch (capability) {
    case 'rewrite':
      return rewriteRetrieve(payload)
    case 'decompose':
      return decomposeRetrieve(payload)
    case 'research':
      return research(payload)
    default:
      return retrieve(payload)
  }
}

const queryText = ref('')
const trimmedQuery = computed(() => queryText.value.trim())

const blockReason = computed(() => {
  if (!keyApplied.value) return '请先在顶栏配置 API Key'
  if (keyVerifying.value) return '正在验证 API Key…'
  if (keyApplyError.value !== '') return '当前 API Key 不可用'
  if (store.selectedCount === 0) return '请先选择至少一个知识库'
  if (trimmedQuery.value === '') return '请输入要检索的问题'
  return ''
})

// —— ③ 工作区 Tab 状态、右栏折叠与结果 ——

type MainTab = 'results' | 'compare' | 'endpoints'
type InspectorTab = 'summary' | 'waterfall' | 'raw' | 'rating'

const mainTab = ref<MainTab>('results')
const inspectorTab = ref<InspectorTab>('summary')
const inspectorOpen = ref(true)

const result = ref<RetrieveData | null>(null)
const decomposeResult = ref<DecomposeData | null>(null)
const researchResult = ref<ResearchData | null>(null)
const runError = ref<{ message: string; limitHint: boolean } | null>(null)

/** 统一判据：覆盖直查、改写、分解与受控 Research 四种能力，保证评分与条数一致。 */
const activeRunResult = computed(() => researchResult.value ?? decomposeResult.value ?? result.value)

const rewriteSummary = computed(() => extractRewriteSummary(result.value))

// Research 证据联动（悬停预览 + 点击平滑滚动与高亮）
const resultsRootRef = ref<HTMLElement | null>(null)
const hoveredEvidenceId = ref<string | null>(null)
const selectedEvidenceId = ref<string | null>(null)
const highlightedEvidenceId = computed(() => hoveredEvidenceId.value ?? selectedEvidenceId.value)
let evidenceHighlightTimer: ReturnType<typeof setTimeout> | null = null

function scrollToEvidence(evidenceId: string): void {
  selectedEvidenceId.value = evidenceId
  if (evidenceHighlightTimer !== null) {
    clearTimeout(evidenceHighlightTimer)
  }
  evidenceHighlightTimer = setTimeout(() => {
    if (selectedEvidenceId.value === evidenceId) {
      selectedEvidenceId.value = null
    }
  }, 2400)

  const selector = `[data-evidence-card="${evidenceId}"]`
  const target = resultsRootRef.value?.querySelector(selector) ?? document.querySelector(selector)
  if (target instanceof HTMLElement && typeof target.scrollIntoView === 'function') {
    const prefersReduced =
      typeof window !== 'undefined' &&
      typeof window.matchMedia === 'function' &&
      window.matchMedia('(prefers-reduced-motion: reduce)').matches
    target.scrollIntoView({
      behavior: prefersReduced ? 'auto' : 'smooth',
      block: 'center',
    })
  }
}

onBeforeUnmount(() => {
  if (evidenceHighlightTimer !== null) {
    clearTimeout(evidenceHighlightTimer)
  }
})

const history = ref<CompareHistoryEntry[]>([])
const pinnedSeq = ref<number | null>(null)
let nextSeq = 1

const recentHistory = ref<RetrieveHistoryItem[]>(readRetrieveHistory())
const activeHistoryId = ref<string | null>(null)
const historyPopoverOpen = ref(false)

function capabilityLabel(cap: Capability): string {
  return CAPABILITY_OPTIONS.find((opt) => opt.key === cap)?.label ?? cap
}

function formatHistoryTime(iso: string): string {
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return ''
  const nowDate = new Date()
  const hh = String(date.getHours()).padStart(2, '0')
  const mm = String(date.getMinutes()).padStart(2, '0')
  const sameDay =
    date.getFullYear() === nowDate.getFullYear() &&
    date.getMonth() === nowDate.getMonth() &&
    date.getDate() === nowDate.getDate()
  if (sameDay) return `${hh}:${mm}`
  const mon = String(date.getMonth() + 1).padStart(2, '0')
  const day = String(date.getDate()).padStart(2, '0')
  return `${mon}-${day} ${hh}:${mm}`
}

function saveRecentHistory(
  vars: RunVars,
  hitCount: number | null,
  traceId: string | null,
  response: RetrieveHistoryResponse,
): void {
  const nameById = new Map(kbs.value.map((kb) => [kb.kb_id, kb.name]))
  const kbNames = vars.payload.kb_ids.map((id) => nameById.get(id) ?? id)
  const next = recordRetrieveHistory(recentHistory.value, {
    query: vars.payload.query,
    capability: vars.capability,
    kbIds: vars.payload.kb_ids,
    kbNames,
    hitCount,
    traceId,
    response,
  })
  recentHistory.value = next
  activeHistoryId.value = next[0]?.id ?? null
  writeRetrieveHistory(next)
}

function applyHistoryEntry(item: RetrieveHistoryItem): void {
  queryText.value = item.query
  runCapability.value = item.capability
  activeHistoryId.value = item.id

  if (keyVerified.value && item.kbIds.length > 0) {
    const validIds = item.kbIds.filter((id) => availableKbIds.value.has(id))
    if (validIds.length > 0) {
      store.setSelection(validIds)
      if (validIds.length < item.kbIds.length) {
        ElMessage.info('部分历史知识库不在当前 Key 范围内，已自动跳过')
      }
    } else {
      ElMessage.info('该历史记录的知识库不在当前 Key 范围内，请重新选库')
    }
  }

  // 同步切换右侧检视器（摘要 / 耗时 / JSON / 评分）与左侧召回结果
  runError.value = null
  waterfall.value = null
  waterfallError.value = null
  lastLoadedWaterfallLogId.value = null
  hoveredEvidenceId.value = null
  selectedEvidenceId.value = null
  expandedChunks.value = new Set()
  mainTab.value = 'results'

  if (item.response !== undefined) {
    lastCapability.value = item.capability
    result.value = null
    decomposeResult.value = null
    researchResult.value = null

    if (item.capability === 'research') {
      const researchData = item.response as ResearchData
      researchResult.value = researchData
      void prepareRating(researchData.metadata.trace_id)
    } else if (item.capability === 'decompose') {
      const decomposeData = item.response as DecomposeData
      decomposeResult.value = decomposeData
      result.value = decomposeData
      void prepareRating(decomposeData.metadata.trace_id)
    } else {
      const retrieveData = item.response as RetrieveData
      result.value = retrieveData
      void prepareRating(retrieveData.metadata.trace_id)
    }
  } else {
    result.value = null
    decomposeResult.value = null
    researchResult.value = null
    ratingLogId.value = null
    ratingSaved.value = null
    ratingScore.value = 0
    ratingError.value = null
  }

  historyPopoverOpen.value = false
}

function deleteHistoryEntry(id: string): void {
  const next = removeRetrieveHistoryItem(recentHistory.value, id)
  recentHistory.value = next
  if (activeHistoryId.value === id) {
    activeHistoryId.value = null
  }
  writeRetrieveHistory(next)
}

function clearAllHistory(): void {
  recentHistory.value = []
  activeHistoryId.value = null
  clearRetrieveHistory()
}

function pinBase(seq: number): void {
  pinnedSeq.value = seq
}

function unpinBase(): void {
  pinnedSeq.value = null
}

interface RunVars {
  capability: Capability
  payload: RetrieveRequest
}

const { mutate, isPending: running } = useMutation<
  RetrieveData | DecomposeData | ResearchData,
  Error,
  RunVars
>({
  mutationFn: (vars: RunVars) => callCapability(vars.capability, vars.payload),
  onMutate: () => {
    runError.value = null
    waterfall.value = null
    waterfallError.value = null
    lastLoadedWaterfallLogId.value = null
    hoveredEvidenceId.value = null
    selectedEvidenceId.value = null
    mainTab.value = 'results'
  },
  onSuccess: (data, vars) => {
    lastCapability.value = vars.capability
    result.value = null
    decomposeResult.value = null
    researchResult.value = null
    expandedChunks.value = new Set()

    const seq = nextSeq
    nextSeq += 1

    if (vars.capability === 'research') {
      const researchData = data as ResearchData
      researchResult.value = researchData
      history.value = pushHistory(history.value, {
        seq,
        at: new Date().toISOString(),
        capability: 'research',
        data: researchToCompareData(researchData),
      })
      saveRecentHistory(
        vars,
        researchData.materials.length,
        researchData.metadata.trace_id,
        researchData,
      )
      void prepareRating(researchData.metadata.trace_id)
      return
    }

    if (vars.capability === 'decompose') {
      const decomposeData = data as DecomposeData
      decomposeResult.value = decomposeData
    }

    const retrieveData = data as RetrieveData
    result.value = retrieveData
    history.value = pushHistory(history.value, {
      seq,
      at: new Date().toISOString(),
      capability: vars.capability,
      data: retrieveData,
    })
    saveRecentHistory(
      vars,
      retrieveData.retrieved_chunks.length,
      retrieveData.metadata.trace_id,
      vars.capability === 'decompose' ? (data as DecomposeData) : retrieveData,
    )
    void prepareRating(retrieveData.metadata.trace_id)
  },
  onError: (error) => {
    result.value = null
    decomposeResult.value = null
    researchResult.value = null
    ratingLogId.value = null
    ratingSaved.value = null
    ratingScore.value = 0
    ratingError.value = null
    runError.value = {
      message: errorText(error),
      limitHint: error instanceof ApiError && error.code === 20013,
    }
  },
})

function submitRetrieve(): void {
  if (blockReason.value !== '' || running.value) return
  mutate({
    capability: runCapability.value,
    payload: { kb_ids: [...store.selectedKbIds], query: trimmedQuery.value },
  })
}

const chunks = computed(() => {
  if (researchResult.value !== null) return researchResult.value.materials
  return result.value?.retrieved_chunks ?? []
})
const emptyReason = computed(() => result.value?.metadata.retrieval.empty_reason ?? null)

const responseFields = computed<Record<string, unknown> | null>(() => {
  const data = activeRunResult.value
  if (data === null) return null
  const fields: Record<string, unknown> = {
    ...(data as unknown as Record<string, unknown>),
  }
  for (const key of ['retrieved_chunks', 'materials', 'sub_results']) {
    const list = fields[key]
    if (Array.isArray(list)) {
      fields[key] = `［${list.length} 条，逐条字段见左侧各卡片的「全部字段」］`
    }
  }
  return fields
})

const responseJson = computed<string>(() => {
  const data = activeRunResult.value
  return data === null ? '' : JSON.stringify(data, null, 2)
})

async function copyResponseJson(): Promise<void> {
  if (responseJson.value === '') return
  try {
    await navigator.clipboard.writeText(responseJson.value)
    ElMessage.success('已复制完整响应 JSON')
  } catch {
    ElMessage.error('浏览器没有授予剪贴板权限，未能复制')
  }
}

const researchTraceCopied = ref(false)
async function copyResearchTraceId(traceId: string): Promise<void> {
  if (!traceId) return
  try {
    await navigator.clipboard.writeText(traceId)
    researchTraceCopied.value = true
    ElMessage.success('已复制 trace_id')
    setTimeout(() => {
      researchTraceCopied.value = false
    }, 1500)
  } catch {
    ElMessage.error('浏览器没有授予剪贴板权限，未能复制')
  }
}

function shortTrace(traceId: string): string {
  return traceId.length > 12 ? `${traceId.slice(0, 8)}…${traceId.slice(-4)}` : traceId
}

const expandedChunks = ref<Set<string>>(new Set())
const expandAll = ref<'open' | 'closed' | null>(null)
const expandSerial = ref(0)

function expandTree(open: boolean): void {
  expandAll.value = open ? 'open' : 'closed'
  expandSerial.value += 1
}

function toggleChunkFields(chunkId: string): void {
  const next = new Set(expandedChunks.value)
  if (next.has(chunkId)) next.delete(chunkId)
  else next.add(chunkId)
  expandedChunks.value = next
}

const emptyCopy = computed(() =>
  result.value !== null && result.value.retrieved_chunks.length === 0
    ? describeEmptyReason(emptyReason.value)
    : null,
)

// —— ④ 六段耗时（切换至耗时标签时自动拉取） ——

const logIdInput = ref('')
const waterfall = ref<RetrievalWaterfall | null>(null)
const waterfallError = ref<string | null>(null)
const lastLoadedWaterfallLogId = ref<string | null>(null)
const trimmedLogId = computed(() => logIdInput.value.trim())

const { mutate: requestWaterfall, isPending: waterfallLoading } = useMutation({
  mutationFn: (logId: string) => fetchWaterfall(logId),
  onMutate: () => {
    waterfallError.value = null
  },
  onSuccess: (data, logId) => {
    waterfall.value = data
    lastLoadedWaterfallLogId.value = logId
  },
  onError: (error) => {
    waterfall.value = null
    waterfallError.value = errorText(error)
  },
})

function loadWaterfall(): void {
  if (waterfallLoading.value) return
  const target = ratingLogId.value ?? trimmedLogId.value
  if (target === '') return
  requestWaterfall(target)
}

// —— ⑤ 评分（支持全部 4 种能力，含受控 Research） ——

const ratingScore = ref(0)
const hoverRating = ref(0)
const ratingComment = ref('')
const ratingLogId = ref<string | null>(null)
const ratingError = ref<string | null>(null)
const ratingSaved = ref<number | null>(null)
const ratingResolving = ref(false)
const ratingSubmitting = ref(false)

const currentTraceId = computed(
  () => researchResult.value?.metadata.trace_id ?? result.value?.metadata.trace_id ?? null,
)

const ratingDisabledCopy = computed(() => {
  if (activeRunResult.value === null) return '先发一次检索，再给这次结果打分。'
  if (currentTraceId.value === null) return '这次响应没有 trace_id，无法定位到那一次检索。'
  if (ratingResolving.value) return '正在定位这次检索…'
  if (ratingLogId.value === null) return '这次检索记录不存在或不属于当前账号，不能打分。'
  return ''
})

watch(
  [inspectorTab, ratingLogId],
  ([tab, logId]) => {
    if (tab !== 'waterfall' || logId === null || waterfallLoading.value) return
    if (lastLoadedWaterfallLogId.value === logId) return
    requestWaterfall(logId)
  },
)

async function prepareRating(traceId: string): Promise<void> {
  ratingResolving.value = true
  ratingLogId.value = null
  ratingError.value = null
  ratingSaved.value = null
  ratingScore.value = 0
  hoverRating.value = 0
  ratingComment.value = ''
  try {
    const lookup = await resolveLogId(traceId)
    if (currentTraceId.value === traceId) {
      ratingLogId.value = lookup.log_id
    }
  } catch (error) {
    if (currentTraceId.value === traceId) {
      ratingError.value = errorText(error)
    }
  } finally {
    ratingResolving.value = false
  }
}

async function sendRating(): Promise<void> {
  const logId = ratingLogId.value
  const traceId = currentTraceId.value
  if (logId === null || traceId === null || ratingSubmitting.value) return
  if (!isValidScore(ratingScore.value)) {
    ratingError.value = feedbackErrorCopy(20022) || '分数需在 1~5 之间'
    return
  }
  ratingSubmitting.value = true
  ratingError.value = null
  try {
    const saved = await submitFeedback({
      log_id: logId,
      trace_id: traceId,
      score: ratingScore.value,
      comment: ratingComment.value.trim() || undefined,
    })
    ratingSaved.value = saved.score
  } catch (error) {
    ratingError.value =
      error instanceof ApiError
        ? feedbackErrorCopy(error.code) || errorText(error)
        : errorText(error)
  } finally {
    ratingSubmitting.value = false
  }
}

const activeStarLevel = computed(() => hoverRating.value || ratingScore.value)
</script>

<template>
  <section class="space-y-4">
    <!-- 极简顶栏：统一标题 + 开发模式紧凑胶囊 + API Key 状态胶囊 -->
    <PageHeader title="检索调试台">
      <template #badge>
        <span
          v-if="authDisabled"
          data-testid="dev-auth-pill"
          class="inline-flex items-center gap-1 rounded-pill border border-indexing-border bg-indexing-bg px-2.5 py-0.5 text-xs font-medium text-indexing"
        >
          <span>开发模式</span>
          <InfoHint
            text="当前是开发身份模式（AUTH_ENABLED=false）：填任何值都能看到全部知识库，检索不按白名单或额度过滤。开启鉴权请将 AUTH_ENABLED 设为 true 并重启 API。"
            label="开发模式说明"
            placement="bottom"
          />
        </span>
      </template>

      <template #actions>
        <el-popover
          v-model:visible="keyPopoverOpen"
          placement="bottom-end"
          :width="360"
          trigger="click"
          :teleported="true"
        >
          <template #reference>
            <button
              type="button"
              data-testid="api-key-pill"
              class="pressable inline-flex h-8 items-center gap-1.5 rounded-pill border px-3 text-xs font-medium transition-colors duration-150"
              :class="
                keyApplyError !== ''
                  ? 'border-fail-border bg-fail-bg text-fail'
                  : keyVerified
                    ? 'border-line bg-surface text-ink hover:border-line-strong'
                    : 'border-accent/40 bg-accent-soft text-accent hover:border-accent'
              "
            >
              <svg class="h-3.5 w-3.5 shrink-0" viewBox="0 0 16 16" fill="none" aria-hidden="true">
                <circle cx="5.5" cy="8" r="3" stroke="currentColor" stroke-width="1.35" />
                <path
                  d="M8.5 8H14.5M12 8V10.2M14 8V9.6"
                  stroke="currentColor"
                  stroke-width="1.35"
                  stroke-linecap="round"
                />
              </svg>

              <template v-if="keyVerifying">
                <span>验证 Key…</span>
              </template>
              <template v-else-if="keyApplyError !== ''">
                <span>Key 无效</span>
                <span class="opacity-65">▾</span>
              </template>
              <template v-else-if="keyVerified">
                <span class="font-mono text-[11.5px]">{{ maskedAppliedKey }}</span>
                <span class="h-1.5 w-1.5 rounded-full bg-ok" aria-hidden="true" />
                <span class="text-ok">有效</span>
                <span class="text-faint">▾</span>
              </template>
              <template v-else>
                <span>配置 API Key</span>
                <span class="opacity-70">▾</span>
              </template>
            </button>
          </template>

          <div class="space-y-3">
            <div class="flex items-center justify-between gap-2">
              <span class="text-xs font-semibold text-ink">数据面 API Key</span>
              <button
                type="button"
                class="pressable text-xs text-accent transition-colors duration-150 hover:underline"
                @click="goToKeysPage"
              >
                去 API Key 页获取
              </button>
            </div>

            <el-input
              v-model="keyInput"
              type="password"
              show-password
              autocomplete="off"
              spellcheck="false"
              placeholder="粘贴 API Key（rc_live_…）"
              class="font-mono"
              @keyup.enter="applyKey()"
            />

            <p v-if="keyApplyError !== ''" role="alert" class="text-xs leading-relaxed text-fail">
              {{ keyApplyError }}
            </p>

            <div class="flex items-center justify-between gap-2 pt-0.5">
              <el-button
                v-if="keyApplied || keyInput.trim() !== ''"
                size="small"
                data-testid="clear-key-btn"
                @click="clearAppliedKey"
              >
                清除
              </el-button>
              <span v-else />
              <el-button
                size="small"
                type="primary"
                data-testid="apply-key-btn"
                :loading="keyVerifying"
                @click="applyKey()"
              >
                应用
              </el-button>
            </div>
          </div>
        </el-popover>
      </template>
    </PageHeader>

    <!-- ① 一体化命令工作台 -->
    <div class="card overflow-hidden">
      <div
        class="flex flex-wrap items-center justify-between gap-2.5 border-b border-line/65 bg-surface-muted/45 px-4 py-2.5"
      >
        <div class="flex flex-wrap items-center gap-2.5">
          <!-- 知识库胶囊选择器 -->
          <button
            type="button"
            data-testid="kb-picker-trigger"
            :disabled="pickerDisabled"
            class="pressable inline-flex h-8 items-center gap-1.5 rounded-pill border px-3 text-xs font-medium transition-colors duration-150 disabled:cursor-not-allowed disabled:opacity-50"
            :class="
              store.selectedCount > 0
                ? 'border-accent/35 bg-accent-soft/75 text-accent'
                : 'border-line bg-surface text-ink hover:border-line-strong'
            "
            @click="openKbDialog"
          >
            <svg class="h-3.5 w-3.5 shrink-0" viewBox="0 0 16 16" fill="none" aria-hidden="true">
              <path
                d="M2.5 4.2C2.5 3.26 4.96 2.5 8 2.5C11.04 2.5 13.5 3.26 13.5 4.2V11.8C13.5 12.74 11.04 13.5 8 13.5C4.96 13.5 2.5 12.74 2.5 11.8V4.2Z"
                stroke="currentColor"
                stroke-width="1.3"
              />
              <path
                d="M2.5 4.2C2.5 5.14 4.96 5.9 8 5.9C11.04 5.9 13.5 5.14 13.5 4.2M2.5 8C2.5 8.94 4.96 9.7 8 9.7C11.04 9.7 13.5 8.94 13.5 8"
                stroke="currentColor"
                stroke-width="1.2"
              />
            </svg>
            <span class="tabular-nums">
              {{ store.selectedCount > 0 ? selectedKbSummary(store.selectedCount) : '选择知识库' }}
            </span>
            <span class="opacity-65">▾</span>
          </button>

          <span class="hidden h-4 w-px bg-line sm:inline-block" aria-hidden="true" />

          <!-- 四模式 Apple 风格分段控件 -->
          <div
            role="radiogroup"
            aria-label="检索能力"
            class="inline-flex items-center gap-0.5 rounded-small border border-line/80 bg-surface-sunken p-0.5 text-xs"
          >
            <el-tooltip
              v-for="option in CAPABILITY_OPTIONS"
              :key="option.key"
              :content="option.hint"
              placement="top"
              :show-after="200"
            >
              <button
                type="button"
                role="radio"
                :aria-checked="runCapability === option.key"
                :data-testid="`mode-${option.key}`"
                class="pressable rounded-[6px] px-3 py-1 font-medium transition-colors duration-150"
                :class="
                  runCapability === option.key
                    ? 'bg-surface text-ink shadow-sm'
                    : 'text-muted hover:text-ink'
                "
                @click="runCapability = option.key"
              >
                {{ option.label }}
              </button>
            </el-tooltip>
          </div>
        </div>

        <!-- 轻量内联就绪提示（无啰嗦整句） -->
        <div class="flex items-center gap-2 text-xs">
          <button
            v-if="keyApplyError !== ''"
            type="button"
            class="pressable rounded-pill border border-fail-border bg-fail-bg px-2.5 py-0.5 font-medium text-fail"
            @click="keyPopoverOpen = true"
          >
            Key 校验失败 · 查看
          </button>
          <button
            v-else-if="!keyApplied"
            type="button"
            class="pressable text-muted transition-colors duration-150 hover:text-accent"
            @click="keyPopoverOpen = true"
          >
            先配置 API Key
          </button>
          <span v-else-if="keyVerifying" class="text-faint">正在验证 Key…</span>
          <button
            v-else-if="store.selectedCount === 0"
            type="button"
            class="pressable text-muted transition-colors duration-150 hover:text-accent"
            @click="openKbDialog"
          >
            {{ selectedKbSummary(store.selectedCount) }} · 点击选库
          </button>

          <!-- 本地检索历史（最多 10 条，localStorage 持久化） -->
          <el-popover
            v-model:visible="historyPopoverOpen"
            placement="bottom-end"
            :width="390"
            trigger="click"
            :teleported="true"
          >
            <template #reference>
              <button
                type="button"
                data-testid="retrieve-history-trigger"
                class="pressable inline-flex h-8 items-center gap-1.5 rounded-pill border border-line bg-surface px-2.5 text-xs font-medium text-muted transition-colors duration-150 hover:border-line-strong hover:text-ink"
              >
                <svg class="h-3.5 w-3.5 shrink-0" viewBox="0 0 16 16" fill="none" aria-hidden="true">
                  <circle cx="8" cy="8" r="5.5" stroke="currentColor" stroke-width="1.3" />
                  <path
                    d="M8 5V8.2L10.2 9.5"
                    stroke="currentColor"
                    stroke-width="1.3"
                    stroke-linecap="round"
                    stroke-linejoin="round"
                  />
                </svg>
                <span class="tabular-nums">
                  历史{{ recentHistory.length > 0 ? ` (${recentHistory.length})` : '' }}
                </span>
              </button>
            </template>

            <div class="space-y-2.5">
              <div class="flex items-center justify-between gap-2 border-b border-line/70 pb-2">
                <span class="text-xs font-semibold text-ink">
                  最近检索（最多 {{ RETRIEVE_HISTORY_LIMIT }} 条）
                </span>
                <button
                  v-if="recentHistory.length > 0"
                  type="button"
                  data-testid="retrieve-history-clear"
                  class="pressable text-[11px] text-faint transition-colors hover:text-fail"
                  @click="clearAllHistory"
                >
                  清空
                </button>
              </div>

              <div
                v-if="recentHistory.length === 0"
                data-testid="retrieve-history-empty"
                class="py-6 text-center text-xs text-faint"
              >
                暂无检索历史，提交检索后会自动保存在本地浏览器。
              </div>

              <div v-else class="max-h-80 space-y-1.5 overflow-y-auto pr-0.5">
                <div
                  v-for="item in recentHistory"
                  :key="item.id"
                  data-testid="retrieve-history-item"
                  role="button"
                  tabindex="0"
                  class="group flex cursor-pointer items-start justify-between gap-2 rounded-small border px-2.5 py-2 transition-colors hover:border-accent/40 hover:bg-accent-soft/35"
                  :class="
                    activeHistoryId === item.id
                      ? 'border-accent/50 bg-accent-soft/45'
                      : 'border-line/60 bg-surface-muted/40'
                  "
                  @click="applyHistoryEntry(item)"
                  @keydown.enter.prevent="applyHistoryEntry(item)"
                >
                  <div class="min-w-0 flex-1 space-y-1">
                    <div class="flex items-center gap-1.5 text-[11px] text-faint">
                      <span class="rounded-pill border border-line bg-surface px-1.5 py-0.5 font-medium text-ink">
                        {{ capabilityLabel(item.capability) }}
                      </span>
                      <span class="tabular-nums">{{ formatHistoryTime(item.at) }}</span>
                      <span v-if="item.hitCount !== null" class="tabular-nums">
                        · {{ item.hitCount }} 条
                      </span>
                    </div>
                    <p class="line-clamp-2 text-xs leading-snug text-ink">
                      {{ item.query }}
                    </p>
                    <p v-if="item.kbNames.length > 0" class="truncate text-[11px] text-faint">
                      {{ item.kbNames.join('、') }}
                    </p>
                  </div>
                  <button
                    type="button"
                    aria-label="删除此条历史"
                    data-testid="retrieve-history-delete"
                    class="pressable mt-0.5 shrink-0 rounded p-0.5 text-faint opacity-70 transition-colors hover:text-fail group-hover:opacity-100"
                    @click.stop="deleteHistoryEntry(item.id)"
                  >
                    ×
                  </button>
                </div>
              </div>
            </div>
          </el-popover>
        </div>
      </div>

      <form class="px-4 py-3" @submit.prevent="submitRetrieve">
        <div class="flex flex-col gap-3 sm:flex-row sm:items-end">
          <el-input
            v-model="queryText"
            data-testid="query-input"
            type="textarea"
            :autosize="{ minRows: 1, maxRows: 4 }"
            maxlength="2000"
            resize="none"
            placeholder="输入要检索的问题…"
            class="command-textarea flex-1"
            @keydown.meta.enter.prevent="submitRetrieve"
            @keydown.ctrl.enter.prevent="submitRetrieve"
          />

          <div class="flex shrink-0 items-center justify-end gap-2.5">
            <span
              v-if="queryText.length > 0"
              class="text-[11px] tabular-nums text-faint"
            >
              {{ queryText.length }}/2000
            </span>

            <el-button
              data-testid="submit-retrieve"
              type="primary"
              native-type="submit"
              :disabled="blockReason !== '' || running"
              :loading="running"
              :title="blockReason || undefined"
            >
              <span>检索</span>
              <kbd
                class="ml-1.5 inline-flex items-center rounded border border-white/25 bg-white/15 px-1.5 py-0.5 font-mono text-[10.5px] leading-none"
              >
                {{ shortcutLabel }}
              </kbd>
            </el-button>
          </div>
        </div>
      </form>
    </div>

    <!-- 选择知识库弹窗 -->
    <el-dialog
      v-model="configDialogOpen"
      append-to-body
      title="选择知识库"
      width="820px"
    >
      <div class="space-y-4 text-sm">
        <div class="flex flex-wrap items-baseline justify-between gap-2">
          <span class="text-xs font-semibold text-ink">要查的知识库</span>
          <span class="text-xs tabular-nums text-muted">
            已选 {{ dialogSelection.length }} / 共 {{ kbs.length }}
          </span>
        </div>
        <p v-if="!keyApplied" class="text-xs text-muted">请先在顶栏配置 API Key</p>
        <p v-else-if="treePending" class="text-xs text-muted">
          正在问服务端：这把 Key 能查哪些库…
        </p>
        <div v-else-if="keyApplyError !== ''" role="alert" class="callout callout--fail text-xs">
          {{ keyApplyError }}
        </div>
        <div
          v-else-if="kbs.length === 0"
          class="rounded-control border border-line bg-surface-muted px-3 py-3 text-xs text-muted"
        >
          这把 Key 目前查不到任何库。
          <RouterLink to="/keys" class="text-accent underline">去 Key 管理页调整</RouterLink>
        </div>
        <el-checkbox-group
          v-else
          class="grid gap-2 sm:grid-cols-2"
          :model-value="dialogSelection"
          @update:model-value="onSelectionChange"
        >
          <template v-for="kb in kbs" :key="kb.kb_id">
            <el-checkbox
              :value="kb.kb_id"
              class="kb-option !mr-0"
              :class="{ 'kb-option--on': dialogSelection.includes(kb.kb_id) }"
            >
              <span class="flex flex-col leading-tight">
                <span class="text-[13px] font-medium text-ink">{{ kb.name }}</span>
                <span class="mt-0.5 font-mono text-xs text-faint">{{ kb.kb_id }}</span>
              </span>
            </el-checkbox>
          </template>
        </el-checkbox-group>

        <div
          v-if="treeLoaded && unpickableSelected.length > 0"
          class="callout callout--warn text-xs"
        >
          <p class="m-0">以下已选库不在这把 Key 的可用范围内：</p>
          <p class="mt-1 font-mono text-ink">{{ unpickableSelected.join('、') }}</p>
          <el-button class="mt-2" size="small" @click="dropUnpickable">移除这些选择</el-button>
        </div>
      </div>

      <template #footer>
        <div class="flex justify-end gap-2">
          <el-button @click="configDialogOpen = false">取消</el-button>
          <el-button type="primary" @click="confirmKbDialog">确定</el-button>
        </div>
      </template>
    </el-dialog>

    <!-- ② 双栏工作区：左主区（召回结果 / 对比面板 / 数据面接口），右 360px 可折叠吸顶检视器 -->
    <div
      class="grid items-start gap-5"
      :class="inspectorOpen ? 'lg:grid-cols-[minmax(0,1fr)_360px]' : 'grid-cols-1'"
    >
      <!-- 左栏 -->
      <el-card shadow="never" class="min-w-0">
        <template #header>
          <div class="flex flex-wrap items-center justify-between gap-2">
            <div
              role="tablist"
              aria-label="主工作区视图"
              class="inline-flex flex-wrap items-center gap-0.5 rounded-small border border-line/80 bg-surface-sunken p-0.5 text-xs"
            >
              <button
                type="button"
                role="tab"
                data-testid="tab-results"
                :aria-selected="mainTab === 'results'"
                class="pressable rounded-[6px] px-2.5 py-1 font-medium transition-colors duration-150"
                :class="
                  mainTab === 'results'
                    ? 'bg-surface text-ink shadow-sm'
                    : 'text-muted hover:text-ink'
                "
                @click="mainTab = 'results'"
              >
                召回结果
                <span v-if="activeRunResult !== null" class="ml-1 tabular-nums text-accent">
                  ({{ chunks.length }})
                </span>
              </button>
              <button
                type="button"
                role="tab"
                data-testid="tab-compare"
                :aria-selected="mainTab === 'compare'"
                class="pressable rounded-[6px] px-2.5 py-1 font-medium transition-colors duration-150"
                :class="
                  mainTab === 'compare'
                    ? 'bg-surface text-ink shadow-sm'
                    : 'text-muted hover:text-ink'
                "
                @click="mainTab = 'compare'"
              >
                对比
                <span class="ml-1 tabular-nums text-faint">({{ history.length }})</span>
              </button>
              <button
                type="button"
                role="tab"
                data-testid="tab-endpoints"
                :aria-selected="mainTab === 'endpoints'"
                class="pressable rounded-[6px] px-2.5 py-1 font-medium transition-colors duration-150"
                :class="
                  mainTab === 'endpoints'
                    ? 'bg-surface text-ink shadow-sm'
                    : 'text-muted hover:text-ink'
                "
                @click="mainTab = 'endpoints'"
              >
                接口调试
                <span class="ml-1 tabular-nums text-faint">({{ DATA_PLANE_ENDPOINTS.length }})</span>
              </button>
            </div>

            <div class="flex items-center gap-2">
              <span
                v-if="mainTab === 'results' && activeRunResult !== null"
                class="text-xs tabular-nums text-muted"
              >
                共 {{ chunks.length }} 条
              </span>
              <span v-else-if="mainTab === 'endpoints'" class="chip text-[11px]">
                只读 {{ trialableCount }} 条可试
              </span>

              <button
                v-if="!inspectorOpen"
                type="button"
                data-testid="expand-inspector"
                class="pressable inline-flex items-center gap-1 rounded-small border border-line bg-surface px-2.5 py-1 text-xs font-medium text-muted transition-colors duration-150 hover:border-line-strong hover:text-ink"
                @click="inspectorOpen = true"
              >
                <svg class="h-3.5 w-3.5" viewBox="0 0 16 16" fill="none" aria-hidden="true">
                  <rect x="2" y="2.5" width="12" height="11" rx="2" stroke="currentColor" stroke-width="1.3" />
                  <path d="M10 2.5V13.5" stroke="currentColor" stroke-width="1.3" />
                </svg>
                <span>检视器</span>
              </button>
            </div>
          </div>
        </template>

        <!-- 左 Tab 1：召回结果 -->
        <div v-if="mainTab === 'results'" ref="resultsRootRef">
          <p v-if="running" class="py-10 text-center text-sm text-muted">正在检索…</p>

          <div v-else-if="runError !== null" role="alert" class="callout callout--fail">
            <p class="m-0 text-sm">{{ runError.message }}</p>
            <p v-if="runError.limitHint" class="mt-1 text-xs">
              本次库数或能力超出限制，可减少勾选知识库或前往 Key 管理页调整策略。
            </p>
          </div>

          <p v-else-if="activeRunResult === null" class="py-12 text-center text-sm text-faint">
            选择知识库并输入问题，按 {{ shortcutLabel }} 开始调试。
          </p>

          <template v-else>
            <!-- rewrite 专属：1 行查询优化对比条 -->
            <div
              v-if="rewriteSummary !== null"
              data-testid="rewrite-diff-strip"
              class="mb-3.5 flex flex-wrap items-center gap-2 rounded-control border border-line/80 bg-surface-muted/75 px-3 py-2 text-xs"
            >
              <template v-if="rewriteSummary.kept">
                <span
                  class="shrink-0 rounded-pill border border-ok-border bg-ok-bg px-2 py-0.5 text-[11px] font-medium text-ok"
                >
                  保持原句
                </span>
                <span class="min-w-0 break-words text-muted">{{ rewriteSummary.originalQuery }}</span>
              </template>
              <template v-else>
                <span
                  class="shrink-0 rounded-pill border border-accent/30 bg-accent-soft px-2 py-0.5 text-[11px] font-medium text-accent"
                >
                  已改写
                </span>
                <span
                  v-if="rewriteSummary.action === 'denoise'"
                  class="shrink-0 rounded-pill border border-line bg-surface px-1.5 py-0.5 text-[10.5px] text-muted"
                >
                  去噪
                </span>
                <span class="min-w-0 break-words text-muted">{{ rewriteSummary.originalQuery }}</span>
                <span class="shrink-0 text-faint" aria-hidden="true">→</span>
                <span class="min-w-0 break-words font-medium text-ink">
                  {{ rewriteSummary.rewrittenQuery }}
                </span>
              </template>
            </div>

            <!-- research 专属：综合回答卡片（[E#] 悬停预览 / 点击定位 + 缺口要点解析） -->
            <ResearchResultCard
              v-if="researchResult !== null"
              :data="researchResult"
              :active-evidence-id="highlightedEvidenceId"
              @select-evidence="scrollToEvidence"
              @hover-evidence="hoveredEvidenceId = $event"
            />

            <!-- 诚实空提示 -->
            <div
              v-else-if="emptyCopy !== null"
              class="rounded-control border border-line bg-surface-muted px-4 py-3"
            >
              <p class="text-sm font-semibold text-ink">{{ emptyCopy.title }}</p>
              <p class="mt-1 text-sm text-muted">{{ emptyCopy.hint }}</p>
              <p class="mt-2 text-xs text-faint">
                metadata.retrieval.empty_reason =
                <code class="mono-tag">{{ emptyReason ?? '—' }}</code>
              </p>
            </div>

            <!-- decompose 专属双视图（空结果时不隐藏） -->
            <DecomposeResultView
              v-if="decomposeResult !== null"
              :class="{ 'mt-4': emptyCopy !== null }"
              :data="decomposeResult"
            />

            <!-- 召回切片 / Research 证据列表（带 E1..En 角标） -->
            <ul
              v-else-if="chunks.length > 0"
              class="divide-y divide-line/70"
            >
              <RetrievedChunkCard
                v-for="(chunk, index) in chunks"
                :key="chunk.chunk_id"
                :chunk="chunk"
                :index="index"
                :expanded="expandedChunks.has(chunk.chunk_id)"
                :evidence-id="researchResult !== null ? `E${index + 1}` : null"
                :highlighted="researchResult !== null && highlightedEvidenceId === `E${index + 1}`"
                @toggle-fields="toggleChunkFields(chunk.chunk_id)"
              />
            </ul>
          </template>
        </div>

        <!-- 左 Tab 2：对比面板（无多余嵌套卡片） -->
        <div v-else-if="mainTab === 'compare'">
          <ComparePanel
            v-if="history.length > 0"
            :history="history"
            :pinned-seq="pinnedSeq"
            @pin="pinBase"
            @unpin="unpinBase"
          />
          <p v-else class="py-10 text-center text-sm text-faint">
            暂无对比记录：运行任意检索能力后自动记录最近 5 次结果用于并排对比。
          </p>
        </div>

        <!-- 左 Tab 3：数据面接口 -->
        <DataPlanePanel v-else :kb-id="firstSelectedKbId" :has-key="keyApplied" />
      </el-card>

      <!-- 右栏：360px 吸顶可折叠检视器 -->
      <aside
        v-if="inspectorOpen"
        data-testid="right-inspector"
        class="card min-w-0 p-4 lg:sticky lg:top-[76px]"
      >
        <div class="flex items-center gap-2">
          <div
            role="tablist"
            aria-label="诊断检查器"
            class="grid flex-1 grid-cols-4 gap-0.5 rounded-small border border-line/80 bg-surface-sunken p-0.5 text-xs"
          >
            <button
              type="button"
              role="tab"
              :aria-selected="inspectorTab === 'summary'"
              class="pressable rounded-[6px] px-1.5 py-1.5 text-center font-medium transition-colors duration-150"
              :class="
                inspectorTab === 'summary'
                  ? 'bg-surface text-ink shadow-sm'
                  : 'text-muted hover:text-ink'
              "
              @click="inspectorTab = 'summary'"
            >
              摘要
            </button>
            <button
              type="button"
              role="tab"
              :aria-selected="inspectorTab === 'waterfall'"
              class="pressable rounded-[6px] px-1.5 py-1.5 text-center font-medium transition-colors duration-150"
              :class="
                inspectorTab === 'waterfall'
                  ? 'bg-surface text-ink shadow-sm'
                  : 'text-muted hover:text-ink'
              "
              @click="inspectorTab = 'waterfall'"
            >
              耗时
            </button>
            <button
              type="button"
              role="tab"
              :aria-selected="inspectorTab === 'raw'"
              class="pressable rounded-[6px] px-1.5 py-1.5 text-center font-medium transition-colors duration-150"
              :class="
                inspectorTab === 'raw'
                  ? 'bg-surface text-ink shadow-sm'
                  : 'text-muted hover:text-ink'
              "
              @click="inspectorTab = 'raw'"
            >
              JSON
            </button>
            <button
              type="button"
              role="tab"
              :aria-selected="inspectorTab === 'rating'"
              class="pressable rounded-[6px] px-1.5 py-1.5 text-center font-medium transition-colors duration-150"
              :class="
                inspectorTab === 'rating'
                  ? 'bg-surface text-ink shadow-sm'
                  : 'text-muted hover:text-ink'
              "
              @click="inspectorTab = 'rating'"
            >
              评分
            </button>
          </div>

          <button
            type="button"
            data-testid="toggle-inspector"
            aria-label="收起检视器"
            title="收起检视器"
            class="pressable inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-small border border-line/80 bg-surface text-muted transition-colors duration-150 hover:border-line-strong hover:text-ink"
            @click="inspectorOpen = false"
          >
            <svg class="h-3.5 w-3.5" viewBox="0 0 16 16" fill="none" aria-hidden="true">
              <path
                d="M6.5 4L10.5 8L6.5 12"
                stroke="currentColor"
                stroke-width="1.4"
                stroke-linecap="round"
                stroke-linejoin="round"
              />
              <path
                d="M12.5 3.5V12.5"
                stroke="currentColor"
                stroke-width="1.4"
                stroke-linecap="round"
              />
            </svg>
          </button>
        </div>

        <div class="mt-4">
          <!-- Inspector 1：运行摘要 -->
          <div v-if="inspectorTab === 'summary'">
            <RunSummary v-if="result !== null" :metadata="result.metadata" />

            <!-- Research 专属运行摘要（含 trace_id 复制与链路直达） -->
            <div v-else-if="researchResult !== null" class="space-y-3">
              <div
                v-if="researchResult.metadata.trace_id"
                class="flex items-center justify-between gap-2 rounded-control border border-line/80 bg-surface-muted/80 px-2.5 py-2 text-xs"
              >
                <div class="flex min-w-0 items-center gap-1.5">
                  <span class="shrink-0 text-muted">trace_id</span>
                  <code
                    class="truncate font-mono text-[11.5px] text-ink tabular-nums"
                    :title="researchResult.metadata.trace_id"
                  >
                    {{ shortTrace(researchResult.metadata.trace_id) }}
                  </code>
                </div>
                <div class="flex shrink-0 items-center gap-2">
                  <button
                    type="button"
                    data-testid="copy-trace-id"
                    class="pressable rounded-small border border-line bg-surface px-2 py-0.5 text-[11px] font-medium text-muted transition-colors duration-150 hover:border-line-strong hover:text-ink"
                    @click="copyResearchTraceId(researchResult.metadata.trace_id)"
                  >
                    {{ researchTraceCopied ? '已复制' : '复制' }}
                  </button>
                  <RouterLink
                    data-testid="trace-link"
                    :to="{ path: '/traces', query: { trace_id: researchResult.metadata.trace_id } }"
                    class="pressable inline-flex items-center gap-0.5 text-[11.5px] font-medium text-accent transition-colors duration-150 hover:underline"
                  >
                    链路 ↗
                  </RouterLink>
                </div>
              </div>

              <div
                v-if="researchResult.metadata.sub_search_degraded_reasons.length > 0"
                class="callout callout--warn text-xs"
              >
                子检索存在降级：{{ researchResult.metadata.sub_search_degraded_reasons.join('、') }}
              </div>

              <dl class="text-xs">
                <div class="flex items-baseline justify-between gap-2 border-b border-line/70 py-1.5">
                  <dt class="text-muted">停止原因 <code class="mono-tag text-[11px]">stop_reason</code></dt>
                  <dd class="font-mono text-ink">{{ researchResult.metadata.stop_reason }}</dd>
                </div>
                <div class="flex items-baseline justify-between gap-2 border-b border-line/70 py-1.5">
                  <dt class="text-muted">证据状态 <code class="mono-tag text-[11px]">evidence_state</code></dt>
                  <dd class="font-mono text-ink">{{ researchResult.metadata.evidence_state }}</dd>
                </div>
                <div class="flex items-baseline justify-between gap-2 border-b border-line/70 py-1.5">
                  <dt class="text-muted">子检索 / 补证轮数</dt>
                  <dd class="font-mono tabular-nums text-ink">
                    {{ researchResult.rounds.searches }} 次 / {{ researchResult.rounds.followup }} 轮
                  </dd>
                </div>
                <div class="flex items-baseline justify-between gap-2 border-b border-line/70 py-1.5">
                  <dt class="text-muted">材料 / 引用块</dt>
                  <dd class="font-mono tabular-nums text-ink">
                    {{ researchResult.materials.length }} 条 / {{ researchResult.citations.length }} 块
                  </dd>
                </div>
                <div
                  v-if="researchResult.metadata.tenant_policy"
                  class="flex items-baseline justify-between gap-2 py-1.5"
                >
                  <dt class="text-muted">套餐与模式</dt>
                  <dd class="font-mono tabular-nums text-ink">
                    {{ researchResult.metadata.tenant_policy.plan }} ·
                    {{ researchResult.metadata.tenant_policy.mode }} · top_k
                    {{ researchResult.metadata.tenant_policy.top_k }}
                  </dd>
                </div>
              </dl>
            </div>

            <p v-else class="py-6 text-center text-xs text-faint">
              运行一次检索后显示生效策略与元数据。
            </p>
          </div>

          <!-- Inspector 2：六段耗时 -->
          <div v-else-if="inspectorTab === 'waterfall'" class="space-y-3">
            <template v-if="ratingLogId !== null">
              <div class="flex flex-wrap items-center justify-between gap-2">
                <span class="text-xs text-muted">
                  记录 <code class="mono-tag">{{ ratingLogId.slice(0, 8) }}…</code>
                </span>
                <el-button size="small" :loading="waterfallLoading" @click="loadWaterfall">
                  刷新
                </el-button>
              </div>
            </template>
            <template v-else>
              <div class="flex items-center gap-2">
                <el-input
                  v-model="logIdInput"
                  size="small"
                  clearable
                  placeholder="输入 log_id 查询耗时瀑布"
                  @keyup.enter="loadWaterfall"
                />
                <el-button
                  size="small"
                  :loading="waterfallLoading"
                  :disabled="trimmedLogId === ''"
                  @click="loadWaterfall"
                >
                  查询
                </el-button>
              </div>
            </template>

            <p v-if="waterfallError !== null" role="alert" class="callout callout--fail text-xs">
              {{ waterfallError }}
            </p>
            <p v-else-if="waterfallLoading" class="py-6 text-center text-xs text-muted">
              正在读取六段耗时…
            </p>
            <StageWaterfall v-else-if="waterfall !== null" :data="waterfall" />
            <p v-else class="py-4 text-center text-xs text-faint">
              检索后自动加载六段耗时，或手动输入 log_id 查询。
            </p>
          </div>

          <!-- Inspector 3：原始 JSON -->
          <div v-else-if="inspectorTab === 'raw'">
            <template v-if="responseFields !== null">
              <div class="mb-2.5 flex flex-wrap items-center justify-end gap-3 text-xs">
                <button
                  type="button"
                  class="pressable text-muted transition-colors duration-150 hover:text-ink"
                  @click="expandTree(true)"
                >
                  全部展开
                </button>
                <button
                  type="button"
                  class="pressable text-muted transition-colors duration-150 hover:text-ink"
                  @click="expandTree(false)"
                >
                  全部收起
                </button>
                <button
                  type="button"
                  class="pressable font-medium text-accent transition-colors duration-150 hover:underline"
                  @click="copyResponseJson"
                >
                  复制 JSON
                </button>
              </div>
              <div class="max-h-[540px] overflow-auto rounded-control border border-line bg-surface-muted px-3 py-2.5 text-xs">
                <ResponseFields
                  :value="responseFields"
                  :default-open-depth="1"
                  :expand-all="expandAll"
                  :serial="expandSerial"
                />
              </div>
            </template>
            <p v-else class="py-6 text-center text-xs text-faint">
              运行一次检索后查看完整响应结构。
            </p>
          </div>

          <!-- Inspector 4：评分 -->
          <div v-else class="space-y-3">
            <p v-if="ratingDisabledCopy !== ''" class="py-4 text-center text-xs text-muted">
              {{ ratingDisabledCopy }}
            </p>
            <template v-else>
              <div>
                <p class="field-label mb-2">结果评分（1–5 星）</p>
                <div
                  class="flex flex-wrap items-center gap-1"
                  @mouseleave="hoverRating = 0"
                >
                  <button
                    v-for="score in [1, 2, 3, 4, 5]"
                    :key="score"
                    type="button"
                    class="pressable inline-flex h-8 w-8 items-center justify-center rounded-small border text-base leading-none transition-colors duration-150"
                    :class="
                      score <= activeStarLevel
                        ? 'border-star/50 bg-indexing-bg text-star'
                        : 'border-line bg-surface-muted text-faint hover:text-star'
                    "
                    :aria-label="`打 ${score} 分`"
                    :aria-pressed="ratingScore === score"
                    @mouseenter="hoverRating = score"
                    @click="ratingScore = score"
                  >
                    {{ score <= activeStarLevel ? '★' : '☆' }}
                  </button>
                  <span class="ml-2 text-xs font-medium tabular-nums text-muted">
                    {{ activeStarLevel === 0 ? '未评分' : `${activeStarLevel} / 5 分` }}
                  </span>
                </div>
              </div>

              <el-input
                v-model="ratingComment"
                type="textarea"
                :rows="2"
                maxlength="512"
                show-word-limit
                placeholder="补充备注（可选）"
              />

              <div class="flex flex-wrap items-center gap-2">
                <el-button
                  size="small"
                  type="primary"
                  :disabled="ratingScore === 0 || ratingSubmitting"
                  :loading="ratingSubmitting"
                  @click="sendRating"
                >
                  提交评分
                </el-button>
                <span v-if="ratingSaved !== null" class="text-xs font-medium text-ok">
                  已评 {{ ratingSaved }} 分
                </span>
              </div>

              <p v-if="ratingError !== null" role="alert" class="callout callout--fail text-xs">
                {{ ratingError }}
              </p>
            </template>
          </div>
        </div>
      </aside>
    </div>
  </section>
</template>

<style scoped>
.command-textarea :deep(.el-textarea__inner) {
  border-radius: var(--r-control);
  box-shadow: inset 0 0 0 1px rgb(var(--c-line) / 0.75);
  background-color: rgb(var(--c-surface-muted) / 0.65);
  padding: 9px 12px;
  font-size: 13.5px;
  line-height: 1.55;
  color: rgb(var(--c-ink));
}

.command-textarea :deep(.el-textarea__inner:focus) {
  box-shadow: inset 0 0 0 1.5px rgb(var(--c-accent));
  background-color: rgb(var(--c-surface));
}
</style>
