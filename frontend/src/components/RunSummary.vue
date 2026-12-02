<script setup lang="ts">
/**
 * 运行摘要（只读）：把一次响应的 `metadata` 摊成字段清单。
 * 顶部提供 `trace_id` 一键复制与直达检索记录页面的联动链接；
 * 英文码（mode / vector_store / degraded_reason / empty_reason）一律照原文显示。
 */
import { ElMessage } from 'element-plus'
import { computed, ref } from 'vue'

import InfoHint from './InfoHint.vue'
import type { RetrievalMetadata } from '../types/retrieval'
import { buildRunSummary } from '../utils/format'

const props = defineProps<{
  metadata: RetrievalMetadata
}>()

const rows = computed(() => buildRunSummary(props.metadata))
const degraded = computed(() => props.metadata.retrieval.degraded)
const degradedReason = computed(() => props.metadata.retrieval.degraded_reason)
const hasTenantPolicy = computed(() => props.metadata.tenant_policy !== undefined)
const traceId = computed(() => props.metadata.trace_id)
const shortTraceId = computed(() =>
  traceId.value.length > 12 ? `${traceId.value.slice(0, 8)}…${traceId.value.slice(-4)}` : traceId.value,
)
const copied = ref(false)

const policyHintText = computed(() =>
  hasTenantPolicy.value
    ? 'tenant_policy 为本次实际生效的参数（重排或改写可能被能力或套餐上限裁掉）。'
    : '本次响应未返回 tenant_policy：仅经套餐门禁解析的调用才包含策略回显。',
)

async function copyTraceId(): Promise<void> {
  if (!traceId.value) return
  try {
    await navigator.clipboard.writeText(traceId.value)
    copied.value = true
    ElMessage.success('已复制 trace_id')
    setTimeout(() => {
      copied.value = false
    }, 1500)
  } catch {
    ElMessage.error('浏览器没有授予剪贴板权限，未能复制')
  }
}
</script>

<template>
  <div class="space-y-3">
    <!-- 顶部 trace_id 一键复制 + 直达检索记录 -->
    <div
      v-if="traceId"
      class="flex items-center justify-between gap-2 rounded-control border border-line/80 bg-surface-muted/80 px-2.5 py-2 text-xs"
    >
      <div class="flex min-w-0 items-center gap-1.5">
        <span class="shrink-0 text-muted">trace_id</span>
        <code
          class="truncate font-mono text-[11.5px] text-ink tabular-nums"
          :title="traceId"
        >
          {{ shortTraceId }}
        </code>
      </div>
      <div class="flex shrink-0 items-center gap-2">
        <button
          type="button"
          data-testid="copy-trace-id"
          class="pressable rounded-small border border-line bg-surface px-2 py-0.5 text-[11px] font-medium text-muted transition-colors duration-150 hover:border-line-strong hover:text-ink"
          @click="copyTraceId"
        >
          {{ copied ? '已复制' : '复制' }}
        </button>
        <RouterLink
          data-testid="trace-link"
          :to="{ path: '/traces', query: { trace_id: traceId } }"
          class="pressable inline-flex items-center gap-0.5 text-[11.5px] font-medium text-accent transition-colors duration-150 hover:underline"
        >
          链路 ↗
        </RouterLink>
      </div>
    </div>

    <div v-if="degraded" class="callout callout--warn text-xs">
      本次结果不完整（degraded = true）：{{ degradedReason ?? '后端没有给出原因' }}。
      降级那一路的分数、名次会是「—」。
    </div>

    <dl class="text-sm">
      <div
        v-for="row in rows"
        :key="row.field"
        class="flex flex-wrap items-baseline gap-x-3 gap-y-0.5 border-b border-line/70 py-1.5 last:border-b-0"
      >
        <dt class="min-w-0 break-all text-xs text-muted">
          {{ row.label }}
          <code class="mono-tag ml-1 text-[11px] text-muted">{{ row.field }}</code>
        </dt>
        <dd class="ml-auto min-w-0 break-all text-right font-mono text-xs text-ink tabular-nums">
          <el-tooltip v-if="row.hint !== null" :content="row.hint" placement="top">
            <span class="cursor-help underline decoration-line-strong decoration-dotted underline-offset-2">
              {{ row.value }}
            </span>
          </el-tooltip>
          <span v-else>{{ row.value }}</span>
        </dd>
      </div>
    </dl>

    <div class="flex items-center justify-between border-t border-line/60 pt-2 text-xs text-muted">
      <span class="inline-flex items-center gap-1.5">
        <span>策略口径</span>
        <InfoHint :text="policyHintText" label="策略口径说明" />
      </span>
      <span class="font-mono text-[11px] text-faint">
        {{ hasTenantPolicy ? 'tenant_policy 已回显' : '无 tenant_policy' }}
      </span>
    </div>
  </div>
</template>
