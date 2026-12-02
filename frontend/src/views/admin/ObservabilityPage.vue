<script setup lang="ts">
/**
 * 观测总览（管理员）：一屏回答「今天查了多少、慢在哪、谁在拖、质量如何」。
 *
 * 两层数据分开呈现，不合并成一个数：
 * - 本地事实层：来自本地检索轨迹与反馈表，零外部依赖；
 * - 观测栈层：六段耗时分位数，仅在 Langfuse 接入且凭据齐全时可用，取不到时明示原因而非画 0。
 */
import { useQuery } from '@tanstack/vue-query'
import { computed, ref } from 'vue'
import { useRouter } from 'vue-router'

import AdminHourlyChart from '../../components/AdminHourlyChart.vue'
import InfoHint from '../../components/InfoHint.vue'
import PageHeader from '../../components/PageHeader.vue'
import {
  OBS_WINDOWS,
  fetchObservabilityOverview,
  fetchObservabilityStack,
  fetchObservabilityStages,
  observabilityOverviewQueryKey,
  observabilityStackQueryKey,
  observabilityStagesQueryKey,
  type ObsWindow,
} from '../../services/adminObservability'
import { USAGE_SCOPES, type UsageScope } from '../../types/usage'
import { errorText } from '../../utils/errorText'
import { formatPercent } from '../../utils/format'

const router = useRouter()
const hours = ref<ObsWindow>(24)
const scope = ref<UsageScope>('all')

const overviewQuery = useQuery({
  queryKey: computed(() => observabilityOverviewQueryKey(hours.value, scope.value)),
  queryFn: () => fetchObservabilityOverview(hours.value, scope.value),
})
const stagesQuery = useQuery({
  queryKey: computed(() => observabilityStagesQueryKey(hours.value)),
  queryFn: () => fetchObservabilityStages(hours.value),
})
const stackQuery = useQuery({
  queryKey: observabilityStackQueryKey(),
  queryFn: fetchObservabilityStack,
})

const overview = computed(() => overviewQuery.data.value ?? null)
const stages = computed(() => stagesQuery.data.value ?? null)
const stack = computed(() => stackQuery.data.value ?? null)
const loadError = computed(() =>
  overviewQuery.isError.value ? errorText(overviewQuery.error.value) : '',
)

const isRefreshing = computed(
  () =>
    overviewQuery.isFetching.value ||
    stagesQuery.isFetching.value ||
    stackQuery.isFetching.value,
)

async function refreshAll(): Promise<void> {
  await Promise.all([overviewQuery.refetch(), stagesQuery.refetch(), stackQuery.refetch()])
}

// —— KPI ——
const ratesMeaningful = computed(() => overview.value?.rates_meaningful ?? false)

const degradedRate = computed(() => {
  const data = overview.value
  if (data === null || data.total === 0 || !ratesMeaningful.value) return null
  return data.degraded / data.total
})

function ms(value: number | null | undefined): string {
  if (value === null || value === undefined) return '—'
  return value >= 1000 ? `${(value / 1000).toFixed(2)} s` : `${value.toFixed(0)} ms`
}

function rate(value: number | null | undefined): string {
  return formatPercent(value)
}

function countText(value: number | null | undefined): string {
  if (value === null || value === undefined) return '—'
  return value.toLocaleString('zh-CN')
}

// —— 趋势峰值 ——
const hourlyRows = computed(() => overview.value?.hourly ?? [])
const trendMax = computed(() =>
  hourlyRows.value.length === 0
    ? 0
    : Math.max(...hourlyRows.value.map((row) => row.total)),
)

// —— 5 行水平评分分布（5★ → 1★，彻底避免垂直百分比高度 0px 塌陷）——
const ratingRows = computed(() => {
  const histogram = overview.value?.ratings.histogram ?? {}
  const scores = [5, 4, 3, 2, 1] as const
  const counts = scores.map((score) => Number(histogram[String(score)] ?? 0))
  const total = counts.reduce((acc, n) => acc + n, 0)
  const max = Math.max(...counts, 1)
  return scores.map((score, index) => {
    const count = counts[index]
    return {
      score,
      count,
      widthPct: count === 0 ? 0 : Math.max((count / max) * 100, 4),
      sharePct: total === 0 ? 0 : Math.round((count / total) * 100),
    }
  })
})

// —— 六段耗时 ——
const stageRows = computed(() =>
  (stages.value?.stages ?? []).filter((stage) => stage.samples > 0),
)
const stageUnavailable = computed(
  () => stages.value !== null && stages.value.source === 'none',
)
const stageReasonText = computed(() => {
  const reason = stages.value?.reason
  if (reason === 'stack_not_configured') {
    return '观测栈未接入：把 TRACE_SINK 设为 langfuse 并配好凭据后，这里才有数据。'
  }
  if (reason === 'stack_unreachable') {
    return '观测栈这次取不到：可能不可达或凭据失效。本地事实层的数字不受影响。'
  }
  return '观测栈层暂无数据。'
})

function shareBarWidth(share: number | null | undefined): string {
  if (share === null || share === undefined || share <= 0) return '0%'
  return `${Math.min(Math.max(share * 100, 2), 100).toFixed(1)}%`
}

function onWindowChange(value: ObsWindow): void {
  hours.value = value
}

function openTenant(tenantId: string): void {
  void router.push(`/admin/usage/${encodeURIComponent(tenantId)}`)
}
</script>

<template>
  <section class="space-y-6">
    <PageHeader title="观测总览">
      <template #badge>
        <InfoHint
          text="本地事实层来自检索账本与评分表（零外部依赖）；六段耗时层在接入 Langfuse 且凭据齐全时可用。"
          label="观测总览口径说明"
        />
      </template>
      <template #actions>
        <RouterLink
          to="/admin/traces"
          class="inline-flex items-center rounded-small border border-line bg-surface px-2.5 py-1 text-xs font-medium text-ink transition-colors hover:border-accent hover:text-accent"
        >
          检索记录 →
        </RouterLink>
        <el-radio-group v-model="scope" size="small">
          <el-radio-button v-for="item in USAGE_SCOPES" :key="item.value" :value="item.value">
            {{ item.label }}
          </el-radio-button>
        </el-radio-group>
        <el-select
          :model-value="hours"
          size="small"
          class="!w-28"
          @update:model-value="onWindowChange"
        >
          <el-option
            v-for="option in OBS_WINDOWS"
            :key="option"
            :value="option"
            :label="`近 ${option} 小时`"
          />
        </el-select>
        <el-button size="small" :loading="isRefreshing" @click="refreshAll">
          刷新
        </el-button>
      </template>
    </PageHeader>

    <div v-if="loadError !== ''" class="callout callout--fail space-y-2" role="alert">
      <p>观测总览读取失败：{{ loadError }}</p>
      <el-button size="small" @click="refreshAll">重试</el-button>
    </div>

    <template v-else>
      <!-- KPI 卡片：含加载骨架 -->
      <div class="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <template v-if="overviewQuery.isPending.value">
          <div v-for="n in 4" :key="n" class="card card-body space-y-2.5">
            <div class="h-3.5 w-20 animate-pulse rounded bg-surface-sunken" />
            <div class="h-7 w-28 animate-pulse rounded bg-surface-sunken" />
            <div class="h-3 w-36 animate-pulse rounded bg-surface-sunken" />
          </div>
        </template>

        <template v-else>
          <div class="card card-body">
            <p class="metric-label">请求数</p>
            <p class="metric-value mt-1 text-[26px]">{{ countText(overview?.total) }}</p>
            <p class="mt-1 text-xs tabular-nums text-muted">
              <span class="text-ok">成功 {{ countText(overview?.ok ?? 0) }}</span>
              <span aria-hidden="true"> · </span>
              <span :class="(overview?.failed ?? 0) > 0 ? 'text-fail' : 'text-muted'">
                失败 {{ countText(overview?.failed ?? 0) }}
              </span>
              <template v-if="(overview?.unknown_code ?? 0) > 0">
                <span aria-hidden="true"> · </span>未统计 {{ countText(overview?.unknown_code) }}
              </template>
            </p>
          </div>

          <div class="card card-body">
            <p class="metric-label">P50 耗时</p>
            <p class="metric-value mt-1 text-[26px]">{{ ms(overview?.latency.p50) }}</p>
            <p class="mt-1 text-xs tabular-nums text-muted">
              P95 {{ ms(overview?.latency.p95) }} · 最慢 {{ ms(overview?.latency.worst) }}
            </p>
          </div>

          <div class="card card-body">
            <p class="metric-label">
              降级率<template v-if="!ratesMeaningful">（仅成功）</template>
            </p>
            <p
              class="metric-value mt-1 text-[26px]"
              :class="{
                'text-muted': !ratesMeaningful,
                'text-indexing': ratesMeaningful && degradedRate !== null && degradedRate > 0.1,
              }"
            >
              {{ rate(degradedRate) }}
            </p>
            <p class="mt-1 text-xs tabular-nums text-muted">
              <template v-if="ratesMeaningful">
                {{ countText(overview?.degraded ?? 0) }} 次降级
              </template>
              <template v-else>切到「只看成功」才有意义</template>
            </p>
          </div>

          <div class="card card-body">
            <p class="metric-label">平均评分</p>
            <p class="metric-value mt-1 text-[26px]">
              {{
                overview?.ratings.average === null || overview?.ratings.average === undefined
                  ? '—'
                  : overview.ratings.average
              }}
            </p>
            <p class="mt-1 text-xs tabular-nums text-muted">
              {{ countText(overview?.ratings.count ?? 0) }} 条评分
            </p>
          </div>
        </template>
      </div>

      <div class="grid items-start gap-6 lg:grid-cols-[minmax(0,1fr)_320px]">
        <div class="space-y-6">
          <!-- 每小时检索量：ECharts 面积折线图 -->
          <section class="card card-body">
            <div class="mb-3 flex flex-wrap items-baseline justify-between gap-2">
              <h2 class="section-title">每小时检索量</h2>
              <span class="text-xs tabular-nums text-muted">
                峰值 {{ countText(trendMax) }}
              </span>
            </div>

            <div
              v-if="overviewQuery.isPending.value"
              class="h-[220px] animate-pulse rounded-control bg-surface-sunken"
            />
            <div
              v-else-if="hourlyRows.length === 0"
              class="py-12 text-center text-sm text-muted"
            >
              窗口内还没有检索记录。
            </div>
            <AdminHourlyChart v-else :rows="hourlyRows" :height="220" />
          </section>

          <!-- 六段耗时：行内占比条 -->
          <section class="card card-body">
            <div class="flex flex-wrap items-center justify-between gap-2">
              <h2 class="section-title">六段耗时</h2>
              <span
                class="whitespace-nowrap rounded-pill border px-2.5 py-0.5 text-[11px] font-medium"
                :class="
                  stages?.source === 'langfuse'
                    ? 'border-ok-border bg-ok-bg text-ok'
                    : 'border-line bg-unknown-bg text-muted'
                "
              >
                {{ stages?.source === 'langfuse' ? '来自观测栈' : '未接入' }}
              </span>
            </div>

            <div
              v-if="stagesQuery.isPending.value"
              class="mt-4 space-y-2.5"
            >
              <div
                v-for="n in 4"
                :key="n"
                class="h-8 animate-pulse rounded bg-surface-sunken"
              />
            </div>

            <div
              v-else-if="stageUnavailable"
              class="callout callout--info mt-4"
            >
              {{ stageReasonText }}
            </div>

            <div
              v-else-if="stageRows.length === 0"
              class="py-8 text-center text-sm text-muted"
            >
              窗口内暂无分阶段耗时样本。
            </div>

            <div v-else class="mt-4 overflow-x-auto">
              <table class="w-full border-collapse text-sm">
                <thead>
                  <tr>
                    <th class="th-label border-b border-line px-2 py-2 text-left">阶段</th>
                    <th class="th-label border-b border-line px-2 py-2 text-right">样本</th>
                    <th class="th-label border-b border-line px-2 py-2 text-right">P50</th>
                    <th class="th-label border-b border-line px-2 py-2 text-right">P95</th>
                    <th class="th-label w-44 border-b border-line px-2 py-2 text-right">占六段之和</th>
                  </tr>
                </thead>
                <tbody>
                  <tr
                    v-for="stage in stageRows"
                    :key="stage.name"
                    class="border-t border-line transition-colors duration-150 hover:bg-surface-muted/60"
                  >
                    <td class="px-2 py-2.5 font-mono text-xs font-medium text-ink">
                      {{ stage.name }}
                    </td>
                    <td class="px-2 py-2.5 text-right text-xs tabular-nums text-muted">
                      {{ countText(stage.samples) }}
                    </td>
                    <td class="px-2 py-2.5 text-right tabular-nums text-ink">
                      {{ ms(stage.p50) }}
                    </td>
                    <td class="px-2 py-2.5 text-right tabular-nums text-muted">
                      {{ ms(stage.p95) }}
                    </td>
                    <td class="px-2 py-2.5">
                      <div class="flex items-center justify-end gap-2.5">
                        <div class="h-1.5 w-20 overflow-hidden rounded-full bg-surface-sunken">
                          <div
                            class="h-full rounded-full bg-accent"
                            :style="{ width: shareBarWidth(stage.share) }"
                          />
                        </div>
                        <span class="w-11 text-right text-xs tabular-nums text-muted">
                          {{ rate(stage.share) }}
                        </span>
                      </div>
                    </td>
                  </tr>
                </tbody>
              </table>
            </div>
          </section>

          <!-- 租户榜：整行可点击下钻至租户用量详情 -->
          <section class="card card-body">
            <div class="flex flex-wrap items-baseline justify-between gap-2">
              <h2 class="section-title">租户榜（按调用量）</h2>
              <span class="text-xs text-muted">点击租户查看用量详情</span>
            </div>

            <div v-if="overviewQuery.isPending.value" class="mt-4 space-y-2.5">
              <div
                v-for="n in 4"
                :key="n"
                class="h-8 animate-pulse rounded bg-surface-sunken"
              />
            </div>

            <div
              v-else-if="(overview?.by_tenant.length ?? 0) === 0"
              class="py-8 text-center text-sm text-muted"
            >
              窗口内没有记录。
            </div>

            <div v-else class="mt-3 overflow-x-auto">
              <table class="w-full border-collapse text-sm">
                <thead>
                  <tr>
                    <th class="th-label border-b border-line px-2 py-2 text-left">租户</th>
                    <th class="th-label border-b border-line px-2 py-2 text-right">检索</th>
                    <th class="th-label border-b border-line px-2 py-2 text-right">降级率</th>
                    <th class="th-label border-b border-line px-2 py-2 text-right">平均耗时</th>
                    <th class="th-label w-32 border-b border-line px-2 py-2 text-right" />
                  </tr>
                </thead>
                <tbody>
                  <tr
                    v-for="row in overview?.by_tenant ?? []"
                    :key="row.tenant_id"
                    class="cursor-pointer border-t border-line transition-colors duration-150 hover:bg-surface-muted/70"
                    @click="openTenant(row.tenant_id)"
                  >
                    <td class="max-w-[220px] px-2 py-2.5">
                      <RouterLink
                        :to="`/admin/usage/${encodeURIComponent(row.tenant_id)}`"
                        class="block truncate font-mono text-xs font-medium text-ink transition-colors hover:text-accent"
                        :title="row.tenant_id"
                        @click.stop
                      >
                        {{ row.tenant_id }}
                      </RouterLink>
                    </td>
                    <td class="px-2 py-2.5 text-right tabular-nums text-ink">
                      {{ countText(row.total) }}
                    </td>
                    <td
                      class="px-2 py-2.5 text-right tabular-nums"
                      :class="
                        row.degraded_rate !== null && row.degraded_rate > 0.1
                          ? 'font-medium text-indexing'
                          : 'text-muted'
                      "
                    >
                      {{ rate(row.degraded_rate) }}
                    </td>
                    <td class="px-2 py-2.5 text-right tabular-nums text-muted">
                      {{ ms(row.avg_latency_ms) }}
                    </td>
                    <td class="whitespace-nowrap px-2 py-2.5 text-right text-xs">
                      <div class="inline-flex items-center justify-end gap-2.5">
                        <RouterLink
                          :to="{ path: '/admin/traces', query: { tenant_id: row.tenant_id } }"
                          class="text-accent hover:underline"
                          @click.stop
                        >
                          检索记录
                        </RouterLink>
                        <span class="text-muted">用量 →</span>
                      </div>
                    </td>
                  </tr>
                </tbody>
              </table>
            </div>
          </section>
        </div>

        <!-- 右栏：5 行水平评分分布 + 观测栈状态 -->
        <div class="space-y-6">
          <section class="card card-body">
            <div class="flex items-baseline justify-between gap-2">
              <h2 class="section-title">评分分布</h2>
              <span class="text-xs tabular-nums text-muted">
                共 {{ countText(overview?.ratings.count ?? 0) }} 条
              </span>
            </div>

            <div v-if="overviewQuery.isPending.value" class="mt-4 space-y-3">
              <div
                v-for="n in 5"
                :key="n"
                class="h-4 animate-pulse rounded bg-surface-sunken"
              />
            </div>

            <!-- 5 行水平分布条（5★ → 1★），免疫百分比高度塌陷 -->
            <div v-else class="mt-4 space-y-2.5">
              <div
                v-for="bar in ratingRows"
                :key="bar.score"
                class="flex items-center gap-2.5 text-xs"
              >
                <span class="w-8 shrink-0 whitespace-nowrap font-medium tabular-nums text-ink">
                  {{ bar.score }}★
                </span>
                <div class="h-2 flex-1 overflow-hidden rounded-full bg-surface-sunken">
                  <div
                    class="h-full rounded-full bg-accent transition-[width] duration-200"
                    :style="{ width: `${bar.widthPct}%` }"
                  />
                </div>
                <span class="w-10 shrink-0 text-right font-medium tabular-nums text-ink">
                  {{ bar.count }}
                </span>
                <span class="w-9 shrink-0 text-right tabular-nums text-faint">
                  {{ bar.sharePct }}%
                </span>
              </div>
            </div>
          </section>

          <section class="card card-body">
            <h2 class="section-title">观测栈</h2>

            <div v-if="stackQuery.isPending.value" class="mt-3 space-y-2.5">
              <div v-for="n in 3" :key="n" class="h-4 animate-pulse rounded bg-surface-sunken" />
            </div>

            <template v-else>
              <dl class="mt-3 space-y-2.5 text-sm">
                <div class="flex items-center justify-between gap-2">
                  <dt class="text-muted">去向</dt>
                  <dd class="mono-tag">{{ stack?.sink ?? '—' }}</dd>
                </div>
                <div class="flex items-center justify-between gap-2">
                  <dt class="text-muted">凭据</dt>
                  <dd>
                    <span
                      class="whitespace-nowrap rounded-pill border px-2 py-0.5 text-[11px] font-medium"
                      :class="
                        stack?.has_keys
                          ? 'border-ok-border bg-ok-bg text-ok'
                          : 'border-indexing-border bg-indexing-bg text-indexing'
                      "
                    >
                      {{ stack?.has_keys ? '已配置' : '未配置' }}
                    </span>
                  </dd>
                </div>
                <div class="flex items-center justify-between gap-2">
                  <dt class="text-muted">观测栈层</dt>
                  <dd>
                    <span
                      class="whitespace-nowrap rounded-pill border px-2 py-0.5 text-[11px] font-medium"
                      :class="
                        stack?.stack_layer_available
                          ? 'border-ok-border bg-ok-bg text-ok'
                          : 'border-line bg-unknown-bg text-muted'
                      "
                    >
                      {{ stack?.stack_layer_available ? '可用' : '不可用' }}
                    </span>
                  </dd>
                </div>
              </dl>

              <a
                v-if="stack?.langfuse_host"
                :href="stack.langfuse_host"
                target="_blank"
                rel="noopener noreferrer"
                class="mt-4 inline-flex items-center gap-1 text-xs font-medium text-accent hover:underline"
              >
                打开 Langfuse ↗
              </a>
            </template>
          </section>
        </div>
      </div>
    </template>
  </section>
</template>
