import { useQueryClient, type QueryClient } from '@tanstack/vue-query'
import { onScopeDispose, ref, watch, type Ref } from 'vue'

import {
  CONSOLE_EVENTS_PATH,
  DOC_VERSIONS_QUERY_KEY,
  KB_DOCUMENTS_QUERY_KEY,
  KB_LIST_QUERY_KEY,
  KB_QUERY_PREFIX,
} from '../services/consoleKb'

export type ConsoleEventConnectionState = 'connected' | 'reconnecting' | 'disconnected'

export interface ConsoleEventPayload {
  type: string
  kb_id?: string
  document_id?: string
  status?: number
  ts?: string
}

export interface EventSourceLike {
  readyState: number
  onopen: ((ev: Event) => void) | null
  onmessage: ((ev: MessageEvent) => void) | null
  onerror: ((ev: Event) => void) | null
  close(): void
}

export interface VisibilityDocumentLike {
  readonly hidden: boolean
  addEventListener(type: string, listener: EventListenerOrEventListenerObject): void
  removeEventListener(type: string, listener: EventListenerOrEventListenerObject): void
}

export interface UseConsoleEventsOptions {
  /** 是否允许保持 SSE 连接（默认 true；离开页面或关闭时立即断开）。 */
  enabled?: Ref<boolean>
  /** SSE 端点地址，默认 `/console/events`。 */
  url?: string
  /** TanStack QueryClient（默认取组件上下文 `useQueryClient()`）。 */
  queryClient?: QueryClient
  /** 收到合法租户事件时的可选回调（用于驱动非 QueryClient 局部视图刷新，如版本抽屉）。 */
  onEvent?: (event: ConsoleEventPayload) => void
  /** 可注入的 EventSource 工厂（测试替身用）。 */
  createEventSource?: (url: string) => EventSourceLike
  /** 可注入的 document 对象（测试模拟 `visibilitychange` 用）。 */
  doc?: VisibilityDocumentLike
}

const INITIAL_RECONNECT_DELAY_MS = 2_000
const MAX_RECONNECT_DELAY_MS = 30_000

function defaultCreateEventSource(url: string): EventSourceLike | null {
  if (typeof EventSource === 'undefined') return null
  return new EventSource(url)
}

function parseConsoleEvent(raw: unknown): ConsoleEventPayload | null {
  if (typeof raw !== 'string' || raw.trim() === '') return null
  try {
    const parsed: unknown = JSON.parse(raw)
    if (typeof parsed !== 'object' || parsed === null) return null
    const record = parsed as Record<string, unknown>
    if (typeof record.type !== 'string') return null
    return {
      type: record.type,
      kb_id: typeof record.kb_id === 'string' ? record.kb_id : undefined,
      document_id: typeof record.document_id === 'string' ? record.document_id : undefined,
      status: typeof record.status === 'number' ? record.status : undefined,
      ts: typeof record.ts === 'string' ? record.ts : undefined,
    }
  } catch {
    return null
  }
}

/**
 * 知识库页租户级 SSE 实时订阅（#285）：
 *
 * - 仅在 `enabled` 为真 **且** 当前浏览器标签页可见（`!document.hidden`）时维持 `EventSource`；
 * - 切走标签页立即关闭连接释放 HTTP/1.1 同源 6 连接槽；切回标签页自动重连并静默同步一次最新数据；
 * - 收到租户推送事件后，按 `kb_id` / `document_id` 精准失效 TanStack Query 缓存；
 * - 断线自动标记 `'reconnecting'`（触发 `useKbQueries` 仅限在途文档的 3 秒按需降级轮询），
 *   重连恢复时自动补刷一次并恢复零轮询。
 */
export function useConsoleEvents(options: UseConsoleEventsOptions = {}) {
  const enabled = options.enabled ?? ref(true)
  const url = options.url ?? CONSOLE_EVENTS_PATH
  const queryClient = options.queryClient ?? useQueryClient()
  const doc: VisibilityDocumentLike | undefined =
    options.doc ?? (typeof document !== 'undefined' ? document : undefined)

  const connectionState = ref<ConsoleEventConnectionState>('disconnected')
  const lastEvent = ref<ConsoleEventPayload | null>(null)

  let source: EventSourceLike | null = null
  let hadConnectedOnce = false
  let reconnectTimer: ReturnType<typeof setTimeout> | null = null
  let reconnectAttempt = 0

  function clearReconnectTimer(): void {
    if (reconnectTimer !== null) {
      clearTimeout(reconnectTimer)
      reconnectTimer = null
    }
  }

  function invalidateForEvent(event: ConsoleEventPayload): void {
    void queryClient.invalidateQueries({ queryKey: KB_LIST_QUERY_KEY })
    if (event.kb_id) {
      void queryClient.invalidateQueries({
        queryKey: [...KB_DOCUMENTS_QUERY_KEY, event.kb_id],
      })
    }
    if (event.document_id) {
      void queryClient.invalidateQueries({
        queryKey: [...DOC_VERSIONS_QUERY_KEY, event.document_id],
      })
    }
  }

  function close(): void {
    clearReconnectTimer()
    if (source !== null) {
      source.onopen = null
      source.onmessage = null
      source.onerror = null
      source.close()
      source = null
    }
    connectionState.value = 'disconnected'
  }

  function reconnect(): void {
    close()
    connect()
  }

  function scheduleReconnect(): void {
    if (!enabled.value || doc?.hidden) return
    if (reconnectTimer !== null) return
    const delayMs = Math.min(
      INITIAL_RECONNECT_DELAY_MS * 2 ** reconnectAttempt,
      MAX_RECONNECT_DELAY_MS,
    )
    reconnectAttempt += 1
    reconnectTimer = setTimeout(() => {
      reconnectTimer = null
      if (!enabled.value || doc?.hidden) return
      reconnect()
    }, delayMs)
  }

  function connect(): void {
    if (!enabled.value) return
    if (doc?.hidden) return
    if (source !== null) return

    const created = options.createEventSource
      ? options.createEventSource(url)
      : defaultCreateEventSource(url)
    if (created === null) {
      connectionState.value = 'disconnected'
      return
    }

    source = created
    connectionState.value = 'reconnecting'

    created.onopen = () => {
      const wasReconnectingAfterDrop = hadConnectedOnce && connectionState.value === 'reconnecting'
      hadConnectedOnce = true
      reconnectAttempt = 0
      clearReconnectTimer()
      connectionState.value = 'connected'
      if (wasReconnectingAfterDrop) {
        void queryClient.invalidateQueries({ queryKey: KB_QUERY_PREFIX })
      }
    }

    created.onmessage = (ev: MessageEvent) => {
      const payload = parseConsoleEvent(ev.data)
      if (payload === null) return
      lastEvent.value = payload
      invalidateForEvent(payload)
      options.onEvent?.(payload)
    }

    created.onerror = () => {
      if (source !== created) return
      // readyState === 2 (CLOSED) 表示浏览器已放弃自动重连（如瞬态 502 / API 重启）；
      // 按 2s → 4s → 8s → 16s → max 30s 指数退避自动重连，避免永久卡在 disconnected。
      connectionState.value = 'reconnecting'
      if (created.readyState === 2) {
        scheduleReconnect()
      }
    }
  }

  function handleVisibilityChange(): void {
    if (doc === undefined) return
    if (doc.hidden) {
      reconnectAttempt = 0
      close()
      return
    }
    if (!enabled.value) return
    reconnectAttempt = 0
    connect()
    // 后台期间可能错过了状态变更事件：回前台立刻静默同步一次最新真值。
    void queryClient.invalidateQueries({ queryKey: KB_QUERY_PREFIX })
  }

  if (doc !== undefined) {
    doc.addEventListener('visibilitychange', handleVisibilityChange)
  }

  watch(
    enabled,
    (active) => {
      if (active) {
        reconnectAttempt = 0
        connect()
      } else {
        reconnectAttempt = 0
        close()
      }
    },
    { immediate: true },
  )

  onScopeDispose(() => {
    if (doc !== undefined) {
      doc.removeEventListener('visibilitychange', handleVisibilityChange)
    }
    close()
  })

  return {
    connectionState,
    lastEvent,
    close,
    reconnect,
  }
}
