import { QueryClient } from '@tanstack/vue-query'
import { effectScope, nextTick, ref } from 'vue'
import { describe, expect, it, vi } from 'vitest'

import {
  useConsoleEvents,
  type EventSourceLike,
} from '../useConsoleEvents'
import {
  CONSOLE_EVENTS_PATH,
  DOC_VERSIONS_QUERY_KEY,
  KB_DOCUMENTS_QUERY_KEY,
  KB_LIST_QUERY_KEY,
  KB_QUERY_PREFIX,
} from '../../services/consoleKb'

class FakeEventSource implements EventSourceLike {
  static instances: FakeEventSource[] = []

  readonly url: string
  readyState = 0
  closed = false
  onopen: ((ev: Event) => void) | null = null
  onmessage: ((ev: MessageEvent) => void) | null = null
  onerror: ((ev: Event) => void) | null = null

  constructor(url: string) {
    this.url = url
    FakeEventSource.instances.push(this)
  }

  emitOpen(): void {
    this.readyState = 1
    this.onopen?.(new Event('open'))
  }

  emitMessage(payload: unknown): void {
    const data = typeof payload === 'string' ? payload : JSON.stringify(payload)
    this.onmessage?.(new MessageEvent('message', { data }))
  }

  emitError(closed = false): void {
    this.readyState = closed ? 2 : 0
    this.onerror?.(new Event('error'))
  }

  close(): void {
    this.closed = true
    this.readyState = 2
  }
}

class FakeDocument {
  hidden: boolean
  private readonly listeners = new Map<string, Set<() => void>>()

  constructor(hidden = false) {
    this.hidden = hidden
  }

  addEventListener(type: string, fn: EventListenerOrEventListenerObject): void {
    if (typeof fn !== 'function') return
    if (!this.listeners.has(type)) this.listeners.set(type, new Set())
    this.listeners.get(type)!.add(fn as () => void)
  }

  removeEventListener(type: string, fn: EventListenerOrEventListenerObject): void {
    if (typeof fn !== 'function') return
    this.listeners.get(type)?.delete(fn as () => void)
  }

  setHidden(next: boolean): void {
    this.hidden = next
    for (const fn of this.listeners.get('visibilitychange') ?? []) fn()
  }

  listenerCount(type: string): number {
    return this.listeners.get(type)?.size ?? 0
  }
}

describe('useConsoleEvents', () => {
  it('页面可见时建立 SSE，收到租户事件精准失效列表、对应知识库文档与文档版本缓存', () => {
    FakeEventSource.instances = []
    const queryClient = new QueryClient()
    const invalidateSpy = vi.spyOn(queryClient, 'invalidateQueries').mockResolvedValue()
    const doc = new FakeDocument(false)
    const onEvent = vi.fn()

    const scope = effectScope()
    const api = scope.run(() =>
      useConsoleEvents({
        queryClient,
        doc,
        createEventSource: (url) => new FakeEventSource(url),
        onEvent,
      }),
    )!

    expect(FakeEventSource.instances).toHaveLength(1)
    const es = FakeEventSource.instances[0]
    expect(es.url).toBe(CONSOLE_EVENTS_PATH)
    expect(api.connectionState.value).toBe('reconnecting')

    es.emitOpen()
    expect(api.connectionState.value).toBe('connected')

    es.emitMessage({
      type: 'document.indexed',
      kb_id: 'kb-42',
      document_id: 'doc-9',
      status: 1,
      ts: '2026-12-02T10:00:00Z',
    })

    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: KB_LIST_QUERY_KEY })
    expect(invalidateSpy).toHaveBeenCalledWith({
      queryKey: [...KB_DOCUMENTS_QUERY_KEY, 'kb-42'],
    })
    expect(invalidateSpy).toHaveBeenCalledWith({
      queryKey: [...DOC_VERSIONS_QUERY_KEY, 'doc-9'],
    })
    expect(onEvent).toHaveBeenCalledTimes(1)

    // 断线自动标记 reconnecting，重连成功触发一次静默补齐刷新
    invalidateSpy.mockClear()
    es.emitError(false)
    expect(api.connectionState.value).toBe('reconnecting')
    es.emitOpen()
    expect(api.connectionState.value).toBe('connected')
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: KB_QUERY_PREFIX })

    scope.stop()
    expect(es.closed).toBe(true)
    expect(doc.listenerCount('visibilitychange')).toBe(0)
  })

  it('切后台立即关闭 EventSource 释放连接槽；切回前台自动重连并静默刷新一次', () => {
    FakeEventSource.instances = []
    const queryClient = new QueryClient()
    const invalidateSpy = vi.spyOn(queryClient, 'invalidateQueries').mockResolvedValue()
    const doc = new FakeDocument(false)

    const scope = effectScope()
    const api = scope.run(() =>
      useConsoleEvents({
        queryClient,
        doc,
        createEventSource: (url) => new FakeEventSource(url),
      }),
    )!

    const first = FakeEventSource.instances[0]
    first.emitOpen()
    expect(api.connectionState.value).toBe('connected')

    // 切走标签页 → 立即关闭，不占 HTTP/1.1 连接槽
    doc.setHidden(true)
    expect(first.closed).toBe(true)
    expect(api.connectionState.value).toBe('disconnected')
    expect(invalidateSpy).not.toHaveBeenCalled()

    // 切回标签页 → 重新建立 SSE 并触发一次静默刷新补齐后台遗漏事件
    doc.setHidden(false)
    expect(FakeEventSource.instances).toHaveLength(2)
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: KB_QUERY_PREFIX })

    FakeEventSource.instances[1].emitOpen()
    expect(api.connectionState.value).toBe('connected')

    scope.stop()
    expect(FakeEventSource.instances[1].closed).toBe(true)
  })

  it('初始隐藏或 enabled=false 时不建连，仅在激活且可见时连接', async () => {
    FakeEventSource.instances = []
    const queryClient = new QueryClient()
    vi.spyOn(queryClient, 'invalidateQueries').mockResolvedValue()
    const doc = new FakeDocument(true)
    const enabled = ref(false)

    const scope = effectScope()
    const api = scope.run(() =>
      useConsoleEvents({
        enabled,
        queryClient,
        doc,
        createEventSource: (url) => new FakeEventSource(url),
      }),
    )!

    expect(FakeEventSource.instances).toHaveLength(0)
    expect(api.connectionState.value).toBe('disconnected')

    doc.setHidden(false)
    expect(FakeEventSource.instances).toHaveLength(0)

    enabled.value = true
    await nextTick()
    expect(FakeEventSource.instances).toHaveLength(1)

    enabled.value = false
    await nextTick()
    expect(FakeEventSource.instances[0].closed).toBe(true)
    expect(api.connectionState.value).toBe('disconnected')

    scope.stop()
  })
})
