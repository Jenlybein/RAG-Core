import { describe, expect, it } from 'vitest'

import type { SettingRow } from '../../types/runtimeSettings'
import {
  ALL_MAPPED_SETTING_KEYS,
  DEFAULT_SETTINGS_SECTION,
  SETTINGS_SECTIONS,
  SETTING_FIELD_META,
  UNMAPPED_FALLBACK_SECTION,
  buildSectionCards,
  getFieldMeta,
  resolveSectionId,
  rowsForSection,
  sectionIdOfKey,
} from '../settingsSections'

/**
 * 后端 `app/services/runtime_settings.py` `SETTING_SPECS` 全部 73 个白名单键的镜像清单。
 * 用于钉死前端 7 子页目录覆盖全部后端白名单项且零遗漏、零重复。
 */
const BACKEND_SETTING_SPEC_KEYS: readonly string[] = [
  'APP_ENV',
  'AUTH_ENABLED',
  'CHUNK_OVERLAP',
  'CHUNK_SIZE',
  'CONSOLE_SESSION_TTL_SECONDS',
  'DATABASE_URL',
  'DECOMPOSE_TIMEOUT_MS',
  'DEV_API_KEY',
  'DEV_TENANT_ID',
  'DOCUMENT_MAX_SIZE_MB',
  'DOCUMENT_STORAGE_PATH',
  'ELASTICSEARCH_INDEX',
  'ELASTICSEARCH_URL',
  'EMBEDDING_BATCH_SIZE',
  'EMBEDDING_DIMENSIONS',
  'EMBEDDING_MODEL',
  'EMBEDDING_PROVIDER',
  'ENABLE_MCP',
  'EVAL_CONCURRENCY',
  'HATCHET_CLIENT_HOST_PORT',
  'HATCHET_CLIENT_SERVER_URL',
  'HATCHET_CLIENT_TLS_STRATEGY',
  'HYBRID_RECALL_TOP_K',
  'KEYWORD_SEARCH_PROVIDER',
  'KEYWORD_SEARCH_TIMEOUT_S',
  'KEY_VERIFY_CACHE_TTL_SECONDS',
  'LLM_BASE_URL',
  'LLM_MODEL',
  'LLM_PROVIDER',
  'LLM_REASONING_EFFORT',
  'LLM_TIMEOUT_SECONDS',
  'LOG_DIR',
  'LOG_LEVEL',
  'MODEL_API_KEY',
  'MODEL_BASE_URL',
  'OCR_MODE',
  'OCR_MODEL_DIRECTORY',
  'OCR_OFFLINE',
  'ORT_DYLIB_PATH',
  'PDFIUM_LIB_PATH',
  'PLAN_CACHE_TTL_SECONDS',
  'QUERY_REWRITE_ENABLED',
  'QUERY_REWRITE_TIMEOUT_MS',
  'QWEN_TOKENIZER_PATH',
  'RATE_LIMIT_ENABLED',
  'REDIS_URL',
  'RERANK_API_KEY',
  'RERANK_BASE_URL',
  'RERANK_CHUNK_MAX_CHARS',
  'RERANK_ENABLED',
  'RERANK_MAX_CANDIDATES',
  'RERANK_MODEL',
  'RERANK_TIMEOUT_SECONDS',
  'RESEARCH_DECIDER_MAX_ITEM_CHARS',
  'RESEARCH_DECIDER_MAX_MATERIAL_CHARS',
  'RESEARCH_FINALIZER_TIMEOUT_SECONDS',
  'RETENTION_DOCUMENT_VERSIONS',
  'RETENTION_INDEX_GENERATIONS',
  'RETENTION_USAGE_EVENTS_DAYS',
  'RETRIEVAL_MODE',
  'RRF_BM25_WEIGHT',
  'RRF_K',
  'RRF_VECTOR_WEIGHT',
  'SECTION_CONTEXT_ENABLED',
  'SECTION_CONTEXT_MAX_INPUT_CHARS',
  'SECTION_CONTEXT_TIMEOUT_MS',
  'SIDE_EVIDENCE_CONCURRENCY',
  'SIDE_EVIDENCE_JUDGE_MAX_TOKENS',
  'SIDE_EVIDENCE_JUDGE_TIMEOUT_SECONDS',
  'SIDE_EVIDENCE_METRICS_PARALLEL',
  'TABLE_MAX_ROWS_PER_CHUNK',
  'TENANT_MAX_CONCURRENT_INDEX',
  'TOP_K',
  'TRACE_JSONL_RETENTION_DAYS',
  'USAGE_ALERT_QUOTA_PCT',
  'USAGE_ALERT_SUCCESS_DROP_PP',
  'VECTOR_STORE',
  'WORKER_SLOTS',
  'model.role.default',
]

function rowOf(key: string, overrides: Partial<SettingRow> = {}): SettingRow {
  return {
    key,
    tier: 'hot',
    editable: true,
    value: 'sample',
    source: 'env',
    invalid: false,
    why: `说明：${key}`,
    invalid_reason: null,
    minimum: null,
    maximum: null,
    ...overrides,
  }
}

describe('settingsSections：8 个能力子页与白名单完整映射', () => {
  it('定义了 8 个子页，且顺序与侧边栏导航一致', () => {
    expect(SETTINGS_SECTIONS.map((s) => s.id)).toEqual([
      'retrieval',
      'query',
      'rerank',
      'research',
      'indexing',
      'evaluation',
      'runtime',
      'infra',
    ])
  })

  it('零重复键，且 100% 覆盖后端 SETTING_SPECS 全部 79 项参数', () => {
    expect(BACKEND_SETTING_SPEC_KEYS.length).toBe(79)
    const uniqueMapped = new Set(ALL_MAPPED_SETTING_KEYS)
    expect(uniqueMapped.size).toBe(ALL_MAPPED_SETTING_KEYS.length)

    const missing = BACKEND_SETTING_SPEC_KEYS.filter((key) => !uniqueMapped.has(key))
    const extra = ALL_MAPPED_SETTING_KEYS.filter(
      (key) => !BACKEND_SETTING_SPEC_KEYS.includes(key),
    )
    expect(missing).toEqual([])
    expect(extra).toEqual([])
  })

  it('每个已映射键都配有中文标题与人类可读元信息', () => {
    for (const key of ALL_MAPPED_SETTING_KEYS) {
      const meta = SETTING_FIELD_META[key]
      expect(meta, `${key} 缺少 SETTING_FIELD_META`).toBeDefined()
      expect(meta.label.trim().length).toBeGreaterThan(0)
      expect(meta.label).not.toBe(key)
    }
  })

  it('受控研究、RRF 与数据保留期等新增参数全部归属预期子页', () => {
    expect(sectionIdOfKey('KEYWORD_SEARCH_TIMEOUT_S')).toBe('retrieval')
    expect(sectionIdOfKey('RRF_K')).toBe('retrieval')
    expect(sectionIdOfKey('RRF_VECTOR_WEIGHT')).toBe('retrieval')
    expect(sectionIdOfKey('RRF_BM25_WEIGHT')).toBe('retrieval')
    expect(sectionIdOfKey('DECOMPOSE_TIMEOUT_MS')).toBe('query')
    expect(sectionIdOfKey('RESEARCH_FINALIZER_TIMEOUT_SECONDS')).toBe('research')
    expect(sectionIdOfKey('RESEARCH_DECIDER_MAX_MATERIAL_CHARS')).toBe('research')
    expect(sectionIdOfKey('RESEARCH_DECIDER_MAX_ITEM_CHARS')).toBe('research')
    expect(sectionIdOfKey('WORKER_SLOTS')).toBe('runtime')
    expect(sectionIdOfKey('TENANT_MAX_CONCURRENT_INDEX')).toBe('runtime')
    expect(sectionIdOfKey('EVAL_CONCURRENCY')).toBe('evaluation')
    expect(sectionIdOfKey('SIDE_EVIDENCE_CONCURRENCY')).toBe('evaluation')
    expect(sectionIdOfKey('SIDE_EVIDENCE_METRICS_PARALLEL')).toBe('evaluation')
    expect(sectionIdOfKey('SIDE_EVIDENCE_JUDGE_TIMEOUT_SECONDS')).toBe('evaluation')
    expect(sectionIdOfKey('SIDE_EVIDENCE_JUDGE_MAX_TOKENS')).toBe('evaluation')
    expect(sectionIdOfKey('KEY_VERIFY_CACHE_TTL_SECONDS')).toBe('runtime')
    expect(sectionIdOfKey('TRACE_JSONL_RETENTION_DAYS')).toBe('runtime')
    expect(sectionIdOfKey('RETENTION_DOCUMENT_VERSIONS')).toBe('runtime')
    expect(sectionIdOfKey('RETENTION_INDEX_GENERATIONS')).toBe('runtime')
    expect(sectionIdOfKey('RETENTION_USAGE_EVENTS_DAYS')).toBe('runtime')
    expect(sectionIdOfKey('HATCHET_CLIENT_SERVER_URL')).toBe('infra')
  })

  it('resolveSectionId 对非法/缺失参数回落到默认子页 retrieval', () => {
    expect(resolveSectionId(undefined)).toBe(DEFAULT_SETTINGS_SECTION)
    expect(resolveSectionId('')).toBe(DEFAULT_SETTINGS_SECTION)
    expect(resolveSectionId('unknown-tab')).toBe(DEFAULT_SETTINGS_SECTION)
    expect(resolveSectionId('rerank')).toBe('rerank')
    expect(resolveSectionId('research')).toBe('research')
    expect(resolveSectionId(['query', 'extra'])).toBe('query')
  })

  it('buildSectionCards 按子页卡片分组，自动隐藏过滤后为空的卡片', () => {
    const rows = [
      rowOf('RERANK_ENABLED', { value: true, source: 'db' }),
      rowOf('RERANK_BASE_URL', { value: 'https://example.com', source: 'env' }),
      rowOf('RERANK_MAX_CANDIDATES', { value: 20, source: 'env' }),
      rowOf('TOP_K', { value: 5, source: 'db' }),
    ]

    const allRerankCards = buildSectionCards('rerank', rows)
    expect(allRerankCards.map((c) => c.id)).toEqual(['rerank-endpoint', 'rerank-budget'])
    expect(allRerankCards[0].rows.map((r) => r.key)).toEqual([
      'RERANK_ENABLED',
      'RERANK_BASE_URL',
    ])
    expect(allRerankCards[1].rows.map((r) => r.key)).toEqual(['RERANK_MAX_CANDIDATES'])

    // 仅保留 source='db' 时，第二张卡片为空并被省略
    const dbOnly = buildSectionCards('rerank', rows, (r) => r.source === 'db')
    expect(dbOnly.map((c) => c.id)).toEqual(['rerank-endpoint'])
    expect(dbOnly[0].rows.map((r) => r.key)).toEqual(['RERANK_ENABLED'])
  })

  it('后端新增未归类键会落入 infra 子页的「其他参数」兜底卡片，不静默消失', () => {
    const rows = [rowOf('APP_ENV', { tier: 'locked', editable: false }), rowOf('FUTURE_NEW_KEY')]

    const infraCards = buildSectionCards(UNMAPPED_FALLBACK_SECTION, rows)
    const fallbackCard = infraCards.find((c) => c.title === '其他参数')
    expect(fallbackCard).toBeDefined()
    expect(fallbackCard?.rows.map((r) => r.key)).toEqual(['FUTURE_NEW_KEY'])

    expect(rowsForSection(UNMAPPED_FALLBACK_SECTION, rows).map((r) => r.key)).toContain(
      'FUTURE_NEW_KEY',
    )
    expect(getFieldMeta('FUTURE_NEW_KEY')).toEqual({
      key: 'FUTURE_NEW_KEY',
      label: 'FUTURE_NEW_KEY',
    })
  })
})
