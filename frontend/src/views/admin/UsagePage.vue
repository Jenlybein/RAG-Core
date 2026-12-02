<script setup lang="ts">
/**
 * 站点用量（管理员）：全站调用量、四本账汇总、健康告警与租户排名下钻。
 *
 * 与观测页的分工：观测页看「质量」（降级、空结果、评分、六段耗时），这一页看「量」——
 * 全站用了多少、四本账各自消耗多少、谁在拖、有没有需要关注的事。
 */
import { useQuery } from '@tanstack/vue-query'
import { computed, ref } from 'vue'
import { useRouter } from 'vue-router'

import InfoHint from '../../components/InfoHint.vue'
import PageHeader from '../../components/PageHeader.vue'
import UsageChart from '../../components/UsageChart.vue'
import {
  SERIES_ACCENT,
  SERIES_TEAL,
  SERIES_VIOLET,
  SERIES_WARM,
} from '../../lib/charts'
import { fetchSiteUsage, fetchTenantRanking, usageQueryKey } from '../../services/usageService'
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

const router = useRouter()
const window = ref<UsageWindow>('1d')

const siteQuery = useQuery({
  queryKey: computed(() => usageQueryKey('site', window.value)),
  queryFn: () => fetchSiteUsage(window.value),
})
const rankingQuery = useQuery({
  queryKey: computed(() => usageQueryKey('tenants', window.value)),
  queryFn: () => fetchTenantRanking(window.value),
})

const site = computed(() => siteQuery.data.value ?? null)
const ranking = computed(() => rankingQuery.data.value?.tenants ?? [])
const loadError = computed(() =>
  siteQuery.isError.value ? errorText(siteQuery.error.value) : '',
)
const totals = computed(() => site.value?.totals ?? null)

const isRefreshing = computed(
  () => siteQuery.isFetching.value || rankingQuery.isFetching.value,
)
const hasSiteActivity = computed(() => hasUsageActivity(site.value))
const siteTrendHint = computed(() => {
  const tail = site.value?.partialLastBucket ? '当前最后一桶仍在统计中。' : ''
  return `左轴为全站检索、重排、大模型调用次数（堆叠）；右轴为切块消耗（token，无消耗时自动隐藏）。${tail}`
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

function alertCalloutClass(level: string): string {
  if (level === 'error') return 'callout--fail'
  if (level === 'warn') return 'callout--warn'
  return 'callout--info'
}

function successRateClass(rate: number | null | undefined): string {
  if (rate === null || rate === undefined) return 'text-muted'
  if (rate >= 0.95) return 'text-ok font-medium'
  if (rate >= 0.9) return 'text-indexing font-medium'
  return 'text-fail font-medium'
}

function openTenant(tenantId: string): void {
  void router.push(`/admin/usage/${encodeURIComponent(tenantId)}`)
}

async function refreshAll(): Promise<void> {
  await Promise.all([siteQuery.refetch(), rankingQuery.refetch()])
}
</script>

<template>
  <section class="space-y-6">
    <PageHeader title="站点用量">
      <template #actions>
        <el-radio-group v-model="window" size="small">
          <el-radio-button v-for="item in USAGE_WINDOWS" :key="item.value" :value="item.value">
            {{ item.label }}
          </el-radio-button>
        </el-radio-group>
        <el-button size="small" :loading="isRefreshing" @click="refreshAll">
          刷新
        </el-button>
      </template>
    </PageHeader>

    <div v-if="loadError !== ''" class="callout callout--fail space-y-2" role="alert">
      <p>站点用量读取失败：{{ loadError }}</p>
      <el-button size="small" @click="refreshAll">重试</el-button>
    </div>

    <template v-else>
      <!-- KPI 卡片 + 加载骨架 -->
      <div class="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <template v-if="siteQuery.isPending.value">
          <div v-for="n in 4" :key="n" class="card card-body space-y-2.5">
            <div class="h-3.5 w-20 animate-pulse rounded bg-surface-sunken" />
            <div class="h-7 w-28 animate-pulse rounded bg-surface-sunken" />
            <div class="h-3 w-24 animate-pulse rounded bg-surface-sunken" />
          </div>
        </template>

        <template v-else>
          <div class="card card-body">
            <p class="metric-label">站点调用</p>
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
            <p class="metric-label">{{ p95Label(site?.p95Source ?? 'exact') }}</p>
            <p class="metric-value mt-1 text-[26px]">{{ formatMs(totals?.p95Ms) }}</p>
          </div>
        </template>
      </div>

      <!-- 需要看一眼（语义 callout 列表） -->
      <section v-if="(site?.alerts.length ?? 0) > 0" class="card card-body space-y-2.5">
        <h2 class="section-title">需要看一眼</h2>
        <div class="space-y-2">
          <div
            v-for="alert in site?.alerts ?? []"
            :key="alert.kind + alert.message"
            class="callout"
            :class="alertCalloutClass(alert.level)"
          >
            {{ alert.message }}
          </div>
        </div>
      </section>

      <!-- 全站趋势 + 四本账色点汇总条 -->
      <section class="card card-body space-y-4">
        <div class="flex flex-wrap items-center justify-between gap-3">
          <div class="flex flex-wrap items-center gap-2">
            <div class="flex items-center gap-1.5">
              <h2 class="section-title">全站趋势</h2>
              <InfoHint label="全站趋势图表说明" :text="siteTrendHint" />
            </div>
            <span class="text-xs text-muted">{{ sourceLabel(site?.source ?? 'events') }}</span>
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
          v-if="siteQuery.isPending.value"
          class="h-[240px] animate-pulse rounded-control bg-surface-sunken"
        />
        <div
          v-else-if="!hasSiteActivity"
          class="flex h-[240px] items-center justify-center rounded-control border border-dashed border-line text-sm text-faint"
        >
          这个窗口内全站没有调用记录。
        </div>
        <UsageChart
          v-else
          :buckets="site?.buckets ?? []"
          :bucket-width="site?.bucket"
          kind="stacked"
          :height="240"
        />
      </section>

      <!-- 租户排名表 -->
      <section class="card overflow-hidden">
        <div class="card-body flex flex-wrap items-center justify-between gap-2 pb-3">
          <h2 class="section-title">租户排名</h2>
        </div>

        <div v-if="rankingQuery.isPending.value" class="space-y-2.5 px-5 pb-5">
          <div
            v-for="n in 4"
            :key="n"
            class="h-9 animate-pulse rounded bg-surface-sunken"
          />
        </div>

        <div v-else class="px-5 pb-5">
          <el-table
            :data="ranking"
            size="small"
            row-class-name="cursor-pointer"
            empty-text="这个窗口内没有租户调用过"
            @row-click="(row: { tenantId: string }) => openTenant(row.tenantId)"
          >
            <el-table-column label="租户" min-width="220">
              <template #default="{ row }">
                <span class="block truncate font-mono text-xs font-medium text-ink" :title="row.tenantId">
                  {{ row.tenantId }}
                </span>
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
            <el-table-column label="P95" width="110" align="right">
              <template #default="{ row }">
                <span class="tabular-nums text-muted">{{ formatMs(row.p95Ms) }}</span>
              </template>
            </el-table-column>
            <el-table-column label="" width="88" align="right">
              <template #default="{ row }">
                <RouterLink
                  :to="`/admin/usage/${encodeURIComponent(row.tenantId)}`"
                  class="whitespace-nowrap text-xs font-medium text-accent hover:underline"
                  @click.stop
                >
                  详情 →
                </RouterLink>
              </template>
            </el-table-column>
          </el-table>
        </div>
      </section>
    </template>
  </section>
</template>
