/**
 * 检索调试台展示层纯函数：
 * 1. API Key 脱敏显示（顶栏胶囊）；
 * 2. `rewrite` 模式查询优化摘要提取；
 * 3. `research` 模式答案 `[E#]` / `（E#、E#）` 引用片段解析；
 * 4. `research` 模式 `coverage.gaps` 回查 `plan.points` 文案。
 */

import { API_KEY_PREFIX } from '../lib/apiKey'
import type { ResearchCoverage, ResearchPlan } from '../types/research'
import type { QueryOptimizationInfo, RetrieveData } from '../types/retrieval'

/** 顶栏状态胶囊展示的脱敏 Key 串，绝不暴露密钥尾段。 */
export function maskApiKey(raw: string): string {
  const trimmed = raw.trim()
  if (trimmed === '') return ''
  if (trimmed.startsWith(API_KEY_PREFIX)) {
    const rest = trimmed.slice(API_KEY_PREFIX.length)
    const head = rest.slice(0, 4)
    return `${API_KEY_PREFIX}${head}…`
  }
  if (trimmed.length > 10) {
    return `${trimmed.slice(0, 6)}…${trimmed.slice(-4)}`
  }
  return `${trimmed.slice(0, 4)}…`
}

export interface RewriteSummary {
  kept: boolean
  action: string
  originalQuery: string
  rewrittenQuery: string
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null
}

/** 从 `metadata.retrieval.query_optimization` 提取单行对比条所需字段。 */
export function extractRewriteSummary(data: RetrieveData | null): RewriteSummary | null {
  if (data === null) return null
  const opt = data.metadata.retrieval.query_optimization
  if (!isRecord(opt)) return null
  const info = opt as QueryOptimizationInfo
  if (info.rewrite_applied !== true) return null

  const originalQuery = data.query
  const effectiveQuery =
    typeof info.effective_query === 'string' ? info.effective_query.trim() : ''
  const action = typeof info.action === 'string' ? info.action : ''
  const kept =
    action === 'keep' || effectiveQuery === '' || effectiveQuery === originalQuery.trim()

  return {
    kept,
    action: action || (kept ? 'keep' : 'expand'),
    originalQuery,
    rewrittenQuery: kept ? originalQuery : effectiveQuery,
  }
}

export type AnswerSegment =
  | { kind: 'text'; value: string }
  | { kind: 'citation'; id: string; materialIndex: number }

/**
 * 匹配 `[E1]`、`[E1, E2]`、`（E1、E3）`、`(E1, E2)` 两类引用标记，
 * 拆成连续文本与可交互证据徽章。
 */
const CITATION_GROUP_RE = /\[(\s*E\d+(?:\s*[,，、]\s*E\d+)*\s*)\]|[（(](\s*E\d+(?:\s*[,，、]\s*E\d+)*\s*)[）)]/g

export function parseAnswerSegments(answer: string): AnswerSegment[] {
  const segments: AnswerSegment[] = []
  let cursor = 0

  for (const match of answer.matchAll(CITATION_GROUP_RE)) {
    const start = match.index ?? 0
    if (start > cursor) {
      segments.push({ kind: 'text', value: answer.slice(cursor, start) })
    }

    const inner = (match[1] ?? match[2] ?? '').trim()
    const ids = inner
      .split(/[,，、]/)
      .map((part) => part.trim())
      .filter((part) => /^E\d+$/.test(part))

    for (const id of ids) {
      const order = Number.parseInt(id.slice(1), 10)
      segments.push({ kind: 'citation', id, materialIndex: order - 1 })
    }

    cursor = start + match[0].length
  }

  if (cursor < answer.length) {
    segments.push({ kind: 'text', value: answer.slice(cursor) })
  }

  return segments
}

export interface ResolvedCoverageGap {
  pointId: string
  text: string
  resolved: boolean
}

/** 用 `plan.points` 将 `coverage.gaps` 的 `point_id` 解析为可读要点文本。 */
export function resolveCoverageGaps(
  coverage: ResearchCoverage,
  plan: ResearchPlan,
): ResolvedCoverageGap[] {
  const byId = new Map<string, string>()
  for (const point of plan.points) {
    const trimmed = point.text.trim()
    if (trimmed !== '') byId.set(point.point_id, trimmed)
  }

  return coverage.gaps.map((pointId) => {
    const text = byId.get(pointId)
    if (text !== undefined) {
      return { pointId, text, resolved: true }
    }
    return { pointId, text: pointId, resolved: false }
  })
}
