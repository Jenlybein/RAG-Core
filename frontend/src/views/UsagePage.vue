<script setup lang="ts">
/**
 * 用量总览（租户，第 14 步 #203）。
 *
 * 复用 `UsageMetricsBoard` 与 `QuotaPanel`，下方按 Key 明细表支持整行点击与 `<RouterLink>` 下钻。
 */
import { useQuery } from '@tanstack/vue-query'
import { computed, ref } from 'vue'
import { useRouter } from 'vue-router'

import PageHeader from '../components/PageHeader.vue'
import QuotaPanel from '../components/QuotaPanel.vue'
import UsageMetricsBoard from '../components/UsageMetricsBoard.vue'
import { fetchTenantUsage, usageQueryKey } from '../services/usageService'
import { USAGE_WINDOWS, type UsageWindow } from '../types/usage'
import { errorText } from '../utils/errorText'
import { formatCount, formatRatio } from '../utils/usageFormat'

const router = useRouter()
const window = ref<UsageWindow>('1d')

const query = useQuery({
  queryKey: computed(() => usageQueryKey('tenant', window.value)),
  queryFn: () => fetchTenantUsage(window.value),
})

const data = computed(() => query.data.value ?? null)
const loadError = computed(() => (query.isError.value ? errorText(query.error.value) : ''))

function openKey(keyId: string): void {
  if (keyId === '') return
  void router.push(`/usage/keys/${encodeURIComponent(keyId)}`)
}
</script>

<template>
  <section class="space-y-5">
    <PageHeader title="用量">
      <template #actions>
        <el-radio-group v-model="window" size="small">
          <el-radio-button v-for="item in USAGE_WINDOWS" :key="item.value" :value="item.value">
            {{ item.label }}
          </el-radio-button>
        </el-radio-group>
        <el-button size="small" :loading="query.isFetching.value" @click="query.refetch()">
          刷新
        </el-button>
      </template>
    </PageHeader>

    <div v-if="loadError !== ''" role="alert" class="callout callout--fail">
      {{ loadError }}
    </div>

    <template v-else>
      <UsageMetricsBoard
        :data="data"
        :loading="query.isPending.value"
        empty-text="这个窗口内还没有调用记录。"
      />

      <QuotaPanel />

      <section class="card overflow-hidden">
        <div class="flex flex-wrap items-center justify-between gap-2 border-b border-line px-5 py-3.5">
          <h2 class="section-title">API Key 消耗分布</h2>
        </div>
        <div class="px-2 pb-2 pt-1">
          <el-table
            :data="data?.keys ?? []"
            size="small"
            :row-class-name="({ row }: { row: { keyId: string } }) => (row.keyId ? 'cursor-pointer' : '')"
            empty-text="这个窗口内没有 Key 调用过"
            @row-click="(row: { keyId: string }) => openKey(row.keyId)"
          >
            <el-table-column label="Key" min-width="200">
              <template #default="{ row }">
                <RouterLink
                  v-if="row.keyId"
                  :to="`/usage/keys/${encodeURIComponent(row.keyId)}`"
                  class="font-medium text-ink transition-colors duration-150 hover:text-accent"
                  @click.stop
                >
                  {{ row.label ?? '（未命名）' }}
                </RouterLink>
                <span v-else class="font-medium text-muted">非 Key 调用（开发/内部）</span>
                <code v-if="row.masked" class="mono-tag ml-2 text-[11px] text-muted">
                  {{ row.masked }}
                </code>
              </template>
            </el-table-column>

            <el-table-column label="调用" width="110" align="right" class-name="num-end">
              <template #default="{ row }">
                <span class="tabular-nums text-ink">{{ formatCount(row.requests) }}</span>
              </template>
            </el-table-column>

            <el-table-column label="成功率" width="110" align="right" class-name="num-end">
              <template #default="{ row }">
                <span class="tabular-nums text-ink">{{ formatRatio(row.successRate) }}</span>
              </template>
            </el-table-column>

            <el-table-column label="状态" width="120">
              <template #default="{ row }">
                <span
                  class="inline-flex items-center rounded-pill border px-2 py-0.5 text-[11px] font-medium"
                  :class="
                    !row.keyId || row.deleted
                      ? 'border-unknown-border bg-unknown-bg text-unknown'
                      : 'border-ok-border bg-ok-bg text-ok'
                  "
                >
                  {{ !row.keyId ? '无 Key' : row.deleted ? '已删除（历史）' : '在用' }}
                </span>
              </template>
            </el-table-column>

            <el-table-column label="" width="44" align="right">
              <template #default="{ row }">
                <span v-if="row.keyId" class="text-sm text-faint" aria-hidden="true">›</span>
              </template>
            </el-table-column>
          </el-table>
        </div>
      </section>
    </template>
  </section>
</template>
