<script setup lang="ts">
/**
 * 检索记录全功能搜索工作台（租户 `/traces` 与管理员 `/admin/traces` 共用）。
 *
 * - URL Query 双向同步（支持刷新保留、浏览器前进后退、从 `/retrieve?trace_id=...` 跳转与 `/admin/observability` 下钻）；
 * - 严格遵守 ADR-0021：仅检索结构化字段与人工评分备注，不展示或存储原始问句；
 * - 正确渲染 `code != 0` 的红色错误结局徽章，不再误判为绿色「正常」。
 */
import { useQuery } from '@tanstack/vue-query'
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import InfoHint from './InfoHint.vue'
import PageHeader from './PageHeader.vue'
import StageWaterfall from './StageWaterfall.vue'
import {
  fetchObservabilityStack,
  observabilityStackQueryKey,
} from '../services/adminObservability'
import { ACCOUNTS_QUERY_KEY, fetchAccounts } from '../services/consoleAdmin'
import { fetchKbList, KB_LIST_QUERY_KEY } from '../services/consoleKb'
import { fetchAdminWaterfall, fetchWaterfall } from '../services/consoleTraces'
import { fetchKeys, KEYS_QUERY_KEY } from '../services/keyService'
import {
  adminRecentTracesQueryKey,
  fetchAdminRecentTraces,
  fetchRecentTraces,
  fetchRuntimeInfo,
  recentTracesQueryKey,
  runtimeInfoQueryKey,
  type RecentTrace,
  type TraceEndpointFilter,
  type TraceOutcomeFilter,
  type TraceRatingFilter,
  type TraceSortOption,
} from '../services/traceService'
import { formatDateTime } from '../utils/datetime'
import { errorText } from '../utils/errorText'
import {
  DEFAULT_TRACE_FILTER_STATE,
  ENDPOINT_OPTIONS,
  LATENCY_PRESETS,
  OUTCOME_OPTIONS,
  RATING_OPTIONS,
  SORT_OPTIONS,
  TIME_PRESETS,
  buildActiveChips,
  countSecondaryFilters,
  describeOutcome,
  endpointLabel,
  parseTraceFilterState,
  toApiParams,
  toRouteQuery,
  type TraceFilterChip,
  type TraceFilterState,
  type TraceTimePreset,
} from '../utils/traceFilters'

const props = defineProps<{
  mode: 'tenant' | 'admin'
}>()

const isAdmin = computed(() => props.mode === 'admin')
const route = useRoute()
const router = useRouter()

const filterState = ref<TraceFilterState>(
  parseTraceFilterState(route.query as Record<string, unknown>, isAdmin.value),
)
const searchInput = ref(filterState.value.q)
const codeInput = ref(filterState.value.code === null ? '' : String(filterState.value.code))
const timeAnchor = ref<Date>(new Date())
let searchTimer: ReturnType<typeof setTimeout> | null = null

function syncRouteFromState(next: TraceFilterState): void {
  const nextQuery = toRouteQuery(next, isAdmin.value)
  const current = route.query as Record<string, unknown>
  const currentKeys = Object.keys(current).filter((k) => {
    const val = current[k]
    return typeof val === 'string' && val.trim() !== ''
  })
  const nextKeys = Object.keys(nextQuery)
  const same =
    currentKeys.length === nextKeys.length &&
    nextKeys.every((k) => current[k] === nextQuery[k])
  if (!same) {
    void router.replace({ query: nextQuery })
  }
}

function updateFilters(
  patch: Partial<TraceFilterState>,
  options: { resetPage?: boolean; refreshAnchor?: boolean } = {},
): void {
  const { resetPage = true, refreshAnchor = false } = options
  if (refreshAnchor) {
    timeAnchor.value = new Date()
  }
  const next: TraceFilterState = {
    ...filterState.value,
    ...patch,
    page: resetPage ? 1 : (patch.page ?? filterState.value.page),
  }
  filterState.value = next
  searchInput.value = next.q
  codeInput.value = next.code === null ? '' : String(next.code)
  syncRouteFromState(next)
}

watch(
  () => route.query,
  (rawQuery) => {
    const parsed = parseTraceFilterState(rawQuery as Record<string, unknown>, isAdmin.value)
    if (JSON.stringify(parsed) !== JSON.stringify(filterState.value)) {
      filterState.value = parsed
      searchInput.value = parsed.q
      codeInput.value = parsed.code === null ? '' : String(parsed.code)
    }
  },
)

function onSearchInput(value: string): void {
  searchInput.value = value
  if (searchTimer !== null) clearTimeout(searchTimer)
  searchTimer = setTimeout(() => {
    updateFilters({ q: value.trim() })
  }, 280)
}

function commitSearchNow(): void {
  if (searchTimer !== null) {
    clearTimeout(searchTimer)
    searchTimer = null
  }
  updateFilters({ q: searchInput.value.trim() })
}

function commitCodeInput(): void {
  const raw = codeInput.value.trim()
  if (raw === '') {
    updateFilters({ code: null })
    return
  }
  const parsed = Number.parseInt(raw, 10)
  if (Number.isFinite(parsed) && parsed >= 0) {
    updateFilters({ code: parsed })
  }
}

onBeforeUnmount(() => {
  if (searchTimer !== null) clearTimeout(searchTimer)
})

const apiParams = computed(() => toApiParams(filterState.value, isAdmin.value, timeAnchor.value))

const tracesQuery = useQuery({
  queryKey: computed(() =>
    isAdmin.value
      ? adminRecentTracesQueryKey(apiParams.value)
      : recentTracesQueryKey(apiParams.value),
  ),
  queryFn: () =>
    isAdmin.value
      ? fetchAdminRecentTraces(apiParams.value)
      : fetchRecentTraces(apiParams.value),
})

// —— Langfuse 外链来源（租户走 runtime-info，管理员走 observability/stack） ——
const runtimeQuery = useQuery({
  queryKey: computed(() => runtimeInfoQueryKey()),
  queryFn: fetchRuntimeInfo,
  enabled: computed(() => !isAdmin.value),
})

const stackQuery = useQuery({
  queryKey: observabilityStackQueryKey(),
  queryFn: fetchObservabilityStack,
  enabled: computed(() => isAdmin.value),
})

const langfuseHost = computed(() =>
  isAdmin.value
    ? (stackQuery.data.value?.langfuse_host ?? null)
    : (runtimeQuery.data.value?.langfuse_host ?? null),
)

// —— 筛选下拉选项数据源 ——
const kbListQuery = useQuery({
  queryKey: KB_LIST_QUERY_KEY,
  queryFn: fetchKbList,
  enabled: computed(() => !isAdmin.value),
})

const keysQuery = useQuery({
  queryKey: KEYS_QUERY_KEY,
  queryFn: fetchKeys,
  enabled: computed(() => !isAdmin.value),
})

const accountsQuery = useQuery({
  queryKey: ACCOUNTS_QUERY_KEY,
  queryFn: fetchAccounts,
  enabled: computed(() => isAdmin.value),
})

const kbOptions = computed(() =>
  (kbListQuery.data.value?.items ?? []).map((kb) => ({
    value: kb.kb_id,
    label: kb.name,
  })),
)

const keyOptions = computed(() =>
  (keysQuery.data.value ?? []).map((key) => ({
    value: key.key_id,
    label: key.label ? `${key.label} (${key.key_masked})` : key.key_masked,
  })),
)

const tenantOptions = computed(() => {
  const seen = new Map<string, string>()
  for (const acc of accountsQuery.data.value?.accounts ?? []) {
    if (acc.tenant_id && !seen.has(acc.tenant_id)) {
      seen.set(acc.tenant_id, acc.tenant_name ? `${acc.tenant_name} (${acc.tenant_id})` : acc.tenant_id)
    }
  }
  return Array.from(seen.entries()).map(([value, label]) => ({ value, label }))
})

const kbNameMap = computed<Record<string, string>>(() =>
  Object.fromEntries(kbOptions.value.map((item) => [item.value, item.label])),
)
const keyLabelMap = computed<Record<string, string>>(() =>
  Object.fromEntries(keyOptions.value.map((item) => [item.value, item.label])),
)
const tenantNameMap = computed<Record<string, string>>(() =>
  Object.fromEntries(tenantOptions.value.map((item) => [item.value, item.label])),
)

const rows = computed(() => tracesQuery.data.value?.items ?? [])
const total = computed(() => tracesQuery.data.value?.total ?? 0)
const summary = computed(
  () =>
    tracesQuery.data.value?.summary ?? {
      total: 0,
      abnormal_count: 0,
      rated_count: 0,
      avg_latency_ms: null,
    },
)
const loading = computed(() => tracesQuery.isPending.value)
const loadError = computed(() =>
  tracesQuery.isError.value ? errorText(tracesQuery.error.value) : '',
)

const secondaryFilterCount = computed(() => countSecondaryFilters(filterState.value, isAdmin.value))
const activeChips = computed(() =>
  buildActiveChips(filterState.value, isAdmin.value, {
    kbNames: kbNameMap.value,
    keyLabels: keyLabelMap.value,
    tenantNames: tenantNameMap.value,
  }),
)

function removeChip(key: TraceFilterChip['key']): void {
  switch (key) {
    case 'q':
      updateFilters({ q: '' })
      break
    case 'range':
      updateFilters({ range: 'all' })
      break
    case 'endpoint':
      updateFilters({ endpoint: 'all' })
      break
    case 'outcome':
      updateFilters({ outcome: 'all' })
      break
    case 'code':
      updateFilters({ code: null })
      break
    case 'kb_id':
      updateFilters({ kb_id: '' })
      break
    case 'key_id':
      updateFilters({ key_id: '' })
      break
    case 'tenant_id':
      updateFilters({ tenant_id: '' })
      break
    case 'rating':
      updateFilters({ rating: 'all' })
      break
    case 'min_latency_ms':
      updateFilters({ min_latency_ms: null })
      break
    case 'sort':
      updateFilters({ sort: 'created_desc' })
      break
  }
}

function resetAllFilters(): void {
  updateFilters({ ...DEFAULT_TRACE_FILTER_STATE }, { resetPage: true, refreshAnchor: true })
}

function refreshNow(): void {
  if (filterState.value.range !== 'all') {
    timeAnchor.value = new Date()
  }
  void tracesQuery.refetch()
}

// —— 复制反馈 ——
const copiedKey = ref<string | null>(null)
let copyTimer: ReturnType<typeof setTimeout> | null = null

async function copyText(text: string, tag: string): Promise<void> {
  try {
    await navigator.clipboard?.writeText(text)
    copiedKey.value = tag
    if (copyTimer !== null) clearTimeout(copyTimer)
    copyTimer = setTimeout(() => {
      copiedKey.value = null
    }, 1400)
  } catch {
    // 剪贴板不可用时静默降级
  }
}

onBeforeUnmount(() => {
  if (copyTimer !== null) clearTimeout(copyTimer)
})

// —— 详情抽屉与六段瀑布 ——
const selectedRow = ref<RecentTrace | null>(null)
const drawerOpen = computed({
  get: () => selectedRow.value !== null,
  set: (value: boolean) => {
    if (!value) selectedRow.value = null
  },
})

const openLogId = computed(() => selectedRow.value?.log_id ?? null)

const waterfallQuery = useQuery({
  queryKey: computed(() => ['console', props.mode, 'waterfall', openLogId.value]),
  queryFn: ({ signal }) =>
    isAdmin.value
      ? fetchAdminWaterfall(openLogId.value!, signal)
      : fetchWaterfall(openLogId.value!, signal),
  enabled: computed(() => openLogId.value !== null),
  retry: false,
})

const waterfall = computed(() => waterfallQuery.data.value ?? null)
const waterfallLoading = computed(() => waterfallQuery.isFetching.value)
const waterfallError = computed(() =>
  waterfallQuery.isError.value ? errorText(waterfallQuery.error.value) : null,
)

function openRowDetail(row: RecentTrace): void {
  selectedRow.value = row
}

const versionSnapshotRows = computed(() => {
  const row = selectedRow.value
  if (row === null) return []
  const docVersions = row.doc_versions ?? {}
  const indexGens = row.index_generations ?? {}
  const docIds = Array.from(new Set([...Object.keys(docVersions), ...Object.keys(indexGens)]))
  return docIds.map((docId) => ({
    docId,
    docVersion: docVersions[docId] ?? null,
    indexGeneration: indexGens[docId] ?? null,
  }))
})

function traceUrl(traceId: string): string | null {
  const host = langfuseHost.value
  if (host === null || host === '') return null
  return `${host}/traces/${traceId}`
}

function shortId(value: string | null | undefined): string {
  if (!value) return '—'
  return value.length > 10 ? `${value.slice(0, 8)}…` : value
}

function outcomeBadgeClass(row: RecentTrace): string {
  const kind = describeOutcome(row).kind
  if (kind === 'error') return 'border-fail-border bg-fail-bg text-fail'
  if (kind === 'degraded' || kind === 'empty') {
    return 'border-indexing-border bg-indexing-bg text-indexing'
  }
  return 'border-ok-border bg-ok-bg text-ok'
}

function kbDisplayText(row: RecentTrace): string {
  const names = row.kb_names?.length ? row.kb_names : row.kb_ids ?? []
  if (names.length === 0) return '—'
  if (names.length === 1) return names[0]
  return `${names[0]} +${names.length - 1}`
}

function kbTooltipText(row: RecentTrace): string {
  const names = row.kb_names?.length ? row.kb_names : row.kb_ids ?? []
  return names.join('、')
}

function asTrace(row: unknown): RecentTrace {
  return row as RecentTrace
}

function onSelectRange(value: TraceTimePreset): void {
  updateFilters({ range: value }, { resetPage: true, refreshAnchor: true })
}

function onSelectOutcome(value: TraceOutcomeFilter): void {
  updateFilters({ outcome: value })
}

function onSelectEndpoint(value: TraceEndpointFilter): void {
  updateFilters({ endpoint: value })
}

function onSelectRating(value: TraceRatingFilter): void {
  updateFilters({ rating: value })
}

function onSelectSort(value: TraceSortOption): void {
  updateFilters({ sort: value })
}

function onPageChange(nextPage: number): void {
  updateFilters({ page: nextPage }, { resetPage: false })
}

function onPageSizeChange(nextSize: number): void {
  updateFilters({ page_size: nextSize, page: 1 }, { resetPage: false })
}
</script>

<template>
  <section class="space-y-4">
    <PageHeader title="检索记录">
      <template #badge>
        <InfoHint
          text="仅记录结构化追踪与人工评分备注，不落盘查询原文；业务失败（code ≠ 0）、降级与空结果均归入异常统计。"
          label="检索记录口径说明"
        />
      </template>
      <template #actions>
        <el-button
          size="small"
          :loading="tracesQuery.isFetching.value"
          @click="refreshNow"
        >
          刷新
        </el-button>
      </template>
    </PageHeader>

    <div v-if="loadError !== ''" role="alert" class="callout callout--fail text-xs">
      {{ loadError }}
    </div>

    <el-card shadow="never">
      <template #header>
        <div class="space-y-3">
          <!-- 第一行：主筛选栏 -->
          <div class="flex flex-wrap items-center gap-2">
            <el-input
              :model-value="searchInput"
              size="small"
              clearable
              placeholder="搜 trace_id / log_id / 评分备注"
              class="!w-64"
              @update:model-value="onSearchInput"
              @keyup.enter="commitSearchNow"
              @clear="updateFilters({ q: '' })"
            />

            <!-- 时间预设分段器 -->
            <div
              role="group"
              aria-label="时间范围"
              class="inline-flex items-center gap-0.5 rounded-small border border-line bg-surface-sunken p-0.5 text-xs"
            >
              <button
                v-for="preset in TIME_PRESETS"
                :key="preset.value"
                type="button"
                class="rounded-[6px] px-2.5 py-1 font-medium transition-colors duration-150"
                :class="
                  filterState.range === preset.value
                    ? 'bg-surface text-ink shadow-sm'
                    : 'text-muted hover:text-ink'
                "
                @click="onSelectRange(preset.value)"
              >
                {{ preset.label }}
              </button>
            </div>

            <el-select
              :model-value="filterState.outcome"
              size="small"
              class="!w-28"
              @update:model-value="onSelectOutcome"
            >
              <el-option
                v-for="opt in OUTCOME_OPTIONS"
                :key="opt.value"
                :value="opt.value"
                :label="opt.label"
              />
            </el-select>

            <el-select
              :model-value="filterState.endpoint"
              size="small"
              class="!w-28"
              @update:model-value="onSelectEndpoint"
            >
              <el-option
                v-for="opt in ENDPOINT_OPTIONS"
                :key="opt.value"
                :value="opt.value"
                :label="opt.label"
              />
            </el-select>

            <!-- 更多筛选 Popover -->
            <el-popover placement="bottom-end" :width="340" trigger="click">
              <template #reference>
                <el-button size="small">
                  更多筛选
                  <span
                    v-if="secondaryFilterCount > 0"
                    class="ml-1 inline-flex h-4 min-w-[16px] items-center justify-center rounded-full bg-accent px-1 text-[10px] font-semibold text-white tabular-nums"
                  >
                    {{ secondaryFilterCount }}
                  </span>
                  <span class="ml-1 text-[10px] text-muted" aria-hidden="true">▾</span>
                </el-button>
              </template>

              <div class="space-y-3 text-xs">
                <div v-if="isAdmin" class="space-y-1">
                  <label class="block font-medium text-muted">租户</label>
                  <el-select
                    :model-value="filterState.tenant_id"
                    size="small"
                    filterable
                    allow-create
                    clearable
                    placeholder="全部租户"
                    class="w-full"
                    @update:model-value="(val: string) => updateFilters({ tenant_id: val || '' })"
                  >
                    <el-option
                      v-for="opt in tenantOptions"
                      :key="opt.value"
                      :value="opt.value"
                      :label="opt.label"
                    />
                  </el-select>
                </div>

                <div class="space-y-1">
                  <label class="block font-medium text-muted">知识库</label>
                  <el-select
                    v-if="!isAdmin"
                    :model-value="filterState.kb_id"
                    size="small"
                    filterable
                    clearable
                    placeholder="全部知识库"
                    class="w-full"
                    @update:model-value="(val: string) => updateFilters({ kb_id: val || '' })"
                  >
                    <el-option
                      v-for="opt in kbOptions"
                      :key="opt.value"
                      :value="opt.value"
                      :label="opt.label"
                    />
                  </el-select>
                  <el-input
                    v-else
                    :model-value="filterState.kb_id"
                    size="small"
                    clearable
                    placeholder="输入知识库 ID"
                    @update:model-value="(val: string) => updateFilters({ kb_id: val.trim() })"
                  />
                </div>

                <div class="space-y-1">
                  <label class="block font-medium text-muted">API Key</label>
                  <el-select
                    v-if="!isAdmin"
                    :model-value="filterState.key_id"
                    size="small"
                    filterable
                    clearable
                    placeholder="全部 Key"
                    class="w-full"
                    @update:model-value="(val: string) => updateFilters({ key_id: val || '' })"
                  >
                    <el-option
                      v-for="opt in keyOptions"
                      :key="opt.value"
                      :value="opt.value"
                      :label="opt.label"
                    />
                  </el-select>
                  <el-input
                    v-else
                    :model-value="filterState.key_id"
                    size="small"
                    clearable
                    placeholder="输入 Key ID"
                    @update:model-value="(val: string) => updateFilters({ key_id: val.trim() })"
                  />
                </div>

                <div class="grid grid-cols-2 gap-2.5">
                  <div class="space-y-1">
                    <label class="block font-medium text-muted">人工评分</label>
                    <el-select
                      :model-value="filterState.rating"
                      size="small"
                      class="w-full"
                      @update:model-value="onSelectRating"
                    >
                      <el-option
                        v-for="opt in RATING_OPTIONS"
                        :key="opt.value"
                        :value="opt.value"
                        :label="opt.label"
                      />
                    </el-select>
                  </div>

                  <div class="space-y-1">
                    <label class="block font-medium text-muted">慢查询阈值</label>
                    <el-select
                      :model-value="filterState.min_latency_ms ?? 0"
                      size="small"
                      class="w-full"
                      @update:model-value="
                        (val: number) => updateFilters({ min_latency_ms: val > 0 ? val : null })
                      "
                    >
                      <el-option
                        v-for="opt in LATENCY_PRESETS"
                        :key="String(opt.value ?? 0)"
                        :value="opt.value ?? 0"
                        :label="opt.label"
                      />
                    </el-select>
                  </div>
                </div>

                <div class="grid grid-cols-2 gap-2.5">
                  <div class="space-y-1">
                    <label class="block font-medium text-muted">错误码</label>
                    <el-input
                      v-model="codeInput"
                      size="small"
                      clearable
                      placeholder="如 20014"
                      @blur="commitCodeInput"
                      @keyup.enter="commitCodeInput"
                      @clear="updateFilters({ code: null })"
                    />
                  </div>

                  <div class="space-y-1">
                    <label class="block font-medium text-muted">排序</label>
                    <el-select
                      :model-value="filterState.sort"
                      size="small"
                      class="w-full"
                      @update:model-value="onSelectSort"
                    >
                      <el-option
                        v-for="opt in SORT_OPTIONS"
                        :key="opt.value"
                        :value="opt.value"
                        :label="opt.label"
                      />
                    </el-select>
                  </div>
                </div>
              </div>
            </el-popover>

            <el-button
              v-if="activeChips.length > 0"
              size="small"
              link
              type="primary"
              @click="resetAllFilters"
            >
              重置
            </el-button>
          </div>

          <!-- 第二行：命中集统计 + 激活筛选条件 Chips -->
          <div class="flex flex-wrap items-center justify-between gap-2 text-xs">
            <div class="flex flex-wrap items-center gap-2 tabular-nums">
              <span class="chip">共 {{ summary.total }} 条</span>
              <span
                class="chip"
                :class="
                  summary.abnormal_count > 0
                    ? '!border-fail-border !bg-fail-bg !text-fail'
                    : ''
                "
              >
                异常 {{ summary.abnormal_count }}
              </span>
              <span class="chip">已评分 {{ summary.rated_count }}</span>
              <span v-if="summary.avg_latency_ms !== null" class="chip">
                均值 {{ summary.avg_latency_ms }} ms
              </span>
            </div>

            <div v-if="activeChips.length > 0" class="flex flex-wrap items-center gap-1.5">
              <span
                v-for="chip in activeChips"
                :key="chip.key"
                class="inline-flex items-center gap-1 rounded-pill border border-line bg-surface-muted px-2 py-0.5 text-[11.5px] text-ink"
              >
                <span>{{ chip.label }}</span>
                <button
                  type="button"
                  class="ml-0.5 text-muted hover:text-ink"
                  :aria-label="`移除筛选 ${chip.label}`"
                  @click="removeChip(chip.key)"
                >
                  ×
                </button>
              </span>
            </div>
          </div>
        </div>
      </template>

      <el-table
        v-loading="loading"
        :data="rows"
        size="small"
        row-class-name="cursor-pointer"
        empty-text="当前筛选下没有检索记录。"
        @row-click="(row: unknown) => openRowDetail(asTrace(row))"
      >
        <el-table-column label="时间" min-width="148">
          <template #default="{ row }">
            <span class="text-xs tabular-nums text-muted">
              {{ formatDateTime(asTrace(row).created_at) }}
            </span>
          </template>
        </el-table-column>

        <el-table-column v-if="isAdmin" label="租户" min-width="130">
          <template #default="{ row }">
            <span
              class="block truncate text-xs font-medium text-ink"
              :title="asTrace(row).tenant_id ?? ''"
            >
              {{ asTrace(row).tenant_name || asTrace(row).tenant_id || '—' }}
            </span>
          </template>
        </el-table-column>

        <el-table-column label="trace_id" min-width="136">
          <template #default="{ row }">
            <div class="inline-flex items-center gap-1.5">
              <span class="font-mono text-xs text-ink" :title="asTrace(row).trace_id">
                {{ shortId(asTrace(row).trace_id) }}
              </span>
              <button
                type="button"
                class="rounded px-1 py-0.5 text-[11px] text-muted transition-colors hover:bg-surface-sunken hover:text-ink"
                :aria-label="`复制 trace_id ${asTrace(row).trace_id}`"
                @click.stop="copyText(asTrace(row).trace_id, `row-${asTrace(row).log_id}`)"
              >
                {{ copiedKey === `row-${asTrace(row).log_id}` ? '已复制' : '复制' }}
              </button>
            </div>
          </template>
        </el-table-column>

        <el-table-column label="能力" width="76">
          <template #default="{ row }">
            <span class="rounded border border-line bg-surface-muted px-1.5 py-0.5 text-[11px] text-ink">
              {{ endpointLabel(asTrace(row).endpoint) }}
            </span>
          </template>
        </el-table-column>

        <el-table-column label="知识库" min-width="130">
          <template #default="{ row }">
            <span
              class="block truncate text-xs text-ink"
              :title="kbTooltipText(asTrace(row))"
            >
              {{ kbDisplayText(asTrace(row)) }}
            </span>
          </template>
        </el-table-column>

        <el-table-column label="命中 / TopK" width="96" align="right" class-name="num-end">
          <template #default="{ row }">
            <span class="font-mono text-xs tabular-nums text-ink">
              {{ asTrace(row).hit_count }} / {{ asTrace(row).top_k ?? '—' }}
            </span>
          </template>
        </el-table-column>

        <el-table-column label="耗时" width="88" align="right" class-name="num-end">
          <template #default="{ row }">
            <span class="font-mono text-xs tabular-nums text-ink">
              {{ asTrace(row).latency_ms === null ? '—' : `${asTrace(row).latency_ms} ms` }}
            </span>
          </template>
        </el-table-column>

        <el-table-column label="结局" min-width="160">
          <template #default="{ row }">
            <span
              data-testid="outcome-badge"
              class="inline-flex items-center rounded-pill border px-2 py-0.5 text-[11.5px] font-medium"
              :class="outcomeBadgeClass(asTrace(row))"
            >
              {{ describeOutcome(asTrace(row)).label }}
            </span>
          </template>
        </el-table-column>

        <el-table-column label="评分" width="82" align="right" class-name="num-end">
          <template #default="{ row }">
            <span
              class="text-xs tabular-nums"
              :class="asTrace(row).score === null ? 'text-faint' : 'font-medium text-ink'"
              :title="asTrace(row).comment ?? undefined"
            >
              {{ asTrace(row).score === null ? '—' : `${asTrace(row).score}★` }}
            </span>
          </template>
        </el-table-column>

        <el-table-column label="操作" width="136" align="right">
          <template #default="{ row }">
            <div class="inline-flex items-center justify-end gap-2">
              <el-button
                link
                type="primary"
                size="small"
                @click.stop="openRowDetail(asTrace(row))"
              >
                详情
              </el-button>
              <a
                v-if="traceUrl(asTrace(row).trace_id) !== null"
                :href="traceUrl(asTrace(row).trace_id)!"
                target="_blank"
                rel="noopener noreferrer"
                class="text-xs font-medium text-accent transition-colors duration-150 hover:underline"
                @click.stop
              >
                Langfuse ↗
              </a>
            </div>
          </template>
        </el-table-column>
      </el-table>

      <div v-if="total > 0" class="mt-4 flex justify-end">
        <el-pagination
          background
          small
          layout="total, sizes, prev, pager, next"
          :total="total"
          :current-page="filterState.page"
          :page-size="filterState.page_size"
          :page-sizes="[20, 50, 100]"
          @current-change="onPageChange"
          @size-change="onPageSizeChange"
        />
      </div>
    </el-card>

    <!-- 检索详情与六段耗时抽屉 -->
    <el-drawer
      v-model="drawerOpen"
      append-to-body
      title="检索详情"
      size="min(620px, 94vw)"
    >
      <div v-if="selectedRow !== null" class="space-y-5">
        <!-- 结构化元信息卡 -->
        <div class="rounded-control border border-line bg-surface-muted/60 p-4 text-xs space-y-3">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <div class="flex flex-wrap items-center gap-2">
              <span
                class="inline-flex items-center rounded-pill border px-2 py-0.5 text-[11.5px] font-medium"
                :class="outcomeBadgeClass(selectedRow)"
              >
                {{ describeOutcome(selectedRow).label }}
              </span>
              <span class="rounded border border-line bg-surface px-1.5 py-0.5 text-[11px] text-ink">
                {{ endpointLabel(selectedRow.endpoint) }}
              </span>
              <span class="font-mono text-muted tabular-nums">
                code = {{ selectedRow.code ?? '—' }}
              </span>
            </div>

            <a
              v-if="traceUrl(selectedRow.trace_id) !== null"
              :href="traceUrl(selectedRow.trace_id)!"
              target="_blank"
              rel="noopener noreferrer"
              class="font-medium text-accent hover:underline"
            >
              在 Langfuse 中查看 ↗
            </a>
          </div>

          <dl class="grid grid-cols-[84px_minmax(0,1fr)] gap-x-3 gap-y-2">
            <dt class="text-muted">trace_id</dt>
            <dd class="flex items-center gap-2 min-w-0">
              <code class="mono-tag truncate">{{ selectedRow.trace_id }}</code>
              <button
                type="button"
                class="shrink-0 text-accent hover:underline"
                @click="copyText(selectedRow.trace_id, 'drawer-trace')"
              >
                {{ copiedKey === 'drawer-trace' ? '已复制' : '复制' }}
              </button>
            </dd>

            <dt class="text-muted">log_id</dt>
            <dd class="flex items-center gap-2 min-w-0">
              <code class="mono-tag truncate">{{ selectedRow.log_id }}</code>
              <button
                type="button"
                class="shrink-0 text-accent hover:underline"
                @click="copyText(selectedRow.log_id, 'drawer-log')"
              >
                {{ copiedKey === 'drawer-log' ? '已复制' : '复制' }}
              </button>
            </dd>

            <template v-if="isAdmin">
              <dt class="text-muted">租户</dt>
              <dd class="text-ink">
                {{ selectedRow.tenant_name || '—' }}
                <code v-if="selectedRow.tenant_id" class="mono-tag ml-1">
                  {{ selectedRow.tenant_id }}
                </code>
              </dd>
            </template>

            <dt class="text-muted">时间与耗时</dt>
            <dd class="tabular-nums text-ink">
              {{ formatDateTime(selectedRow.created_at) }} ·
              <span class="font-mono font-medium">
                {{ selectedRow.latency_ms === null ? '—' : `${selectedRow.latency_ms} ms` }}
              </span>
            </dd>

            <dt class="text-muted">API Key</dt>
            <dd class="text-ink">
              <template v-if="selectedRow.key_id">
                <span>{{ selectedRow.key_label || '未命名 Key' }}</span>
                <code class="mono-tag ml-1.5">{{ selectedRow.key_id }}</code>
              </template>
              <span v-else class="text-muted">—</span>
            </dd>

            <dt class="text-muted">知识库</dt>
            <dd class="flex flex-wrap gap-1.5">
              <span
                v-for="(name, idx) in selectedRow.kb_names"
                :key="selectedRow.kb_ids[idx] ?? idx"
                class="rounded border border-line bg-surface px-1.5 py-0.5 text-ink"
                :title="selectedRow.kb_ids[idx]"
              >
                {{ name }}
              </span>
              <span v-if="selectedRow.kb_names.length === 0" class="text-muted">—</span>
            </dd>

            <dt class="text-muted">命中 / TopK</dt>
            <dd class="font-mono tabular-nums text-ink">
              {{ selectedRow.hit_count }} / {{ selectedRow.top_k ?? '—' }}
            </dd>

            <dt class="text-muted">计量消耗</dt>
            <dd class="tabular-nums text-ink">
              检索 {{ selectedRow.meter_r }} · 重排 {{ selectedRow.meter_rr }} · 大模型
              {{ selectedRow.meter_llm }}
            </dd>

            <dt class="text-muted">人工评分</dt>
            <dd class="space-y-1 text-ink">
              <span class="tabular-nums font-medium">
                {{ selectedRow.score === null ? '未评分' : `${selectedRow.score} ★` }}
              </span>
              <p
                v-if="selectedRow.comment"
                class="rounded border border-line bg-surface px-2.5 py-1.5 text-ink leading-relaxed"
              >
                {{ selectedRow.comment }}
              </p>
            </dd>
          </dl>

          <!-- 文档版本与索引版本快照 -->
          <div class="border-t border-line pt-3 space-y-1.5">
            <div class="flex items-center gap-1.5">
              <span class="font-medium text-ink">文档版本与索引版本快照</span>
              <InfoHint
                text="记录本次检索交付的各篇文档所命中的内容版本（vN）与索引构建版本（#N），用于事后回溯版本变更。"
              />
            </div>
            <div v-if="versionSnapshotRows.length === 0" class="text-muted">
              无命中文档版本快照
            </div>
            <div v-else class="flex flex-wrap gap-1.5">
              <span
                v-for="snap in versionSnapshotRows"
                :key="snap.docId"
                class="inline-flex items-center gap-1.5 rounded border border-line bg-surface px-2 py-0.5 font-mono text-[11px] tabular-nums text-ink"
                :title="snap.docId"
              >
                <span>{{ snap.docId }}</span>
                <span v-if="snap.docVersion !== null" class="text-accent">
                  v{{ snap.docVersion }}
                </span>
                <span v-if="snap.indexGeneration !== null" class="text-muted">
                  #{{ snap.indexGeneration }}
                </span>
              </span>
            </div>
          </div>
        </div>

        <!-- 六段耗时瀑布 -->
        <div class="space-y-2.5">
          <div class="flex items-center gap-1.5">
            <h3 class="text-sm font-semibold text-ink">六段耗时</h3>
            <InfoHint
              text="向量一路与关键词一路并行召回，关键路径取较长分支；总耗时还包含链路外开销。"
            />
          </div>

          <div v-if="waterfallError !== null" role="alert" class="callout callout--fail text-xs">
            {{ waterfallError }}
          </div>
          <div v-else-if="waterfallLoading" class="py-8 text-center text-xs text-muted">
            正在读取六段耗时…
          </div>
          <StageWaterfall v-else-if="waterfall !== null" :data="waterfall" />
        </div>
      </div>
    </el-drawer>
  </section>
</template>
