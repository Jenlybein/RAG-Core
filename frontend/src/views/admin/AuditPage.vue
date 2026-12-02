<script setup lang="ts">
/**
 * 审计日志页：只读，不提供任何写入口。
 *
 * 分页与动作过滤均在服务端做（`limit` / `offset` / `action`）。
 * 展开行默认展示结构化键级 Diff 表（字段 | 改动前 → 改动后），并附带完整 JSON 切换。
 */
import { useQuery } from '@tanstack/vue-query'
import { computed, onBeforeUnmount, ref, watch } from 'vue'

import PageHeader from '../../components/PageHeader.vue'
import { auditLogsQueryKey, fetchAuditLogs } from '../../services/consoleAdmin'
import type { AuditLogFilters, AuditLogItem } from '../../types/consoleAdmin'
import { formatDateTime } from '../../utils/datetime'
import { errorText } from '../../utils/errorText'

const SYSTEM_ACTOR_TOKEN = '__system__'

const pageSize = ref(20)
const page = ref(1)
const actionFilter = ref('')
const keywordInput = ref('')
const debouncedKeyword = ref('')
const actorFilter = ref('')
const dateRange = ref<[Date, Date] | null>(null)

let keywordTimer: ReturnType<typeof setTimeout> | null = null
watch(keywordInput, (val) => {
  if (keywordTimer !== null) clearTimeout(keywordTimer)
  keywordTimer = setTimeout(() => {
    debouncedKeyword.value = val.trim()
  }, 280)
})
onBeforeUnmount(() => {
  if (keywordTimer !== null) clearTimeout(keywordTimer)
})

function applyKeywordNow(): void {
  if (keywordTimer !== null) clearTimeout(keywordTimer)
  debouncedKeyword.value = keywordInput.value.trim()
}

const dateShortcuts = [
  {
    text: '近 24 小时',
    value: () => {
      const end = new Date()
      const start = new Date(end.getTime() - 24 * 3600 * 1000)
      return [start, end]
    },
  },
  {
    text: '近 7 天',
    value: () => {
      const end = new Date()
      const start = new Date(end.getTime() - 7 * 24 * 3600 * 1000)
      return [start, end]
    },
  },
  {
    text: '近 30 天',
    value: () => {
      const end = new Date()
      const start = new Date(end.getTime() - 30 * 24 * 3600 * 1000)
      return [start, end]
    },
  },
]

const activeFilters = computed<AuditLogFilters>(() => ({
  action: actionFilter.value || undefined,
  q: debouncedKeyword.value || undefined,
  actor_id: actorFilter.value.trim() || undefined,
  start_at: dateRange.value?.[0] ? dateRange.value[0].toISOString() : undefined,
  end_at: dateRange.value?.[1] ? dateRange.value[1].toISOString() : undefined,
}))

const hasActiveFilters = computed(
  () =>
    actionFilter.value !== '' ||
    keywordInput.value.trim() !== '' ||
    actorFilter.value.trim() !== '' ||
    dateRange.value !== null,
)

function resetFilters(): void {
  if (keywordTimer !== null) clearTimeout(keywordTimer)
  actionFilter.value = ''
  keywordInput.value = ''
  debouncedKeyword.value = ''
  actorFilter.value = ''
  dateRange.value = null
  page.value = 1
}

const offset = computed(() => (page.value - 1) * pageSize.value)

const auditQuery = useQuery({
  queryKey: computed(() => auditLogsQueryKey(pageSize.value, offset.value, activeFilters.value)),
  queryFn: () => fetchAuditLogs(pageSize.value, offset.value, activeFilters.value),
})

const rows = computed(() => auditQuery.data.value?.audit_logs ?? [])
const total = computed(() => auditQuery.data.value?.total ?? 0)
const loading = computed(() => auditQuery.isPending.value)
const loadError = computed(() =>
  auditQuery.isError.value ? errorText(auditQuery.error.value) : '',
)

watch([pageSize, actionFilter, debouncedKeyword, actorFilter, dateRange], () => {
  page.value = 1
})

const actionOptions = computed(() => {
  const actions = new Set<string>(auditQuery.data.value?.available_actions ?? [])
  for (const log of rows.value) actions.add(log.action)
  if (actionFilter.value !== '') actions.add(actionFilter.value)
  return [...actions].sort()
})

const actorOptions = computed(() => {
  const seen = new Set<string>()
  for (const log of rows.value) {
    if (log.actor_id) seen.add(log.actor_id)
  }
  return [...seen].sort()
})

function actorLabel(actorId: string | null): string {
  return actorId ?? '系统'
}

/** 动作语义色胶囊：破坏/停用偏红，创建/启用偏绿，查看敏感信息偏琥珀，常规修改走主色。 */
function actionPillClass(action: string): string {
  const lower = action.toLowerCase()
  if (/(delete|remove|disable|revoke|drop|purge)/.test(lower)) {
    return 'border-fail-border bg-fail-bg text-fail'
  }
  if (/(create|enable|issue|add)/.test(lower)) {
    return 'border-ok-border bg-ok-bg text-ok'
  }
  if (/(reveal|secret|rotate|reset)/.test(lower)) {
    return 'border-indexing-border bg-indexing-bg text-indexing'
  }
  return 'border-line bg-accent-soft text-accent'
}

const expandedId = ref<string | null>(null)
const showRawJsonMap = ref<Record<string, boolean>>({})

function toggleExpand(auditId: string): void {
  expandedId.value = expandedId.value === auditId ? null : auditId
}

function toggleRawJson(auditId: string): void {
  showRawJsonMap.value[auditId] = !showRawJsonMap.value[auditId]
}

function isRawJsonVisible(log: AuditLogItem): boolean {
  if (changedKeys(log).length === 0) return true
  return Boolean(showRawJsonMap.value[log.audit_id])
}

function changedKeys(log: AuditLogItem): string[] {
  const before = log.before ?? {}
  const after = log.after ?? {}
  const keys = new Set([...Object.keys(before), ...Object.keys(after)])
  return [...keys].filter(
    (key) => JSON.stringify(before[key]) !== JSON.stringify(after[key]),
  )
}

function hasSnapshot(log: AuditLogItem): boolean {
  return log.before !== null || log.after !== null
}

function formatDiffCell(value: unknown): string {
  if (value === undefined) return '（无）'
  if (value === null) return 'null'
  if (typeof value === 'string') return value === '' ? '""' : value
  if (typeof value === 'boolean' || typeof value === 'number') return String(value)
  return JSON.stringify(value)
}

function prettyJson(value: Record<string, unknown> | null): string {
  if (value === null) return '（无）'
  return JSON.stringify(value, null, 2)
}

async function refresh(): Promise<void> {
  await auditQuery.refetch()
}
</script>

<template>
  <section class="space-y-6">
    <PageHeader title="审计日志" subtitle="记录后台写操作与敏感读取，支持按关键词、动作、操作者与时间范围筛选并展开查看字段差异。">
      <template #actions>
        <el-button size="small" :loading="auditQuery.isFetching.value" @click="refresh">
          刷新
        </el-button>
      </template>
    </PageHeader>

    <section class="card card-body space-y-4">
      <div class="flex flex-wrap items-center justify-between gap-2.5 text-sm">
        <div class="flex flex-wrap items-center gap-2.5">
          <el-input
            v-model="keywordInput"
            size="small"
            clearable
            data-testid="audit-search-input"
            placeholder="搜索目标 / 动作 / 操作者…"
            class="!w-56"
            @keyup.enter="applyKeywordNow"
          />

          <el-select
            v-model="actionFilter"
            size="small"
            clearable
            filterable
            data-testid="audit-action-select"
            placeholder="全部动作"
            class="!w-48"
          >
            <el-option
              v-for="action in actionOptions"
              :key="action"
              :value="action"
              :label="action"
            />
          </el-select>

          <el-select
            v-model="actorFilter"
            size="small"
            clearable
            filterable
            allow-create
            default-first-option
            data-testid="audit-actor-select"
            placeholder="全部操作者"
            class="!w-44"
          >
            <el-option :value="SYSTEM_ACTOR_TOKEN" label="系统（无操作者）" />
            <el-option
              v-for="actor in actorOptions"
              :key="actor"
              :value="actor"
              :label="actor"
            />
          </el-select>

          <el-date-picker
            v-model="dateRange"
            type="datetimerange"
            size="small"
            range-separator="至"
            start-placeholder="开始时间"
            end-placeholder="结束时间"
            :shortcuts="dateShortcuts"
            class="!w-80"
          />

          <el-button
            v-if="hasActiveFilters"
            size="small"
            data-testid="audit-reset-btn"
            @click="resetFilters"
          >
            重置
          </el-button>
        </div>

        <div class="flex items-center gap-3">
          <label class="flex items-center gap-1.5 text-xs text-muted">
            <span class="whitespace-nowrap">每页</span>
            <el-select v-model="pageSize" size="small" class="!w-24">
              <el-option v-for="n in [20, 50, 100, 200]" :key="n" :value="n" :label="`${n} 条`" />
            </el-select>
          </label>
          <span class="whitespace-nowrap text-xs tabular-nums text-muted">共 {{ total }} 条</span>
        </div>
      </div>

      <!-- 加载骨架 -->
      <div v-if="loading" class="space-y-2.5 py-2">
        <div
          v-for="n in 6"
          :key="n"
          class="flex items-center justify-between gap-4 rounded-control border border-line bg-surface-muted/50 px-3.5 py-3"
        >
          <div class="h-3.5 w-32 animate-pulse rounded bg-surface-sunken" />
          <div class="h-5 w-32 animate-pulse rounded-pill bg-surface-sunken" />
          <div class="h-3.5 w-44 animate-pulse rounded bg-surface-sunken" />
          <div class="h-3.5 w-24 animate-pulse rounded bg-surface-sunken" />
          <div class="h-5 w-20 animate-pulse rounded-pill bg-surface-sunken" />
        </div>
      </div>

      <div v-else-if="loadError !== ''" class="callout callout--fail space-y-2" role="alert">
        <p>审计列表读取失败：{{ loadError }}</p>
        <el-button size="small" @click="refresh">重试</el-button>
      </div>

      <template v-else>
        <div v-if="rows.length === 0" class="py-10 text-center">
          <p class="text-[15px] font-semibold text-ink">没有记录</p>
          <p class="mx-auto mt-1.5 max-w-md text-xs leading-relaxed text-muted">
            {{ hasActiveFilters ? '没有匹配当前筛选条件的审计记录。' : '还没有审计记录。' }}
          </p>
        </div>

        <div v-else class="overflow-x-auto">
          <table class="min-w-full text-sm">
            <thead>
              <tr>
                <th class="th-label w-40 whitespace-nowrap px-3 py-2.5 text-left">时间</th>
                <th class="th-label w-44 whitespace-nowrap px-3 py-2.5 text-left">动作</th>
                <th class="th-label px-3 py-2.5 text-left">目标</th>
                <th class="th-label w-36 whitespace-nowrap px-3 py-2.5 text-left">操作者</th>
                <th class="th-label w-32 whitespace-nowrap px-3 py-2.5 text-right">改动</th>
              </tr>
            </thead>
            <tbody>
              <template v-for="log in rows" :key="log.audit_id">
                <tr
                  class="border-t border-line align-middle transition-colors duration-150"
                  :class="[
                    hasSnapshot(log) ? 'cursor-pointer hover:bg-surface-muted/70' : '',
                    expandedId === log.audit_id
                      ? 'border-l-2 border-l-accent bg-surface-muted/50'
                      : '',
                  ]"
                  @click="hasSnapshot(log) ? toggleExpand(log.audit_id) : undefined"
                >
                  <td class="w-40 whitespace-nowrap px-3 py-3 text-xs tabular-nums text-muted">
                    {{ formatDateTime(log.created_at) }}
                  </td>
                  <td class="w-44 whitespace-nowrap px-3 py-3">
                    <span
                      class="inline-flex items-center whitespace-nowrap rounded-pill border px-2 py-0.5 font-mono text-[11px] font-medium"
                      :class="actionPillClass(log.action)"
                    >
                      {{ log.action }}
                    </span>
                  </td>
                  <td class="max-w-[220px] px-3 py-3">
                    <span
                      class="block truncate font-mono text-xs text-ink"
                      :title="log.target"
                    >
                      {{ log.target }}
                    </span>
                  </td>
                  <td class="w-36 whitespace-nowrap px-3 py-3 text-xs">
                    <span
                      class="block max-w-[136px] truncate"
                      :class="log.actor_id === null ? 'text-faint' : 'text-muted'"
                      :title="actorLabel(log.actor_id)"
                    >
                      {{ actorLabel(log.actor_id) }}
                    </span>
                  </td>
                  <td class="w-32 whitespace-nowrap px-3 py-3 text-right text-xs">
                    <button
                      v-if="hasSnapshot(log)"
                      type="button"
                      class="pressable inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded-pill border border-line bg-surface-muted px-2.5 py-0.5 text-xs text-ink hover:border-line-strong"
                      :aria-expanded="expandedId === log.audit_id"
                      @click.stop="toggleExpand(log.audit_id)"
                    >
                      <span v-if="changedKeys(log).length > 0" class="tabular-nums">
                        {{ changedKeys(log).length }} 项变更
                      </span>
                      <span v-else>查看快照</span>
                      <svg
                        class="h-3 w-3 shrink-0 text-muted transition-transform duration-150"
                        :class="expandedId === log.audit_id ? 'rotate-180' : ''"
                        viewBox="0 0 12 12"
                        fill="none"
                        stroke="currentColor"
                        stroke-width="1.6"
                        stroke-linecap="round"
                        stroke-linejoin="round"
                        aria-hidden="true"
                      >
                        <path d="M2.5 4.5 6 8l3.5-3.5" />
                      </svg>
                    </button>
                    <span v-else class="text-faint">—</span>
                  </td>
                </tr>

                <!-- 展开行：结构化键级 Diff 表 + 完整 JSON 折叠切换 -->
                <tr
                  v-if="expandedId === log.audit_id"
                  class="border-l-2 border-l-accent bg-surface-muted/70"
                >
                  <td colspan="5" class="px-4 py-4">
                    <div class="space-y-3">
                      <div
                        v-if="changedKeys(log).length > 0"
                        class="overflow-x-auto rounded-control border border-line bg-surface"
                      >
                        <table class="min-w-full text-xs">
                          <thead>
                            <tr class="border-b border-line bg-surface-muted/70">
                              <th class="th-label w-48 px-3 py-2 text-left">字段</th>
                              <th class="th-label px-3 py-2 text-left">改动前</th>
                              <th class="th-label w-8 px-1 py-2 text-center" aria-hidden="true" />
                              <th class="th-label px-3 py-2 text-left">改动后</th>
                            </tr>
                          </thead>
                          <tbody>
                            <tr
                              v-for="key in changedKeys(log)"
                              :key="key"
                              class="border-t border-line/70 align-top"
                            >
                              <td class="px-3 py-2 font-mono font-medium text-ink">
                                {{ key }}
                              </td>
                              <td class="px-3 py-2">
                                <span
                                  class="inline-block max-w-md break-all rounded-small bg-fail-bg px-2 py-0.5 font-mono text-fail"
                                >
                                  {{ formatDiffCell(log.before?.[key]) }}
                                </span>
                              </td>
                              <td class="px-1 py-2 text-center text-faint" aria-hidden="true">
                                →
                              </td>
                              <td class="px-3 py-2">
                                <span
                                  class="inline-block max-w-md break-all rounded-small bg-ok-bg px-2 py-0.5 font-mono text-ok"
                                >
                                  {{ formatDiffCell(log.after?.[key]) }}
                                </span>
                              </td>
                            </tr>
                          </tbody>
                        </table>
                      </div>

                      <div class="flex items-center justify-between gap-2">
                        <span v-if="changedKeys(log).length === 0" class="text-xs text-muted">
                          完整快照
                        </span>
                        <span v-else class="text-xs text-muted">
                          共 {{ changedKeys(log).length }} 个字段发生变化
                        </span>
                        <button
                          v-if="changedKeys(log).length > 0"
                          type="button"
                          class="pressable text-xs font-medium text-accent hover:underline"
                          @click="toggleRawJson(log.audit_id)"
                        >
                          {{ isRawJsonVisible(log) ? '收起完整 JSON' : '查看完整 JSON' }}
                        </button>
                      </div>

                      <div
                        v-if="isRawJsonVisible(log)"
                        class="grid gap-3 sm:grid-cols-2"
                      >
                        <div>
                          <p class="mb-1 text-xs font-medium text-muted">改动前（原始 JSON）</p>
                          <pre
                            class="max-h-64 overflow-auto rounded-control border border-line bg-surface-sunken p-3 font-mono text-xs leading-relaxed text-ink"
                          >{{ prettyJson(log.before) }}</pre>
                        </div>
                        <div>
                          <p class="mb-1 text-xs font-medium text-muted">改动后（原始 JSON）</p>
                          <pre
                            class="max-h-64 overflow-auto rounded-control border border-line bg-surface-sunken p-3 font-mono text-xs leading-relaxed text-ink"
                          >{{ prettyJson(log.after) }}</pre>
                        </div>
                      </div>
                    </div>
                  </td>
                </tr>
              </template>
            </tbody>
          </table>
        </div>

        <div v-if="total > pageSize" class="flex justify-end pt-2">
          <el-pagination
            v-model:current-page="page"
            :page-size="pageSize"
            :total="total"
            layout="prev, pager, next"
            background
            small
          />
        </div>
      </template>
    </section>
  </section>
</template>
