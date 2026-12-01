<script setup lang="ts">
/**
 * 检索参数页：可搜索、可筛选的分组设置检查器（替代旧 4 列表格）。
 *
 * 核心业务契约保持不变：
 * 1. 分组顺序照后端（locked → restart → hot），空组不渲染；
 * 2. 每行展示服务端白名单给的 `why`；
 * 3. 两步保存（`useDryRunSave`：试算 → 有影响才确认 → 真写）；
 * 4. 区分热生效（使用 `cache_ttl_seconds`）、Worker 批大小（`EMBEDDING_BATCH_SIZE`）、需重启三类提示；
 * 5. 非法行标红提示 `invalid_reason` 并说明已回退 `.env`；
 * 6. 仅 `isEditable(row)` 的行可编辑，脏态底部滑出悬浮保存条。
 */
import { useQuery, useQueryClient } from '@tanstack/vue-query'
import { ElMessage } from 'element-plus'
import { computed, h, reactive, ref, watch } from 'vue'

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
import { MODEL_VENDORS } from '../../utils/modelsPage'
import {
  EMBEDDING_BATCH_SIZE_KEY,
  embeddingBatchHintOf,
  groupByTier,
  isEditable,
  isRolePointerKey,
  kindOf,
  restartNoticeOf,
  validateHotValue,
} from '../../utils/settingsTier'

type SettingFilter = 'all' | 'hot' | 'restart' | 'locked' | 'db' | 'alert'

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

const groups = computed(() => {
  const data = settingsQuery.data.value
  if (data === undefined) return []

  const metaByTier = new Map(data.groups.map((group) => [group.tier, group]))
  return groupByTier(data.groups.flatMap((group) => group.settings)).map((group) => {
    const meta = metaByTier.get(group.tier)
    return {
      tier: group.tier,
      title: meta?.title ?? group.tier,
      rows: group.rows,
    }
  })
})

const allRows = computed(() => groups.value.flatMap((group) => group.rows))

// ───────────────────────────────────────────────── 搜索与筛选

const searchQuery = ref('')
const filterMode = ref<SettingFilter>('all')

function isRowAlert(row: SettingRow): boolean {
  return row.invalid || (row.tier === 'restart' && row.source === 'db')
}

const filterChips = computed(() => {
  const rows = allRows.value
  return [
    { value: 'all' as const, label: '全部', count: rows.length },
    { value: 'hot' as const, label: '可热生效', count: rows.filter((r) => r.tier === 'hot').length },
    { value: 'restart' as const, label: '需重启', count: rows.filter((r) => r.tier === 'restart').length },
    { value: 'locked' as const, label: '只读', count: rows.filter((r) => r.tier === 'locked').length },
    { value: 'db' as const, label: '面板覆盖', count: rows.filter((r) => r.source === 'db').length },
    { value: 'alert' as const, label: '异常', count: rows.filter(isRowAlert).length },
  ]
})

function matchesFilter(row: SettingRow): boolean {
  if (filterMode.value === 'hot' && row.tier !== 'hot') return false
  if (filterMode.value === 'restart' && row.tier !== 'restart') return false
  if (filterMode.value === 'locked' && row.tier !== 'locked') return false
  if (filterMode.value === 'db' && row.source !== 'db') return false
  if (filterMode.value === 'alert' && !isRowAlert(row)) return false

  const kw = searchQuery.value.trim().toLowerCase()
  if (kw !== '') {
    const hitKey = row.key.toLowerCase().includes(kw)
    const hitWhy = row.why.toLowerCase().includes(kw)
    if (!hitKey && !hitWhy) return false
  }
  return true
}

const filteredGroups = computed(() =>
  groups.value
    .map((group) => ({
      ...group,
      rows: group.rows.filter(matchesFilter),
    }))
    .filter((group) => group.rows.length > 0),
)

// ───────────────────────────────────────────────── 草稿与差异

const textDrafts = reactive<Record<string, string>>({})
const numberDrafts = reactive<Record<string, number>>({})
const boolDrafts = reactive<Record<string, boolean>>({})

const VALUE_DOMAINS: Record<string, readonly string[]> = {
  RETRIEVAL_MODE: ['vector', 'bm25', 'hybrid'],
  LLM_PROVIDER: MODEL_VENDORS,
  KEYWORD_SEARCH_PROVIDER: ['none', 'elasticsearch'],
}

function domainOf(row: SettingRow): readonly string[] | null {
  return VALUE_DOMAINS[row.key] ?? null
}

function resetDrafts(rows: readonly SettingRow[]): void {
  for (const row of rows) {
    if (!isEditable(row)) continue
    if (typeof row.value === 'boolean') {
      boolDrafts[row.key] = row.value
    } else if (typeof row.value === 'number') {
      numberDrafts[row.key] = row.value
    } else {
      textDrafts[row.key] = row.value === null ? '' : String(row.value)
    }
  }
}

function discardChanges(): void {
  resetDrafts(allRows.value)
}

watch(
  groups,
  (current) => {
    resetDrafts(current.flatMap((group) => group.rows))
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
  for (const group of groups.value) {
    for (const row of group.rows) {
      if (!isEditable(row)) continue
      const next = inputValueOf(row)
      if (!sameValue(row, next)) {
        values[row.key] = next
      }
    }
  }
  return values
})

const dirtyCount = computed(() => Object.keys(changes.value).length)
const dirty = computed(() => dirtyCount.value > 0)

function isRowDirty(row: SettingRow): boolean {
  return row.key in changes.value
}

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

function formatValue(row: SettingRow): string {
  if (row.value === null) return '不指向（回落 .env）'
  if (typeof row.value === 'boolean') return row.value ? '已开启 (true)' : '已关闭 (false)'
  if (row.value === '') return '（空）'
  return String(row.value)
}

function rangeHintOf(row: SettingRow): string | null {
  if (row.minimum !== null && row.maximum !== null) {
    return `允许范围：${row.minimum} ~ ${row.maximum}`
  }
  if (row.minimum !== null) return `下限：≥ ${row.minimum}`
  if (row.maximum !== null) return `上限：≤ ${row.maximum}`
  return null
}

// ───────────────────────────────────────────────── 折叠控制

const openGroups = ref<string[]>(['hot'])

const allOpen = computed(
  () =>
    filteredGroups.value.length > 0 &&
    filteredGroups.value.every((group) => openGroups.value.includes(group.tier)),
)

function toggleAll(): void {
  openGroups.value = allOpen.value ? [] : filteredGroups.value.map((group) => group.tier)
}

// 搜索或切换特定快筛时，自动展开命中的分组，避免结果藏在折叠里
watch([searchQuery, filterMode], ([kw, mode]) => {
  if (kw.trim() !== '' || mode !== 'all') {
    openGroups.value = filteredGroups.value.map((group) => group.tier)
  }
})

function alertCountOf(group: { tier: string; rows: readonly SettingRow[] }): number {
  return group.rows.filter(isRowAlert).length
}

function writableCountOf(group: { tier: string; rows: readonly SettingRow[] }): number {
  return group.rows.filter((row) => isEditable(row)).length
}

function dirtyCountOf(group: { rows: readonly SettingRow[] }): number {
  return group.rows.filter((row) => isRowDirty(row)).length
}

function tierBadgeClass(tier: string): string {
  if (tier === 'hot') return 'border-ok-border bg-ok-bg text-ok'
  if (tier === 'restart') return 'border-indexing-border bg-indexing-bg text-indexing'
  return 'border-line bg-unknown-bg text-unknown'
}

function tierBadgeText(tier: string): string {
  if (tier === 'hot') return '热生效'
  if (tier === 'restart') return '待重启'
  return '只读'
}

// ───────────────────────────────────────────────── 保存

async function save(): Promise<void> {
  const values = { ...changes.value }
  const keys = Object.keys(values)
  if (keys.length === 0) {
    ElMessage.info('没有改动，未发送请求')
    return
  }

  for (const group of groups.value) {
    for (const row of group.rows) {
      if (!(row.key in values)) continue
      const check = validateHotValue(row, values[row.key])
      if (!check.ok) {
        ElMessage.warning(`${row.key}：${check.message}`)
        return
      }
      values[row.key] = check.value
    }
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
  if (restart.includes(EMBEDDING_BATCH_SIZE_KEY)) parts.push('已保存，需重启 Worker 生效')
  if (restart.some((key) => key !== EMBEDDING_BATCH_SIZE_KEY)) parts.push('已保存，待重启生效')
  ElMessage.success(parts.length > 0 ? parts.join('；') : note || '已保存')
}

async function refresh(): Promise<void> {
  await settingsQuery.refetch()
}
</script>

<template>
  <section class="space-y-6 pb-16">
    <PageHeader title="检索参数" subtitle="查看并调整白名单运行时配置；可热生效项保存后无需重启服务。">
      <template #actions>
        <el-button size="small" :loading="settingsQuery.isFetching.value" @click="refresh">
          刷新
        </el-button>
      </template>
    </PageHeader>

    <section class="card card-body space-y-5">
      <!-- 顶部过滤工具栏：关键字搜索 + 分段快筛 + 展开/收起全部 -->
      <div class="flex flex-col gap-3 border-b border-line/70 pb-4">
        <div class="flex flex-wrap items-center justify-between gap-3">
          <el-input
            v-model="searchQuery"
            size="small"
            clearable
            placeholder="搜索配置键或说明…"
            class="!w-full sm:!w-72"
          />

          <el-button
            v-if="filteredGroups.length > 0"
            size="small"
            @click="toggleAll"
          >
            {{ allOpen ? '收起全部' : '展开全部' }}
          </el-button>
        </div>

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

      <!-- 加载骨架 -->
      <div v-if="loading" class="space-y-3 py-2">
        <div
          v-for="n in 5"
          :key="n"
          class="flex flex-col justify-between gap-3 rounded-control border border-line bg-surface-muted/50 p-4 sm:flex-row sm:items-center"
        >
          <div class="space-y-2">
            <div class="h-4 w-48 animate-pulse rounded bg-surface-sunken" />
            <div class="h-3 w-80 max-w-full animate-pulse rounded bg-surface-sunken" />
          </div>
          <div class="h-8 w-full animate-pulse rounded bg-surface-sunken sm:w-80" />
        </div>
      </div>

      <div v-else-if="loadError !== ''" class="callout callout--fail space-y-2" role="alert">
        <p>检索参数读取失败：{{ loadError }}</p>
        <el-button size="small" @click="refresh">重试</el-button>
      </div>

      <div v-else-if="filteredGroups.length === 0" class="py-10 text-center">
        <p class="text-sm font-medium text-ink">没有匹配的配置项</p>
        <p class="mt-1 text-xs text-muted">试试清除搜索关键词或切回「全部」。</p>
      </div>

      <!-- 分组检查器 -->
      <el-collapse v-else v-model="openGroups">
        <el-collapse-item
          v-for="group in filteredGroups"
          :key="group.tier"
          :name="group.tier"
        >
          <template #title>
            <div class="flex flex-wrap items-center gap-2 py-1.5">
              <span class="text-[14px] font-semibold tracking-tight text-ink">
                {{ group.title }}
              </span>
              <span
                class="whitespace-nowrap rounded-pill border px-2 py-0.5 text-[11px] font-medium"
                :class="tierBadgeClass(group.tier)"
              >
                {{ tierBadgeText(group.tier) }}
              </span>
              <span class="whitespace-nowrap text-xs tabular-nums text-muted">
                {{ group.rows.length }} 项
              </span>
              <span
                v-if="group.tier !== 'hot' && writableCountOf(group) > 0"
                class="whitespace-nowrap rounded-pill border border-ok-border bg-ok-bg px-2 py-0.5 text-[11px] font-medium text-ok"
              >
                {{ writableCountOf(group) }} 项可改
              </span>
              <span
                v-if="dirtyCountOf(group) > 0"
                class="whitespace-nowrap rounded-pill border border-indexing-border bg-indexing-bg px-2 py-0.5 text-[11px] font-medium text-indexing"
              >
                {{ dirtyCountOf(group) }} 项已修改
              </span>
              <span
                v-if="alertCountOf(group) > 0"
                class="whitespace-nowrap rounded-pill border border-fail-border bg-fail-bg px-2 py-0.5 text-[11px] font-medium text-fail"
              >
                {{ alertCountOf(group) }} 项需注意
              </span>
            </div>
          </template>

          <div class="divide-y divide-line/80">
            <div
              v-for="row in group.rows"
              :key="row.key"
              class="flex flex-col gap-3 rounded-small px-2 py-4 transition-colors duration-150 sm:flex-row sm:items-start sm:justify-between"
              :class="[
                row.invalid ? 'bg-fail-bg/50' : '',
                isRowDirty(row) && !row.invalid ? 'bg-indexing-bg/35' : '',
              ]"
            >
              <!-- 左列：配置键 + 状态徽章 + 说明 -->
              <div class="min-w-0 flex-1 space-y-1.5 sm:pr-6">
                <div class="flex flex-wrap items-center gap-2">
                  <code class="break-all font-mono text-[13.5px] font-semibold text-ink">
                    {{ row.key }}
                  </code>

                  <span
                    class="inline-flex shrink-0 items-center whitespace-nowrap rounded-pill border px-2 py-0.5 text-[11px] font-medium"
                    :class="
                      row.source === 'db'
                        ? 'border-accent/25 bg-accent-soft text-accent'
                        : 'border-line bg-unknown-bg text-muted'
                    "
                  >
                    {{ row.source === 'db' ? '面板覆盖' : '.env' }}
                  </span>

                  <span
                    v-if="isRowDirty(row)"
                    class="inline-flex shrink-0 items-center whitespace-nowrap rounded-pill border border-indexing-border bg-indexing-bg px-2 py-0.5 text-[11px] font-medium text-indexing"
                  >
                    已修改
                  </span>

                  <span
                    v-if="group.tier === 'restart' && row.source === 'db'"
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
                  {{ row.why }}
                </p>

                <div v-if="row.invalid" class="callout callout--fail !py-1.5 !text-xs">
                  库里那一行被丢弃：{{ row.invalid_reason }}；当前已回退到 .env 值。
                </div>
              </div>

              <!-- 右列：固定宽度输入或只读值块（确保长模型名 / UUID 零截断） -->
              <div class="w-full shrink-0 space-y-1.5 sm:w-[340px]">
                <template v-if="isEditable(row)">
                  <div
                    v-if="kindOf(row) === 'boolean'"
                    class="flex h-9 items-center justify-between rounded-control border border-line bg-surface-muted/70 px-3"
                  >
                    <span
                      class="text-xs font-medium"
                      :class="boolDrafts[row.key] ? 'text-ok' : 'text-muted'"
                    >
                      {{ boolDrafts[row.key] ? '已开启' : '已关闭' }}
                    </span>
                    <el-switch v-model="boolDrafts[row.key]" />
                  </div>

                  <template v-else-if="kindOf(row) === 'number'">
                    <el-input-number
                      v-model="numberDrafts[row.key]"
                      controls-position="right"
                      class="!w-full"
                      :min="row.minimum ?? undefined"
                      :max="row.maximum ?? undefined"
                    />
                    <p
                      v-if="rangeHintOf(row) !== null"
                      class="text-[11px] tabular-nums text-faint"
                    >
                      {{ rangeHintOf(row) }}
                    </p>
                  </template>

                  <el-select
                    v-else-if="domainOf(row) !== null"
                    v-model="textDrafts[row.key]"
                    class="!w-full"
                  >
                    <el-option
                      v-for="option in domainOf(row) ?? []"
                      :key="option"
                      :value="option"
                      :label="option"
                    />
                  </el-select>

                  <el-input
                    v-else
                    v-model="textDrafts[row.key]"
                    class="mono-input !w-full"
                    :placeholder="
                      isRolePointerKey(row.key) ? '留空 = 不指向（回落 .env）' : ''
                    "
                  />

                  <p
                    v-if="embeddingBatchHintOf(row, embeddingHint) !== null"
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
                </template>

                <!-- 只读值：内凹等宽代码块 -->
                <div
                  v-else
                  class="break-all rounded-control border border-line bg-surface-sunken px-3 py-2 font-mono text-xs leading-relaxed text-ink"
                >
                  {{ formatValue(row) }}
                </div>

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
        </el-collapse-item>
      </el-collapse>
    </section>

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
