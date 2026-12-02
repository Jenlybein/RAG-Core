<script setup lang="ts">
/**
 * 管理员下钻到某个租户：面包屑返回「站点用量」、固定标题「租户用量」+ 可复制租户 ID 徽章，
 * 四本账拆分汇总、趋势图与该租户的 Key 消耗明细。
 */
import { useQuery } from '@tanstack/vue-query'
import { ElMessage } from 'element-plus'
import { computed, onBeforeUnmount, ref } from 'vue'
import { useRoute } from 'vue-router'

import InfoHint from '../../components/InfoHint.vue'
import PageHeader, { type PageBreadcrumb } from '../../components/PageHeader.vue'
import UsageChart from '../../components/UsageChart.vue'
import {
  SERIES_ACCENT,
  SERIES_TEAL,
  SERIES_VIOLET,
  SERIES_WARM,
} from '../../lib/charts'
import { fetchTenantUsageDetail, usageQueryKey } from '../../services/usageService'
import { USAGE_WINDOWS, type UsageWindow } from '../../types/usage'
import { errorText } from '../../utils/errorText'
import {
  formatCount,
  formatMs,
  formatRatio,
  formatTokens,
  hasUsageActivity,
  p95Label,
  sourceLabel,
} from '../../utils/usageFormat'

const route = useRoute()
const tenantId = computed(() => String(route.params.tenantId ?? ''))
const window = ref<UsageWindow>('1d')

const breadcrumbs: readonly PageBreadcrumb[] = [
  { label: '站点用量', to: '/admin/usage' },
  { label: '租户详情' },
]

const query = useQuery({
  queryKey: computed(() => usageQueryKey('tenant-detail', window.value, tenantId.value)),
  queryFn: () => fetchTenantUsageDetail(tenantId.value, window.value),
  enabled: computed(() => tenantId.value !== ''),
})

const data = computed(() => query.data.value ?? null)
const loadError = computed(() => (query.isError.value ? errorText(query.error.value) : ''))
const totals = computed(() => data.value?.totals ?? null)
const hasTenantActivity = computed(() => hasUsageActivity(data.value))
const tenantTrendHint = computed(() => {
  const tail = data.value?.partialLastBucket ? '当前最后一桶仍在统计中。' : ''
  return `左轴为检索、重排、大模型调用次数（堆叠）；右轴为切块消耗（token，无消耗时自动隐藏）。${tail}`
})

const ledgerItems = computed(() => {
  const t = totals.value
  return [
    {
      key: 'retrieve',
      label: '检索',
      color: SERIES_ACCENT,
      value: t === null ? '—' : `${formatCount(t.meterR)} 次`,
    },
    {
      key: 'rerank',
      label: '重排',
      color: SERIES_WARM,
      value: t === null ? '—' : `${formatCount(t.meterRr)} 次`,
    },
    {
      key: 'llm',
      label: '大模型',
      color: SERIES_VIOLET,
      value: t === null ? '—' : `${formatCount(t.meterLlm)} 次`,
    },
    {
      key: 'chunk',
      label: '切块',
      color: SERIES_TEAL,
      value: t === null ? '—' : `${formatTokens(t.meterChunk)} tok`,
    },
  ]
})

function successRateClass(rate: number | null | undefined): string {
  if (rate === null || rate === undefined) return 'text-muted'
  if (rate >= 0.95) return 'text-ok font-medium'
  if (rate >= 0.9) return 'text-indexing font-medium'
  return 'text-fail font-medium'
}

// ── 复制租户 ID ──
const copied = ref(false)
let copyTimer: ReturnType<typeof setTimeout> | null = null

function clearCopyTimer(): void {
  if (copyTimer !== null) {
    clearTimeout(copyTimer)
    copyTimer = null
  }
}

async function copyTenantId(): Promise<void> {
  if (tenantId.value === '') return
  try {
    await navigator.clipboard.writeText(tenantId.value)
    clearCopyTimer()
    copied.value = true
    copyTimer = setTimeout(() => {
      copied.value = false
      copyTimer = null
    }, 2000)
  } catch {
    ElMessage.error('复制失败，请手动选中复制')
  }
}

async function refresh(): Promise<void> {
  await query.refetch()
}

onBeforeUnmount(() => {
  clearCopyTimer()
})
</script>

<template>
  <section class="space-y-6">
    <PageHeader title="租户用量" :breadcrumbs="breadcrumbs">
      <template #badge>
        <button
          v-if="tenantId !== ''"
          type="button"
          class="pressable inline-flex max-w-full items-center gap-1.5 rounded-pill border border-line bg-surface-sunken px-2.5 py-0.5 font-mono text-xs text-ink hover:border-line-strong"
          :title="`点击复制租户 ID：${tenantId}`"
          @click="copyTenantId"
        >
          <span class="truncate">{{ tenantId }}</span>
          <span
            class="shrink-0 whitespace-nowrap text-[11px] font-sans font-medium"
            :class="copied ? 'text-ok' : 'text-accent'"
          >
            {{ copied ? '已复制' : '复制' }}
          </span>
        </button>
      </template>

      <template #actions>
        <el-radio-group v-model="window" size="small">
          <el-radio-button v-for="item in USAGE_WINDOWS" :key="item.value" :value="item.value">
            {{ item.label }}
          </el-radio-button>
        </el-radio-group>
        <el-button size="small" :loading="query.isFetching.value" @click="refresh">
          刷新
        </el-button>
      </template>
    </PageHeader>

    <div v-if="loadError !== ''" class="callout callout--fail space-y-2" role="alert">
      <p>租户用量读取失败：{{ loadError }}</p>
      <el-button size="small" @click="refresh">重试</el-button>
    </div>

    <template v-else>
      <!-- KPI 卡片 + 加载骨架 -->
      <div class="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <template v-if="query.isPending.value">
          <div v-for="n in 4" :key="n" class="card card-body space-y-2.5">
            <div class="h-3.5 w-20 animate-pulse rounded bg-surface-sunken" />
            <div class="h-7 w-28 animate-pulse rounded bg-surface-sunken" />
            <div class="h-3 w-24 animate-pulse rounded bg-surface-sunken" />
          </div>
        </template>

        <template v-else>
          <div class="card card-body">
            <p class="metric-label">调用次数</p>
            <p class="metric-value mt-1 text-[26px]">{{ formatCount(totals?.requests) }}</p>
            <p class="mt-1 text-xs tabular-nums text-muted">
              <span :class="(totals?.failed ?? 0) > 0 ? 'text-fail' : 'text-muted'">
                失败 {{ formatCount(totals?.failed) }} 次
              </span>
            </p>
          </div>

          <div class="card card-body">
            <div class="flex items-center gap-1.5">
              <p class="metric-label">成功率</p>
              <InfoHint
                label="成功率统计口径"
                text="仅以结局已知的请求作为分母；历史无业务码记录不计入成功或失败。"
              />
            </div>
            <p
              class="metric-value mt-1 text-[26px]"
              :class="successRateClass(totals?.successRate)"
            >
              {{ formatRatio(totals?.successRate) }}
            </p>
            <p v-if="(totals?.unknownCode ?? 0) > 0" class="mt-1 text-xs tabular-nums text-muted">
              其中 {{ formatCount(totals?.unknownCode) }} 次未统计
            </p>
          </div>

          <div class="card card-body">
            <p class="metric-label">P50 耗时</p>
            <p class="metric-value mt-1 text-[26px]">{{ formatMs(totals?.p50Ms) }}</p>
          </div>

          <div class="card card-body">
            <p class="metric-label">{{ p95Label(data?.p95Source ?? 'exact') }}</p>
            <p class="metric-value mt-1 text-[26px]">{{ formatMs(totals?.p95Ms) }}</p>
          </div>
        </template>
      </div>

      <!-- 趋势 + 四本账汇总条 -->
      <section class="card card-body space-y-4">
        <div class="flex flex-wrap items-center justify-between gap-3">
          <div class="flex flex-wrap items-center gap-2">
            <div class="flex items-center gap-1.5">
              <h2 class="section-title">四本账</h2>
              <InfoHint label="四本账图表说明" :text="tenantTrendHint" />
            </div>
            <span class="text-xs text-muted">{{ sourceLabel(data?.source ?? 'events') }}</span>
          </div>

          <div class="flex flex-wrap items-center gap-2">
            <span
              v-for="item in ledgerItems"
              :key="item.key"
              class="inline-flex items-center gap-1.5 whitespace-nowrap rounded-pill border border-line bg-surface-muted px-2.5 py-0.5 text-xs tabular-nums"
            >
              <span
                class="h-2 w-2 shrink-0 rounded-full"
                :style="{ backgroundColor: item.color }"
                aria-hidden="true"
              />
              <span class="text-muted">{{ item.label }}</span>
              <span class="font-medium text-ink">{{ item.value }}</span>
            </span>
          </div>
        </div>

        <div
          v-if="query.isPending.value"
          class="h-[220px] animate-pulse rounded-control bg-surface-sunken"
        />
        <div
          v-else-if="!hasTenantActivity"
          class="flex h-[220px] items-center justify-center rounded-control border border-dashed border-line text-sm text-faint"
        >
          这个窗口内该租户没有调用记录。
        </div>
        <UsageChart
          v-else
          :buckets="data?.buckets ?? []"
          :bucket-width="data?.bucket"
          kind="stacked"
          :height="220"
        />
      </section>

      <!-- API Key 消耗分布 -->
      <section class="card overflow-hidden">
        <div class="card-body flex flex-wrap items-center justify-between gap-2 pb-3">
          <div class="flex items-center gap-1.5">
            <h2 class="section-title">API Key 消耗分布</h2>
            <InfoHint
              label="历史 Key 说明"
              text="已删除的 API Key 仍保留历史调用账目。"
            />
          </div>
        </div>

        <div v-if="query.isPending.value" class="space-y-2.5 px-5 pb-5">
          <div
            v-for="n in 3"
            :key="n"
            class="h-9 animate-pulse rounded bg-surface-sunken"
          />
        </div>

        <div v-else class="px-5 pb-5">
          <el-table :data="data?.keys ?? []" size="small" empty-text="这个窗口内没有 Key 调用过">
            <el-table-column label="Key" min-width="220">
              <template #default="{ row }">
                <div class="flex flex-wrap items-center gap-2">
                  <span class="font-medium" :class="row.keyId ? 'text-ink' : 'text-muted'">
                    {{ row.keyId ? (row.label ?? '（未命名）') : '非 Key 调用（开发/内部）' }}
                  </span>
                  <span v-if="row.masked" class="mono-tag">{{ row.masked }}</span>
                </div>
              </template>
            </el-table-column>
            <el-table-column label="调用" width="110" align="right">
              <template #default="{ row }">
                <span class="tabular-nums text-ink">{{ formatCount(row.requests) }}</span>
              </template>
            </el-table-column>
            <el-table-column label="成功率" width="110" align="right">
              <template #default="{ row }">
                <span class="tabular-nums" :class="successRateClass(row.successRate)">
                  {{ formatRatio(row.successRate) }}
                </span>
              </template>
            </el-table-column>
            <el-table-column label="状态" width="130" align="right">
              <template #default="{ row }">
                <span
                  class="inline-flex items-center whitespace-nowrap rounded-pill border px-2 py-0.5 text-[11px] font-medium"
                  :class="
                    !row.keyId || row.deleted
                      ? 'border-line bg-unknown-bg text-unknown'
                      : 'border-ok-border bg-ok-bg text-ok'
                  "
                >
                  {{ !row.keyId ? '无 Key' : row.deleted ? '已删除（历史）' : '在用' }}
                </span>
              </template>
            </el-table-column>
          </el-table>
        </div>
      </section>
    </template>
  </section>
</template>
