<script setup lang="ts">
/**
 * 知识库管理：一个页面管完「有哪些库、库里有什么、对库和文档做什么」。
 *
 * 合并的原因：原来「建库与上传」和「知识库列表」是两页，用户描述同一件事（我有哪些库、
 * 往哪个库传东西）却要在两个入口之间来回跳；而两页各自都只讲了一半——前者不能看库里的
 * 文档，后者不能建库。现在一页：列表是骨架，详情弹窗是库内文档的工作区。
 *
 * 几条刻意的设计：
 *
 * - **整行可点 = 详情**。列表行最想干的事就是「看看里面有什么」，让它成为一个可点的目标，
 *   比只给一个小按钮好点得多；操作列仍然保留显式入口，键盘与习惯点击的人都能用。
 * - **删除只对空库**。后端对非空库回 20015 而不是级联删除（级联要跨清向量/清关键词/
 *   删文件/删记录四件事，中途失败就留下一半一半的状态）。确认框把这条说清楚，别让
 *   用户以为是「删除失败」。
 * - **「改」= 重建索引**。仓库里没有「改文档标题 / 改正文」的接口，能改的只有切块结果，
 *   所以操作列给的是「重建」而不是编辑入口；对已成功的文档重建需要 force=true，
 *   等于丢掉一份还能用的索引，因此必须二次确认。
 *
 * 读与写都走**控制面会话门**（`services/consoleKb.ts`），本页不 import `lib/dataHttp`。
 */
import { Loading, Search } from '@element-plus/icons-vue'
import { useMutation, useQueryClient } from '@tanstack/vue-query'
import { ElMessage } from 'element-plus'
import { computed, ref } from 'vue'
import { useRouter } from 'vue-router'
import ConfirmDialog from '../components/ConfirmDialog.vue'
import CreateKbDialog from '../components/CreateKbDialog.vue'
import DocumentVersionsDialog from '../components/DocumentVersionsDialog.vue'
import InfoHint from '../components/InfoHint.vue'
import KbSettingsDialog from '../components/KbSettingsDialog.vue'
import PageHeader from '../components/PageHeader.vue'
import StatusBadge from '../components/StatusBadge.vue'
import UpdateDocumentDialog from '../components/UpdateDocumentDialog.vue'
import UploadPickerDialog from '../components/UploadPickerDialog.vue'
import {
  useUploadDocuments,
  type UploadFileItem,
  type UploadResultRow,
  type UploadRowStatus,
} from '../composables/useUploadDocuments'
import LiveStatus from '../components/LiveStatus.vue'
import {
  useConsoleEvents,
  type ConsoleEventPayload,
} from '../composables/useConsoleEvents'
import {
  PAGE_SIZE_OPTIONS,
  useKbDocumentsFilter,
  useKbDocumentsQuery,
  useKbListQuery,
} from '../composables/useKbQueries'
import { errorText } from '../lib/errorText'
import { listRefreshReason } from '../lib/refreshPolicy'
import {
  deleteDocumentConsole,
  deleteKbConsole,
  fetchDocumentContentConsole,
  KB_QUERY_PREFIX,
  reindexDocumentConsole,
  rebuildKbConsole,
  uploadConsole,
} from '../services/consoleKb'
import type { DocumentContent } from '../types/document'
import type { KbDocumentRow, KbSummary } from '../types/knowledgeBase'
import { DOCUMENT_STATUS, isDocumentBusy } from '../utils/documentStatus'
import { formatTokens } from '../utils/usageFormat'

const SPLIT_LABELS: Record<string, string> = {
  structure: '结构切块',
  size: '窗口切块',
}

const STATUS_TEXT: Record<UploadRowStatus, string> = {
  pending: '上传中…',
  success: '上传成功',
  // 回执里的 4 是「已收下、在排队」，3 是「Worker 已经接走、在索引」——都不是失败，
  // 也都不是「0 个切片」。两种说法只用「排队中」与「索引中」这两个词（GLOSSARY）。
  queued: '已提交，排队中',
  processing: '已受理，索引中',
  failed: '上传失败',
  unknown: '未知状态',
}

/**
 * el-table 的插槽只把行标成 `DefaultRow`（不是我们的类型）。在边界处做一次形状判定，
 * 比在模板里堆类型断言可读得多——而且判定本身就是安全网：把库对象当文档发删除请求，
 * 在后端是一次 20016，在这里就是被拦下的一次空操作。
 */
function isKbRow(row: unknown): row is KbSummary {
  // `document_count` 而不是 `documents`：列表摘要**不再带文档数组**（第 17 步 #227）。
  // 判定条件跟着契约走——拿旧字段判会让每次点击都静默变成空操作。
  return typeof row === 'object' && row !== null && 'kb_id' in row && 'document_count' in row
}

function isDocRow(row: unknown): row is KbDocumentRow {
  return typeof row === 'object' && row !== null && 'document_id' in row
}

const router = useRouter()
const queryClient = useQueryClient()

/**
 * **本页最近一次写操作**的时刻（上传 / 重建 / 重交 / 回滚 / 删文档 / 改设置成功时打点）。
 *
 * 它是刷新策略里「刚写完、再跟几轮」那个活动窗的信号：读模型里没有「谁在写」的时间戳，
 * 所以这个时刻只能由页面自己记；`useKbQueries` 把它塞进 `refetchInterval`，详见
 * `lib/refreshPolicy.ts` 的文件头。跨库共用一格——活动窗说的是「这一屏刚动过」，
 * 不必按库分开（而且分开也不会改变任何一次请求）。
 */
const lastWriteAt = ref<number | null>(null)
const versionsRefreshSeq = ref(0)

// 租户级 SSE 实时推送：仅在本页且标签页可见时建连，收到事件按 kb_id 精准失效缓存。
const { connectionState: sseState } = useConsoleEvents({
  onEvent: (event: ConsoleEventPayload) => {
    if (event.document_id && event.document_id === versionsDocId.value) {
      versionsRefreshSeq.value += 1
    }
  },
})

/**
 * 列表与详情是**两条查询、两种节奏**（第 17 步 #227，#285 升级为 SSE 优先 + 零空闲轮询）：
 *
 * - SSE 已连接时零周期轮询，状态变更由服务端实时推送；
 * - SSE 断线时仅对在途文档 / 近期写入降级 3 秒按需轮询，空闲期零请求。
 */
const { query: listQuery, items: kbs, mode: listMode, updatedAt: listUpdatedAt } =
  useKbListQuery(lastWriteAt, sseState)
/**
 * 为什么此刻在快刷。横幅按它写话——**不能写死一句台词**：`recent`（刚写完，再跟几轮）
 * 与 `running`（真有文档在跑）是两种事实，念同一句话就会出现「卡片都写着成功，顶上还说
 * 有东西在跑」这种自相矛盾。
 */
const listReason = computed(() => listRefreshReason(listQuery.data.value, { writeAt: lastWriteAt.value }))
const listPending = listQuery.isPending
const listError = listQuery.error
const refetchList = listQuery.refetch

/** 容量占用百分比；上限为 0 时按 0 处理（那是异常配置，不该除以零让页面炸掉）。 */
function usagePercent(row: KbSummary): number {
  const usage = row.token_usage
  if (!usage || usage.limit <= 0) return 0
  return Math.round((usage.used / usage.limit) * 100)
}

// 库名搜索仍在客户端：列表是整个租户的（十几到几十条），没有搜索参数的后端接口，
// 前端不能自己发明一个 query。文档搜索不一样——那是分页的，必须交给服务端。
const keyword = ref('')
const filteredKbs = computed(() => {
  const needle = keyword.value.trim().toLowerCase()
  if (needle === '') return kbs.value
  return kbs.value.filter((kb) => kb.name.toLowerCase().includes(needle))
})

/**
 * 写操作之后刷新：**失效整组读模型**（列表与详情都在 `['knowledge-bases']` 前缀下）。
 *
 * 为什么用失效而不是 `refetch`：轮询、弹窗关闭后的即时刷新、手动刷新三条路径必须落在同一份
 * 缓存上，否则它们会互相覆盖（上一版就是两份状态互相对打）。
 */
async function refresh(): Promise<void> {
  await queryClient.invalidateQueries({ queryKey: KB_QUERY_PREFIX })
}

/**
 * 写操作成功之后的统一收尾：先打「刚写过」的点，再失效读模型。
 *
 * 打点必须**在**刷新之前：`invalidateQueries` 会立即发一次请求，而下一轮 3 秒/60 秒的档位
 * 是在那次请求收尾时按 `lastWriteAt` 重新算出来的——顺序反了就会先排一轮慢查，
 * 那一轮最长 60 秒，用户会以为「点了没反应」。
 */
async function afterWrite(): Promise<void> {
  lastWriteAt.value = Date.now()
  await refresh()
}

// ───────── 详情弹窗：自己的查询、自己的节奏 ─────────
const detailKbId = ref<string | null>(null)
const detailOpen = ref(false)
const detailFilter = useKbDocumentsFilter()

/**
 * 详情一条查询：**打开即取**（`enabled` 由 `detailKbId` 控制，键里带页码与筛选）。
 *
 * 这一条是本轮「进详情要按 F5」的正面回答：它有请求，所以永远是打开那一刻的数据；
 * 响应带 `generated_at`，界面上就写得出「更新于 14:03:12」。
 */
const {
  query: detailQuery,
  payload: detailPayload,
  mode: detailMode,
  updatedAt: detailUpdatedAt,
} = useKbDocumentsQuery(detailKbId, detailFilter, lastWriteAt, sseState)

/**
 * 四个筛选参数单独拆出来给模板用：`useKbDocumentsFilter()` 返回的是装在普通对象里的 ref，
 * 模板不会自动解包对象内的 ref（只有顶层 ref 才会）——所以要么到处写 `.value`，
 * 要么在这里拆一次。这里拆。
 */
const docKeyword = detailFilter.keyword
const detailStatus = detailFilter.status
const detailPage = detailFilter.page
const detailPageSize = detailFilter.pageSize

const detailKb = computed<KbSummary | null>(() => detailPayload.value?.kb ?? null)
const detailDocuments = computed<KbDocumentRow[]>(() => detailPayload.value?.documents ?? [])
const detailTotal = computed(() => detailPayload.value?.total ?? 0)
const detailPending = detailQuery.isPending
const detailError = detailQuery.error
const detailFetching = detailQuery.isFetching

function openDetail(row: unknown): void {
  if (!isKbRow(row)) return
  detailKbId.value = row.kb_id
  // 换库就回第一页并清掉筛选：带着上一个库的关键字打开新库，多半是空表。
  detailFilter.keyword.value = ''
  detailFilter.status.value = undefined
  detailFilter.page.value = 1
  detailOpen.value = true
}

/**
 * 关窗即停：把 `kb_id` 清空，详情查询的 `enabled` 变 false，轮询也就停了。
 *
 * 只把 `detailOpen` 置 false 不够——`enabled` 只看 `kb_id`，弹窗关了但 id 还在，
 * 那条查询会继续按 3 秒/60 秒的节奏打后端（用户已经不在看了）。
 */
function closeDetail(): void {
  detailKbId.value = null
  detailFilter.page.value = 1
}

// ───────── 查看原文 ─────────
const contentOpen = ref(false)
const contentLoading = ref(false)
const contentError = ref('')
const contentData = ref<DocumentContent | null>(null)

/**
 * 「查看」= 读原文。
 *
 * 不复用 vue-query：这是一次性的、按需的读，缓存下来只会让人看到过期的原文
 * （刚重建过索引的文档，用户最想看的恰恰是「现在这份是什么」）。
 */
async function openContent(row: unknown): Promise<void> {
  if (!isDocRow(row)) return
  contentData.value = null
  contentError.value = ''
  contentOpen.value = true
  contentLoading.value = true
  try {
    contentData.value = await fetchDocumentContentConsole(row.document_id)
  } catch (error) {
    // 20016（跨租户/已删）、20023（没有解析器）、20024（解析失败）都走这里：
    // 原文读不出来是**业务结果**，把后端原文展示出来比一句「加载失败」有用得多。
    contentError.value = errorText(error)
  } finally {
    contentLoading.value = false
  }
}

// ───────── 版本历史抽屉与更新文档弹窗（响应式跟随轮询）─────────
const versionsOpen = ref(false)
const versionsDocId = ref<string | null>(null)
const versionsFallbackTitle = ref('')
const versionsFallbackStatus = ref<number | null>(null)

const versionsDoc = computed<KbDocumentRow | null>(
  () => detailDocuments.value.find((doc) => doc.document_id === versionsDocId.value) ?? null,
)
const versionsDocTitle = computed(() => versionsDoc.value?.title ?? versionsFallbackTitle.value)
const versionsDocumentStatus = computed<number | null>(
  () => versionsDoc.value?.status ?? versionsFallbackStatus.value,
)
const versionsDocPendingVersion = computed<number | null>(
  () => versionsDoc.value?.pending_version ?? null,
)
const versionsDocError = computed<string | null>(
  () => versionsDoc.value?.error_message ?? null,
)
const versionsDocHasOnlineIndex = computed<boolean>(() =>
  versionsDoc.value === null ? true : versionsDoc.value.current_index_generation !== null,
)

function openVersions(row: unknown): void {
  if (!isDocRow(row)) return
  versionsDocId.value = row.document_id
  versionsFallbackTitle.value = row.title
  versionsFallbackStatus.value = row.status
  versionsOpen.value = true
}

function afterRolledBack(): void {
  void afterWrite()
}

// ───────── 更新文档弹窗（文档行按钮 + 版本抽屉顶部按钮双入口）─────────
const updateDocOpen = ref(false)
const updateDocId = ref<string | null>(null)
const updateDocTitle = ref('')

function openUpdateDocument(row: unknown): void {
  if (!isDocRow(row)) return
  updateDocId.value = row.document_id
  updateDocTitle.value = row.title
  updateDocOpen.value = true
}

function openUpdateFromVersionsDrawer(): void {
  if (versionsDocId.value === null) return
  updateDocId.value = versionsDocId.value
  updateDocTitle.value = versionsDocTitle.value
  updateDocOpen.value = true
}

function afterDocumentUpdated(): void {
  void afterWrite()
}

function retryPendingFromVersionsDrawer(): void {
  const doc = versionsDoc.value
  if (doc === null) return
  reindexMutation.mutate({ document: doc, reparse: false })
}

function afterPendingDiscarded(): void {
  void afterWrite()
}

// ───────── 新建 / 上传弹窗 ─────────
const createOpen = ref(false)
const uploadOpen = ref(false)
const uploadPresetKbId = ref('')

const kbOptions = computed(() =>
  kbs.value.map((kb) => ({
    value: kb.kb_id,
    label: `${kb.name}（${kb.document_count} 篇）`,
  })),
)

function openUpload(kbId: string): void {
  uploadPresetKbId.value = kbId
  uploadOpen.value = true
}

/** 改切块设置（第 16 步 #207）：弹窗自己读预览、自己二次确认、成功后通知刷新。 */
const settingsKbId = ref<string | null>(null)

function openSettings(row: unknown): void {
  if (!isKbRow(row)) return
  settingsKbId.value = row.kb_id
}

function afterCreated(): void {
  void afterWrite()
}

function continueUploadTo(kbId: string): void {
  void afterWrite()
  openUpload(kbId)
}

// ───────── 上传（编排在 composable 里，页面只管何时开始与结果展示）─────────
const uploader = useUploadDocuments({
  upload: (item, targetKbId) =>
    // 标题用文件基名：选文件夹时 item.fileName 含相对路径，整条路径当文档标题只是噪声。
    uploadConsole({ kb_id: targetKbId, title: item.file.name, file: item.file }),
})
const { results, succeededCount, failedCount, uploadAll } = uploader
const showResults = computed(() => results.value.length > 0)

async function handleUpload(targetKbId: string, files: UploadFileItem[]): Promise<void> {
  await uploadAll(targetKbId, files)
  // 上传只登记 + 投递，行状态要等轮询看到终态；这里先打点 + 刷一次，让新文档立刻出现。
  void afterWrite()
}

function rowErrorText(row: UploadResultRow): string {
  if (row.errorMessage === null) return ''
  if (row.errorCode === null || row.errorCode === -1) return row.errorMessage
  return `${row.errorMessage}（业务码 ${row.errorCode}）`
}

// ───────── 删除知识库 / 删除文档 / 重建索引 ─────────
type PendingAction =
  | { kind: 'deleteKb'; kb: KbSummary }
  | { kind: 'deleteDoc'; document: KbDocumentRow }
  | { kind: 'reindex'; document: KbDocumentRow; reparse: boolean }
  | { kind: 'rebuild'; kb: KbSummary }

const pendingAction = ref<PendingAction | null>(null)
const confirmOpen = ref(false)

const dialogTitle = computed(() => {
  const action = pendingAction.value
  if (action === null) return ''
  if (action.kind === 'deleteKb') return '删除知识库'
  if (action.kind === 'deleteDoc') return '删除文档'
  if (action.kind === 'rebuild') return '重建这个知识库'
  if (action.reparse) return '重新解析原文件并重建索引'
  if (action.document.status === DOCUMENT_STATUS.QUEUED) return '重新提交（替换排队）'
  return action.document.status === DOCUMENT_STATUS.SUCCESS ? '重新索引文档' : '重试索引'
})

const dialogMessage = computed(() => {
  const action = pendingAction.value
  if (action === null) return ''
  if (action.kind === 'deleteKb') {
    const count = action.kb.document_count
    if (count === 0) return `确认删除空知识库《${action.kb.name}》？删除后无法恢复。`
    return `《${action.kb.name}》里还有 ${count} 篇文档，删不掉。先在这个库的详情里把文档删空，再删库。`
  }
  if (action.kind === 'rebuild') {
    const count = action.kb.stale_documents
    return (
      `按当前切块设置重建《${action.kb.name}》中 ${count} 篇待更新索引的文档？` +
      '这批文档会逐篇重新排队切块与向量化；' +
      '新索引版本逐篇建好后自动切换生效，重建期间检索仍使用当前在线的索引版本，不受影响。'
    )
  }
  if (action.kind === 'deleteDoc') {
    if (action.document.status === DOCUMENT_STATUS.QUEUED) {
      return `确认撤回《${action.document.title}》的排队？它会连同已落库的记录一起被清掉，后台不会再为它切块。`
    }
    return `确认删除《${action.document.title}》？后端会清除切片、删除原文与所有历史版本文件，无法撤销。`
  }
  if (action.reparse) {
    return (
      `确认重新解析《${action.document.title}》的原始文件并构建新的索引版本？` +
      '系统会重新读取落盘原文件并生成新索引版本，建好后自动无感切换，重建期间不影响检索。'
    )
  }
  if (action.document.status === DOCUMENT_STATUS.SUCCESS) {
    return (
      `确认重新索引《${action.document.title}》？` +
      '系统将按当前切块设置生成新的索引版本，建好后自动无感切换生效，重建期间当前在线版本仍可正常检索。'
    )
  }
  if (action.document.status === DOCUMENT_STATUS.QUEUED) {
    return `《${action.document.title}》正在排队中。重新提交会替换掉当前这次排队（旧任务不会再切一遍），确认继续？`
  }
  return `重新提交《${action.document.title}》的索引任务？提交后状态回到「排队中」，由后台接着处理。`
})

const dialogConfirmText = computed(() => {
  const action = pendingAction.value
  if (action === null) return '确认'
  if (action.kind === 'rebuild') return '开始重建'
  if (action.kind === 'reindex') {
    if (action.reparse) return '重新解析'
    if (action.document.status === DOCUMENT_STATUS.QUEUED) return '替换排队'
    return action.document.status === DOCUMENT_STATUS.SUCCESS ? '开始重建' : '重试'
  }
  return '删除'
})

const dialogDanger = computed(
  () =>
    pendingAction.value?.kind !== 'reindex' && pendingAction.value?.kind !== 'rebuild',
)
/** 非空库不允许点删除确认：规则来自后端，这里只是别给一个注定失败的按钮。 */
const confirmDisabled = computed(
  () => pendingAction.value?.kind === 'deleteKb' && pendingAction.value.kb.document_count > 0,
)

function askDeleteKb(row: unknown): void {
  if (!isKbRow(row)) return
  pendingAction.value = { kind: 'deleteKb', kb: row }
  confirmOpen.value = true
}

function askDeleteDoc(row: unknown): void {
  if (!isDocRow(row)) return
  pendingAction.value = { kind: 'deleteDoc', document: row }
  confirmOpen.value = true
}

function askRebuild(row: unknown): void {
  if (!isKbRow(row)) return
  pendingAction.value = { kind: 'rebuild', kb: row }
  confirmOpen.value = true
}

function askReindex(row: unknown, options: { reparse?: boolean } = {}): void {
  if (!isDocRow(row)) return
  pendingAction.value = { kind: 'reindex', document: row, reparse: options.reparse ?? false }
  confirmOpen.value = true
}

function handleDocMenuCommand(row: unknown, command: string): void {
  if (!isDocRow(row)) return
  if (command === 'content') openContent(row)
  else if (command === 'versions') openVersions(row)
  else if (command === 'reindex') askReindex(row, { reparse: false })
  else if (command === 'reparse') askReindex(row, { reparse: true })
  else if (command === 'delete') askDeleteDoc(row)
}

function closeDialog(): void {
  confirmOpen.value = false
  pendingAction.value = null
}

const deleteKbMutation = useMutation({
  mutationFn: (kb: KbSummary) => deleteKbConsole(kb.kb_id),
  onSuccess: () => {
    ElMessage.success('知识库已删除')
    closeDialog()
    void afterWrite()
  },
  onError: (error) => {
    // 20015 的原文要说给用户听（先删文档），不要翻译成「删除失败」。
    ElMessage.error(errorText(error))
  },
})

const deleteDocMutation = useMutation({
  mutationFn: (document: KbDocumentRow) => deleteDocumentConsole(document.document_id),
  onSuccess: () => {
    ElMessage.success('文档已删除')
    closeDialog()
    void afterWrite()
  },
  onError: (error) => {
    ElMessage.error(errorText(error))
  },
})

const reindexMutation = useMutation({
  mutationFn: ({ document, reparse }: { document: KbDocumentRow; reparse: boolean }) =>
    reindexDocumentConsole(document.document_id, {
      reparse,
      force: document.status === DOCUMENT_STATUS.SUCCESS,
    }),
  onSuccess: () => {
    ElMessage.success('已提交重建任务，新索引版本建好后将自动无感切换')
    closeDialog()
    void afterWrite()
  },
  onError: (error) => {
    ElMessage.error(errorText(error))
  },
})

/**
 * 重建这个库：按当前切块设置把索引版本落后的文档逐篇重新排队重切。
 * 每篇文档各自推进自己的索引版本，建好一篇无感生效一篇。
 */
const rebuildingKbId = ref<string | null>(null)

async function rebuildKb(kb: KbSummary): Promise<void> {
  rebuildingKbId.value = kb.kb_id
  try {
    const receipt = await rebuildKbConsole(kb.kb_id)
    // 回执只剩「这批投了多少、还有多少篇落后」——没有构建行、没有版本号。
    // `documents_total` 是**产物落后的篇数**，不是「库里一共有多少」；两个数不等只表示
    // 这次没投完（撞单次上限，或个别篇刚被别处投走、CAS 抢不到），投完就投完了，不是
    // 「还差几次」。所以说清「再点一次会接着投剩下的落后篇」，否则用户会以为漏了一部分文档。
    const dispatchedNote =
      receipt.documents_dispatched < receipt.documents_total
        ? '（本次达到单批上限，可再次点击「重建」继续投递剩余待更新文档）'
        : ''
    ElMessage.success(
      `已开始重建：本次投递 ${receipt.documents_dispatched} / ${receipt.documents_total} 篇待更新文档，` +
        `新索引版本逐篇建好后自动切换${dispatchedNote}`,
    )
    void afterWrite()
  } catch (error) {
    ElMessage.error(errorText(error))
  } finally {
    rebuildingKbId.value = null
  }
}

const acting = computed(
  () =>
    deleteKbMutation.isPending.value ||
    deleteDocMutation.isPending.value ||
    reindexMutation.isPending.value,
)

function confirmAction(): void {
  const action = pendingAction.value
  if (action === null) return
  if (action.kind === 'deleteKb') deleteKbMutation.mutate(action.kb)
  else if (action.kind === 'deleteDoc') deleteDocMutation.mutate(action.document)
  else if (action.kind === 'rebuild') {
    closeDialog()
    void rebuildKb(action.kb)
  } else reindexMutation.mutate({ document: action.document, reparse: action.reparse })
}

function goRetrieve(kbId: string): void {
  void router.push({ path: '/retrieve', query: { kb_id: kbId } })
}
</script>

<template>
  <section class="space-y-6">
    <PageHeader title="知识库管理">
      <template #actions>
        <el-button type="primary" @click="createOpen = true">新建知识库</el-button>
      </template>
    </PageHeader>

    <el-card shadow="never">
      <template #header>
        <div class="flex flex-wrap items-center justify-between gap-3">
          <span class="th-label">{{ kbs.length }} 个知识库</span>
          <LiveStatus
            :updated-at="listUpdatedAt"
            :mode="listMode"
            :sse-state="sseState"
            :refreshing="listQuery.isFetching.value"
            @refresh="refresh()"
          />
          <el-input v-model="keyword" class="w-64" placeholder="搜索知识库" clearable>
            <template #prefix>
              <el-icon><Search /></el-icon>
            </template>
          </el-input>
        </div>
      </template>

      <!--
        在途提示：按真实理由显示；SSE 已连接且无在途文档时不闪多余横幅。
      -->
      <div
        v-if="listReason === 'running' || (listReason === 'recent' && sseState !== 'connected')"
        class="callout callout--warn mb-4 flex items-center gap-2 text-xs"
      >
        <el-icon class="is-loading"><Loading /></el-icon>
        <span v-if="listReason === 'running'">有文档在排队或索引中，状态将自动同步</span>
        <span v-else>刚有写入，正在短暂确认最新状态</span>
      </div>

      <p v-if="listPending" class="py-8 text-center text-sm text-muted">正在读取知识库…</p>

      <!-- 读取失败不假装空列表：空列表会让人以为库被删了。 -->
      <div
        v-else-if="listError !== null"
        role="alert"
        class="callout callout--fail"
      >
        <p class="m-0">{{ errorText(listError) }}</p>
        <el-button class="mt-2" size="small" @click="refetchList()">重试</el-button>
      </div>

      <div v-else-if="kbs.length === 0" class="py-12 text-center">
        <p class="text-base font-semibold text-ink">还没有知识库</p>
        <p class="mt-1 text-xs text-muted">创建知识库后即可上传语料并调试检索。</p>
        <el-button type="primary" class="!mt-5" @click="createOpen = true">新建知识库</el-button>
      </div>

      <p v-else-if="filteredKbs.length === 0" class="py-8 text-center text-sm text-muted">
        没有名称匹配「{{ keyword.trim() }}」的知识库。
      </p>

      <!--
        库列表用卡片而不是表格：知识库是「一个个实体」（各自的格式、窗口、文档量），
        卡片给「进详情」一个大的点击面。
      -->
      <div v-else class="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
        <!--
          外层用 div 而不是 button：卡片里还有操作按钮，button 套 button 是非法结构。
          用 role+tabindex 保留键盘可达。
        -->
        <div
          v-for="row in filteredKbs"
          :key="row.kb_id"
          role="button"
          tabindex="0"
          class="pressable-card group flex cursor-pointer flex-col gap-3 rounded-card border border-line bg-surface p-4 text-left hover:bg-surface-muted/50"
          @click="openDetail(row)"
          @keydown.enter="openDetail(row)"
          @keydown.space.prevent="openDetail(row)"
        >
          <div class="flex items-start justify-between gap-2">
            <div class="min-w-0">
              <p class="truncate text-[15px] font-semibold text-ink">{{ row.name }}</p>
              <p class="mt-0.5 truncate text-xs text-muted">
                {{ row.allowed_formats.join('、') || '（无格式）' }}
              </p>
            </div>
            <span class="chip shrink-0">{{ SPLIT_LABELS[row.split_strategy] ?? row.split_strategy }}</span>
          </div>

          <div class="flex items-end gap-6">
            <div>
              <p class="metric-value">{{ row.document_count }}</p>
              <p class="metric-label">篇文档</p>
            </div>
            <div>
              <p class="metric-value">{{ row.chunk_count }}</p>
              <p class="metric-label">分块数</p>
            </div>
            <div class="ml-auto flex flex-wrap justify-end gap-1.5 pb-0.5">
              <span class="chip text-[11px] tabular-nums">窗口 {{ row.chunk_size }}</span>
              <span class="chip text-[11px] tabular-nums">重叠 {{ row.chunk_overlap }}</span>
              <span class="chip text-[11px] tabular-nums">节段 {{ row.section_part_max_chars }}</span>
            </div>
          </div>

          <div
            v-if="row.token_usage"
            class="flex items-center gap-2 text-xs"
            :class="usagePercent(row) >= 100 ? 'text-fail' : usagePercent(row) >= 90 ? 'text-indexing' : 'text-muted'"
          >
            <span class="shrink-0 tabular-nums">
              {{ formatTokens(row.token_usage.used) }} / {{ formatTokens(row.token_usage.limit) }}
              token
            </span>
            <div class="h-1.5 flex-1 overflow-hidden rounded-full bg-surface-sunken">
              <div
                class="h-full rounded-full transition-[width] duration-200"
                :class="usagePercent(row) >= 100 ? 'bg-fail' : usagePercent(row) >= 90 ? 'bg-indexing' : 'bg-accent'"
                :style="{ width: `${Math.min(usagePercent(row), 100)}%` }"
              ></div>
            </div>
            <span v-if="usagePercent(row) >= 100" class="shrink-0 font-medium">已满，需先删文档</span>
            <span v-else class="shrink-0 tabular-nums">余 {{ formatTokens(row.token_usage.limit - row.token_usage.used) }}</span>
          </div>

          <!--
            两条按篇可数的提示，各自都是独立的 v-if（不组成 v-if / v-else-if 链）：
            有失败就要能一眼看到，不能被其他提示顶掉。
          -->
          <p
            v-if="row.status_counts.failed > 0"
            class="rounded-small border border-fail-border bg-fail-bg px-2.5 py-1.5 text-xs font-medium text-fail"
          >
            {{ row.status_counts.failed }} 篇索引失败（点开卡片看原因）
          </p>

          <p
            v-if="row.stale_documents > 0"
            class="rounded-small border border-indexing-border bg-indexing-bg px-2.5 py-1.5 text-xs font-medium text-indexing"
            data-testid="kb-stale-documents"
          >
            {{ row.stale_documents }} 篇文档的索引版本待更新，重建后生效
          </p>

          <!-- 按钮阻止冒泡，否则顺带触发整卡打开抽屉 -->
          <div class="mt-auto flex flex-wrap items-center gap-1 border-t border-line pt-2.5" @click.stop>
            <el-button link type="primary" size="small" @click="openUpload(row.kb_id)">上传</el-button>
            <el-button link type="primary" size="small" @click="goRetrieve(row.kb_id)">检索</el-button>
            <el-button link type="primary" size="small" @click="openSettings(row)">设置</el-button>
            <el-tooltip
              :disabled="row.stale_documents > 0"
              content="索引版本已全部最新"
              placement="top"
            >
              <span class="inline-flex">
                <el-button
                  link
                  type="primary"
                  size="small"
                  :disabled="rebuildingKbId !== null || row.stale_documents === 0"
                  :loading="rebuildingKbId === row.kb_id"
                  @click="askRebuild(row)"
                >
                  {{ row.stale_documents > 0 ? `重建 (${row.stale_documents})` : '重建' }}
                </el-button>
              </span>
            </el-tooltip>
            <el-button class="!ml-auto" link type="danger" size="small" @click="askDeleteKb(row)">删除</el-button>
          </div>
        </div>
      </div>
    </el-card>

    <!-- 本次上传回执：只在真传过之后出现 -->
    <el-card v-if="showResults" shadow="never">
      <template #header>
        <div class="flex flex-wrap items-center justify-between gap-4">
          <h2 class="section-title">本次上传</h2>
          <div class="shrink-0 text-sm tabular-nums text-muted">
            <span class="text-ok">成功 {{ succeededCount }}</span>
            <span class="mx-2 text-line-strong">/</span>
            <span :class="failedCount > 0 ? 'text-fail font-medium' : ''">失败 {{ failedCount }}</span>
          </div>
        </div>
      </template>
      <ul class="divide-y divide-line">
        <li v-for="row in results" :key="row.key" class="py-2.5">
          <div class="flex flex-wrap items-center gap-x-3 gap-y-1">
            <span class="break-all text-sm font-medium text-ink">{{ row.fileName }}</span>
            <span class="chip text-xs">{{ STATUS_TEXT[row.status] }}</span>
          </div>
          <div class="mt-1 flex flex-wrap gap-x-6 gap-y-1 text-xs text-muted tabular-nums">
            <span class="break-all">文档 ID：<code class="mono-tag">{{ row.documentId ?? '—' }}</code></span>
            <span>分块数：{{ row.chunkCount === null ? '—' : row.chunkCount }}</span>
          </div>
          <p v-if="row.errorMessage !== null" class="mt-1 break-words text-xs text-fail">
            {{ rowErrorText(row) }}
          </p>
        </li>
      </ul>
    </el-card>

    <!-- ───────── 详情：右侧抽屉工作区（自己的查询、自己的节奏）───────── -->
    <el-drawer
      v-model="detailOpen"
      append-to-body
      size="min(960px, 92vw)"
      @closed="closeDetail"
    >
      <template #header>
        <div class="flex flex-wrap items-start justify-between gap-3 pr-4">
          <div class="min-w-0">
            <div class="flex flex-wrap items-center gap-2">
              <h2 class="text-[17px] font-semibold tracking-tight text-ink">
                {{ detailKb?.name ?? '知识库详情' }}
              </h2>
              <span v-if="detailKb !== null" class="chip">
                {{ SPLIT_LABELS[detailKb.split_strategy] ?? detailKb.split_strategy }}
              </span>
            </div>
            <p v-if="detailKb !== null" class="mt-1 text-xs text-muted tabular-nums">
              {{ detailKb.document_count }} 篇文档 · {{ detailKb.chunk_count }} 个分块
              · 窗口 {{ detailKb.chunk_size }} token · 重叠 {{ detailKb.chunk_overlap }} token · 节段上限 {{ detailKb.section_part_max_chars }} 字
              <span v-if="detailKb.stale_documents > 0" class="ml-1.5 font-medium text-indexing">
                · {{ detailKb.stale_documents }} 篇待更新索引
              </span>
            </p>
            <LiveStatus
              class="mt-1.5"
              :updated-at="detailUpdatedAt"
              :mode="detailMode"
              :sse-state="sseState"
              :refreshing="detailFetching"
              @refresh="detailQuery.refetch()"
            />
          </div>
          <div v-if="detailKb !== null" class="flex shrink-0 flex-wrap items-center gap-2">
            <el-tooltip
              :disabled="detailKb.stale_documents > 0"
              content="索引版本已全部最新"
              placement="top"
            >
              <span class="inline-flex">
                <el-button
                  size="small"
                  data-testid="detail-rebuild-btn"
                  :disabled="rebuildingKbId !== null || detailKb.stale_documents === 0"
                  :loading="rebuildingKbId === detailKb.kb_id"
                  @click="askRebuild(detailKb)"
                >
                  {{ detailKb.stale_documents > 0 ? `重建待更新 (${detailKb.stale_documents})` : '重建索引' }}
                </el-button>
              </span>
            </el-tooltip>
            <el-button size="small" @click="openSettings(detailKb)">知识库设置</el-button>
            <el-button type="primary" size="small" @click="openUpload(detailKb.kb_id)">
              上传文档
            </el-button>
          </div>
        </div>
      </template>

      <div class="space-y-4">
        <div class="flex flex-wrap items-center gap-2">
          <!-- 关键字交给服务端（库可能几千篇，前端只拿一页）：输入有 300ms 防抖。 -->
          <el-input
            v-model="docKeyword"
            class="min-w-[200px] flex-1"
            placeholder="搜索文档标题（服务端筛选）"
            clearable
          >
            <template #prefix>
              <el-icon><Search /></el-icon>
            </template>
          </el-input>
          <el-select
            v-model="detailStatus"
            class="w-36"
            placeholder="全部状态"
            clearable
          >
            <el-option label="成功" :value="1" />
            <el-option label="失败" :value="2" />
            <el-option label="索引中" :value="3" />
            <el-option label="排队中" :value="4" />
          </el-select>
        </div>

        <div v-if="detailError !== null" role="alert" class="callout callout--fail">
          {{ errorText(detailError) }}
        </div>

        <p v-else-if="detailPending" class="py-8 text-center text-sm text-muted">
          正在读取文档…
        </p>

        <p
          v-else-if="detailKb !== null && detailKb.document_count === 0"
          class="rounded-control border border-line bg-surface-muted px-3 py-8 text-center text-sm text-muted"
        >
          这个库还没有文档，点击右上角「上传文档」开始入库。
        </p>

        <p v-else-if="detailDocuments.length === 0" class="py-6 text-center text-sm text-muted">
          没有匹配的文档。
        </p>

        <template v-else>
          <el-table :data="detailDocuments" row-key="document_id" class="w-full">
            <el-table-column label="文档" min-width="200">
              <template #default="{ row }">
                <span class="break-all text-sm font-medium text-ink">{{ row.title }}</span>
                <p class="mt-0.5 text-xs text-muted">{{ row.source_type }}</p>
              </template>
            </el-table-column>

            <el-table-column label="文档版本" width="132">
              <template #default="{ row }">
                <div class="flex flex-wrap items-center gap-1.5">
                  <button
                    type="button"
                    data-testid="doc-version-pill"
                    class="inline-flex cursor-pointer items-center rounded-pill border border-line bg-surface-muted px-2 py-0.5 font-mono text-xs font-medium text-ink transition-colors hover:border-accent hover:text-accent tabular-nums"
                    @click="openVersions(row)"
                  >
                    v{{ row.current_version }}
                  </button>
                  <span
                    v-if="row.pending_version != null && row.status === 2"
                    data-testid="doc-pending-failed-badge"
                    class="inline-flex items-center rounded-pill border border-fail-border bg-fail-bg px-1.5 py-0.5 font-mono text-[10px] font-medium text-fail tabular-nums"
                  >
                    v{{ row.pending_version }} 失败
                  </span>
                  <span
                    v-else-if="row.pending_version != null"
                    data-testid="doc-pending-building-badge"
                    class="inline-flex items-center rounded-pill border border-indexing-border bg-indexing-bg px-1.5 py-0.5 font-mono text-[10px] font-medium text-indexing tabular-nums"
                  >
                    → v{{ row.pending_version }}
                  </span>
                </div>
              </template>
            </el-table-column>

            <el-table-column width="152">
              <template #header>
                <span class="inline-flex items-center gap-1">
                  <span>索引版本</span>
                  <InfoHint
                    text="每次切块设置变更或重新索引都会生成新的索引版本；构建期间旧索引版本继续在线服务检索，建好后自动无感切换。"
                    label="索引版本说明"
                  />
                </span>
              </template>
              <template #default="{ row }">
                <span
                  v-if="row.current_index_generation == null"
                  class="text-xs text-muted"
                >
                  暂无索引
                </span>
                <span
                  v-else-if="row.is_stale"
                  data-testid="doc-index-stale"
                  class="inline-flex items-center gap-1.5 text-xs font-medium text-indexing tabular-nums"
                >
                  <span class="h-1.5 w-1.5 rounded-full bg-indexing" aria-hidden="true" />
                  #{{ row.current_index_generation }} · 待更新索引
                </span>
                <span
                  v-else
                  data-testid="doc-index-fresh"
                  class="inline-flex items-center gap-1.5 text-xs text-muted tabular-nums"
                >
                  <span class="h-1.5 w-1.5 rounded-full bg-ok" aria-hidden="true" />
                  #{{ row.current_index_generation }} · 最新
                </span>
              </template>
            </el-table-column>

            <el-table-column label="状态" width="104">
              <template #default="{ row }">
                <StatusBadge :status="row.status" :error-message="row.error_message" />
              </template>
            </el-table-column>

            <el-table-column label="分块数" width="84" align="right" class-name="num-end">
              <template #default="{ row }">
                <span class="text-sm tabular-nums text-ink">{{ row.chunk_count }} 块</span>
              </template>
            </el-table-column>

            <el-table-column label="操作" width="210" align="right">
              <template #default="{ row }">
                <div class="inline-flex flex-wrap items-center justify-end gap-1.5">
                  <el-button
                    link
                    type="primary"
                    size="small"
                    data-testid="row-update-doc-btn"
                    :disabled="isDocumentBusy(row.status)"
                    @click="openUpdateDocument(row)"
                  >
                    更新文档
                  </el-button>

                  <span v-if="isDocumentBusy(row.status)" class="px-1 text-xs text-indexing">
                    索引中
                  </span>
                  <el-button
                    v-else-if="row.status === 1 || row.status === 2 || row.status === 4"
                    link
                    :type="row.is_stale || row.status === 2 ? 'warning' : 'primary'"
                    size="small"
                    data-testid="row-reindex-btn"
                    @click="askReindex(row, { reparse: false })"
                  >
                    {{ row.status === 2 ? '重试' : '重建' }}
                  </el-button>

                  <el-dropdown
                    trigger="click"
                    @command="(cmd: string) => handleDocMenuCommand(row, cmd)"
                  >
                    <el-button link size="small" data-testid="row-more-btn">
                      更多 ▾
                    </el-button>
                    <template #dropdown>
                      <el-dropdown-menu>
                        <el-dropdown-item command="content">查看原文</el-dropdown-item>
                        <el-dropdown-item command="versions">版本历史</el-dropdown-item>
                        <el-dropdown-item
                          command="reindex"
                          :disabled="isDocumentBusy(row.status)"
                        >
                          重新索引
                        </el-dropdown-item>
                        <el-dropdown-item
                          command="reparse"
                          data-testid="menu-reparse-item"
                          :disabled="isDocumentBusy(row.status)"
                        >
                          重新解析原文件
                        </el-dropdown-item>
                        <el-dropdown-item
                          divided
                          command="delete"
                          :disabled="isDocumentBusy(row.status)"
                        >
                          <span class="text-fail">删除文档</span>
                        </el-dropdown-item>
                      </el-dropdown-menu>
                    </template>
                  </el-dropdown>
                </div>
              </template>
            </el-table-column>
          </el-table>

          <el-pagination
            class="justify-end"
            layout="total, sizes, prev, pager, next"
            :total="detailTotal"
            :current-page="detailPage"
            :page-size="detailPageSize"
            :page-sizes="[...PAGE_SIZE_OPTIONS]"
            @current-change="(page: number) => (detailPage = page)"
            @size-change="(size: number) => { detailPageSize = size; detailPage = 1 }"
          />
        </template>
      </div>

      <template #footer>
        <div class="flex justify-end">
          <el-button @click="detailOpen = false">关闭</el-button>
        </div>
      </template>
    </el-drawer>

    <!-- ───────── 原文：只读，独立弹窗叠在详情之上 ───────── -->
    <el-dialog
      v-model="contentOpen"
      width="880px"
      append-to-body
      :close-on-click-modal="false"
    >
      <template #header>
        <div class="pr-6">
          <h2 class="text-[17px] font-semibold tracking-tight text-ink">
            {{ contentData?.title ?? '原文' }}
          </h2>
          <p v-if="contentData !== null" class="mt-0.5 text-xs text-muted tabular-nums">
            {{ contentData.source_type }}
            <span v-if="contentData.source_filename"> · {{ contentData.source_filename }}</span>
            · 共 {{ contentData.length }} 字符
          </p>
        </div>
      </template>

      <div class="space-y-3">
        <p v-if="contentLoading" class="py-8 text-center text-sm text-muted">正在读取原文…</p>

        <div v-else-if="contentError !== ''" role="alert" class="callout callout--fail">
          <p class="m-0">{{ contentError }}</p>
        </div>

        <template v-else-if="contentData !== null">
          <div v-if="contentData.truncated" class="callout callout--warn text-xs">
            原文共 {{ contentData.length }} 字符，这里只显示前 {{ contentData.content.length }} 字符。
          </div>

          <div
            v-if="contentData.content.trim() === ''"
            class="rounded-control border border-line bg-surface-muted px-3 py-6 text-center text-sm text-muted"
          >
            这份文档解析后没有可显示的正文。
          </div>

          <pre
            v-else
            class="max-h-[58vh] overflow-auto whitespace-pre-wrap break-words rounded-control border border-line bg-surface-sunken p-4 font-mono text-[12.5px] leading-relaxed text-ink"
          >{{ contentData.content }}</pre>
        </template>
      </div>

      <template #footer>
        <div class="flex justify-end">
          <el-button @click="contentOpen = false">关闭</el-button>
        </div>
      </template>
    </el-dialog>

    <CreateKbDialog
      v-model="createOpen"
      @created="afterCreated"
      @continue-upload="continueUploadTo"
    />

    <!-- 版本历史右侧抽屉：状态响应式跟随轮询，支持预览/Diff/回滚/新建版本/失败重试。 -->
    <DocumentVersionsDialog
      v-model="versionsOpen"
      :document-id="versionsDocId"
      :document-title="versionsDocTitle"
      :busy="versionsDocumentStatus !== null && isDocumentBusy(versionsDocumentStatus)"
      :live-status="versionsDocumentStatus"
      :pending-version="versionsDocPendingVersion"
      :error-message="versionsDocError"
      :refresh-seq="versionsRefreshSeq"
      :has-online-index="versionsDocHasOnlineIndex"
      @rolled-back="afterRolledBack"
      @upload-new-version="openUpdateFromVersionsDrawer"
      @retry-pending="retryPendingFromVersionsDrawer"
      @pending-discarded="afterPendingDiscarded"
    />

    <!-- 更新文档弹窗：支持上传新文件与在线编辑正文双 Tab。 -->
    <UpdateDocumentDialog
      v-model="updateDocOpen"
      :document-id="updateDocId"
      :document-title="updateDocTitle"
      :allowed-formats="detailKb?.allowed_formats ?? []"
      @updated="afterDocumentUpdated"
    />

    <UploadPickerDialog
      v-model="uploadOpen"
      :kb-options="kbOptions"
      :preset-kb-id="uploadPresetKbId"
      @upload="handleUpload"
    />

    <KbSettingsDialog
      :kb-id="settingsKbId"
      @updated="afterWrite"
      @closed="settingsKbId = null"
    />

    <ConfirmDialog
      v-model="confirmOpen"
      :title="dialogTitle"
      :message="dialogMessage"
      :confirm-text="dialogConfirmText"
      :danger="dialogDanger"
      :loading="acting"
      :confirm-disabled="confirmDisabled"
      @confirm="confirmAction"
    />
  </section>
</template>
