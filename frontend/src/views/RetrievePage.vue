<script setup lang="ts">
/**
 * 检索调试台：应用 Key → 勾库 → 选能力提问 → 双栏 IDE 工作区（左：结果 / 对比 / 接口，右：摘要 / 瀑布 / JSON / 评分）。
 *
 * 工程边界：
 * 1. 请求体只有 `kb_ids` + `query`；
 * 2. 运行摘要只读响应 `metadata`；
 * 3. 本页不拉 `GET /console/keys`，身份以主面板常驻 Key 输入框 + 服务端 `GET /api/v1/knowledge-bases` 为准。
 */
import { useMutation, useQuery } from '@tanstack/vue-query'
import { ElMessage } from 'element-plus'
import { computed, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import ComparePanel from '../components/ComparePanel.vue'
import DataPlanePanel from '../components/DataPlanePanel.vue'
import DecomposeResultView from '../components/DecomposeResultView.vue'
import PageHeader from '../components/PageHeader.vue'
import ResponseFields from '../components/ResponseFields.vue'
import RetrievedChunkCard from '../components/RetrievedChunkCard.vue'
import RunSummary from '../components/RunSummary.vue'
import StageWaterfall from '../components/StageWaterfall.vue'
import { readRetrieveApiKey, writeRetrieveApiKey } from '../lib/apiKeySession'
import { keyIdOf } from '../lib/apiKey'
import { ApiError } from '../lib/envelope'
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
import { pushHistory, type CompareHistoryEntry } from '../utils/retrieveCompare'
import { selectedKbSummary } from '../utils/retrieveSelection'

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

// —— ① 应用 Key 与检索范围 ——

const initialStoredKey = readRetrieveApiKey()
const keyInput = ref(initialStoredKey ?? '')
const keyApplied = ref(false)
const lastAppliedValue = ref<string | null>(null)
const applySerial = ref(0)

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

  if (options.silent !== true && (changed || hadSelection)) {
    ElMessage.info('Key 已更换，请重新选库')
  }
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

// —— ② 能力选择与提问 ——

type Capability = 'retrieve' | 'rewrite' | 'decompose' | 'research'

interface CapabilityOption {
  key: Capability
  label: string
  hint: string
}

const CAPABILITY_OPTIONS: readonly CapabilityOption[] = [
  { key: 'retrieve', label: '检索', hint: '原句直查，零模型调用' },
  { key: 'rewrite', label: '改写后检索', hint: '一次改写，原句与改写句并池' },
  { key: 'decompose', label: '分解后检索', hint: '拆子问题，各查一次再合并' },
  { key: 'research', label: '研究模式', hint: '多轮补证 + 引用块，最贵' },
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
  if (!keyApplied.value) return '还没应用 Key —— 在上面粘贴 API Key 后点「应用」'
  if (keyVerifying.value) return '正在验证这把 Key 能查哪些库…'
  if (keyApplyError.value !== '') return 'Key 不可用 —— 看输入框下面那句报错'
  if (store.selectedCount === 0) return '还没选库 —— 点「选择知识库」勾选至少一个知识库'
  if (trimmedQuery.value === '') return '先写要检索的问题（全空白不算问题）'
  return ''
})

// —— ③ 工作区 Tab 状态与结果 ——

type MainTab = 'results' | 'compare' | 'endpoints'
type InspectorTab = 'summary' | 'waterfall' | 'raw' | 'rating'

const mainTab = ref<MainTab>('results')
const inspectorTab = ref<InspectorTab>('summary')

const result = ref<RetrieveData | null>(null)
const decomposeResult = ref<DecomposeData | null>(null)
const researchResult = ref<ResearchData | null>(null)
const runError = ref<{ message: string; limitHint: boolean } | null>(null)

/** 统一判据：覆盖直查、改写、分解与受控 Research 四种能力，修复 Research 下评分与条数丢失。 */
const activeRunResult = computed(() => researchResult.value ?? decomposeResult.value ?? result.value)

const history = ref<CompareHistoryEntry[]>([])
const pinnedSeq = ref<number | null>(null)
let nextSeq = 1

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
    mainTab.value = 'results'
  },
  onSuccess: (data, vars) => {
    lastCapability.value = vars.capability
    result.value = null
    decomposeResult.value = null
    researchResult.value = null
    expandedChunks.value = new Set()

    if (vars.capability === 'research') {
      const researchData = data as ResearchData
      researchResult.value = researchData
      void prepareRating(researchData.metadata.trace_id)
      return
    }

    if (vars.capability === 'decompose') {
      const decomposeData = data as DecomposeData
      decomposeResult.value = decomposeData
    }

    const retrieveData = data as RetrieveData
    result.value = retrieveData
    const seq = nextSeq
    nextSeq += 1
    history.value = pushHistory(history.value, {
      seq,
      at: new Date().toISOString(),
      data: retrieveData,
    })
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
    ElMessage.success('已复制完整响应的 JSON')
  } catch {
    ElMessage.error('浏览器没有授予剪贴板权限，没能复制')
  }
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

// —— ④ 六段耗时（切换至瀑布流标签时自动拉取） ——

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

// 切换到「六段耗时」且已有本次检索 log_id 时自动拉取一次。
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
  <section class="space-y-5">
    <PageHeader
      title="调试台"
      subtitle="粘贴数据面 API Key，实测四种检索能力并查看运行摘要、六段耗时与原始响应"
    />

    <!-- ① 顶部紧凑会话条 + 提问编排区 -->
    <el-card shadow="never">
      <div
        v-if="authDisabled"
        class="callout callout--warn mb-4 flex flex-wrap items-center gap-2 text-xs"
      >
        <span>
          当前是开发身份模式：这里填任何值都能看到全部知识库，检索不会按它的白名单或额度过滤。
        </span>
        <el-tooltip
          content="把 AUTH_ENABLED 设为 true 并重启 API，控制台签发的 Key 才会生效"
          placement="top"
          :show-after="200"
        >
          <span class="cursor-help underline decoration-dotted underline-offset-2">怎么改</span>
        </el-tooltip>
      </div>

      <!-- 紧凑会话条：Key + 选库 -->
      <div class="flex flex-wrap items-center gap-2">
        <el-input
          v-model="keyInput"
          type="password"
          show-password
          autocomplete="off"
          spellcheck="false"
          placeholder="粘贴 API Key（rc_live_…）"
          class="w-full max-w-sm font-mono"
          @keyup.enter="applyKey()"
        />
        <el-button :loading="keyVerifying" @click="applyKey()">应用</el-button>
        <span
          v-if="keyVerified"
          class="inline-flex items-center rounded-pill border border-ok-border bg-ok-bg px-2 py-0.5 text-xs font-medium text-ok"
        >
          已应用
        </span>
        <button
          type="button"
          class="pressable text-xs text-accent underline underline-offset-2 transition-colors duration-150 hover:text-ink"
          @click="router.push('/keys')"
        >
          去 API Key 页获取
        </button>

        <span class="hidden h-4 w-px bg-line sm:inline-block" aria-hidden="true" />

        <div class="flex flex-wrap items-center gap-2">
          <el-button size="small" :disabled="pickerDisabled" @click="openKbDialog">
            选择知识库
          </el-button>
          <span class="text-xs text-muted">{{ selectedKbSummary(store.selectedCount) }}</span>
        </div>
      </div>

      <p v-if="keyApplyError !== ''" role="alert" class="mt-2 text-xs leading-relaxed text-fail">
        {{ keyApplyError }}
      </p>

      <!-- 能力选择 + 提问输入 -->
      <div class="mt-4 border-t border-line pt-4">
        <div class="mb-3 flex flex-wrap items-center justify-between gap-2">
          <div class="flex flex-wrap items-center gap-2.5">
            <span class="field-label">检索能力</span>
            <el-radio-group v-model="runCapability" size="small">
              <el-tooltip
                v-for="option in CAPABILITY_OPTIONS"
                :key="option.key"
                :content="option.hint"
                placement="top"
                :show-after="200"
              >
                <span class="inline-flex">
                  <el-radio-button :value="option.key">
                    {{ option.label }}
                  </el-radio-button>
                </span>
              </el-tooltip>
            </el-radio-group>
          </div>
          <span class="hidden text-xs text-faint sm:inline">⌘ / Ctrl + Enter 发起检索</span>
        </div>

        <el-form label-position="top" @submit.prevent="submitRetrieve">
          <el-form-item class="!mb-3">
            <el-input
              v-model="queryText"
              type="textarea"
              :rows="3"
              maxlength="2000"
              show-word-limit
              placeholder="输入要检索的问题（可多行）· 例如：退款申请提交后，一般几天能到账？"
              @keydown.meta.enter.prevent="submitRetrieve"
              @keydown.ctrl.enter.prevent="submitRetrieve"
            />
          </el-form-item>
          <div class="flex flex-wrap items-center justify-end gap-2">
            <span v-if="blockReason !== ''" class="mr-auto text-xs text-muted">
              {{ blockReason }}
            </span>
            <el-button
              type="primary"
              native-type="submit"
              :disabled="blockReason !== '' || running"
              :loading="running"
            >
              检索
            </el-button>
          </div>
        </el-form>
      </div>
    </el-card>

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
        <p v-if="!keyApplied" class="text-xs text-muted">先在上面粘贴并应用一把 Key</p>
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
          <p class="m-0">这些已选库不在这把 Key 的可用范围内，带它们检索大概率会失败：</p>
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

    <!-- ② IDE 双栏工作区：左主区（召回结果 / 对比面板 / 数据面接口），右检查器（运行摘要 / 六段耗时 / 原始 JSON / 评分） -->
    <div class="grid items-start gap-5 lg:grid-cols-[minmax(0,1fr)_400px]">
      <!-- 左栏 -->
      <el-card shadow="never" class="min-w-0">
        <template #header>
          <div class="flex flex-wrap items-center justify-between gap-2">
            <div
              role="tablist"
              aria-label="主工作区视图"
              class="inline-flex flex-wrap items-center gap-1 rounded-small border border-line bg-surface-sunken p-0.5 text-xs"
            >
              <button
                type="button"
                role="tab"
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
                :aria-selected="mainTab === 'compare'"
                class="pressable rounded-[6px] px-2.5 py-1 font-medium transition-colors duration-150"
                :class="
                  mainTab === 'compare'
                    ? 'bg-surface text-ink shadow-sm'
                    : 'text-muted hover:text-ink'
                "
                @click="mainTab = 'compare'"
              >
                对比面板
                <span class="ml-1 tabular-nums text-faint">({{ history.length }})</span>
              </button>
              <button
                type="button"
                role="tab"
                :aria-selected="mainTab === 'endpoints'"
                class="pressable rounded-[6px] px-2.5 py-1 font-medium transition-colors duration-150"
                :class="
                  mainTab === 'endpoints'
                    ? 'bg-surface text-ink shadow-sm'
                    : 'text-muted hover:text-ink'
                "
                @click="mainTab = 'endpoints'"
              >
                数据面接口
                <span class="ml-1 tabular-nums text-faint">({{ DATA_PLANE_ENDPOINTS.length }})</span>
              </button>
            </div>

            <span v-if="mainTab === 'results' && activeRunResult !== null" class="text-xs tabular-nums text-muted">
              共 {{ chunks.length }} 条
            </span>
            <span v-else-if="mainTab === 'endpoints'" class="chip text-[11px]">
              只读 {{ trialableCount }} 条可试
            </span>
          </div>
        </template>

        <!-- 左 Tab 1：召回结果 -->
        <div v-if="mainTab === 'results'">
          <p v-if="running" class="py-8 text-center text-sm text-muted">正在检索…</p>

          <div v-else-if="runError !== null" role="alert" class="callout callout--fail">
            <p class="m-0 text-sm">{{ runError.message }}</p>
            <p v-if="runError.limitHint" class="mt-1 text-xs">
              这次要查的库数 / 能力超出限制：少勾几个库再试，或去 Key 管理页调整密钥配置。
            </p>
          </div>

          <p v-else-if="activeRunResult === null" class="py-10 text-center text-sm text-faint">
            还没发起检索：先应用 Key、选择知识库、输入问题后点击「检索」。
          </p>

          <!-- Research 引用块输出 -->
          <div
            v-if="researchResult !== null"
            class="mb-4 rounded-control border border-line bg-surface-muted px-4 py-3"
          >
            <p class="text-xs text-muted">
              停止原因
              <code class="mono-tag ml-1">{{ researchResult.metadata.stop_reason }}</code>
              · 子检索 <span class="tabular-nums text-ink">{{ researchResult.rounds.searches }}</span> 次
              · 证据
              <code class="mono-tag ml-1">{{ researchResult.metadata.evidence_state }}</code>
            </p>
            <p v-if="researchResult.answer === null" class="mt-2 text-sm text-muted">
              没有通过校验的引用块，<code class="mono-tag">answer</code> 为空。
            </p>
            <p v-else class="mt-2 whitespace-pre-wrap break-words text-sm leading-[1.8] text-ink">
              {{ researchResult.answer }}
            </p>
            <p
              v-if="researchResult.coverage.gaps.length > 0"
              class="callout callout--warn mt-2.5 text-xs"
            >
              未覆盖的要点：{{ researchResult.coverage.gaps.join('、') }}
            </p>
          </div>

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

          <DecomposeResultView
            v-if="decomposeResult !== null"
            :class="{ 'mt-4': emptyCopy !== null }"
            :data="decomposeResult"
          />

          <ul v-else-if="chunks.length > 0" class="divide-y divide-line">
            <RetrievedChunkCard
              v-for="(chunk, index) in chunks"
              :key="chunk.chunk_id"
              :chunk="chunk"
              :index="index"
              :expanded="expandedChunks.has(chunk.chunk_id)"
              @toggle-fields="toggleChunkFields(chunk.chunk_id)"
            />
          </ul>
        </div>

        <!-- 左 Tab 2：对比面板 -->
        <div v-else-if="mainTab === 'compare'">
          <ComparePanel
            v-if="history.length > 0"
            :history="history"
            :pinned-seq="pinnedSeq"
            @pin="pinBase"
            @unpin="unpinBase"
          />
          <p v-else class="py-10 text-center text-sm text-faint">
            还没有对比记录：运行检索、改写或分解后会自动记录最近 5 次结果用于并排 diff。
          </p>
        </div>

        <!-- 左 Tab 3：数据面接口 -->
        <DataPlanePanel v-else :kb-id="firstSelectedKbId" :has-key="keyApplied" />
      </el-card>

      <!-- 右栏：诊断检查器 -->
      <section class="card min-w-0 p-4">
        <div
          role="tablist"
          aria-label="诊断检查器"
          class="grid grid-cols-4 gap-1 rounded-small border border-line bg-surface-sunken p-0.5 text-xs"
        >
          <button
            type="button"
            role="tab"
            :aria-selected="inspectorTab === 'summary'"
            class="pressable rounded-[6px] px-2 py-1.5 text-center font-medium transition-colors duration-150"
            :class="
              inspectorTab === 'summary'
                ? 'bg-surface text-ink shadow-sm'
                : 'text-muted hover:text-ink'
            "
            @click="inspectorTab = 'summary'"
          >
            运行摘要
          </button>
          <button
            type="button"
            role="tab"
            :aria-selected="inspectorTab === 'waterfall'"
            class="pressable rounded-[6px] px-2 py-1.5 text-center font-medium transition-colors duration-150"
            :class="
              inspectorTab === 'waterfall'
                ? 'bg-surface text-ink shadow-sm'
                : 'text-muted hover:text-ink'
            "
            @click="inspectorTab = 'waterfall'"
          >
            六段耗时
          </button>
          <button
            type="button"
            role="tab"
            :aria-selected="inspectorTab === 'raw'"
            class="pressable rounded-[6px] px-2 py-1.5 text-center font-medium transition-colors duration-150"
            :class="
              inspectorTab === 'raw'
                ? 'bg-surface text-ink shadow-sm'
                : 'text-muted hover:text-ink'
            "
            @click="inspectorTab = 'raw'"
          >
            原始 JSON
          </button>
          <button
            type="button"
            role="tab"
            :aria-selected="inspectorTab === 'rating'"
            class="pressable rounded-[6px] px-2 py-1.5 text-center font-medium transition-colors duration-150"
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

        <div class="mt-4">
          <!-- Inspector 1：运行摘要 -->
          <div v-if="inspectorTab === 'summary'">
            <RunSummary v-if="result !== null" :metadata="result.metadata" />

            <!-- Research 专属运行摘要 -->
            <div v-else-if="researchResult !== null" class="space-y-3">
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
                  <dd class="font-mono text-ink">
                    {{ researchResult.metadata.tenant_policy.plan }} ·
                    {{ researchResult.metadata.tenant_policy.mode }} · top_k
                    {{ researchResult.metadata.tenant_policy.top_k }}
                  </dd>
                </div>
              </dl>
            </div>

            <p v-else class="py-6 text-center text-xs text-faint">
              跑一次检索后显示本次实际生效的策略与元数据。
            </p>
          </div>

          <!-- Inspector 2：六段耗时 -->
          <div v-else-if="inspectorTab === 'waterfall'" class="space-y-3">
            <template v-if="ratingLogId !== null">
              <div class="flex flex-wrap items-center justify-between gap-2">
                <span class="text-xs text-muted">
                  当前记录 <code class="mono-tag">{{ ratingLogId.slice(0, 8) }}…</code>
                </span>
                <el-button size="small" :loading="waterfallLoading" @click="loadWaterfall">
                  重新加载
                </el-button>
              </div>
            </template>
            <template v-else>
              <p class="text-xs text-muted">
                手填 <code class="mono-tag">log_id</code> 查询单次检索的六段耗时：
              </p>
              <div class="flex items-center gap-2">
                <el-input
                  v-model="logIdInput"
                  size="small"
                  clearable
                  placeholder="log_id（36 位 UUID）"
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
              发起检索后将自动展示本次六段耗时，或手动输入 log_id 查询。
            </p>
          </div>

          <!-- Inspector 3：原始 JSON -->
          <div v-else-if="inspectorTab === 'raw'">
            <template v-if="responseFields !== null">
              <div class="mb-2.5 flex flex-wrap items-center justify-end gap-3 text-xs">
                <button
                  type="button"
                  class="pressable text-muted underline underline-offset-2 transition-colors duration-150 hover:text-ink"
                  @click="expandTree(true)"
                >
                  全部展开
                </button>
                <button
                  type="button"
                  class="pressable text-muted underline underline-offset-2 transition-colors duration-150 hover:text-ink"
                  @click="expandTree(false)"
                >
                  全部收起
                </button>
                <button
                  type="button"
                  class="pressable text-accent underline underline-offset-2 transition-colors duration-150 hover:text-ink"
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
              跑一次检索后显示完整响应结构与 JSON 复制入口。
            </p>
          </div>

          <!-- Inspector 4：评分 -->
          <div v-else class="space-y-3">
            <p v-if="ratingDisabledCopy !== ''" class="py-4 text-center text-xs text-muted">
              {{ ratingDisabledCopy }}
            </p>
            <template v-else>
              <div>
                <p class="field-label mb-2">为本次检索质量打分（1–5 星）</p>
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
                placeholder="一句话说明（可不填）"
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
                  已评 {{ ratingSaved }} 分（再提交一次可改分）
                </span>
              </div>

              <p v-if="ratingError !== null" role="alert" class="callout callout--fail text-xs">
                {{ ratingError }}
              </p>
            </template>
          </div>
        </div>
      </section>
    </div>
  </section>
</template>
