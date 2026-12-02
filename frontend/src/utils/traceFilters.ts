import type {
  RecentTrace,
  TraceEndpointFilter,
  TraceOutcomeFilter,
  TraceRatingFilter,
  TraceSearchParams,
  TraceSortOption,
} from '../services/traceService'

export type TraceTimePreset = '24h' | '7d' | '30d' | 'all'

export interface TraceFilterState {
  q: string
  range: TraceTimePreset
  endpoint: TraceEndpointFilter
  outcome: TraceOutcomeFilter
  code: number | null
  kb_id: string
  key_id: string
  tenant_id: string
  rating: TraceRatingFilter
  min_latency_ms: number | null
  sort: TraceSortOption
  page: number
  page_size: number
}

export interface TraceOutcomeDescriptor {
  kind: 'ok' | 'error' | 'degraded' | 'empty'
  label: string
}

export interface TraceFilterChip {
  key:
    | 'q'
    | 'range'
    | 'endpoint'
    | 'outcome'
    | 'code'
    | 'kb_id'
    | 'key_id'
    | 'tenant_id'
    | 'rating'
    | 'min_latency_ms'
    | 'sort'
  label: string
}

export const DEFAULT_TRACE_FILTER_STATE: TraceFilterState = {
  q: '',
  range: 'all',
  endpoint: 'all',
  outcome: 'all',
  code: null,
  kb_id: '',
  key_id: '',
  tenant_id: '',
  rating: 'all',
  min_latency_ms: null,
  sort: 'created_desc',
  page: 1,
  page_size: 20,
}

export const TIME_PRESETS: readonly { value: TraceTimePreset; label: string; hours: number | null }[] = [
  { value: '24h', label: '24 小时', hours: 24 },
  { value: '7d', label: '7 天', hours: 24 * 7 },
  { value: '30d', label: '30 天', hours: 24 * 30 },
  { value: 'all', label: '全部', hours: null },
]

export const ENDPOINT_OPTIONS: readonly { value: TraceEndpointFilter; label: string }[] = [
  { value: 'all', label: '全部能力' },
  { value: 'retrieve', label: '检索' },
  { value: 'rewrite', label: '改写' },
  { value: 'decompose', label: '分解' },
  { value: 'research', label: '研究' },
]

export const OUTCOME_OPTIONS: readonly { value: TraceOutcomeFilter; label: string }[] = [
  { value: 'all', label: '全部结局' },
  { value: 'ok', label: '正常' },
  { value: 'error', label: '失败' },
  { value: 'degraded', label: '降级' },
  { value: 'empty', label: '空结果' },
  { value: 'abnormal', label: '仅异常' },
]

export const RATING_OPTIONS: readonly { value: TraceRatingFilter; label: string }[] = [
  { value: 'all', label: '全部评分' },
  { value: 'rated', label: '已评分' },
  { value: 'unrated', label: '未评分' },
  { value: 'low', label: '低分 (1–2★)' },
  { value: '5', label: '5★' },
  { value: '4', label: '4★' },
  { value: '3', label: '3★' },
  { value: '2', label: '2★' },
  { value: '1', label: '1★' },
]

export const SORT_OPTIONS: readonly { value: TraceSortOption; label: string }[] = [
  { value: 'created_desc', label: '最新优先' },
  { value: 'latency_desc', label: '最慢优先' },
  { value: 'score_asc', label: '最低分优先' },
]

export const LATENCY_PRESETS: readonly { value: number | null; label: string }[] = [
  { value: null, label: '不限耗时' },
  { value: 500, label: '≥ 500 ms' },
  { value: 1000, label: '≥ 1000 ms' },
  { value: 3000, label: '≥ 3000 ms' },
]

const SHORT_ERROR_LABELS: Record<number, string> = {
  20002: '参数错误',
  20005: '请求限流',
  20008: '库不可见',
  20010: '鉴权失败',
  20011: '权限不足',
  20013: '未授权能力',
  20014: '额度用尽',
  20016: '对象不存在',
  20033: '无效问句',
  50002: '检索失败',
  50003: '服务异常',
}

export function shortErrorLabel(code: number): string {
  return SHORT_ERROR_LABELS[code] ?? '请求失败'
}

export function describeOutcome(
  row: Pick<RecentTrace, 'code' | 'degraded_reason' | 'empty_reason'>,
): TraceOutcomeDescriptor {
  if (row.code !== null && row.code !== undefined && row.code !== 0) {
    return {
      kind: 'error',
      label: `${row.code} ${shortErrorLabel(row.code)}`,
    }
  }
  if (row.degraded_reason) {
    return { kind: 'degraded', label: `降级：${row.degraded_reason}` }
  }
  if (row.empty_reason) {
    return { kind: 'empty', label: `空结果：${row.empty_reason}` }
  }
  return { kind: 'ok', label: '正常' }
}

export function isAbnormalTrace(
  row: Pick<RecentTrace, 'code' | 'degraded_reason' | 'empty_reason'>,
): boolean {
  return describeOutcome(row).kind !== 'ok'
}

export function endpointLabel(endpoint: string | null | undefined): string {
  switch (endpoint) {
    case 'retrieve':
      return '检索'
    case 'rewrite':
      return '改写'
    case 'decompose':
      return '分解'
    case 'research':
      return '研究'
    default:
      return '历史'
  }
}

function firstString(raw: unknown): string {
  if (typeof raw === 'string') return raw.trim()
  if (Array.isArray(raw) && typeof raw[0] === 'string') return raw[0].trim()
  return ''
}

function positiveIntOrNull(raw: unknown): number | null {
  const text = firstString(raw)
  if (text === '' || !/^\d+$/.test(text)) return null
  const num = Number.parseInt(text, 10)
  return Number.isFinite(num) ? num : null
}

function validEnum<T extends string>(raw: unknown, allowed: readonly T[], fallback: T): T {
  const value = firstString(raw) as T
  return allowed.includes(value) ? value : fallback
}

export function parseTraceFilterState(
  query: Record<string, unknown>,
  isAdmin: boolean,
): TraceFilterState {
  const qRaw = firstString(query.q)
  const traceIdDeepLink = firstString(query.trace_id)
  const pageParsed = positiveIntOrNull(query.page)
  const pageSizeParsed = positiveIntOrNull(query.page_size)
  const minLatencyParsed = positiveIntOrNull(query.min_latency_ms)
  const codeParsed = positiveIntOrNull(query.code)

  return {
    q: qRaw !== '' ? qRaw : traceIdDeepLink,
    range: validEnum(query.range, ['24h', '7d', '30d', 'all'] as const, 'all'),
    endpoint: validEnum(
      query.endpoint,
      ['all', 'retrieve', 'rewrite', 'decompose', 'research'] as const,
      'all',
    ),
    outcome: validEnum(
      query.outcome,
      ['all', 'ok', 'error', 'degraded', 'empty', 'abnormal'] as const,
      'all',
    ),
    code: codeParsed,
    kb_id: firstString(query.kb_id),
    key_id: firstString(query.key_id),
    tenant_id: isAdmin ? firstString(query.tenant_id) : '',
    rating: validEnum(
      query.rating,
      ['all', 'rated', 'unrated', 'low', '1', '2', '3', '4', '5'] as const,
      'all',
    ),
    min_latency_ms: minLatencyParsed,
    sort: validEnum(
      query.sort,
      ['created_desc', 'latency_desc', 'score_asc'] as const,
      'created_desc',
    ),
    page: pageParsed !== null && pageParsed >= 1 ? pageParsed : 1,
    page_size:
      pageSizeParsed !== null && pageSizeParsed >= 1 && pageSizeParsed <= 100
        ? pageSizeParsed
        : 20,
  }
}

export function toRouteQuery(
  state: TraceFilterState,
  isAdmin: boolean,
): Record<string, string> {
  const query: Record<string, string> = {}
  if (state.q.trim() !== '') query.q = state.q.trim()
  if (state.range !== 'all') query.range = state.range
  if (state.endpoint !== 'all') query.endpoint = state.endpoint
  if (state.outcome !== 'all') query.outcome = state.outcome
  if (state.code !== null) query.code = String(state.code)
  if (state.kb_id.trim() !== '') query.kb_id = state.kb_id.trim()
  if (state.key_id.trim() !== '') query.key_id = state.key_id.trim()
  if (isAdmin && state.tenant_id.trim() !== '') query.tenant_id = state.tenant_id.trim()
  if (state.rating !== 'all') query.rating = state.rating
  if (state.min_latency_ms !== null) query.min_latency_ms = String(state.min_latency_ms)
  if (state.sort !== 'created_desc') query.sort = state.sort
  if (state.page > 1) query.page = String(state.page)
  if (state.page_size !== 20) query.page_size = String(state.page_size)
  return query
}

export function toApiParams(
  state: TraceFilterState,
  isAdmin: boolean,
  now: Date = new Date(),
): TraceSearchParams {
  const preset = TIME_PRESETS.find((item) => item.value === state.range)
  const since =
    preset && preset.hours !== null
      ? new Date(now.getTime() - preset.hours * 3600_000).toISOString()
      : undefined

  return {
    q: state.q.trim() || undefined,
    endpoint: state.endpoint,
    outcome: state.outcome,
    code: state.code,
    kb_id: state.kb_id.trim() || undefined,
    key_id: state.key_id.trim() || undefined,
    tenant_id: isAdmin ? state.tenant_id.trim() || undefined : undefined,
    rating: state.rating,
    since,
    min_latency_ms: state.min_latency_ms,
    sort: state.sort,
    page: state.page,
    page_size: state.page_size,
  }
}

export function countSecondaryFilters(state: TraceFilterState, isAdmin: boolean): number {
  let count = 0
  if (state.kb_id.trim() !== '') count += 1
  if (state.key_id.trim() !== '') count += 1
  if (isAdmin && state.tenant_id.trim() !== '') count += 1
  if (state.rating !== 'all') count += 1
  if (state.code !== null) count += 1
  if (state.min_latency_ms !== null) count += 1
  if (state.sort !== 'created_desc') count += 1
  return count
}

export function buildActiveChips(
  state: TraceFilterState,
  isAdmin: boolean,
  labels: {
    kbNames?: Record<string, string>
    keyLabels?: Record<string, string>
    tenantNames?: Record<string, string>
  } = {},
): TraceFilterChip[] {
  const chips: TraceFilterChip[] = []
  if (state.q.trim() !== '') {
    chips.push({ key: 'q', label: `搜索：${state.q.trim()}` })
  }
  if (state.range !== 'all') {
    const preset = TIME_PRESETS.find((item) => item.value === state.range)
    chips.push({ key: 'range', label: `时间：${preset?.label ?? state.range}` })
  }
  if (state.outcome !== 'all') {
    const opt = OUTCOME_OPTIONS.find((item) => item.value === state.outcome)
    chips.push({ key: 'outcome', label: `结局：${opt?.label ?? state.outcome}` })
  }
  if (state.endpoint !== 'all') {
    const opt = ENDPOINT_OPTIONS.find((item) => item.value === state.endpoint)
    chips.push({ key: 'endpoint', label: `能力：${opt?.label ?? state.endpoint}` })
  }
  if (isAdmin && state.tenant_id.trim() !== '') {
    const name = labels.tenantNames?.[state.tenant_id] ?? state.tenant_id
    chips.push({ key: 'tenant_id', label: `租户：${name}` })
  }
  if (state.kb_id.trim() !== '') {
    const name = labels.kbNames?.[state.kb_id] ?? state.kb_id
    chips.push({ key: 'kb_id', label: `知识库：${name}` })
  }
  if (state.key_id.trim() !== '') {
    const name = labels.keyLabels?.[state.key_id] ?? state.key_id
    chips.push({ key: 'key_id', label: `Key：${name}` })
  }
  if (state.rating !== 'all') {
    const opt = RATING_OPTIONS.find((item) => item.value === state.rating)
    chips.push({ key: 'rating', label: `评分：${opt?.label ?? state.rating}` })
  }
  if (state.code !== null) {
    chips.push({ key: 'code', label: `错误码：${state.code}` })
  }
  if (state.min_latency_ms !== null) {
    chips.push({ key: 'min_latency_ms', label: `耗时 ≥ ${state.min_latency_ms} ms` })
  }
  if (state.sort !== 'created_desc') {
    const opt = SORT_OPTIONS.find((item) => item.value === state.sort)
    chips.push({ key: 'sort', label: `排序：${opt?.label ?? state.sort}` })
  }
  return chips
}
