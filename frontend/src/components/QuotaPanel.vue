<script setup lang="ts">
/**
 * 今日额度：四本账（检索 / 重排 / 大模型 / 切块）今日剩余与消耗进度。
 *
 * 复用 `CONSOLE_ME_QUERY_KEY`，不随时间窗重查；本地换天时刻根据浏览器的 UTC 偏移动态计算。
 */
import { useQuery } from '@tanstack/vue-query'
import { computed } from 'vue'

import InfoHint from './InfoHint.vue'
import { SERIES_ACCENT, SERIES_TEAL, SERIES_VIOLET, SERIES_WARM } from '../lib/charts'
import { CONSOLE_ME_QUERY_KEY, fetchMe } from '../services/console'
import type { ConsoleUsage } from '../types/console'
import {
  isWordState,
  remainingOf,
  showsMeter,
  stateOf,
  usedPercentOf,
  type QuotaState,
} from '../utils/quota'
import { formatCount } from '../utils/usageFormat'

const me = useQuery({
  queryKey: CONSOLE_ME_QUERY_KEY,
  queryFn: fetchMe,
  retry: false,
})

interface BookRow {
  key: string
  name: string
  unit: string
  color: string
  state: QuotaState
  value: string
  limit: string | null
  percent: number | null
  used: string | null
}

function toRow(
  key: string,
  name: string,
  unit: string,
  color: string,
  usage: ConsoleUsage | null,
): BookRow {
  const state = stateOf(usage)

  if (state === 'missing' || state === 'off') {
    return {
      key,
      name,
      unit,
      color,
      state,
      value: state === 'off' ? '未开通' : '—',
      limit: null,
      percent: null,
      used: null,
    }
  }
  if (state === 'untracked') {
    return {
      key,
      name,
      unit,
      color,
      state,
      value: '未统计',
      limit: usage === null ? null : `${formatCount(usage.limit)} ${unit}`,
      percent: null,
      used: null,
    }
  }
  return {
    key,
    name,
    unit,
    color,
    state,
    value: formatCount(remainingOf(usage)),
    limit: usage === null ? null : `${formatCount(usage.limit)} ${unit}`,
    percent: usedPercentOf(usage),
    used: usage === null || usage.used === null ? null : `已用 ${formatCount(usage.used)} ${unit}`,
  }
}

const rows = computed<BookRow[]>(() => {
  const data = me.data.value
  return [
    toRow('retrieve', '检索', '次', SERIES_ACCENT, data?.usage ?? null),
    toRow('rerank', '重排', '次', SERIES_WARM, data?.rerank_usage ?? null),
    toRow('llm', '大模型', '次', SERIES_VIOLET, data?.llm_usage ?? null),
    toRow('chunk', '切块', 'token', SERIES_TEAL, data?.chunk_usage ?? null),
  ]
})

const visible = computed(() => me.isSuccess.value && me.data.value?.tenant != null)

const untracked = computed(() => {
  const present = rows.value.filter((row) => row.state !== 'off' && row.state !== 'missing')
  return present.length > 0 && present.every((row) => row.state === 'untracked')
})

/** 根据浏览器时区动态换算 UTC 00:00 对应的本地换天时刻。 */
const localResetClock = computed(() =>
  new Date(Date.UTC(2026, 0, 1, 0, 0)).toLocaleTimeString('zh-CN', {
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  }),
)

const quotaHintText = computed(() => {
  const base = `按 UTC 日界清零，对应本地时间 ${localResetClock.value} 换天。`
  return untracked.value ? `${base} 当前限流已关闭，仅展示配置上限。` : base
})
</script>

<template>
  <section v-if="visible" class="card card-body">
    <div class="flex flex-wrap items-center justify-between gap-2">
      <div class="flex items-center gap-1.5">
        <h2 class="section-title">今日额度</h2>
        <InfoHint label="今日额度重置口径" :text="quotaHintText" />
      </div>
      <span v-if="untracked" class="text-xs text-muted">限流关闭</span>
    </div>

    <div class="mt-4 grid gap-3 sm:grid-cols-2">
      <div
        v-for="row in rows"
        :key="row.key"
        class="quota rounded-control border border-line/80 bg-surface-muted/70 px-3.5 py-3"
        :class="`quota--${row.state}`"
      >
        <div class="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
          <span class="flex items-center gap-2 text-[13px] font-medium text-ink">
            <i class="quota-dot" :style="{ background: row.color }" aria-hidden="true" />
            <span>{{ row.name }}</span>
            <span class="text-[11px] font-normal text-faint">({{ row.unit }})</span>
            <span v-if="row.state === 'near'" class="quota-state">接近上限</span>
            <span v-else-if="row.state === 'out'" class="quota-state">已用尽</span>
          </span>
          <span class="flex items-baseline gap-1.5 tabular-nums">
            <span v-if="showsMeter(row.state)" class="text-xs text-muted">剩余</span>
            <span class="quota-value" :class="{ 'quota-value--word': isWordState(row.state) }">
              {{ row.value }}
            </span>
            <span v-if="row.limit !== null" class="text-xs text-muted">/ {{ row.limit }}</span>
          </span>
        </div>

        <div v-if="showsMeter(row.state)" class="mt-2.5 flex items-center gap-3">
          <div
            class="progress flex-1"
            :class="{ 'progress--unknown': row.percent === null }"
            role="progressbar"
            :aria-label="`${row.name}已用额度占比`"
            aria-valuemin="0"
            aria-valuemax="100"
            :aria-valuenow="row.percent ?? undefined"
          >
            <span v-if="row.percent !== null" :style="{ width: `${row.percent}%` }" />
          </div>
          <span v-if="row.used !== null" class="whitespace-nowrap text-xs tabular-nums text-muted">
            {{ row.used }}
          </span>
        </div>
      </div>
    </div>
  </section>
</template>

<style scoped>
.quota-dot {
  width: 8px;
  height: 8px;
  border-radius: 3px;
  flex: none;
}

.progress {
  height: 6px;
  border-radius: 9999px;
  background: rgb(var(--c-line) / 0.9);
  overflow: hidden;
}

.progress > span {
  display: block;
  height: 100%;
  border-radius: inherit;
  background: rgb(var(--c-accent));
}

.quota-value {
  font-size: 16px;
  font-weight: 600;
  letter-spacing: -0.01em;
  color: rgb(var(--c-ink));
}

.quota-value--word {
  font-size: 14px;
  font-weight: 500;
  letter-spacing: 0;
  color: rgb(var(--c-muted));
}

.quota-state {
  font-size: 11.5px;
  font-weight: 500;
  color: rgb(var(--c-indexing));
}

.quota--near .quota-value {
  color: rgb(var(--c-indexing));
}

.quota--near .progress > span {
  background: rgb(var(--c-star));
}

.quota--out .quota-value,
.quota--out .quota-state {
  color: rgb(var(--c-fail));
}

.quota--out .progress > span {
  background: rgb(var(--c-danger));
}

.progress--unknown {
  background: transparent;
  border: 1px dashed rgb(var(--c-line-strong));
  height: 7px;
}
</style>
