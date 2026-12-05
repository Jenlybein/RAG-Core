<script setup lang="ts">
import { computed, ref } from 'vue'

export interface TraceChunkItem {
  rank?: number
  chunk_id?: string
  document?: string
  chunk_type?: string
  heading_path?: string
  start?: number
  end?: number
  score?: number | null
  char_len?: number
  hit_status?: 'hit' | 'trap' | 'miss' | string
  excerpt?: string | null
}

export interface TraceSubQueryResult {
  sub_query: string
  degraded_reason?: string | null
  chunks: TraceChunkItem[]
}

export interface TraceResearchPoint {
  point_id: string
  text: string
  depends_on?: string[]
}

export interface TraceResearchQuery {
  point_id?: string
  query: string
  round?: number
  reason?: string | null
  chunks?: TraceChunkItem[]
}

export interface TraceCoveragePoint {
  point_id: string
  status: 'supported' | 'none' | 'unknown' | string
  evidence_ids?: string[]
  bridge_fact?: string | null
}

export interface TraceHopStep {
  step: 'search' | 'judge' | 'followup' | 'recheck' | string
  round?: number
  route?: string | null
  added_count?: number
  queries?: TraceResearchQuery[]
  coverage?: TraceCoveragePoint[]
  gaps?: string[]
  proposed_queries?: TraceResearchQuery[]
}

export interface TraceCitationBlock {
  text?: string
  evidence_ids?: string[]
  status?: 'supported' | 'insufficient' | string
}

export interface RewriteTraceInput {
  action?: string | null
  rewritten_query?: string | null
  recall_queries?: string[]
  rerank?: boolean
  latency_ms?: number | null
}

export interface DecomposeTraceInput {
  action?: string | null
  rewritten_query?: string | null
  sub_queries?: string[]
  sub_results?: TraceSubQueryResult[]
  rerank?: boolean
  latency_ms?: number | null
}

export interface ResearchTraceInput {
  route?: string | null
  plan_reason?: string | null
  rewritten_query?: string | null
  stop_reason?: string | null
  evidence_state?: string | null
  answered?: boolean
  answer?: string | null
  citations_count?: number
  citations?: Array<number | string | TraceCitationBlock | Record<string, unknown>>
  plan_points?: string[]
  plan_points_detail?: TraceResearchPoint[]
  plan_queries?: string[]
  plan_queries_detail?: TraceResearchQuery[]
  coverage_points?: TraceCoveragePoint[]
  hops?: TraceHopStep[]
  gaps?: string[]
  searches?: number | null
  followup_rounds?: number | null
  model_calls?: number | null
  rerank?: boolean
  latency_ms?: number | null
}

export interface RetrieveTraceInput {
  mode?: string
  rerank?: boolean
  latency_ms?: number | null
}

const props = defineProps<{
  mode: 'retrieve' | 'rewrite' | 'decompose' | 'research'
  originalQuery: string
  stageLabel?: string
  retrieve?: RetrieveTraceInput | null
  rewrite?: RewriteTraceInput | null
  decompose?: DecomposeTraceInput | null
  research?: ResearchTraceInput | null
  excerptsMap?: Record<string, string>
}>()

const emit = defineEmits<{
  (e: 'focus-evidence', evidenceIndex: number): void
}>()

const expandedChunks = ref<Record<string, boolean>>({})
const collapsedBranches = ref<Record<string, boolean>>({})

function toggleChunk(key: string): void {
  expandedChunks.value = {
    ...expandedChunks.value,
    [key]: !expandedChunks.value[key],
  }
}

function toggleBranch(key: string): void {
  collapsedBranches.value = {
    ...collapsedBranches.value,
    [key]: !collapsedBranches.value[key],
  }
}

function chunkTextOf(ch: TraceChunkItem): string {
  if (ch.excerpt && ch.excerpt.trim()) return ch.excerpt.trim()
  if (ch.chunk_id && props.excerptsMap && props.excerptsMap[ch.chunk_id]) {
    return props.excerptsMap[ch.chunk_id]
  }
  return '（该片段正文暂不可用或已被重建替换）'
}

function hitBadgeMeta(status?: string): { label: string; cls: string } | null {
  if (status === 'hit') {
    return { label: '命中金标', cls: 'border-ok-border bg-ok-bg text-ok' }
  }
  if (status === 'trap') {
    return { label: '干扰陷阱', cls: 'border-fail-border bg-fail-bg text-fail' }
  }
  if (status === 'miss') {
    return { label: '未命中', cls: 'border-line bg-surface-muted text-muted' }
  }
  return null
}

const REWRITE_ACTION_MAP: Record<string, { label: string; tone: string }> = {
  rewrite: { label: '语义重写 (rewrite)', tone: 'border-accent/30 bg-accent-soft text-accent' },
  expand: { label: '查询扩展 (expand)', tone: 'border-accent/30 bg-accent-soft text-accent' },
  denoise: { label: '口语去噪 (denoise)', tone: 'border-indexing-border bg-indexing-bg text-indexing' },
  keep: { label: '保持原句 (keep)', tone: 'border-line bg-surface-muted text-muted' },
}

const DECOMPOSE_ACTION_MAP: Record<string, { label: string; tone: string }> = {
  decompose: { label: '多子问题拆解 (decompose)', tone: 'border-accent/30 bg-accent-soft text-accent' },
  direct: { label: '单问直连快路径 (direct)', tone: 'border-line bg-surface-muted text-muted' },
}

const RESEARCH_ROUTE_MAP: Record<string, { label: string; tone: string }> = {
  direct: { label: '单事实快路径 (direct)', tone: 'border-line bg-surface-muted text-ink' },
  parallel: { label: '多要点并行 (parallel)', tone: 'border-accent/30 bg-accent-soft text-accent' },
  multihop: { label: '依赖多跳推理 (multihop)', tone: 'border-queued-border bg-queued-bg text-queued' },
}

const FOLLOWUP_REASON_MAP: Record<string, string> = {
  bridge_hop: '桥接多跳',
  rephrase: '换词补检',
  absent_likely: '缺口复核',
}

const EVIDENCE_STATE_MAP: Record<string, { label: string; tone: string }> = {
  complete: { label: '证据完备', tone: 'border-ok-border bg-ok-bg text-ok' },
  partial: { label: '部分覆盖', tone: 'border-indexing-border bg-indexing-bg text-indexing' },
  missing: { label: '证据不足', tone: 'border-fail-border bg-fail-bg text-fail' },
}

const rewriteChanged = computed(() => {
  const rw = props.rewrite?.rewritten_query?.trim()
  if (!rw) return false
  return rw !== props.originalQuery.trim()
})

const normalizedPlanPoints = computed<TraceResearchPoint[]>(() => {
  const detail = props.research?.plan_points_detail
  if (Array.isArray(detail) && detail.length > 0) return detail
  const plain = props.research?.plan_points ?? []
  return plain.map((text, idx) => ({
    point_id: `A${idx + 1}`,
    text,
    depends_on: [],
  }))
})

const pointTextMap = computed<Record<string, string>>(() => {
  const m: Record<string, string> = {}
  for (const pt of normalizedPlanPoints.value) {
    m[pt.point_id] = pt.text
  }
  return m
})

const normalizedCitations = computed<TraceCitationBlock[]>(() => {
  const raw = props.research?.citations ?? []
  const list: TraceCitationBlock[] = []
  for (const item of raw) {
    if (item && typeof item === 'object' && !Array.isArray(item)) {
      const rec = item as Record<string, unknown>
      list.push({
        text: typeof rec.text === 'string' ? rec.text : JSON.stringify(rec),
        evidence_ids: Array.isArray(rec.evidence_ids)
          ? rec.evidence_ids.map((x) => String(x))
          : [],
        status: typeof rec.status === 'string' ? rec.status : 'supported',
      })
    } else if (item != null) {
      list.push({ text: String(item), evidence_ids: [], status: 'supported' })
    }
  }
  return list
})

function handleEvidenceClick(eid: string): void {
  const n = Number(String(eid).replace(/^E/i, ''))
  if (Number.isInteger(n) && n >= 1) {
    emit('focus-evidence', n - 1)
  }
}

function stepMeta(hop: TraceHopStep): { title: string; subtitle: string; badge: string } {
  const r = hop.round ?? 1
  if (hop.step === 'search') {
    return {
      title: hop.route === 'direct' ? '单事实双路快检' : `第 ${r} 轮并行检索`,
      subtitle:
        hop.added_count != null ? `本轮新增 ${hop.added_count} 条去重证据` : '执行首轮计划子查询',
      badge: `Round ${r}`,
    }
  }
  if (hop.step === 'followup') {
    return {
      title: `第 ${r} 轮定向多跳补证`,
      subtitle:
        hop.added_count != null
          ? `针对缺口补检，新增 ${hop.added_count} 条新证据`
          : '针对未覆盖要点执行定向补证',
      badge: `Hop ${r}`,
    }
  }
  if (hop.step === 'judge') {
    const gapCount = hop.gaps?.length ?? 0
    return {
      title: '首轮覆盖评估与缺口判定',
      subtitle: gapCount > 0 ? `发现 ${gapCount} 处缺口，决定是否触发补证` : '全部要点均已被证据支撑',
      badge: 'Judge',
    }
  }
  return {
    title: '补证复查与收敛判定',
    subtitle:
      (hop.gaps?.length ?? 0) > 0
        ? `复查后仍有 ${hop.gaps?.length} 处未覆盖缺口`
        : '复查通过，证据覆盖收敛',
    badge: 'Recheck',
  }
}
</script>

<template>
  <div class="trace-surface rounded-control border border-line/85 bg-surface p-4 text-xs">
    <!-- ════════════════════════ 1. 普通检索 (retrieve) ════════════════════════ -->
    <template v-if="mode === 'retrieve'">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <div class="flex items-center gap-2">
          <span class="trace-dot bg-muted" />
          <span class="text-[12px] font-semibold tracking-[-0.01em] text-ink">
            {{ stageLabel || '直接混合检索链路' }}
          </span>
        </div>
        <div class="flex flex-wrap items-center gap-1.5 font-mono text-[11px] tabular-nums text-muted">
          <span v-if="retrieve?.mode" class="trace-pill">模式: {{ retrieve.mode }}</span>
          <span v-if="retrieve?.rerank != null" class="trace-pill">
            重排: {{ retrieve.rerank ? '开启' : '关闭' }}
          </span>
          <span v-if="retrieve?.latency_ms != null" class="trace-pill">
            {{ Math.round(retrieve.latency_ms) }} ms
          </span>
        </div>
      </div>
      <div class="mt-3 rounded-small bg-surface-muted/70 px-3 py-2 text-[12px] leading-relaxed text-ink">
        <span class="mr-2 text-[11px] font-medium text-muted">检索问句</span>
        <span>{{ originalQuery }}</span>
      </div>
    </template>

    <!-- ════════════════════════ 2. 查询改写 (rewrite / S5) ════════════════════════ -->
    <template v-else-if="mode === 'rewrite'">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <div class="flex items-center gap-2">
          <span class="trace-dot bg-accent" />
          <span class="text-[12px] font-semibold tracking-[-0.01em] text-ink">
            {{ stageLabel || '查询改写链路' }}
          </span>
          <span
            v-if="rewrite?.action"
            class="inline-flex items-center rounded-pill border px-2 py-0.5 text-[10px] font-medium"
            :class="REWRITE_ACTION_MAP[rewrite.action]?.tone ?? 'border-line bg-surface-muted text-muted'"
          >
            {{ REWRITE_ACTION_MAP[rewrite.action]?.label ?? rewrite.action }}
          </span>
        </div>
        <div class="flex flex-wrap items-center gap-1.5 font-mono text-[11px] tabular-nums text-muted">
          <span v-if="rewrite?.rerank != null" class="trace-pill">
            重排: {{ rewrite.rerank ? '开启' : '关闭' }}
          </span>
          <span v-if="rewrite?.latency_ms != null" class="trace-pill">
            {{ Math.round(rewrite.latency_ms) }} ms
          </span>
        </div>
      </div>

      <!-- 原问句 → 改写后句子 可视化对照 -->
      <div class="mt-3 grid items-stretch gap-2.5 md:grid-cols-[1fr_auto_1fr]">
        <div class="rounded-small border border-line/75 bg-surface-muted/65 p-3">
          <p class="text-[10px] font-semibold uppercase tracking-[0.04em] text-muted">原始问句</p>
          <p class="mt-1.5 text-[12px] leading-relaxed text-ink">{{ originalQuery }}</p>
        </div>

        <div class="hidden items-center justify-center text-muted md:flex" aria-hidden="true">
          <svg class="h-4 w-4" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6">
            <path d="M3 8h10M9.5 4.5 13 8l-3.5 3.5" stroke-linecap="round" stroke-linejoin="round" />
          </svg>
        </div>

        <div
          class="rounded-small border p-3"
          :class="
            rewriteChanged
              ? 'border-accent/35 bg-accent-soft/30'
              : 'border-line/75 bg-surface-muted/45'
          "
        >
          <div class="flex items-center justify-between gap-2">
            <p class="text-[10px] font-semibold uppercase tracking-[0.04em]" :class="rewriteChanged ? 'text-accent' : 'text-muted'">
              改写后问句
            </p>
            <span v-if="!rewriteChanged" class="text-[10px] text-faint">与原句一致</span>
          </div>
          <p class="mt-1.5 text-[12px] font-medium leading-relaxed text-ink">
            {{ rewrite?.rewritten_query || originalQuery }}
          </p>
        </div>
      </div>

      <!-- 实际下发召回的查询列表 -->
      <div v-if="rewrite?.recall_queries && rewrite.recall_queries.length > 0" class="mt-3 space-y-1.5">
        <p class="text-[11px] font-medium text-muted">
          实际执行双路召回的查询（{{ rewrite.recall_queries.length }} 路 RRF 融合）
        </p>
        <div class="space-y-1">
          <div
            v-for="(rq, idx) in rewrite.recall_queries"
            :key="`rq-${idx}`"
            class="flex items-baseline gap-2 rounded-small border border-line/65 bg-surface-muted/45 px-2.5 py-1.5 text-[11px]"
          >
            <span class="shrink-0 font-mono text-[10px] font-semibold text-accent">Q{{ idx + 1 }}</span>
            <span class="leading-relaxed text-ink">{{ rq }}</span>
          </div>
        </div>
      </div>
    </template>

    <!-- ════════════════════════ 3. 问题分解 (decompose / S6) ════════════════════════ -->
    <template v-else-if="mode === 'decompose'">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <div class="flex items-center gap-2">
          <span class="trace-dot bg-accent" />
          <span class="text-[12px] font-semibold tracking-[-0.01em] text-ink">
            {{ stageLabel || '问题分解与子查询召回链路' }}
          </span>
          <span
            v-if="decompose?.action"
            class="inline-flex items-center rounded-pill border px-2 py-0.5 text-[10px] font-medium"
            :class="DECOMPOSE_ACTION_MAP[decompose.action]?.tone ?? 'border-line bg-surface-muted text-muted'"
          >
            {{ DECOMPOSE_ACTION_MAP[decompose.action]?.label ?? decompose.action }}
          </span>
        </div>
        <div class="flex flex-wrap items-center gap-1.5 font-mono text-[11px] tabular-nums text-muted">
          <span v-if="decompose?.sub_queries?.length" class="trace-pill">
            子查询 {{ decompose.sub_queries.length }} 条
          </span>
          <span v-if="decompose?.rerank != null" class="trace-pill">
            重排: {{ decompose.rerank ? '开启' : '关闭' }}
          </span>
          <span v-if="decompose?.latency_ms != null" class="trace-pill">
            {{ Math.round(decompose.latency_ms) }} ms
          </span>
        </div>
      </div>

      <!-- 若 direct 模式带去噪改写句 -->
      <div
        v-if="decompose?.rewritten_query && decompose.rewritten_query.trim() !== originalQuery.trim()"
        class="mt-3 rounded-small border border-accent/25 bg-accent-soft/25 px-3 py-2 text-[11px]"
      >
        <span class="font-medium text-accent">去噪改写句：</span>
        <span class="text-ink">{{ decompose.rewritten_query }}</span>
      </div>

      <!-- 每个子问题独立分枝卡片 + 该子问题各自召回的片段 -->
      <div v-if="decompose?.sub_results && decompose.sub_results.length > 0" class="mt-3 space-y-2.5">
        <p class="text-[11px] font-medium text-muted">
          逐子问题拆解与各自召回片段（点击片段展开正文，下方汇总区展示最终去重融合结果）
        </p>

        <div class="space-y-2">
          <div
            v-for="(sr, sIdx) in decompose.sub_results"
            :key="`sr-${sIdx}`"
            class="overflow-hidden rounded-small border border-line/80 bg-surface-muted/35"
          >
            <button
              type="button"
              class="trace-row-btn flex w-full items-center justify-between gap-2 px-3 py-2.5 text-left"
              @click="toggleBranch(`sub-${sIdx}`)"
            >
              <div class="flex min-w-0 items-center gap-2">
                <span class="inline-flex h-5 shrink-0 items-center rounded-pill bg-accent-soft px-2 font-mono text-[10px] font-semibold text-accent">
                  子问 {{ sIdx + 1 }}
                </span>
                <span class="text-[12px] font-medium leading-snug text-ink">{{ sr.sub_query }}</span>
              </div>
              <div class="flex shrink-0 items-center gap-2 font-mono text-[10px] tabular-nums text-muted">
                <span v-if="sr.degraded_reason" class="rounded-pill border border-fail-border bg-fail-bg px-1.5 py-0.5 text-fail">
                  降级: {{ sr.degraded_reason }}
                </span>
                <span class="trace-pill">召回 {{ sr.chunks.length }} 条</span>
                <svg
                  class="h-3.5 w-3.5 text-muted transition-transform duration-150"
                  :class="collapsedBranches[`sub-${sIdx}`] ? '-rotate-90' : 'rotate-0'"
                  viewBox="0 0 16 16"
                  fill="none"
                  stroke="currentColor"
                  stroke-width="1.6"
                >
                  <path d="M4 6l4 4 4-4" stroke-linecap="round" stroke-linejoin="round" />
                </svg>
              </div>
            </button>

            <div
              v-if="!collapsedBranches[`sub-${sIdx}`]"
              class="space-y-1.5 border-t border-line/70 bg-surface px-3 py-2.5"
            >
              <p v-if="sr.chunks.length === 0" class="py-2 text-center text-[11px] text-faint">
                该子问题未召回片段
              </p>
              <div
                v-for="(ch, cIdx) in sr.chunks"
                :key="`sr-${sIdx}-ch-${cIdx}`"
                class="overflow-hidden rounded-[6px] border border-line/70 bg-surface-muted/35"
              >
                <button
                  type="button"
                  class="trace-row-btn flex w-full flex-wrap items-center justify-between gap-2 px-2.5 py-1.5 text-left text-[11px]"
                  @click="toggleChunk(`sub-${sIdx}-${cIdx}`)"
                >
                  <div class="flex min-w-0 items-center gap-1.5">
                    <span class="font-mono text-[10px] font-semibold text-accent">#{{ ch.rank ?? cIdx + 1 }}</span>
                    <span
                      v-if="hitBadgeMeta(ch.hit_status)"
                      class="rounded-pill border px-1.5 py-0.2 text-[10px] font-medium"
                      :class="hitBadgeMeta(ch.hit_status)?.cls"
                    >
                      {{ hitBadgeMeta(ch.hit_status)?.label }}
                    </span>
                    <span class="font-mono font-medium text-ink">{{ ch.document || '未知文档' }}</span>
                    <span v-if="ch.heading_path" class="truncate text-muted">{{ ch.heading_path }}</span>
                  </div>
                  <div class="flex shrink-0 items-center gap-2 font-mono text-[10px] tabular-nums text-faint">
                    <span v-if="ch.score != null">{{ ch.score.toFixed(3) }}</span>
                    <span v-if="ch.char_len != null">{{ ch.char_len }}字</span>
                    <span class="text-muted">{{ expandedChunks[`sub-${sIdx}-${cIdx}`] ? '收起' : '看正文' }}</span>
                  </div>
                </button>
                <div
                  v-if="expandedChunks[`sub-${sIdx}-${cIdx}`]"
                  class="border-t border-line/65 bg-surface px-3 py-2 text-[11px] leading-relaxed text-ink whitespace-pre-wrap"
                >
                  {{ chunkTextOf(ch) }}
                </div>
              </div>
            </div>
          </div>
        </div>
      </div>

      <!-- 兼容历史跑批：仅有 sub_queries 字符串数组 -->
      <div v-else-if="decompose?.sub_queries && decompose.sub_queries.length > 0" class="mt-3 space-y-1.5">
        <p class="text-[11px] font-medium text-muted">拆解子问题（{{ decompose.sub_queries.length }} 条）</p>
        <div class="space-y-1">
          <div
            v-for="(sq, idx) in decompose.sub_queries"
            :key="`sq-plain-${idx}`"
            class="flex items-baseline gap-2 rounded-small border border-line/70 bg-surface-muted/45 px-2.5 py-1.5 text-[11px]"
          >
            <span class="shrink-0 font-mono text-[10px] font-semibold text-accent">子问 {{ idx + 1 }}</span>
            <span class="leading-relaxed text-ink">{{ sq }}</span>
          </div>
        </div>
        <p class="text-[10px] text-faint">该历史跑批未保存逐子问题召回快照，重新运行后可查看每个子问题各自召回的片段。</p>
      </div>
    </template>

    <!-- ════════════════════════ 4. 受控研究多跳时间轴 (research / S7) ════════════════════════ -->
    <template v-else-if="mode === 'research'">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <div class="flex flex-wrap items-center gap-2">
          <span class="trace-dot bg-accent" />
          <span class="text-[12px] font-semibold tracking-[-0.01em] text-ink">
            {{ stageLabel || '受控研究多跳推理时间轴' }}
          </span>
          <span
            v-if="research?.route"
            class="inline-flex items-center rounded-pill border px-2 py-0.5 text-[10px] font-medium"
            :class="RESEARCH_ROUTE_MAP[research.route]?.tone ?? 'border-line bg-surface-muted text-muted'"
          >
            {{ RESEARCH_ROUTE_MAP[research.route]?.label ?? research.route }}
          </span>
          <span
            v-if="research?.evidence_state"
            class="inline-flex items-center rounded-pill border px-2 py-0.5 text-[10px] font-medium"
            :class="EVIDENCE_STATE_MAP[research.evidence_state]?.tone ?? 'border-line bg-surface-muted text-muted'"
          >
            {{ EVIDENCE_STATE_MAP[research.evidence_state]?.label ?? research.evidence_state }}
          </span>
        </div>

        <div class="flex flex-wrap items-center gap-1.5 font-mono text-[10px] tabular-nums text-muted">
          <span v-if="research?.searches != null" class="trace-pill">检索 {{ research.searches }} 次</span>
          <span v-if="research?.followup_rounds != null" class="trace-pill">补证 {{ research.followup_rounds }} 轮</span>
          <span v-if="research?.model_calls != null" class="trace-pill">LLM {{ research.model_calls }} 次</span>
          <span v-if="research?.stop_reason" class="trace-pill">停止: {{ research.stop_reason }}</span>
          <span v-if="research?.latency_ms != null" class="trace-pill">{{ Math.round(research.latency_ms) }} ms</span>
        </div>
      </div>

      <!-- 垂直步骤时间轴 -->
      <ol class="relative mt-4 space-y-4 border-l border-line/85 pl-4 ml-2">
        <!-- Step 01: 规划与研究要点 DAG -->
        <li v-if="normalizedPlanPoints.length > 0 || research?.rewritten_query || research?.plan_reason" class="relative">
          <span class="timeline-node">01</span>
          <div class="space-y-2">
            <div class="flex flex-wrap items-center gap-2">
              <span class="text-[12px] font-semibold text-ink">规划拆解与要点依赖</span>
              <span class="text-[11px] text-muted">共 {{ normalizedPlanPoints.length }} 个研究要点</span>
            </div>

            <div
              v-if="research?.rewritten_query && research.rewritten_query.trim() !== originalQuery.trim()"
              class="rounded-small border border-accent/25 bg-accent-soft/20 px-2.5 py-1.5 text-[11px]"
            >
              <span class="font-medium text-accent">规划改写句：</span>
              <span class="text-ink">{{ research.rewritten_query }}</span>
            </div>

            <p v-if="research?.plan_reason" class="text-[11px] text-muted">
              路由理由：{{ research.plan_reason }}
            </p>

            <div class="grid gap-1.5 sm:grid-cols-2">
              <div
                v-for="pt in normalizedPlanPoints"
                :key="pt.point_id"
                class="rounded-small border border-line/75 bg-surface-muted/50 px-2.5 py-2"
              >
                <div class="flex items-center justify-between gap-1.5">
                  <span class="font-mono text-[10px] font-semibold text-accent">{{ pt.point_id }}</span>
                  <span
                    v-if="pt.depends_on && pt.depends_on.length > 0"
                    class="rounded-pill border border-queued-border bg-queued-bg px-1.5 py-0.2 font-mono text-[10px] text-queued"
                  >
                    依赖 {{ pt.depends_on.join(', ') }}
                  </span>
                </div>
                <p class="mt-1 text-[11px] leading-relaxed text-ink">{{ pt.text }}</p>
              </div>
            </div>
          </div>
        </li>

        <!-- Step 02..N: 真实多跳执行轨迹 (search -> judge -> followup -> recheck) -->
        <template v-if="research?.hops && research.hops.length > 0">
          <li
            v-for="(hop, hIdx) in research.hops"
            :key="`hop-${hIdx}`"
            class="relative"
          >
            <span class="timeline-node">{{ String(hIdx + 2).padStart(2, '0') }}</span>
            <div class="space-y-2">
              <div class="flex flex-wrap items-center justify-between gap-2">
                <div class="flex flex-wrap items-center gap-2">
                  <span class="text-[12px] font-semibold text-ink">{{ stepMeta(hop).title }}</span>
                  <span class="trace-pill font-mono text-[10px]">{{ stepMeta(hop).badge }}</span>
                </div>
                <span class="text-[11px] text-muted">{{ stepMeta(hop).subtitle }}</span>
              </div>

              <!-- 检索 / 补证节点：展示每条子查询及其单独召回片段 -->
              <div
                v-if="(hop.step === 'search' || hop.step === 'followup') && hop.queries && hop.queries.length > 0"
                class="space-y-2"
              >
                <div
                  v-for="(hq, qIdx) in hop.queries"
                  :key="`hop-${hIdx}-q-${qIdx}`"
                  class="overflow-hidden rounded-small border border-line/80 bg-surface-muted/35"
                >
                  <button
                    type="button"
                    class="trace-row-btn flex w-full flex-wrap items-center justify-between gap-2 px-3 py-2 text-left"
                    @click="toggleBranch(`hop-${hIdx}-q-${qIdx}`)"
                  >
                    <div class="flex min-w-0 flex-wrap items-center gap-1.5">
                      <span v-if="hq.point_id" class="rounded-pill bg-accent-soft px-1.5 py-0.5 font-mono text-[10px] font-semibold text-accent">
                        {{ hq.point_id }}
                      </span>
                      <span
                        v-if="hq.reason"
                        class="rounded-pill border border-queued-border bg-queued-bg px-1.5 py-0.5 text-[10px] font-medium text-queued"
                      >
                        {{ FOLLOWUP_REASON_MAP[hq.reason] ?? hq.reason }}
                      </span>
                      <span class="text-[11px] font-medium text-ink">{{ hq.query }}</span>
                    </div>
                    <div class="flex shrink-0 items-center gap-1.5 font-mono text-[10px] text-muted">
                      <span class="trace-pill">召回 {{ hq.chunks?.length ?? 0 }} 条</span>
                      <svg
                        class="h-3.5 w-3.5 transition-transform duration-150"
                        :class="collapsedBranches[`hop-${hIdx}-q-${qIdx}`] ? '-rotate-90' : 'rotate-0'"
                        viewBox="0 0 16 16"
                        fill="none"
                        stroke="currentColor"
                        stroke-width="1.6"
                      >
                        <path d="M4 6l4 4 4-4" stroke-linecap="round" stroke-linejoin="round" />
                      </svg>
                    </div>
                  </button>

                  <div
                    v-if="!collapsedBranches[`hop-${hIdx}-q-${qIdx}`]"
                    class="space-y-1 border-t border-line/70 bg-surface px-2.5 py-2"
                  >
                    <p v-if="!hq.chunks || hq.chunks.length === 0" class="py-1.5 text-center text-[11px] text-faint">
                      本条查询未召回片段
                    </p>
                    <div
                      v-for="(hc, cIdx) in hq.chunks ?? []"
                      :key="`hop-${hIdx}-q-${qIdx}-c-${cIdx}`"
                      class="overflow-hidden rounded-[6px] border border-line/65 bg-surface-muted/35"
                    >
                      <button
                        type="button"
                        class="trace-row-btn flex w-full flex-wrap items-center justify-between gap-2 px-2.5 py-1.5 text-left text-[11px]"
                        @click="toggleChunk(`hop-${hIdx}-${qIdx}-${cIdx}`)"
                      >
                        <div class="flex min-w-0 items-center gap-1.5">
                          <span class="font-mono text-[10px] font-semibold text-accent">#{{ hc.rank ?? cIdx + 1 }}</span>
                          <span
                            v-if="hitBadgeMeta(hc.hit_status)"
                            class="rounded-pill border px-1.5 py-0.2 text-[10px] font-medium"
                            :class="hitBadgeMeta(hc.hit_status)?.cls"
                          >
                            {{ hitBadgeMeta(hc.hit_status)?.label }}
                          </span>
                          <span class="font-mono font-medium text-ink">{{ hc.document || '未知文档' }}</span>
                          <span v-if="hc.heading_path" class="truncate text-muted">{{ hc.heading_path }}</span>
                        </div>
                        <div class="flex shrink-0 items-center gap-2 font-mono text-[10px] tabular-nums text-faint">
                          <span v-if="hc.score != null">{{ hc.score.toFixed(3) }}</span>
                          <span class="text-muted">{{ expandedChunks[`hop-${hIdx}-${qIdx}-${cIdx}`] ? '收起' : '看正文' }}</span>
                        </div>
                      </button>
                      <div
                        v-if="expandedChunks[`hop-${hIdx}-${qIdx}-${cIdx}`]"
                        class="border-t border-line/65 bg-surface px-3 py-2 text-[11px] leading-relaxed text-ink whitespace-pre-wrap"
                      >
                        {{ chunkTextOf(hc) }}
                      </div>
                    </div>
                  </div>
                </div>
              </div>

              <!-- 判定 / 复查节点：逐要点覆盖矩阵 + 桥接事实 + 补证计划 -->
              <div v-if="(hop.step === 'judge' || hop.step === 'recheck') && hop.coverage && hop.coverage.length > 0" class="space-y-2">
                <div class="space-y-1.5">
                  <div
                    v-for="cv in hop.coverage"
                    :key="`hop-${hIdx}-cv-${cv.point_id}`"
                    class="rounded-small border px-3 py-2 text-[11px]"
                    :class="
                      cv.status === 'supported'
                        ? 'border-ok-border/75 bg-ok-bg/25'
                        : cv.status === 'none'
                          ? 'border-fail-border/75 bg-fail-bg/25'
                          : 'border-line/75 bg-surface-muted/45'
                    "
                  >
                    <div class="flex flex-wrap items-center justify-between gap-2">
                      <div class="flex min-w-0 items-center gap-2">
                        <span class="font-mono text-[10px] font-semibold text-ink">{{ cv.point_id }}</span>
                        <span
                          class="rounded-pill border px-1.5 py-0.2 text-[10px] font-medium"
                          :class="
                            cv.status === 'supported'
                              ? 'border-ok-border bg-ok-bg text-ok'
                              : cv.status === 'none'
                                ? 'border-fail-border bg-fail-bg text-fail'
                                : 'border-line bg-surface-muted text-muted'
                          "
                        >
                          {{ cv.status === 'supported' ? '已支撑' : cv.status === 'none' ? '缺口' : '待复核' }}
                        </span>
                        <span v-if="pointTextMap[cv.point_id]" class="truncate text-ink/90">
                          {{ pointTextMap[cv.point_id] }}
                        </span>
                      </div>
                      <div v-if="cv.evidence_ids && cv.evidence_ids.length > 0" class="flex flex-wrap items-center gap-1">
                        <button
                          v-for="eid in cv.evidence_ids"
                          :key="eid"
                          type="button"
                          class="pressable rounded-pill border border-accent/35 bg-accent-soft px-1.5 py-0.2 font-mono text-[10px] font-semibold text-accent"
                          @click="handleEvidenceClick(eid)"
                        >
                          {{ eid }}
                        </button>
                      </div>
                    </div>
                    <div
                      v-if="cv.bridge_fact"
                      class="mt-1.5 rounded-[6px] border border-queued-border/70 bg-queued-bg/45 px-2.5 py-1 text-[11px] text-ink"
                    >
                      <span class="font-semibold text-queued">桥接事实：</span>
                      <span>{{ cv.bridge_fact }}</span>
                    </div>
                  </div>
                </div>

                <div
                  v-if="hop.proposed_queries && hop.proposed_queries.length > 0"
                  class="rounded-small border border-line/75 bg-surface-muted/45 px-3 py-2 space-y-1"
                >
                  <p class="text-[10px] font-semibold text-muted">判定器提出的下一步补证查询：</p>
                  <div
                    v-for="(pq, pqi) in hop.proposed_queries"
                    :key="`hop-${hIdx}-pq-${pqi}`"
                    class="flex flex-wrap items-center gap-1.5 text-[11px]"
                  >
                    <span class="font-mono text-[10px] font-semibold text-accent">{{ pq.point_id }}</span>
                    <span v-if="pq.reason" class="text-[10px] text-queued">
                      [{{ FOLLOWUP_REASON_MAP[pq.reason] ?? pq.reason }}]
                    </span>
                    <span class="text-ink">{{ pq.query }}</span>
                  </div>
                </div>
              </div>
            </div>
          </li>
        </template>

        <!-- 兼容旧历史跑批：仅有平铺 plan_queries -->
        <li v-else-if="research?.plan_queries && research.plan_queries.length > 0" class="relative">
          <span class="timeline-node">02</span>
          <div class="space-y-1.5">
            <span class="text-[12px] font-semibold text-ink">已执行子查询</span>
            <div class="flex flex-wrap gap-1.5">
              <span
                v-for="(pq, qi) in research.plan_queries"
                :key="`legacy-pq-${qi}`"
                class="rounded-small border border-line bg-surface-muted px-2.5 py-1 text-[11px] text-ink"
              >
                {{ pq }}
              </span>
            </div>
            <p class="text-[10px] text-faint">该历史跑批未记录逐跳明细，重新运行后可查看每轮检索、覆盖矩阵与桥接事实。</p>
          </div>
        </li>

        <!-- 最终步骤：证据综合与引用块校验 -->
        <li
          v-if="research?.answer || (research?.gaps && research.gaps.length > 0) || normalizedCitations.length > 0"
          class="relative"
        >
          <span class="timeline-node timeline-node--final">终</span>
          <div class="space-y-2">
            <span class="text-[12px] font-semibold text-ink">证据综合与引用校验</span>

            <div
              v-if="research?.gaps && research.gaps.length > 0"
              class="rounded-small border border-indexing-border bg-indexing-bg/40 px-3 py-2 text-[11px] text-indexing"
            >
              未覆盖缺口声明：{{ research.gaps.map((g) => (pointTextMap[g] ? `${g}（${pointTextMap[g]}）` : g)).join('；') }}
            </div>

            <div
              v-if="research?.answer"
              class="rounded-small border border-accent/30 bg-accent-soft/20 p-3 space-y-2"
            >
              <div class="flex items-center justify-between gap-2">
                <span class="text-[11px] font-semibold text-accent">Research 原生合成回答</span>
                <span v-if="normalizedCitations.length > 0" class="font-mono text-[10px] text-muted">
                  {{ normalizedCitations.length }} 条引用块
                </span>
              </div>
              <p class="whitespace-pre-wrap text-[12px] leading-relaxed text-ink">{{ research.answer }}</p>

              <!-- 逐条引用块（可点击 [E1] 高亮对应材料） -->
              <div v-if="normalizedCitations.length > 0" class="space-y-1.5 border-t border-accent/20 pt-2">
                <p class="text-[10px] font-semibold text-muted">引用块溯源（点击证据编号跳转对应片段）</p>
                <div
                  v-for="(cit, ci) in normalizedCitations"
                  :key="`cit-${ci}`"
                  class="flex flex-wrap items-start justify-between gap-2 rounded-[6px] border border-line/70 bg-surface px-2.5 py-1.5 text-[11px]"
                >
                  <span class="flex-1 leading-relaxed text-ink">{{ cit.text }}</span>
                  <div class="flex shrink-0 flex-wrap items-center gap-1">
                    <span
                      v-if="cit.status === 'insufficient'"
                      class="rounded-pill border border-indexing-border bg-indexing-bg px-1.5 py-0.2 text-[10px] font-medium text-indexing"
                    >
                      材料不足
                    </span>
                    <button
                      v-for="eid in cit.evidence_ids ?? []"
                      :key="`cit-${ci}-${eid}`"
                      type="button"
                      class="pressable rounded-pill border border-accent/35 bg-accent-soft px-1.5 py-0.2 font-mono text-[10px] font-semibold text-accent"
                      @click="handleEvidenceClick(eid)"
                    >
                      {{ eid }}
                    </button>
                  </div>
                </div>
              </div>
            </div>
          </div>
        </li>
      </ol>
    </template>
  </div>
</template>

<style scoped>
.trace-dot {
  width: 7px;
  height: 7px;
  border-radius: 999px;
  flex-shrink: 0;
}

.trace-pill {
  display: inline-flex;
  align-items: center;
  border-radius: var(--r-pill);
  border: 1px solid rgb(var(--c-line) / 0.8);
  background: rgb(var(--c-surface-muted));
  padding: 1px 8px;
  line-height: 1.5;
}

.trace-row-btn {
  transition: background-color var(--dur-fast) var(--ease-out);
}

@media (hover: hover) and (pointer: fine) {
  .trace-row-btn:hover {
    background: rgb(var(--c-surface-muted) / 0.72);
  }
}

.timeline-node {
  position: absolute;
  left: -25px;
  top: 0;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 18px;
  height: 18px;
  border-radius: 999px;
  border: 1px solid rgb(var(--c-accent) / 0.4);
  background: rgb(var(--c-surface));
  color: rgb(var(--c-accent));
  font-family: var(--font-mono);
  font-size: 9px;
  font-weight: 600;
}

.timeline-node--final {
  border-color: rgb(var(--c-ok-border));
  background: rgb(var(--c-ok-bg));
  color: rgb(var(--c-ok));
}

.pressable {
  transition: transform var(--dur-press) var(--ease-out), background-color var(--dur-fast) var(--ease-out);
}

.pressable:active {
  transform: scale(0.97);
}

@media (prefers-reduced-motion: reduce) {
  .trace-row-btn,
  .pressable {
    transition: opacity 150ms ease;
  }
  .pressable:active {
    transform: none;
  }
}
</style>
