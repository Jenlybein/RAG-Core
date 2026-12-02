import type { ConsoleEventConnectionState } from '../composables/useConsoleEvents'
import { isPendingDocument } from '../utils/documentStatus'
import type {
  DocumentStatusCounts,
  KbDocumentsPayload,
  KbListPayload,
  KbSummary,
} from '../types/knowledgeBase'

/**
 * 知识库页的**同步与降级刷新策略**（#285）：
 *
 * - **主路径（SSE 已连接）**：由服务端经 Redis Pub/Sub 实时推送租户事件，前端精准失效
 *   TanStack Query 缓存；`intervalOf` 一律返回 `false`，实现**零周期轮询**。
 * - **降级路径（SSE 断开或重连中）**：仅当存在在途文档（排队中 / 索引中）或刚完成写操作
 *   （活动窗 `ACTIVITY_WINDOW_MS` 内）时启用 3 秒轻量按需轮询；空闲期返回 `false`，彻底取消
 *   旧版 60 秒后台静默定时请求。
 */

/** 降级按需轮询间隔（仅 SSE 不可用且存在在途文档 / 近期写入时触发）。 */
export const LIVE_INTERVAL_MS = 3000

/**
 * 「刚写完」降级窗：仅在 SSE 不可用时用于兜底写操作提交后的短暂状态落库延迟。
 */
export const ACTIVITY_WINDOW_MS = 30_000

export type RefreshMode = 'live' | 'idle'
export type SseConnectionState = ConsoleEventConnectionState

export type SyncStatusVariant = 'connected' | 'polling' | 'reconnecting' | 'idle'

export interface SyncStatusView {
  variant: SyncStatusVariant
  label: string
  hint: string
}

/**
 * **为什么此刻是 live** —— 界面要按这个理由写横幅，而不是念一句写死的台词。
 *
 * `running`（真有在途文档）/ `recent`（刚写完，再跟几轮确认）/ `idle`（慢查）是三种事实，
 * 念同一句话就会出现「卡片上都写着成功，顶上还说有东西在跑」这种自相矛盾。状态对了、
 * 解释错了，比不刷新更让人不信。
 */
export type RefreshReason = 'running' | 'recent' | 'idle'

/**
 * 判断刷新档位时能拿到的两个时间信号（都由调用方给，保持本文件是**纯函数**）。
 *
 * 两个都可选：单测固定 `at` 就能把「窗口内 / 窗口外」钉住，而生产代码不传时用真实的
 * `Date.now()`。
 */
export interface RefreshSignals {
  /** 当前时刻（毫秒）。默认 `Date.now()`；单测传固定值。 */
  at?: number
  /**
   * 本页**最近一次写操作**的时刻（毫秒）。`null` / 缺省 = 这一页还没写过东西。
   *
   * 列表页的摘要里没有任何时间戳，这是它唯一的「最近写入」信号；详情页会再与
   * 文档自己的 `created_at` 取较新者（见 :func:`latestWriteAt`）。
   */
  writeAt?: number | null
}

/** 这个库有没有「还没跑完」的文档。 */
export function hasPendingDocuments(counts: DocumentStatusCounts): boolean {
  // 这两个是**篇数**不是状态值：大于 0 就是「有文档在这一态里」。
  // 判「有没有」只看计数；逐个判状态值的是详情页（`isPendingDocument`，四态的唯一来源）。
  return counts.processing > 0 || counts.queued > 0
}

/**
 * 「最近一次写入」是否还落在活动窗内。
 *
 * 判的是「离现在多久」，所以负值（服务端 / 页面时钟略快于心跳）也按「刚刚」处理——
 * 否则一次时钟漂移就会让界面掉进 idle，而它其实正在收尾。
 */
export function recentlyWritten(writeAt: number | null, at: number): boolean {
  if (writeAt === null) return false
  return at - writeAt <= ACTIVITY_WINDOW_MS
}

/**
 * 一份文档落库时刻（毫秒）。`created_at` 是**服务端**给的带时区 ISO 串，
 * 解析不出来（半截负载 / 非法值）就当「不知道」，不要用 `NaN` 去参与比较。
 */
export function documentWriteAt(row: { created_at: string | null }): number | null {
  if (row.created_at === null) return null
  const when = new Date(row.created_at).getTime()
  return Number.isNaN(when) ? null : when
}

/**
 * 这份数据里能看到的「最近写入时刻」：本页写操作时刻与文档落库时刻取较新者。
 *
 * 为什么两个都要：`writeAt` 是**本页发起的**写（上传 / 重建 / 重交…），它在线路上就已经
 * 该算「刚写过」；`created_at` 是**别人发起的**写（另一个标签页 / 另一个同事刚上传），
 * 本页没有自己的写操作可记，但列表下一轮看到它也说明「这里有活要落地」。
 */
export function latestWriteAt(
  writeAt: number | null,
  documents: readonly { created_at: string | null }[],
): number | null {
  let latest = writeAt
  for (const row of documents) {
    const when = documentWriteAt(row)
    if (when !== null && (latest === null || when > latest)) latest = when
  }
  return latest
}

/** 这个库此刻「为什么快刷」（见 :type:`RefreshReason`）。 */
export function kbRefreshReason(
  kb: KbSummary,
  signals: RefreshSignals = {},
): RefreshReason {
  const at = signals.at ?? Date.now()
  if (hasPendingDocuments(kb.status_counts)) return 'running'
  if (recentlyWritten(signals.writeAt ?? null, at)) return 'recent'
  return 'idle'
}

/** 这个库现在有没有在途工作（或刚写完、还要再跟几轮）。 */
export function kbIsLive(kb: KbSummary, signals: RefreshSignals = {}): boolean {
  return kbRefreshReason(kb, signals) !== 'idle'
}

/**
 * 列表页「为什么快刷」：任一个库在跑 → `running`；都不在跑但刚写过 → `recent`。
 *
 * 为什么把 running 优先于 recent：同时有两件事发生时，横幅该说的是**更强的那一件**
 * （「有文档在跑」比「刚写过」更需要用户知道）。
 */
export function listRefreshReason(
  payload: KbListPayload | undefined,
  signals: RefreshSignals = {},
): RefreshReason {
  if (payload === undefined) return 'idle'
  const at = signals.at ?? Date.now()
  for (const kb of payload.items) {
    const reason = kbRefreshReason(kb, signals)
    if (reason === 'running') return 'running'
  }
  // 摘要不带文档数组，列表页的「最近写入」只有本页写操作这一个来源。
  return recentlyWritten(signals.writeAt ?? null, at) ? 'recent' : 'idle'
}

/** 列表页的刷新档位（由理由派生，两者不会各自漂）。 */
export function listRefreshMode(
  payload: KbListPayload | undefined,
  signals: RefreshSignals = {},
): RefreshMode {
  return listRefreshReason(payload, signals) === 'idle' ? 'idle' : 'live'
}

/**
 * 详情页「为什么快刷」：**这个库**在途，或**这一页里**有文档在跑，或最近写过。
 *
 * 为什么不是看整个租户：详情页只对这一个库负责。别的库在跑不该让这一屏每 3 秒重取一次
 * （那样「详情页自己的节奏」就又被列表页的节奏吃掉了——这正是这次要拆开的东西）。
 */
export function documentsRefreshReason(
  payload: KbDocumentsPayload | undefined,
  signals: RefreshSignals = {},
): RefreshReason {
  if (payload === undefined) return 'idle'
  if (hasPendingDocuments(payload.kb.status_counts)) return 'running'
  for (const row of payload.documents) {
    if (isPendingDocument(row.status)) return 'running'
  }
  const at = signals.at ?? Date.now()
  const writeAt = latestWriteAt(signals.writeAt ?? null, payload.documents)
  return recentlyWritten(writeAt, at) ? 'recent' : 'idle'
}

/** 详情页的刷新档位。 */
export function documentsRefreshMode(
  payload: KbDocumentsPayload | undefined,
  signals: RefreshSignals = {},
): RefreshMode {
  return documentsRefreshReason(payload, signals) === 'idle' ? 'idle' : 'live'
}

/**
 * 计算 TanStack Query 的 `refetchInterval`：
 * - SSE 已连接 → 恒返回 `false`（零周期轮询）；
 * - SSE 不可用且存在在途文档 / 近期写入（`live`）→ 降级每 3 秒按需轮询；
 * - 其余空闲场景 → 返回 `false`（空闲期零请求）。
 */
export function intervalOf(
  mode: RefreshMode,
  sseState: SseConnectionState = 'disconnected',
): number | false {
  if (sseState === 'connected') return false
  return mode === 'live' ? LIVE_INTERVAL_MS : false
}

/** 极简状态胶囊的视觉形态与 InfoHint 详情文案。 */
export function syncStatusOf(
  mode: RefreshMode,
  sseState: SseConnectionState = 'disconnected',
): SyncStatusView {
  if (sseState === 'connected') {
    return {
      variant: 'connected',
      label: '实时同步',
      hint: '已连接实时推送通道，文档与知识库变更自动同步（空闲期零轮询）。',
    }
  }
  if (mode === 'live') {
    return {
      variant: 'polling',
      label: '同步中',
      hint: `实时推送暂不可用，已自动切换为按需轮询（每 ${LIVE_INTERVAL_MS / 1000} 秒检查在途文档）。`,
    }
  }
  if (sseState === 'reconnecting') {
    return {
      variant: 'reconnecting',
      label: '重连中',
      hint: '实时推送正在自动重连，当前空闲不发轮询请求。',
    }
  }
  return {
    variant: 'idle',
    label: '',
    hint: '实时推送未连接，空闲期不发轮询请求；点击右侧按钮可手动刷新。',
  }
}
