// @vitest-environment jsdom
import { beforeEach, describe, expect, it } from 'vitest'

import {
  RETRIEVE_HISTORY_LIMIT,
  RETRIEVE_HISTORY_STORAGE_KEY,
  clearRetrieveHistory,
  readRetrieveHistory,
  recordRetrieveHistory,
  removeRetrieveHistoryItem,
  writeRetrieveHistory,
} from '../retrieveHistory'

describe('retrieveHistory', () => {
  beforeEach(() => {
    window.localStorage.clear()
  })

  it('caps history at 10 entries in newest-first order', () => {
    let items = readRetrieveHistory()
    for (let i = 1; i <= 14; i += 1) {
      items = recordRetrieveHistory(items, {
        query: `问题 ${i}`,
        capability: 'retrieve',
        kbIds: ['kb-1'],
        kbNames: ['主库'],
        hitCount: i,
        traceId: `trace-${i}`,
      })
    }

    expect(items).toHaveLength(RETRIEVE_HISTORY_LIMIT)
    expect(items[0].query).toBe('问题 14')
    expect(items[9].query).toBe('问题 5')

    writeRetrieveHistory(items)
    const reloaded = readRetrieveHistory()
    expect(reloaded).toHaveLength(10)
    expect(reloaded[0].query).toBe('问题 14')
    expect(reloaded[9].query).toBe('问题 5')
  })

  it('deduplicates identical capability + query + kbIds and moves to top', () => {
    let items = recordRetrieveHistory([], {
      query: '网关质保',
      capability: 'rewrite',
      kbIds: ['kb-2', 'kb-1'],
      kbNames: ['库B', '库A'],
      hitCount: 3,
    })
    items = recordRetrieveHistory(items, {
      query: '另一题',
      capability: 'retrieve',
      kbIds: ['kb-1'],
      kbNames: ['库A'],
      hitCount: 5,
    })
    items = recordRetrieveHistory(items, {
      query: '  网关质保  ',
      capability: 'rewrite',
      kbIds: ['kb-1', 'kb-2'],
      kbNames: ['库A', '库B'],
      hitCount: 8,
    })

    expect(items).toHaveLength(2)
    expect(items[0].query).toBe('网关质保')
    expect(items[0].hitCount).toBe(8)
    expect(items[1].query).toBe('另一题')
  })

  it('supports deleting a single item and clearing storage', () => {
    let items = recordRetrieveHistory([], {
      query: '第一条',
      capability: 'decompose',
      kbIds: ['kb-1'],
      kbNames: ['库A'],
    })
    items = recordRetrieveHistory(items, {
      query: '第二条',
      capability: 'research',
      kbIds: ['kb-1'],
      kbNames: ['库A'],
    })
    writeRetrieveHistory(items)

    const afterDelete = removeRetrieveHistoryItem(items, items[0].id)
    expect(afterDelete).toHaveLength(1)
    expect(afterDelete[0].query).toBe('第一条')

    clearRetrieveHistory()
    expect(readRetrieveHistory()).toEqual([])
  })

  it('returns empty array on malformed localStorage JSON', () => {
    window.localStorage.setItem(RETRIEVE_HISTORY_STORAGE_KEY, '{broken-json')
    expect(readRetrieveHistory()).toEqual([])
  })
})
