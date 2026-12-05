<script setup lang="ts">
import { computed, ref } from 'vue'
import type {
  RagasJudgeDetails,
  SideEvidenceChunkMeta,
} from '../services/sideEvidenceService'

type MetricTab = 'cp' | 'cr' | 'faith' | 'rel'

const props = defineProps<{
  judgeDetails?: RagasJudgeDetails | null
  cp?: number | null
  cr?: number | null
  faithfulness?: number | null
  answerRelevancy?: number | null
  retrievedChunks?: SideEvidenceChunkMeta[] | null
  excerptsMap?: Record<string, string>
}>()

const activeMetric = ref<MetricTab>('cp')
const expandedCpChunks = ref<Record<number, boolean>>({})

function toggleCpChunk(rank: number): void {
  expandedCpChunks.value = {
    ...expandedCpChunks.value,
    [rank]: !expandedCpChunks.value[rank],
  }
}

function fmtPct(v?: number | null): string {
  if (v == null || Number.isNaN(v)) return '—'
  return `${(v * 100).toFixed(1)}%`
}

const cpItems = computed(() => props.judgeDetails?.context_precision ?? [])
const crItems = computed(() => props.judgeDetails?.context_recall ?? [])
const faithItems = computed(() => props.judgeDetails?.faithfulness ?? [])
const relDetail = computed(() => props.judgeDetails?.answer_relevancy ?? null)

const hasAnyDetail = computed(
  () =>
    cpItems.value.length > 0 ||
    crItems.value.length > 0 ||
    faithItems.value.length > 0 ||
    relDetail.value !== null,
)

const tabs = computed(() => [
  {
    key: 'cp' as MetricTab,
    label: '精确度 CP',
    score: props.cp,
    ratio:
      cpItems.value.length > 0
        ? `${cpItems.value.filter((i) => i.verdict === 1).length}/${cpItems.value.length}`
        : null,
  },
  {
    key: 'cr' as MetricTab,
    label: '召回率 CR',
    score: props.cr,
    ratio:
      crItems.value.length > 0
        ? `${crItems.value.filter((i) => i.attributed === 1).length}/${crItems.value.length}`
        : null,
  },
  {
    key: 'faith' as MetricTab,
    label: '忠实度 Faith',
    score: props.faithfulness,
    ratio:
      faithItems.value.length > 0
        ? `${faithItems.value.filter((i) => i.verdict === 1).length}/${faithItems.value.length}`
        : null,
  },
  {
    key: 'rel' as MetricTab,
    label: '相关性 Rel',
    score: props.answerRelevancy,
    ratio: relDetail.value ? `${relDetail.value.generated_questions.length}问` : null,
  },
])

function chunkForRank(rank: number): SideEvidenceChunkMeta | null {
  const chunks = props.retrievedChunks ?? []
  const byRank = chunks.find((c) => c.rank === rank)
  if (byRank) return byRank
  return chunks[rank - 1] ?? null
}

function chunkExcerptForRank(rank: number): string {
  const ch = chunkForRank(rank)
  if (!ch) return '（未找到对应切片）'
  if (ch.excerpt && ch.excerpt.trim()) return ch.excerpt.trim()
  if (ch.chunk_id && props.excerptsMap && props.excerptsMap[ch.chunk_id]) {
    return props.excerptsMap[ch.chunk_id]
  }
  return '（该片段正文暂不可用）'
}
</script>

<template>
  <div class="rounded-control border border-line/85 bg-surface p-4 text-xs">
    <div class="flex flex-wrap items-center justify-between gap-2.5">
      <div class="flex items-center gap-2">
        <span class="judge-dot" />
        <span class="text-[12px] font-semibold tracking-[-0.01em] text-ink">
          模型裁判逐条判断理由
        </span>
      </div>

      <!-- Apple-style 分段切换条 -->
      <div
        role="tablist"
        aria-label="RAGAS 四维裁判理由"
        class="inline-flex flex-wrap items-center gap-0.5 rounded-small border border-line/80 bg-surface-sunken p-0.5"
      >
        <button
          v-for="tab in tabs"
          :key="tab.key"
          type="button"
          role="tab"
          :aria-selected="activeMetric === tab.key"
          class="judge-seg-btn inline-flex items-center gap-1.5 rounded-[6px] px-2.5 py-1 text-[11px] font-medium"
          :class="
            activeMetric === tab.key
              ? 'bg-surface text-ink shadow-sm'
              : 'text-muted hover:text-ink'
          "
          @click="activeMetric = tab.key"
        >
          <span>{{ tab.label }}</span>
          <span class="font-mono text-[10px] tabular-nums opacity-80">{{ fmtPct(tab.score) }}</span>
          <span
            v-if="tab.ratio"
            class="rounded-pill bg-surface-muted px-1.5 py-0.2 font-mono text-[9px] tabular-nums text-muted"
          >
            {{ tab.ratio }}
          </span>
        </button>
      </div>
    </div>

    <!-- 旧跑批空态兜底 -->
    <div
      v-if="!hasAnyDetail"
      class="mt-3 rounded-small border border-dashed border-line/80 bg-surface-muted/40 px-4 py-5 text-center text-[11px] text-muted"
    >
      该历史跑批尚未记录模型裁判的逐条推理理由；新发起的 RAGAS 评测将自动展示四维裁判的每一条判断依据。
    </div>

    <!-- ═══════════ 1. Context Precision 逐切片裁判理由 ═══════════ -->
    <div v-else-if="activeMetric === 'cp'" class="mt-3 space-y-2">
      <p v-if="cpItems.length === 0" class="py-4 text-center text-[11px] text-muted">
        暂无 Context Precision 逐片裁判记录。
      </p>
      <div
        v-for="item in cpItems"
        :key="`cp-${item.rank}`"
        class="overflow-hidden rounded-small border"
        :class="item.verdict === 1 ? 'border-ok-border/75 bg-ok-bg/20' : 'border-line/80 bg-surface-muted/30'"
      >
        <div class="p-3 space-y-1.5">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <div class="flex min-w-0 items-center gap-2">
              <span class="font-mono text-[11px] font-semibold text-accent">#{{ item.rank }}</span>
              <span
                class="inline-flex items-center gap-1 rounded-pill border px-2 py-0.5 text-[10px] font-medium"
                :class="
                  item.verdict === 1
                    ? 'border-ok-border bg-ok-bg text-ok'
                    : 'border-fail-border bg-fail-bg text-fail'
                "
              >
                <svg v-if="item.verdict === 1" class="h-3 w-3" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="2">
                  <path d="M3.5 8.5 6.5 11.5 12.5 5" stroke-linecap="round" stroke-linejoin="round" />
                </svg>
                <svg v-else class="h-3 w-3" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="2">
                  <path d="M4.5 4.5l7 7M11.5 4.5l-7 7" stroke-linecap="round" />
                </svg>
                {{ item.verdict === 1 ? '判定有效 (1)' : '判定无关 (0)' }}
              </span>
              <span v-if="chunkForRank(item.rank)?.document" class="font-mono text-[11px] font-medium text-ink">
                {{ chunkForRank(item.rank)?.document }}
              </span>
              <span v-if="chunkForRank(item.rank)?.heading_path" class="truncate text-[11px] text-muted">
                {{ chunkForRank(item.rank)?.heading_path }}
              </span>
            </div>

            <button
              v-if="chunkForRank(item.rank)"
              type="button"
              class="judge-link-btn shrink-0 text-[11px] font-medium text-accent"
              @click="toggleCpChunk(item.rank)"
            >
              {{ expandedCpChunks[item.rank] ? '收起片段原文' : '对照片段原文' }}
            </button>
          </div>

          <p class="text-[12px] leading-relaxed text-ink">
            <span class="mr-1.5 text-[11px] font-semibold text-muted">裁判理由：</span>
            <span>{{ item.reason || '（模型未返回文字理由）' }}</span>
          </p>
        </div>

        <div
          v-if="expandedCpChunks[item.rank]"
          class="border-t border-line/70 bg-surface px-3 py-2 text-[11px] leading-relaxed text-ink whitespace-pre-wrap"
        >
          {{ chunkExcerptForRank(item.rank) }}
        </div>
      </div>
    </div>

    <!-- ═══════════ 2. Context Recall 标准答案逐句覆盖理由 ═══════════ -->
    <div v-else-if="activeMetric === 'cr'" class="mt-3 space-y-2">
      <p v-if="crItems.length === 0" class="py-4 text-center text-[11px] text-muted">
        暂无 Context Recall 逐句覆盖记录。
      </p>
      <div
        v-for="(item, idx) in crItems"
        :key="`cr-${idx}`"
        class="rounded-small border p-3 space-y-1.5"
        :class="
          item.attributed === 1
            ? 'border-ok-border/75 bg-ok-bg/20'
            : 'border-fail-border/75 bg-fail-bg/20'
        "
      >
        <div class="flex flex-wrap items-start justify-between gap-2">
          <div class="flex items-start gap-2">
            <span class="mt-0.5 font-mono text-[10px] font-semibold text-muted">S{{ idx + 1 }}</span>
            <p class="text-[12px] font-medium leading-relaxed text-ink">{{ item.statement }}</p>
          </div>
          <span
            class="inline-flex shrink-0 items-center gap-1 rounded-pill border px-2 py-0.5 text-[10px] font-medium"
            :class="
              item.attributed === 1
                ? 'border-ok-border bg-ok-bg text-ok'
                : 'border-fail-border bg-fail-bg text-fail'
            "
          >
            {{ item.attributed === 1 ? '已覆盖 (1)' : '未覆盖 (0)' }}
          </span>
        </div>
        <p class="pl-5 text-[11px] leading-relaxed text-muted">
          <span class="font-semibold text-ink/80">裁判理由：</span>
          <span>{{ item.reason || '（无详细理由）' }}</span>
        </p>
      </div>
    </div>

    <!-- ═══════════ 3. Faithfulness 回答论断逐句忠实度理由 ═══════════ -->
    <div v-else-if="activeMetric === 'faith'" class="mt-3 space-y-2">
      <p v-if="faithItems.length === 0" class="py-4 text-center text-[11px] text-muted">
        暂无 Faithfulness 逐句忠实度记录。
      </p>
      <div
        v-for="(item, idx) in faithItems"
        :key="`faith-${idx}`"
        class="rounded-small border p-3 space-y-1.5"
        :class="
          item.verdict === 1
            ? 'border-ok-border/75 bg-ok-bg/20'
            : 'border-fail-border/75 bg-fail-bg/25'
        "
      >
        <div class="flex flex-wrap items-start justify-between gap-2">
          <div class="flex items-start gap-2">
            <span class="mt-0.5 font-mono text-[10px] font-semibold text-muted">C{{ idx + 1 }}</span>
            <p class="text-[12px] font-medium leading-relaxed text-ink">{{ item.statement }}</p>
          </div>
          <span
            class="inline-flex shrink-0 items-center gap-1 rounded-pill border px-2 py-0.5 text-[10px] font-medium"
            :class="
              item.verdict === 1
                ? 'border-ok-border bg-ok-bg text-ok'
                : 'border-fail-border bg-fail-bg text-fail'
            "
          >
            {{ item.verdict === 1 ? '有据可依 (1)' : '缺乏依据 (0)' }}
          </span>
        </div>
        <p class="pl-5 text-[11px] leading-relaxed text-muted">
          <span class="font-semibold text-ink/80">裁判理由：</span>
          <span>{{ item.reason || '（无详细理由）' }}</span>
        </p>
      </div>
    </div>

    <!-- ═══════════ 4. Answer Relevancy 反推问题与语义相似度 ═══════════ -->
    <div v-else class="mt-3 space-y-2.5">
      <p v-if="!relDetail" class="py-4 text-center text-[11px] text-muted">
        暂无 Answer Relevancy 反推记录。
      </p>
      <template v-else>
        <div
          v-if="relDetail.all_noncommittal"
          class="rounded-small border border-indexing-border bg-indexing-bg/45 px-3 py-2 text-[11px] text-indexing"
        >
          裁判判定该回答属于「回避 / 拒答 / 敷衍（noncommittal）」，因此 Answer Relevancy 归零。
        </div>

        <p class="text-[11px] text-muted">
          裁判根据模型回答反推了 {{ relDetail.generated_questions.length }} 个预期问题，并与用户原问句计算向量余弦相似度取均值：
        </p>

        <div class="space-y-1.5">
          <div
            v-for="(gq, idx) in relDetail.generated_questions"
            :key="`rel-${idx}`"
            class="rounded-small border border-line/80 bg-surface-muted/40 p-3 space-y-1.5"
          >
            <div class="flex flex-wrap items-center justify-between gap-2">
              <div class="flex min-w-0 items-center gap-2">
                <span class="font-mono text-[10px] font-semibold text-accent">反推 #{{ idx + 1 }}</span>
                <span class="text-[12px] font-medium text-ink">{{ gq.question }}</span>
              </div>
              <div class="flex shrink-0 items-center gap-2 font-mono text-[11px] tabular-nums">
                <span
                  v-if="gq.noncommittal"
                  class="rounded-pill border border-indexing-border bg-indexing-bg px-1.5 py-0.2 text-[10px] text-indexing"
                >
                  敷衍/拒答
                </span>
                <span class="font-semibold text-ink">{{ (gq.similarity * 100).toFixed(1) }}%</span>
              </div>
            </div>
            <div class="h-1.5 w-full overflow-hidden rounded-pill bg-surface-sunken">
              <div
                class="h-full rounded-pill bg-accent"
                :style="{ width: `${Math.max(0, Math.min(100, gq.similarity * 100))}%` }"
              />
            </div>
          </div>
        </div>
      </template>
    </div>
  </div>
</template>

<style scoped>
.judge-dot {
  width: 7px;
  height: 7px;
  border-radius: 999px;
  background: rgb(var(--c-accent));
  flex-shrink: 0;
}

.judge-seg-btn {
  transition:
    background-color var(--dur-fast) var(--ease-out),
    color var(--dur-fast) var(--ease-out),
    transform var(--dur-press) var(--ease-out);
}

.judge-seg-btn:active {
  transform: scale(0.97);
}

.judge-link-btn {
  transition: opacity var(--dur-fast) var(--ease-out), transform var(--dur-press) var(--ease-out);
}

.judge-link-btn:active {
  transform: scale(0.97);
}

@media (hover: hover) and (pointer: fine) {
  .judge-link-btn:hover {
    opacity: 0.78;
  }
}

@media (prefers-reduced-motion: reduce) {
  .judge-seg-btn,
  .judge-link-btn {
    transition: opacity 150ms ease;
  }
  .judge-seg-btn:active,
  .judge-link-btn:active {
    transform: none;
  }
}
</style>
