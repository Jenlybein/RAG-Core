<script setup lang="ts">
/**
 * 对比面板：把「当前这次」与基准那次并排逐字段 diff。
 * 历史只在内存，刷新即清空。
 */
import { computed } from 'vue'

import type { CompareHistoryEntry } from '../utils/retrieveCompare'
import {
  HISTORY_LIMIT,
  diffResults,
  diffSummary,
  isLatest,
  resolveBase,
  type DiffDirection,
  type ResultFieldName,
} from '../utils/retrieveCompare'
import CollapsibleCard from './CollapsibleCard.vue'
import { formatDateTime } from '../utils/datetime'
import { formatRank, formatScore } from '../utils/format'

const props = defineProps<{
  history: CompareHistoryEntry[]
  pinnedSeq: number | null
}>()

const emit = defineEmits<{
  pin: [seq: number]
  unpin: []
}>()

const latest = computed<CompareHistoryEntry | null>(
  () => props.history[props.history.length - 1] ?? null,
)
const base = computed(() => resolveBase(props.history, props.pinnedSeq))
const pinnedApplied = computed(
  () => base.value !== null && props.pinnedSeq !== null && base.value.seq === props.pinnedSeq,
)
const pinnedPresent = computed(
  () => props.pinnedSeq !== null && props.history.some((entry) => entry.seq === props.pinnedSeq),
)

const summaryRows = computed(() => {
  if (base.value === null || latest.value === null) return []
  return diffSummary(base.value.data, latest.value.data)
})

const resultDiff = computed(() => {
  if (base.value === null || latest.value === null) return null
  return diffResults(base.value.data, latest.value.data)
})

const diffCount = computed(() => {
  const diff = resultDiff.value
  if (diff === null) return '没有可比的结果'
  return `新增 ${diff.added.length} · 消失 ${diff.removed.length} · 变化 ${diff.changed.length} · 其余 ${diff.unchanged} 条一致`
})

const DIRECTION_MARK: Record<DiffDirection, string> = {
  up: '↑',
  down: '↓',
  appear: '+',
  vanish: '−',
  none: '=',
}

function directionMark(direction: DiffDirection): string {
  return DIRECTION_MARK[direction]
}

function directionText(direction: DiffDirection): string {
  if (direction === 'up') return '变好 / 前移'
  if (direction === 'down') return '变差 / 后移'
  if (direction === 'appear') return '这次命中（之前是「—」）'
  if (direction === 'vanish') return '这次没命中（之前有值）'
  return '没变'
}

function directionClass(direction: DiffDirection): string {
  if (direction === 'down' || direction === 'vanish') return 'text-fail'
  if (direction === 'up' || direction === 'appear') return 'text-ok'
  return 'text-muted'
}

function directionCellClass(direction: DiffDirection): string {
  if (direction === 'down' || direction === 'vanish') return 'bg-fail-bg/50'
  if (direction === 'up' || direction === 'appear') return 'bg-ok-bg/50'
  return ''
}

function fieldValue(field: ResultFieldName, value: number | null): string {
  return field === 'score' || field === 'rrf_score' ? formatScore(value) : formatRank(value)
}
</script>

<template>
  <CollapsibleCard
    v-if="history.length > 0"
    title="对比面板"
    subtitle="左「基准」右「当前」，只给有值的差异上色"
    :default-open="true"
  >
    <template #actions>
      <span v-if="latest !== null" class="text-xs tabular-nums text-muted">
        当前：第 {{ latest.seq }} 次 · {{ formatDateTime(latest.at) }}
      </span>
    </template>

    <div class="space-y-4">
      <section>
        <h3 class="text-xs font-semibold text-muted">
          最近几次检索（最多 {{ HISTORY_LIMIT }} 条；点「钉为基准」固定参照）
        </h3>
        <div class="mt-2 flex flex-wrap gap-2">
          <div
            v-for="entry in history"
            :key="entry.seq"
            class="min-w-[15rem] flex-1 rounded-control border px-3 py-2.5 text-xs"
            :class="
              isLatest(history, entry.seq)
                ? 'border-accent bg-accent-soft/40'
                : 'border-line bg-surface-muted/60'
            "
          >
            <div class="flex flex-wrap items-center gap-x-2 gap-y-1">
              <span class="font-semibold text-ink tabular-nums">第 {{ entry.seq }} 次</span>
              <span class="text-faint tabular-nums">{{ formatDateTime(entry.at) }}</span>
              <span
                v-if="isLatest(history, entry.seq)"
                class="rounded-pill bg-accent-soft px-1.5 py-0.5 text-[11px] font-medium text-accent"
              >
                当前
              </span>
              <span
                v-if="pinnedSeq === entry.seq"
                class="rounded-pill border border-queued-border bg-queued-bg px-1.5 py-0.5 text-[11px] font-medium text-queued"
              >
                基准
              </span>
            </div>
            <p class="mt-1 break-all text-muted">
              <span class="font-mono text-ink">{{ entry.data.metadata.mode }}</span>
              · top_k {{ entry.data.metadata.top_k }} · {{ entry.data.retrieved_chunks.length }} 条 ·
              {{ entry.data.query }}
            </p>
            <div class="mt-2">
              <el-button v-if="pinnedSeq !== entry.seq" size="small" @click="emit('pin', entry.seq)">
                钉为基准
              </el-button>
              <el-button v-else size="small" @click="emit('unpin')">取消钉基准</el-button>
            </div>
          </div>
        </div>

        <p
          v-if="pinnedSeq !== null && !pinnedPresent"
          class="callout callout--warn mt-2 text-xs"
        >
          钉住的第 {{ pinnedSeq }} 次已经超出 5 次窗口，暂时按「上一次」对比；要固定参照就重新钉一条。
        </p>
      </section>

      <template v-if="base !== null && latest !== null">
        <section class="border-t border-line pt-3">
          <div class="flex flex-wrap items-center gap-2">
            <h3 class="text-sm font-semibold text-ink tabular-nums">
              与第 {{ base.seq }} 次（{{ formatDateTime(base.at) }}）对比
            </h3>
            <span
              v-if="pinnedApplied"
              class="rounded-pill border border-queued-border bg-queued-bg px-2 py-0.5 text-xs font-medium text-queued"
            >
              已钉为基准
            </span>
            <span v-else-if="pinnedSeq !== null" class="text-xs text-muted">
              已钉住第 {{ pinnedSeq }} 次，下一次检索会自动与它对比
            </span>
          </div>

          <div class="mt-3 overflow-x-auto">
            <table class="w-full table-fixed border-collapse text-sm">
              <thead>
                <tr class="border-b border-line text-left text-xs text-muted">
                  <th class="w-1/4 py-1.5 pr-3 font-medium">字段</th>
                  <th class="w-[37.5%] py-1.5 pr-3 font-medium">基准 · 第 {{ base.seq }} 次</th>
                  <th class="w-[37.5%] py-1.5 font-medium">当前 · 第 {{ latest.seq }} 次</th>
                </tr>
              </thead>
              <tbody>
                <tr
                  v-for="row in summaryRows"
                  :key="row.field"
                  class="border-b border-line/70 align-top"
                  :class="row.changed ? 'bg-accent-soft/35' : ''"
                >
                  <td class="py-1.5 pr-3">
                    <span class="text-ink">{{ row.label }}</span>
                    <code class="mono-tag ml-1 text-[11px] text-muted">{{ row.field }}</code>
                  </td>
                  <td
                    class="break-all py-1.5 pr-3 font-mono text-xs"
                    :class="row.changed ? 'text-faint' : 'text-ink'"
                  >
                    {{ row.before }}
                  </td>
                  <td
                    class="break-all py-1.5 font-mono text-xs"
                    :class="row.changed ? 'font-semibold text-accent' : 'text-ink'"
                  >
                    {{ row.after }}
                  </td>
                </tr>
              </tbody>
            </table>
          </div>

          <div class="mt-4 flex flex-wrap items-center justify-between gap-2 border-t border-line pt-3">
            <h4 class="text-sm font-semibold text-ink">召回结果的变化</h4>
            <span class="text-xs tabular-nums text-muted">{{ diffCount }}</span>
          </div>

          <template v-if="resultDiff !== null">
            <p
              v-if="
                resultDiff.added.length === 0 &&
                resultDiff.removed.length === 0 &&
                resultDiff.changed.length === 0
              "
              class="mt-2 rounded-control border border-line bg-surface-muted px-3 py-2 text-sm text-muted"
            >
              这两次的结果集完全一致（{{ resultDiff.unchanged }} 条）：分数、名次与位次都没动。
            </p>

            <div v-if="resultDiff.added.length > 0" class="mt-3">
              <h5 class="flex items-center gap-2 text-xs font-semibold">
                <span class="rounded-pill border border-ok-border bg-ok-bg px-2 py-0.5 text-xs text-ok">
                  新增 {{ resultDiff.added.length }} 条
                </span>
                <span class="font-normal text-faint">当前这次有、基准没有</span>
              </h5>
              <ul class="mt-1 divide-y divide-line">
                <li
                  v-for="item in resultDiff.added"
                  :key="item.key"
                  class="flex flex-wrap items-baseline gap-x-3 gap-y-1 py-1.5 text-sm"
                >
                  <span class="shrink-0 rounded-pill bg-ok-bg px-1.5 py-0.5 text-xs font-medium text-ok">
                    {{ formatRank(item.rank) }}
                  </span>
                  <span class="text-ink">{{ item.title || '（无标题）' }}</span>
                  <span class="font-mono text-xs text-muted tabular-nums">分 {{ formatScore(item.score) }}</span>
                  <span class="font-mono text-xs text-faint">{{ item.chunk_id }}</span>
                  <span v-if="item.kb_id !== null" class="text-xs text-faint">
                    库：<span class="font-mono">{{ item.kb_id }}</span>
                  </span>
                </li>
              </ul>
            </div>

            <div v-if="resultDiff.removed.length > 0" class="mt-3">
              <h5 class="flex items-center gap-2 text-xs font-semibold">
                <span class="rounded-pill border border-fail-border bg-fail-bg px-2 py-0.5 text-xs text-fail">
                  消失 {{ resultDiff.removed.length }} 条
                </span>
                <span class="font-normal text-faint">基准有、当前这次没有</span>
              </h5>
              <ul class="mt-1 divide-y divide-line">
                <li
                  v-for="item in resultDiff.removed"
                  :key="item.key"
                  class="flex flex-wrap items-baseline gap-x-3 gap-y-1 py-1.5 text-sm"
                >
                  <span class="shrink-0 rounded-pill bg-fail-bg px-1.5 py-0.5 text-xs font-medium text-fail">
                    基准 {{ formatRank(item.rank) }}
                  </span>
                  <span class="text-ink">{{ item.title || '（无标题）' }}</span>
                  <span class="font-mono text-xs text-muted tabular-nums">分 {{ formatScore(item.score) }}</span>
                  <span class="font-mono text-xs text-faint">{{ item.chunk_id }}</span>
                  <span v-if="item.kb_id !== null" class="text-xs text-faint">
                    库：<span class="font-mono">{{ item.kb_id }}</span>
                  </span>
                </li>
              </ul>
            </div>

            <div v-if="resultDiff.changed.length > 0" class="mt-3">
              <h5 class="text-xs font-semibold text-muted">
                变化 {{ resultDiff.changed.length }} 条（两边都有，但分数 / 名次 / 位次不同）
              </h5>
              <ul class="mt-1 divide-y divide-line">
                <li v-for="item in resultDiff.changed" :key="item.key" class="py-2">
                  <div class="flex flex-wrap items-baseline gap-x-3 gap-y-1 text-sm">
                    <span class="font-medium text-ink">{{ item.title || '（无标题）' }}</span>
                    <span class="font-mono text-xs text-faint">{{ item.chunk_id }}</span>
                    <span v-if="item.kb_id !== null" class="text-xs text-faint">
                      库：<span class="font-mono">{{ item.kb_id }}</span>
                    </span>
                  </div>
                  <table class="mt-1.5 w-full table-fixed border-collapse text-xs">
                    <thead>
                      <tr class="text-left text-faint">
                        <th class="w-1/4 py-0.5 pr-2 font-normal">字段</th>
                        <th class="w-[30%] py-0.5 pr-2 font-normal">基准</th>
                        <th class="w-[10%] py-0.5 pr-2 font-normal">方向</th>
                        <th class="w-[35%] py-0.5 font-normal">当前</th>
                      </tr>
                    </thead>
                    <tbody>
                      <tr
                        v-for="field in item.fields"
                        :key="field.field"
                        :class="directionCellClass(field.direction)"
                      >
                        <td class="py-0.5 pr-2 text-muted">{{ field.label }}</td>
                        <td
                          class="break-all py-0.5 pr-2 font-mono tabular-nums"
                          :class="field.changed ? 'text-faint' : 'text-ink'"
                        >
                          {{ fieldValue(field.field, field.before) }}
                        </td>
                        <td
                          class="py-0.5 pr-2 font-mono"
                          :class="directionClass(field.direction)"
                        >
                          <el-tooltip
                            v-if="field.changed"
                            :content="directionText(field.direction)"
                            placement="top"
                          >
                            <span class="cursor-help">{{ directionMark(field.direction) }}</span>
                          </el-tooltip>
                          <span v-else class="text-line-strong">=</span>
                        </td>
                        <td
                          class="break-all py-0.5 font-mono tabular-nums"
                          :class="directionClass(field.direction)"
                        >
                          {{ fieldValue(field.field, field.after) }}
                        </td>
                      </tr>
                    </tbody>
                  </table>
                </li>
              </ul>
            </div>
          </template>
        </section>
      </template>

      <p v-else class="rounded-control border border-line bg-surface-muted px-3 py-2 text-sm text-muted">
        再跑一次检索，这里就会自动拿「上一次」做对照；把某一次钉为基准后，之后每一次都会跟它比。
      </p>
    </div>
  </CollapsibleCard>
</template>
