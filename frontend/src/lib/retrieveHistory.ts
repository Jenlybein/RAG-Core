import type { ResearchData } from '../types/research'
import type { DecomposeData, RetrieveData } from '../types/retrieval'
import type { RetrieveCapability } from '../utils/retrieveCompare'

export const RETRIEVE_HISTORY_STORAGE_KEY = 'rag_core_retrieve_history_v1'
export const RETRIEVE_HISTORY_LIMIT = 10

const VALID_CAPABILITIES = new Set<RetrieveCapability>([
  'retrieve',
  'rewrite',
  'decompose',
  'research',
])

export type RetrieveHistoryResponse = RetrieveData | DecomposeData | ResearchData

export interface RetrieveHistoryItem {
  id: string
  query: string
  capability: RetrieveCapability
  kbIds: string[]
  kbNames: string[]
  at: string
  hitCount: number | null
  traceId: string | null
  /** 对应检索的完整响应快照，切换历史时用于同步恢复召回结果、摘要、耗时、JSON 与评分。 */
  response?: RetrieveHistoryResponse
}

export interface RecordRetrieveHistoryInput {
  query: string
  capability: RetrieveCapability
  kbIds: readonly string[]
  kbNames?: readonly string[]
  at?: string
  hitCount?: number | null
  traceId?: string | null
  response?: RetrieveHistoryResponse
}

function getStorage(): Storage | null {
  try {
    return typeof window !== 'undefined' && window.localStorage ? window.localStorage : null
  } catch {
    return null
  }
}

function isValidResponse(raw: unknown): raw is RetrieveHistoryResponse {
  if (typeof raw !== 'object' || raw === null) return false
  const obj = raw as Record<string, unknown>
  return typeof obj.metadata === 'object' && obj.metadata !== null
}

function isValidItem(raw: unknown): raw is RetrieveHistoryItem {
  if (typeof raw !== 'object' || raw === null) return false
  const obj = raw as Record<string, unknown>
  return (
    typeof obj.id === 'string' &&
    obj.id.length > 0 &&
    typeof obj.query === 'string' &&
    obj.query.trim().length > 0 &&
    typeof obj.capability === 'string' &&
    VALID_CAPABILITIES.has(obj.capability as RetrieveCapability) &&
    Array.isArray(obj.kbIds) &&
    obj.kbIds.every((id) => typeof id === 'string') &&
    Array.isArray(obj.kbNames) &&
    obj.kbNames.every((name) => typeof name === 'string') &&
    typeof obj.at === 'string'
  )
}

function dedupeSignature(
  capability: RetrieveCapability,
  query: string,
  kbIds: readonly string[],
): string {
  const sortedKbs = [...new Set(kbIds)].sort().join(',')
  return `${capability}::${query.trim()}::${sortedKbs}`
}

export function readRetrieveHistory(): RetrieveHistoryItem[] {
  const storage = getStorage()
  if (storage === null) return []
  try {
    const raw = storage.getItem(RETRIEVE_HISTORY_STORAGE_KEY)
    if (!raw) return []
    const parsed: unknown = JSON.parse(raw)
    if (!Array.isArray(parsed)) return []
    return parsed
      .filter(isValidItem)
      .slice(0, RETRIEVE_HISTORY_LIMIT)
      .map((item) => ({
        id: item.id,
        query: item.query,
        capability: item.capability,
        kbIds: [...item.kbIds],
        kbNames: [...item.kbNames],
        at: item.at,
        hitCount: typeof item.hitCount === 'number' ? item.hitCount : null,
        traceId: typeof item.traceId === 'string' ? item.traceId : null,
        ...(isValidResponse(item.response) ? { response: item.response } : {}),
      }))
  } catch {
    return []
  }
}

export function writeRetrieveHistory(items: readonly RetrieveHistoryItem[]): void {
  const storage = getStorage()
  if (storage === null) return
  const working: RetrieveHistoryItem[] = items
    .slice(0, RETRIEVE_HISTORY_LIMIT)
    .map((item) => ({ ...item }))

  // 若完整响应快照触发配额上限，从最旧条目开始逐步剥离 response 降级保存，优先保住最新条目的完整快照。
  for (let stripIndex = working.length; stripIndex >= 0; stripIndex -= 1) {
    try {
      storage.setItem(RETRIEVE_HISTORY_STORAGE_KEY, JSON.stringify(working))
      return
    } catch {
      if (stripIndex === 0) return
      const target = working[stripIndex - 1]
      if (target && target.response !== undefined) {
        const { response: _dropped, ...light } = target
        working[stripIndex - 1] = light
      }
    }
  }
}

export function clearRetrieveHistory(): void {
  const storage = getStorage()
  if (storage === null) return
  try {
    storage.removeItem(RETRIEVE_HISTORY_STORAGE_KEY)
  } catch {
    // 忽略存储异常
  }
}

export function recordRetrieveHistory(
  current: readonly RetrieveHistoryItem[],
  input: RecordRetrieveHistoryInput,
): RetrieveHistoryItem[] {
  const trimmedQuery = input.query.trim()
  if (trimmedQuery === '') return [...current].slice(0, RETRIEVE_HISTORY_LIMIT)

  const uniqueKbIds = [...new Set(input.kbIds)]
  const uniqueKbNames = input.kbNames ? [...input.kbNames] : []
  const sig = dedupeSignature(input.capability, trimmedQuery, uniqueKbIds)
  const at = input.at ?? new Date().toISOString()

  const nextEntry: RetrieveHistoryItem = {
    id: `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`,
    query: trimmedQuery,
    capability: input.capability,
    kbIds: uniqueKbIds,
    kbNames: uniqueKbNames,
    at,
    hitCount: input.hitCount ?? null,
    traceId: input.traceId ?? null,
    ...(input.response !== undefined ? { response: input.response } : {}),
  }

  const remaining = current.filter(
    (item) => dedupeSignature(item.capability, item.query, item.kbIds) !== sig,
  )
  return [nextEntry, ...remaining].slice(0, RETRIEVE_HISTORY_LIMIT)
}

export function removeRetrieveHistoryItem(
  current: readonly RetrieveHistoryItem[],
  id: string,
): RetrieveHistoryItem[] {
  return current.filter((item) => item.id !== id)
}
