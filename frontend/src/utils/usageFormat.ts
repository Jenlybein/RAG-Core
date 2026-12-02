import type { UsageSeries } from '../types/usage'

/**
 * 用量看板的显示格式（第 14 步 #203）。
 *
 * 为什么又开一个 format 文件而不塞进 `utils/format.ts`：那个文件服务的是**检索结果**
 * （分数、名次、相似度），口径是「未命中折成 —」；这里服务的是**用量**，口径是
 * 「没有样本折成 —，但 0 就是 0」。两种「空」的语义不同，混在一个模块里迟早有人用错。
 */

/** 毫秒：≥ 1000 走秒（一位小数），否则整数毫秒。`null` → `—`。 */
export function formatMs(value: number | null | undefined): string {
  if (value === null || value === undefined) return '—'
  return value >= 1000 ? `${(value / 1000).toFixed(2)} s` : `${Math.round(value)} ms`
}

/** 计数：千分位。0 仍然是 `0`——「没有调用」是一个确定的数，不是「没有数据」。 */
export function formatCount(value: number | null | undefined): string {
  if (value === null || value === undefined) return '—'
  return value.toLocaleString('zh-CN')
}

/**
 * 百分比。
 *
 * 与 `formatPercent` 的区别：那个收 0~1 的比值，这个收**已经乘过 100** 的值
 * （后端 `success_rate` 是比值，直方图分位是数；两者混用最容易差 100 倍）。
 * 这里统一收比值，一位小数。
 */
export function formatRatio(value: number | null | undefined): string {
  if (value === null || value === undefined) return '—'
  return `${(value * 100).toFixed(1)}%`
}

/** 数据来源的说明，直接显示在标题旁边，避免「这数哪来的」被反复问。 */
export function sourceLabel(source: 'events' | 'daily'): string {
  return source === 'daily' ? '按天汇总' : '逐条明细'
}

/** P95 的成色：近似值必须标出来（误差约 13%）；算不出来时不能冒充「没有样本」。 */
export function p95Label(source: 'exact' | 'histogram' | 'histogram_missing'): string {
  if (source === 'histogram') return 'P95（直方图近似）'
  if (source === 'histogram_missing') return 'P95（汇总缺失）'
  return 'P95'
}

/**
 * token 数量的人类读法：`12.4 万` / `1.3 亿`。
 *
 * 第四本账是 token（一次整库重建就是几十万），原样打印出来是一串没人愿意数的数字。
 * **刻意不四舍五入到个位以下**：这是「大概烧了多少」的读数，不是账目核对，保留一位小数
 * 就够，多出来的精度反而让人以为它准。
 */
export function formatTokens(value: number): string {
  if (value >= 100_000_000) return `${(value / 100_000_000).toFixed(1)} 亿`
  if (value >= 10_000) return `${(value / 10_000).toFixed(1)} 万`
  return String(value)
}

/** P95 右轴刻度格式化：`0` / `424 ms` / `1.5 s` / `2 s`。 */
export function formatLatencyAxis(value: number): string {
  if (value <= 0) return '0'
  if (value >= 1000) {
    const seconds = Number((value / 1000).toFixed(1))
    return `${seconds} s`
  }
  return `${Math.round(value)} ms`
}

function dateParts(date: Date, timeZone?: string): Record<string, string> {
  const formatter = new Intl.DateTimeFormat('en-CA', {
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    hourCycle: 'h23',
    ...(timeZone ? { timeZone } : {}),
  })
  const parts: Record<string, string> = {}
  for (const part of formatter.formatToParts(date)) {
    if (part.type !== 'literal') {
      parts[part.type] = part.value
    }
  }
  return parts
}

function parseUtcIso(raw: string | undefined): Date | null {
  if (!raw) return null
  const date = new Date(raw)
  return Number.isNaN(date.getTime()) ? null : date
}

/** 将后端 UTC `bucket_start` 渲染为横轴刻度标签：`1d` 固定 UTC 日历日（对齐 `usage_daily.day`），`1h`/`10m` 走浏览器本地时区。 */
export function formatBucketLabel(
  bucketStart: string | undefined,
  bucketWidth: string,
  fallback: string,
  timeZone?: string,
): string {
  const date = parseUtcIso(bucketStart)
  if (date === null) return fallback
  if (bucketWidth === '1d') {
    const p = dateParts(date, 'UTC')
    return `${p.month}-${p.day}`
  }
  const p = dateParts(date, timeZone)
  if (bucketWidth === '1h') {
    return `${p.hour}:00`
  }
  return `${p.hour}:${p.minute}`
}

/** 将后端 UTC `bucket_start` 渲染为 Tooltip 标题时间：`1d` 固定 UTC 日历日，`1h`/`10m` 走浏览器本地时区。 */
export function formatBucketTooltipTime(
  bucketStart: string | undefined,
  bucketWidth: string,
  fallback: string,
  timeZone?: string,
): string {
  const date = parseUtcIso(bucketStart)
  if (date === null) return fallback
  if (bucketWidth === '1d') {
    const p = dateParts(date, 'UTC')
    return `${p.year}-${p.month}-${p.day}`
  }
  const p = dateParts(date, timeZone)
  return `${p.month}-${p.day} ${p.hour}:${p.minute}`
}

/** 窗口内是否存在真实用量（请求或切块 token）；不能用 `buckets.length > 0`（后端始终补齐桶）。 */
export function hasUsageActivity(data: UsageSeries | null | undefined): boolean {
  if (!data) return false
  return data.totals.requests > 0 || data.totals.meterChunk > 0
}
