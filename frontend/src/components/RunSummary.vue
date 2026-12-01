<script setup lang="ts">
/**
 * 运行摘要（只读）：把一次响应的 `metadata` 摊成字段清单。
 * 英文码（mode / vector_store / degraded_reason / empty_reason）一律照原文显示。
 */
import { computed } from 'vue'

import type { RetrievalMetadata } from '../types/retrieval'
import { buildRunSummary } from '../utils/format'

const props = defineProps<{
  metadata: RetrievalMetadata
}>()

const rows = computed(() => buildRunSummary(props.metadata))
const degraded = computed(() => props.metadata.retrieval.degraded)
const degradedReason = computed(() => props.metadata.retrieval.degraded_reason)
const hasTenantPolicy = computed(() => props.metadata.tenant_policy !== undefined)
</script>

<template>
  <div>
    <div v-if="degraded" class="callout callout--warn mb-3 text-xs">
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

    <p v-if="!hasTenantPolicy" class="mt-3 text-xs text-faint">
      这次响应没有 <code class="mono-tag text-[11px]">tenant_policy</code>：只有经套餐门禁解析的调用才有这一栏。
    </p>
    <p v-else class="mt-3 text-xs text-faint">
      <code class="mono-tag text-[11px]">tenant_policy</code> 是本次实际生效的值（重排 / 改写可能被能力或上限裁掉）。
    </p>
  </div>
</template>
