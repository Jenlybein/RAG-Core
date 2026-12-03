<script setup lang="ts">
/**
 * 系统参数 7 能力子页统一视图（`/admin/settings/:section`，旧 `/admin/retrieval` 重定向至 `retrieval`）。
 *
 * 核心业务契约保持不变：
 * 1. 按当前路由子页与语义分组卡片呈现全部白名单配置项（含后端新增键的「其他参数」兜底卡）；
 * 2. 每行展示中文标题、服务端白名单 `why` 与等宽键名副标；
 * 3. 两步保存（`useDryRunSave`：试算 → 有影响才确认 → 真写）；
 * 4. 区分热生效（使用 `cache_ttl_seconds`）、Worker 重启项（`RESTART_PANEL_WRITABLE_KEYS`）与只读项；
 * 5. 非法行标红提示 `invalid_reason` 并说明已回退 `.env`；
 * 6. 仅 `isEditable(row)` 的行可编辑，支持单行还原/恢复默认，脏态底部滑出悬浮保存条。
 */
import { useQuery, useQueryClient } from '@tanstack/vue-query'
import { ElMessage } from 'element-plus'
import { computed, h, reactive, ref, watch } from 'vue'
import { useRoute } from 'vue-router'

import PageHeader from '../../components/PageHeader.vue'
import { useDryRunSave } from '../../composables/useDryRunSave'
import {
  SETTINGS_QUERY_KEY,
  fetchSettings,
  updateSettings,
} from '../../services/consoleSettings'
import type {
  SettingRow,
  SettingValue,
  SettingsImpact,
} from '../../types/runtimeSettings'
import { errorText } from '../../utils/errorText'
import { impactLines, shouldConfirmImpact } from '../../utils/impactPreview'
import {
  buildSectionCards,
  getFieldMeta,
  getSectionDef,
  resolveSectionId,
  rowsForSection,
  type SettingFieldMeta,
  type SettingOption,
} from '../../utils/settingsSections'
import {
  RESTART_PANEL_WRITABLE_KEYS,
  embeddingBatchHintOf,
  isEditable,
  isRolePointerKey,
  kindOf,
  restartNoticeOf,
  validateCrossSettings,
  validateHotValue,
} from '../../utils/settingsTier'

type SettingFilter = 'all' | 'db' | 'alert'

const route = useRoute()
const queryClient = useQueryClient()

const settingsQuery = useQuery({
  queryKey: SETTINGS_QUERY_KEY,
  queryFn: fetchSettings,
})

const cacheTtl = computed(() => settingsQuery.data.value?.cache_ttl_seconds ?? 30)
const loading = computed(() => settingsQuery.isPending.value)
const loadError = computed(() =>
  settingsQuery.isError.value ? errorText(settingsQuery.error.value) : '',
)
const embeddingHint = computed(() => settingsQuery.data.value?.embedding_batch ?? null)

const allRows = computed<SettingRow[]>(() => {
  const data = settingsQuery.data.value
  if (data === undefined) return []
  return data.groups.flatMap((group) => group.settings)
})

// ───────────────────────────────────────────────── 当前子页与统计

const sectionId = computed(() => resolveSectionId(route.params.section))
const sectionDef = computed(() => getSectionDef(sectionId.value))
const sectionRows = computed(() => rowsForSection(sectionId.value, allRows.value))

const sectionStats = computed(() => {
  const rows = sectionRows.value
  return {
    hot: rows.filter((r) => r.tier === 'hot').length,
    restart: rows.filter((r) => r.tier === 'restart').length,
    locked: rows.filter((r) => r.tier === 'locked').length,
    db: rows.filter((r) => r.source === 'db').length,
  }
})

// ───────────────────────────────────────────────── 搜索与筛选

const searchQuery = ref('')
const filterMode = ref<SettingFilter>('all')

watch(sectionId, () => {
  searchQuery.value = ''
  filterMode.value = 'all'
})

function isRowAlert(row: SettingRow): boolean {
  return row.invalid || (row.tier === 'restart' && row.source === 'db')
}

const filterChips = computed(() => {
  const rows = sectionRows.value
  return [
    { value: 'all' as const, label: '全部', count: rows.length },
    { value: 'db' as const, label: '已覆盖', count: rows.filter((r) => r.source === 'db').length },
    { value: 'alert' as const, label: '异常', count: rows.filter(isRowAlert).length },
  ]
})

function fieldMetaOf(key: string): SettingFieldMeta {
  return getFieldMeta(key)
}

function matchesFilter(row: SettingRow): boolean {
  if (filterMode.value === 'db' && row.source !== 'db') return false
  if (filterMode.value === 'alert' && !isRowAlert(row)) return false

  const kw = searchQuery.value.trim().toLowerCase()
  if (kw !== '') {
    const meta = fieldMetaOf(row.key)
    const hitKey = row.key.toLowerCase().includes(kw)
    const hitLabel = meta.label.toLowerCase().includes(kw)
    const hitDesc = (meta.description ?? '').toLowerCase().includes(kw)
    const hitWhy = row.why.toLowerCase().includes(kw)
    if (!hitKey && !hitLabel && !hitDesc && !hitWhy) return false
  }
  return true
}

const visibleCards = computed(() =>
  buildSectionCards(sectionId.value, allRows.value, matchesFilter),
)

// ───────────────────────────────────────────────── 草稿与差异

const textDrafts = reactive<Record<string, string>>({})
const numberDrafts = reactive<Record<string, number>>({})
const boolDrafts = reactive<Record<string, boolean>>({})

function resetSingleDraft(row: SettingRow): void {
  if (!isEditable(row)) return
  if (typeof row.value === 'boolean') {
    boolDrafts[row.key] = row.value
  } else if (typeof row.value === 'number') {
    numberDrafts[row.key] = row.value
  } else {
    textDrafts[row.key] = row.value === null ? '' : String(row.value)
  }
}

function resetDrafts(rows: readonly SettingRow[]): void {
  for (const row of rows) {
    resetSingleDraft(row)
  }
}

function discardChanges(): void {
  resetDrafts(allRows.value)
}

watch(
  allRows,
  (rows) => {
    resetDrafts(rows)
  },
  { immediate: true },
)

function inputValueOf(row: SettingRow): SettingValue {
  const kind = kindOf(row)
  if (kind === 'boolean') return boolDrafts[row.key] ?? false
  if (kind === 'number') return numberDrafts[row.key] ?? Number.NaN
  return textDrafts[row.key] ?? ''
}

function sameValue(row: SettingRow, next: SettingValue): boolean {
  if (isRolePointerKey(row.key)) {
    const current = row.value === null ? '' : String(row.value)
    return current === next
  }
  return row.value === next
}

const changes = computed<Record<string, SettingValue>>(() => {
  const values: Record<string, SettingValue> = {}
  for (const row of allRows.value) {
    if (!isEditable(row)) continue
    const next = inputValueOf(row)
    if (!sameValue(row, next)) {
      values[row.key] = next
    }
  }
  return values
})

const dirtyCount = computed(() => Object.keys(changes.value).length)
const dirty = computed(() => dirtyCount.value > 0)

function isRowDirty(row: SettingRow): boolean {
  return row.key in changes.value
}

function cardDirtyCount(rows: readonly SettingRow[]): number {
  return rows.filter((row) => isRowDirty(row)).length
}

/**
 * 单行恢复/还原动作：
 * - 脏行：一键撤销当前未保存的草稿改动；
 * - 角色指针（`model.role.default`）已覆盖非空值：一键清空草稿回落 `.env`（等待统一保存确认）。
 */
function canResetRow(row: SettingRow): boolean {
  if (!isEditable(row)) return false
  if (isRowDirty(row)) return true
  return isRolePointerKey(row.key) && row.source === 'db' && row.value !== null && row.value !== ''
}

function resetButtonLabel(row: SettingRow): string {
  return isRowDirty(row) ? '还原' : '恢复默认'
}

function resetRow(row: SettingRow): void {
  if (isRowDirty(row)) {
    resetSingleDraft(row)
    return
  }
  if (isRolePointerKey(row.key)) {
    textDrafts[row.key] = ''
  }
}

function optionsOf(row: SettingRow): readonly SettingOption[] | null {
  const options = fieldMetaOf(row.key).options
  return options !== undefined && options.length > 0 ? options : null
}

function useSegmentedControl(row: SettingRow): boolean {
  const options = optionsOf(row)
  if (options === null || options.length > 4) return false
  const current = textDrafts[row.key] ?? ''
  return options.some((opt) => opt.value === current)
}

function inlineErrorOf(row: SettingRow): string | null {
  if (!isEditable(row) || !isRowDirty(row)) return null
  const check = validateHotValue(row, inputValueOf(row))
  return check.ok ? null : check.message
}

function formatValue(row: SettingRow): string {
  if (row.value === null) return '不指向（回落 .env）'
  if (typeof row.value === 'boolean') return row.value ? '已开启 (true)' : '已关闭 (false)'
  if (row.value === '') return '（空）'
  return String(row.value)
}

function rangeHintOf(row: SettingRow): string | null {
  const unit = fieldMetaOf(row.key).unit
  const suffix = unit ? ` ${unit}` : ''
  if (row.minimum !== null && row.maximum !== null) {
    return `允许范围：${row.minimum} ~ ${row.maximum}${suffix}`
  }
  if (row.minimum !== null) return `下限：≥ ${row.minimum}${suffix}`
  if (row.maximum !== null) return `上限：≤ ${row.maximum}${suffix}`
  return null
}

function tierBadgeClass(tier: string): string {
  if (tier === 'hot') return 'border-ok-border bg-ok-bg text-ok'
  if (tier === 'restart') return 'border-indexing-border bg-indexing-bg text-indexing'
  return 'border-line bg-unknown-bg text-unknown'
}

function tierBadgeText(tier: string): string {
  if (tier === 'hot') return '热生效'
  if (tier === 'restart') return '需重启'
  return '只读'
}

// ───────────────────────────────────────────────── 两步保存（试算 → 确认 → 落库）

const { saving, save: runDryRunSave } = useDryRunSave<SettingsImpact>({
  formatImpact: (impact) => {
    if (!shouldConfirmImpact(impact)) return null
    return {
      title: '保存前确认影响面',
      message: h('div', { class: 'text-sm leading-6' }, [
        ...impactLines(impact).map((line) => h('p', line)),
        h('p', { class: 'mt-2 text-muted' }, '确认后才会真正落库；取消不会写入。'),
      ]),
    }
  },
})

async function save(): Promise<void> {
  const values = { ...changes.value }
  const keys = Object.keys(values)
  if (keys.length === 0) {
    ElMessage.info('没有改动，未发送请求')
    return
  }

  for (const row of allRows.value) {
    if (!(row.key in values)) continue
    const check = validateHotValue(row, values[row.key])
    if (!check.ok) {
      ElMessage.warning(`${fieldMetaOf(row.key).label}（${row.key}）：${check.message}`)
      return
    }
    values[row.key] = check.value
  }

  const crossCheck = validateCrossSettings(values, allRows.value)
  if (!crossCheck.ok) {
    ElMessage.warning(crossCheck.message)
    return
  }

  const outcome = await runDryRunSave((dryRun) => updateSettings(values, dryRun))
  if (outcome.status === 'failed') {
    ElMessage.error(errorText(outcome.error))
    return
  }
  if (outcome.status === 'cancelled') return

  const result = outcome.result
  notifySaved(result.hot, result.restart, result.note)
  await queryClient.invalidateQueries({ queryKey: SETTINGS_QUERY_KEY })
}

function notifySaved(hot: readonly string[], restart: readonly string[], note: string): void {
  const parts: string[] = []
  if (hot.length > 0) parts.push(`已推送（各进程 ${cacheTtl.value}s 内生效）`)
  const workerRestartKeys = restart.filter((key) => RESTART_PANEL_WRITABLE_KEYS.includes(key))
  const otherRestartKeys = restart.filter((key) => !RESTART_PANEL_WRITABLE_KEYS.includes(key))
  if (workerRestartKeys.length > 0) parts.push('已保存，需重启 Worker 生效')
  if (otherRestartKeys.length > 0) parts.push('已保存，待重启生效')
  ElMessage.success(parts.length > 0 ? parts.join('；') : note || '已保存')
}

async function refresh(): Promise<void> {
  await settingsQuery.refetch()
}

interface ResearchPolicyBoundRef {
  readonly key: string
  readonly label: string
  readonly range: string
  readonly defaultText: string
  readonly note: string
}

/**
 * 与后端 `app/services/research_limits.py` 的 `RESEARCH_LIMIT_BOUNDS` 保持一致的只读安全护栏参考。
 * 各租户可在自己的 KeyPolicy 中于下列硬上下界内独立调节受控研究预算。
 */
const RESEARCH_POLICY_BOUNDS: readonly ResearchPolicyBoundRef[] = [
  {
    key: 'research_max_points',
    label: '最大要点数',
    range: '1 ~ 6',
    defaultText: '默认 5',
    note: '一次受控研究最多拆出的要点个数',
  },
  {
    key: 'research_max_first_round_queries',
    label: '首轮子查询数',
    range: '1 ~ 5',
    defaultText: '默认 4',
    note: '首轮并行子检索的条数上限',
  },
  {
    key: 'research_max_followup_rounds',
    label: '最大补证轮数',
    range: '0 ~ 3',
    defaultText: '默认 2',
    note: '最多定向补证轮数（0 表示关闭补证）',
  },
  {
    key: 'research_max_followup_queries',
    label: '每轮补证查询数',
    range: '1 ~ 4',
    defaultText: '默认 2',
    note: '每轮定向补证允许发起的子检索条数上限',
  },
  {
    key: 'research_max_model_calls',
    label: '最大模型调用次数',
    range: '2 ~ 7',
    defaultText: '默认 5',
    note: '整次调用的模型调用次数上限（0 轮补证 ≥ 2；R ≥ 1 轮须 ≥ R + 3）',
  },
  {
    key: 'research_stage_budget_seconds',
    label: '阶段时间预算',
    range: '15 ~ 180s',
    defaultText: '默认 90s',
    note: '整次调用的阶段间时间预算（仅阶段间检查，不中断已发出的单次请求）',
  },
]
</script>

<template>
  <section class="space-y-5 pb-20">
    <PageHeader :title="sectionDef.title" :subtitle="sectionDef.subtitle">
      <template #actions>
        <el-button size="small" :loading="settingsQuery.isFetching.value" @click="refresh">
          刷新
        </el-button>
      </template>
    </PageHeader>

    <!-- 顶部状态摘要 + 搜索筛选条 -->
    <div
      class="flex flex-col gap-3 rounded-xl border border-line/80 bg-surface px-4 py-3.5 shadow-card sm:flex-row sm:items-center sm:justify-between"
    >
      <div class="flex flex-wrap items-center gap-3">
        <el-input
          v-model="searchQuery"
          size="small"
          clearable
          placeholder="搜索参数名、键名或说明…"
          class="!w-full sm:!w-64"
        />

        <div class="flex flex-wrap items-center gap-1.5" role="group" aria-label="参数筛选">
          <button
            v-for="chip in filterChips"
            :key="chip.value"
            type="button"
            class="pressable inline-flex items-center gap-1.5 whitespace-nowrap rounded-pill border px-2.5 py-1 text-xs font-medium transition-colors duration-150"
            :class="
              filterMode === chip.value
                ? 'border-accent/40 bg-accent-soft text-accent'
                : 'border-line bg-surface-muted text-muted hover:border-line-strong hover:text-ink'
            "
            @click="filterMode = chip.value"
          >
            <span>{{ chip.label }}</span>
            <span class="tabular-nums opacity-80">{{ chip.count }}</span>
          </button>
        </div>
      </div>

      <!-- 当前子页紧凑统计 -->
      <div
        v-if="!loading && loadError === ''"
        class="flex flex-wrap items-center gap-3 text-xs text-muted"
      >
        <span v-if="sectionStats.hot > 0" class="inline-flex items-center gap-1.5 tabular-nums">
          <span class="h-1.5 w-1.5 rounded-full bg-ok" aria-hidden="true" />
          热生效 <strong class="font-semibold text-ink">{{ sectionStats.hot }}</strong>
        </span>
        <span v-if="sectionStats.restart > 0" class="inline-flex items-center gap-1.5 tabular-nums">
          <span class="h-1.5 w-1.5 rounded-full bg-indexing" aria-hidden="true" />
          需重启 <strong class="font-semibold text-ink">{{ sectionStats.restart }}</strong>
        </span>
        <span v-if="sectionStats.locked > 0" class="inline-flex items-center gap-1.5 tabular-nums">
          <span class="h-1.5 w-1.5 rounded-full bg-faint" aria-hidden="true" />
          只读 <strong class="font-semibold text-ink">{{ sectionStats.locked }}</strong>
        </span>
        <span class="inline-flex items-center gap-1.5 tabular-nums">
          <span class="h-1.5 w-1.5 rounded-full bg-accent" aria-hidden="true" />
          已覆盖 <strong class="font-semibold text-ink">{{ sectionStats.db }}</strong>
        </span>
      </div>
    </div>

    <!-- 加载骨架 -->
    <div v-if="loading" class="space-y-4">
      <div
        v-for="n in 2"
        :key="n"
        class="overflow-hidden rounded-xl border border-line/80 bg-surface shadow-card"
      >
        <div class="border-b border-line/70 bg-surface-muted/40 px-5 py-3.5">
          <div class="h-4 w-40 animate-pulse rounded bg-surface-sunken" />
          <div class="mt-2 h-3 w-72 max-w-full animate-pulse rounded bg-surface-sunken" />
        </div>
        <div class="divide-y divide-line/70">
          <div
            v-for="m in 3"
            :key="m"
            class="flex flex-col justify-between gap-3 px-5 py-4 sm:flex-row sm:items-center"
          >
            <div class="space-y-2">
              <div class="h-4 w-44 animate-pulse rounded bg-surface-sunken" />
              <div class="h-3 w-80 max-w-full animate-pulse rounded bg-surface-sunken" />
            </div>
            <div class="h-9 w-full animate-pulse rounded-control bg-surface-sunken sm:w-80" />
          </div>
        </div>
      </div>
    </div>

    <!-- 读取失败 -->
    <div v-else-if="loadError !== ''" class="callout callout--fail space-y-2" role="alert">
      <p>系统参数读取失败：{{ loadError }}</p>
      <el-button size="small" @click="refresh">重试</el-button>
    </div>

    <!-- 空筛选结果 -->
    <div
      v-else-if="visibleCards.length === 0"
      class="rounded-xl border border-line/80 bg-surface py-12 text-center shadow-card"
    >
      <p class="text-sm font-medium text-ink">当前分类下没有匹配的配置项</p>
      <p class="mt-1 text-xs text-muted">试试清除搜索关键词或切回「全部」。</p>
    </div>

    <!-- 语义分组卡片 -->
    <div v-else class="space-y-4">
      <article
        v-for="card in visibleCards"
        :key="card.id"
        :data-card-id="card.id"
        class="overflow-hidden rounded-xl border border-line/80 bg-surface shadow-card"
      >
        <header
          class="flex flex-wrap items-center justify-between gap-2 border-b border-line/70 bg-surface-muted/40 px-5 py-3.5"
        >
          <div>
            <div class="flex items-center gap-2">
              <h2 class="text-[14.5px] font-semibold tracking-tight text-ink">
                {{ card.title }}
              </h2>
              <span class="text-xs tabular-nums text-faint">{{ card.rows.length }} 项</span>
              <span
                v-if="cardDirtyCount(card.rows) > 0"
                class="rounded-pill border border-indexing-border bg-indexing-bg px-2 py-0.5 text-[11px] font-medium text-indexing"
              >
                {{ cardDirtyCount(card.rows) }} 项待保存
              </span>
            </div>
            <p class="mt-0.5 text-xs text-muted">{{ card.subtitle }}</p>
          </div>
        </header>

        <div class="divide-y divide-line/70">
          <div
            v-for="row in card.rows"
            :key="row.key"
            :data-setting-key="row.key"
            class="flex flex-col gap-3 px-5 py-4 transition-colors duration-150 sm:flex-row sm:items-start sm:justify-between"
            :class="[
              row.invalid ? 'bg-fail-bg/45' : '',
              isRowDirty(row) && !row.invalid ? 'bg-indexing-bg/30' : '',
            ]"
          >
            <!-- 左列：中文标题 + 生效率/状态微徽标 + 说明 + 键名副标 -->
            <div class="min-w-0 flex-1 space-y-1 sm:pr-6">
              <div class="flex flex-wrap items-center gap-2">
                <span class="text-[13.5px] font-semibold text-ink">
                  {{ fieldMetaOf(row.key).label }}
                </span>

                <span
                  class="inline-flex shrink-0 items-center whitespace-nowrap rounded-pill border px-2 py-0.5 text-[11px] font-medium"
                  :class="tierBadgeClass(row.tier)"
                >
                  {{ tierBadgeText(row.tier) }}
                </span>

                <span
                  v-if="row.source === 'db'"
                  class="inline-flex shrink-0 items-center gap-1 whitespace-nowrap rounded-pill border border-accent/25 bg-accent-soft px-2 py-0.5 text-[11px] font-medium text-accent"
                >
                  <span class="h-1.5 w-1.5 rounded-full bg-accent" aria-hidden="true" />
                  已覆盖
                </span>

                <span
                  v-if="isRowDirty(row)"
                  class="inline-flex shrink-0 items-center whitespace-nowrap rounded-pill border border-indexing-border bg-indexing-bg px-2 py-0.5 text-[11px] font-medium text-indexing"
                >
                  已修改
                </span>

                <span
                  v-if="row.tier === 'restart' && row.source === 'db'"
                  class="inline-flex shrink-0 items-center whitespace-nowrap rounded-pill border border-indexing-border bg-indexing-bg px-2 py-0.5 text-[11px] font-medium text-indexing"
                >
                  待重启生效
                </span>

                <span
                  v-if="row.invalid"
                  class="inline-flex shrink-0 items-center whitespace-nowrap rounded-pill border border-fail-border bg-fail-bg px-2 py-0.5 text-[11px] font-medium text-fail"
                >
                  异常回退
                </span>
              </div>

              <p class="text-[12.5px] leading-relaxed text-muted">
                {{ row.why || fieldMetaOf(row.key).description }}
              </p>

              <p class="font-mono text-[11.5px] text-faint">
                {{ row.key }}
              </p>

              <div v-if="row.invalid" class="callout callout--fail mt-1.5 !py-1.5 !text-xs">
                库里那一行被丢弃：{{ row.invalid_reason }}；当前已回退到 .env 值。
              </div>
            </div>

            <!-- 右列：精巧控件 + 单行还原/恢复默认 + 约束提示 -->
            <div class="w-full shrink-0 space-y-1.5 sm:w-[360px]">
              <div class="flex items-center gap-2">
                <template v-if="isEditable(row)">
                  <!-- 布尔开关 -->
                  <div
                    v-if="kindOf(row) === 'boolean'"
                    class="flex h-9 flex-1 items-center justify-between rounded-control border border-line bg-surface-muted/60 px-3"
                  >
                    <span
                      class="text-xs font-medium"
                      :class="boolDrafts[row.key] ? 'text-ok' : 'text-muted'"
                    >
                      {{ boolDrafts[row.key] ? '已开启' : '已关闭' }}
                    </span>
                    <el-switch v-model="boolDrafts[row.key]" />
                  </div>

                  <!-- 数值输入（带单位后缀） -->
                  <template v-else-if="kindOf(row) === 'number'">
                    <div class="flex flex-1 items-center gap-1.5">
                      <el-input-number
                        v-model="numberDrafts[row.key]"
                        controls-position="right"
                        class="!flex-1"
                        :step="fieldMetaOf(row.key).step ?? 1"
                        :min="row.minimum ?? undefined"
                        :max="row.maximum ?? undefined"
                      />
                      <span
                        v-if="fieldMetaOf(row.key).unit"
                        class="shrink-0 rounded-small border border-line bg-surface-muted px-2.5 py-1.5 text-xs font-medium tabular-nums text-muted"
                      >
                        {{ fieldMetaOf(row.key).unit }}
                      </span>
                    </div>
                  </template>

                  <!-- 枚举分段选择（≤4 项） -->
                  <div
                    v-else-if="useSegmentedControl(row)"
                    class="inline-flex flex-1 rounded-control border border-line bg-surface-muted/70 p-0.5"
                    role="radiogroup"
                    :aria-label="fieldMetaOf(row.key).label"
                  >
                    <button
                      v-for="option in optionsOf(row) ?? []"
                      :key="option.value"
                      type="button"
                      class="flex-1 whitespace-nowrap rounded-[8px] px-2.5 py-1.5 text-xs font-medium transition-all duration-150"
                      :class="
                        textDrafts[row.key] === option.value
                          ? 'bg-surface text-ink shadow-nav'
                          : 'text-muted hover:text-ink'
                      "
                      @click="textDrafts[row.key] = option.value"
                    >
                      {{ option.label }}
                    </button>
                  </div>

                  <!-- 枚举下拉选择（>4 项或含自定义值） -->
                  <el-select
                    v-else-if="optionsOf(row) !== null"
                    v-model="textDrafts[row.key]"
                    class="!flex-1"
                  >
                    <el-option
                      v-for="option in optionsOf(row) ?? []"
                      :key="option.value"
                      :value="option.value"
                      :label="option.label"
                    />
                  </el-select>

                  <!-- 文本 / 角色指针 -->
                  <el-input
                    v-else
                    v-model="textDrafts[row.key]"
                    class="mono-input !flex-1"
                    :placeholder="
                      fieldMetaOf(row.key).placeholder ??
                      (isRolePointerKey(row.key) ? '留空 = 不指向（回落 .env）' : '')
                    "
                  />

                  <!-- 单行还原 / 恢复默认 -->
                  <button
                    v-if="canResetRow(row)"
                    type="button"
                    :data-reset-key="row.key"
                    class="shrink-0 rounded-small border border-line px-2 py-1.5 text-xs font-medium text-muted transition-colors hover:border-line-strong hover:bg-surface-muted hover:text-ink"
                    @click="resetRow(row)"
                  >
                    {{ resetButtonLabel(row) }}
                  </button>
                </template>

                <!-- 只读值：等宽胶囊块 -->
                <div
                  v-else
                  class="flex-1 break-all rounded-control border border-line bg-surface-sunken px-3 py-2 font-mono text-xs leading-relaxed text-ink"
                >
                  {{ formatValue(row) }}
                </div>
              </div>

              <!-- 实时越界错误优先展示，否则展示范围提示 -->
              <p v-if="inlineErrorOf(row) !== null" class="text-xs text-fail">
                {{ inlineErrorOf(row) }}
              </p>
              <p
                v-else-if="isEditable(row) && kindOf(row) === 'number' && rangeHintOf(row) !== null"
                class="text-[11px] tabular-nums text-faint"
              >
                {{ rangeHintOf(row) }}
              </p>

              <p
                v-if="isEditable(row) && embeddingBatchHintOf(row, embeddingHint) !== null"
                class="text-xs leading-relaxed text-muted"
              >
                {{ embeddingBatchHintOf(row, embeddingHint) }}
              </p>

              <p
                v-if="restartNoticeOf(row) !== null"
                class="rounded-small border border-indexing-border bg-indexing-bg px-2.5 py-1 text-xs text-indexing"
              >
                {{ restartNoticeOf(row) }}
              </p>

              <p
                v-if="isRolePointerKey(row.key)"
                class="truncate font-mono text-[11px] text-faint"
                :title="row.value === null || row.value === '' ? '不指向' : String(row.value)"
              >
                当前生效：{{ row.value === null || row.value === '' ? '不指向（.env）' : row.value }}
              </p>
            </div>
          </div>
        </div>
      </article>
    </div>

    <!-- 受控研究子页底部：租户预算硬边界只读参考卡片 -->
    <article
      v-if="sectionId === 'research' && !loading && loadError === ''"
      data-card-id="research-policy-bounds"
      class="overflow-hidden rounded-xl border border-line/80 bg-surface shadow-card"
    >
      <header
        class="flex flex-wrap items-center justify-between gap-2 border-b border-line/70 bg-surface-muted/40 px-5 py-3.5"
      >
        <div>
          <div class="flex items-center gap-2">
            <h2 class="text-[14.5px] font-semibold tracking-tight text-ink">
              租户预算硬边界参考（KeyPolicy 安全护栏）
            </h2>
            <span
              class="inline-flex shrink-0 items-center whitespace-nowrap rounded-pill border border-line bg-unknown-bg px-2 py-0.5 text-[11px] font-medium text-unknown"
            >
              平台只读护栏
            </span>
          </div>
          <p class="mt-0.5 text-xs text-muted">
            以下 6 项平台硬上下界由服务端代码强制执行，各租户可在密钥配置（KeyPolicy）中于合法区间内独立微调预算，防止无界循环与失控账单。
          </p>
        </div>
      </header>

      <div class="grid grid-cols-1 divide-y divide-line/70 sm:grid-cols-2 sm:divide-y-0">
        <div
          v-for="bound in RESEARCH_POLICY_BOUNDS"
          :key="bound.key"
          :data-bound-key="bound.key"
          class="flex flex-col justify-between gap-2 border-line/70 px-5 py-3.5 sm:border-b sm:odd:border-r"
        >
          <div class="flex flex-wrap items-center justify-between gap-2">
            <span class="text-[13.5px] font-semibold text-ink">{{ bound.label }}</span>
            <div class="flex items-center gap-1.5 text-xs tabular-nums">
              <span
                class="rounded-small border border-line bg-surface-sunken px-2 py-0.5 font-mono font-medium text-ink"
              >
                {{ bound.range }}
              </span>
              <span
                class="rounded-small border border-accent/25 bg-accent-soft px-2 py-0.5 font-medium text-accent"
              >
                {{ bound.defaultText }}
              </span>
            </div>
          </div>
          <p class="text-[12.5px] leading-relaxed text-muted">{{ bound.note }}</p>
          <p class="font-mono text-[11.5px] text-faint">{{ bound.key }}</p>
        </div>
      </div>
    </article>

    <!-- 底部毛玻璃悬浮保存条 -->
    <Transition name="panel-reveal">
      <div
        v-if="dirty"
        class="pointer-events-none sticky bottom-5 z-30 flex justify-center px-2"
      >
        <div
          class="glass-chrome pointer-events-auto flex flex-wrap items-center gap-3 rounded-pill border px-4 py-2.5"
        >
          <span class="flex items-center gap-2 whitespace-nowrap text-xs font-medium text-ink">
            <span class="h-2 w-2 rounded-full bg-indexing" aria-hidden="true" />
            已修改 <span class="tabular-nums font-semibold">{{ dirtyCount }}</span> 项配置
          </span>
          <div class="flex items-center gap-2">
            <el-button size="small" :disabled="saving" @click="discardChanges">
              放弃改动
            </el-button>
            <el-button type="primary" size="small" :loading="saving" @click="save">
              预估并保存
            </el-button>
          </div>
        </div>
      </div>
    </Transition>
  </section>
</template>

<style scoped>
.mono-input :deep(.el-input__inner) {
  font-family: var(--font-mono);
  font-size: 12.5px;
}
</style>
