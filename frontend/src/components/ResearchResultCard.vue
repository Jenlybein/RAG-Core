<script setup lang="ts">
/**
 * Research 综合回答卡片：
 * - 解析 `answer` 中的 `[E#]` / `（E#、E#）` 引用为可交互徽章（悬停预览对应材料摘录，点击定位下方证据卡）；
 * - 将 `coverage.gaps` 中的 `point_id` 通过 `plan.points` 映射为人类可读的要点文本。
 */
import { computed } from 'vue'

import InfoHint from './InfoHint.vue'
import type { ResearchData } from '../types/research'
import type { RetrievedChunk } from '../types/retrieval'
import { formatScore } from '../utils/format'
import { parseAnswerSegments, resolveCoverageGaps } from '../utils/retrieveView'

const props = defineProps<{
  data: ResearchData
  activeEvidenceId: string | null
}>()

const emit = defineEmits<{
  selectEvidence: [evidenceId: string]
  hoverEvidence: [evidenceId: string | null]
}>()

const segments = computed(() =>
  props.data.answer === null ? [] : parseAnswerSegments(props.data.answer),
)

const resolvedGaps = computed(() =>
  resolveCoverageGaps(props.data.coverage, props.data.plan),
)

const evidenceStateClass = computed(() => {
  const state = props.data.metadata.evidence_state
  if (state === 'complete') return 'border-ok-border bg-ok-bg text-ok'
  if (state === 'partial') return 'border-indexing-border bg-indexing-bg text-indexing'
  return 'border-line bg-surface text-muted'
})

function materialFor(index: number): RetrievedChunk | null {
  return props.data.materials[index] ?? null
}

function previewExcerpt(content: string): string {
  const normalized = content.replace(/\s+/g, ' ').trim()
  return normalized.length > 140 ? `${normalized.slice(0, 140)}…` : normalized
}
</script>

<template>
  <section
    data-testid="research-answer-card"
    class="mb-4 overflow-hidden rounded-control border border-line/90 bg-surface-muted/55"
  >
    <header
      class="flex flex-wrap items-center justify-between gap-2 border-b border-line/70 bg-surface-muted px-4 py-2.5"
    >
      <div class="inline-flex items-center gap-2">
        <h3 class="text-[13px] font-semibold text-ink">综合回答</h3>
        <span
          class="inline-flex items-center rounded-pill border px-2 py-0.5 font-mono text-[11px] font-medium"
          :class="evidenceStateClass"
        >
          {{ data.metadata.evidence_state }}
        </span>
        <InfoHint
          :text="`停止原因：${data.metadata.stop_reason} · 证据完整度由已核验引用块决定，点击 [E#] 可定位下方对应证据卡片。`"
          label="研究结论说明"
        />
      </div>

      <div class="flex flex-wrap items-center gap-2 text-xs tabular-nums text-muted">
        <span>子检索 <strong class="font-medium text-ink">{{ data.rounds.searches }}</strong> 次</span>
        <span class="text-line-strong">·</span>
        <span class="font-mono text-[11px]">{{ data.metadata.stop_reason }}</span>
      </div>
    </header>

    <div class="px-4 py-3.5">
      <p v-if="data.answer === null" class="text-sm text-muted">
        没有通过校验的引用块，<code class="mono-tag">answer</code> 为空。
      </p>

      <div
        v-else
        class="max-w-[72ch] whitespace-pre-wrap break-words text-[13.5px] leading-[1.7] text-ink"
      >
        <template v-for="(seg, idx) in segments" :key="idx">
          <span v-if="seg.kind === 'text'">{{ seg.value }}</span>
          <el-tooltip
            v-else
            placement="top"
            effect="light"
            :teleported="true"
            :show-after="80"
            :popper-style="{ maxWidth: '320px' }"
          >
            <template #content>
              <div v-if="materialFor(seg.materialIndex)" class="space-y-1 text-xs">
                <div class="flex items-baseline justify-between gap-2">
                  <span class="font-semibold text-ink">
                    {{ seg.id }} · {{ materialFor(seg.materialIndex)!.title || '（无标题）' }}
                  </span>
                  <span class="shrink-0 font-mono text-[11px] tabular-nums text-muted">
                    {{ formatScore(materialFor(seg.materialIndex)!.score) }}
                  </span>
                </div>
                <p
                  v-if="materialFor(seg.materialIndex)!.heading_path"
                  class="text-[11px] text-faint"
                >
                  {{ materialFor(seg.materialIndex)!.heading_path }}
                </p>
                <p class="leading-relaxed text-muted">
                  {{ previewExcerpt(materialFor(seg.materialIndex)!.content) }}
                </p>
              </div>
              <span v-else class="text-xs text-muted">未在材料列表中找到 {{ seg.id }}</span>
            </template>

            <button
              type="button"
              data-testid="citation-chip"
              :data-evidence-id="seg.id"
              class="pressable mx-0.5 inline-flex items-center rounded-pill border px-1.5 py-0 font-mono text-[11px] font-semibold leading-[1.55] align-baseline transition-colors duration-150"
              :class="
                activeEvidenceId === seg.id
                  ? 'border-accent bg-accent text-white'
                  : 'border-accent/35 bg-accent-soft text-accent hover:border-accent hover:bg-accent hover:text-white'
              "
              @mouseenter="emit('hoverEvidence', seg.id)"
              @mouseleave="emit('hoverEvidence', null)"
              @focus="emit('hoverEvidence', seg.id)"
              @blur="emit('hoverEvidence', null)"
              @click="emit('selectEvidence', seg.id)"
            >
              {{ seg.id }}
            </button>
          </el-tooltip>
        </template>
      </div>

      <!-- 未覆盖要点（解析为 plan.points 人类可读文本） -->
      <div
        v-if="resolvedGaps.length > 0"
        data-testid="research-coverage-gaps"
        class="callout callout--warn mt-3.5 text-xs"
      >
        <p class="font-medium">未覆盖要点（{{ resolvedGaps.length }}）</p>
        <ul class="mt-1 list-disc space-y-0.5 pl-4">
          <li v-for="gap in resolvedGaps" :key="gap.pointId">
            {{ gap.text }}
          </li>
        </ul>
      </div>
    </div>
  </section>
</template>
