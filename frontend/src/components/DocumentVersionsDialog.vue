<script setup lang="ts">
/**
 * 文档版本历史右侧抽屉（`GET/POST /console/documents/{id}/versions...`）。
 *
 * - 顶部提供「上传新版本」主入口；
 * - 展示待生效 / 构建失败版本状态条，失败时支持一键重试；
 * - 支持任意版本正文预览，以及历史版本对照当前在线版本的行级 Diff；
 * - 回滚前强制二次确认并明说「会影响所有调用方」，同时准确说明零中断切换行为；
 * - 响应式跟随文档状态变化：当待生效版本构建完成自动刷新列表。
 */
import { ElMessage } from 'element-plus'
import { computed, ref, watch } from 'vue'

import { errorText } from '../lib/errorText'
import {
  discardPendingVersionConsole,
  fetchDocumentVersionsConsole,
  rollbackDocumentVersionConsole,
} from '../services/consoleKb'
import type { DocumentVersionItem, DocumentVersionList } from '../types/document'
import { DOCUMENT_STATUS } from '../utils/documentStatus'
import { computeLineDiff, type LineDiffResult } from '../utils/lineDiff'
import ConfirmDialog from './ConfirmDialog.vue'

const open = defineModel<boolean>({ required: true })

const props = withDefaults(
  defineProps<{
    documentId: string | null
    documentTitle: string
    /** 文档此刻正在索引（`status=3`）：更新与回滚会被后端拒绝（20025）。 */
    busy?: boolean
    /** 响应式文档四态（随列表轮询实时更新）。 */
    liveStatus?: number | null
    /** 响应式待生效文档版本号（优先于列表快照）。 */
    pendingVersion?: number | null
    /** 文档最近一次失败原因。 */
    errorMessage?: string | null
    /** SSE 推送命中当前文档时递增的刷新序号。 */
    refreshSeq?: number
    /** 文档是否已有可用的在线索引版本（仅此时允许取消失败草稿恢复线上状态）。 */
    hasOnlineIndex?: boolean
  }>(),
  {
    busy: false,
    liveStatus: null,
    pendingVersion: undefined,
    errorMessage: null,
    refreshSeq: 0,
    hasOnlineIndex: true,
  },
)

const emit = defineEmits<{
  rolledBack: [version: number]
  uploadNewVersion: []
  retryPending: []
  pendingDiscarded: []
}>()

const versions = ref<DocumentVersionList | null>(null)
const loading = ref(false)
const loadError = ref('')
const contentLoaded = ref(false)
const contentLoading = ref(false)

/** 当前展开查看的版本号及模式：preview（正文预览）或 diff（对比当前在线版本）。 */
const expandedVersion = ref<number | null>(null)
const expandedMode = ref<'preview' | 'diff'>('preview')

const items = computed<DocumentVersionItem[]>(() => versions.value?.items ?? [])
const currentVersion = computed(() => versions.value?.current_version ?? null)
const effectivePendingVersion = computed<number | null>(() => {
  if (props.pendingVersion !== undefined) return props.pendingVersion
  return versions.value?.pending_version ?? null
})
const isPendingFailed = computed(
  () =>
    effectivePendingVersion.value !== null &&
    props.liveStatus === DOCUMENT_STATUS.FAILED,
)

const currentItem = computed<DocumentVersionItem | null>(
  () => items.value.find((item) => item.version === currentVersion.value) ?? null,
)

async function load(options: { includeContent?: boolean } = {}): Promise<void> {
  const documentId = props.documentId
  if (documentId === null) {
    versions.value = null
    return
  }
  const wantContent = options.includeContent ?? contentLoaded.value
  if (wantContent) {
    contentLoading.value = true
  } else {
    loading.value = true
  }
  loadError.value = ''
  try {
    versions.value = wantContent
      ? await fetchDocumentVersionsConsole(documentId, { includeContent: true })
      : await fetchDocumentVersionsConsole(documentId)
    if (wantContent) {
      contentLoaded.value = true
    }
  } catch (error) {
    loadError.value = errorText(error)
    if (!wantContent) {
      versions.value = null
    }
  } finally {
    loading.value = false
    contentLoading.value = false
  }
}

watch(
  () => [open.value, props.documentId] as const,
  ([isOpen], prev) => {
    const docChanged = prev !== undefined && prev[1] !== props.documentId
    if (!isOpen || docChanged) {
      expandedVersion.value = null
      contentLoaded.value = false
    }
    if (isOpen) {
      void load({ includeContent: false })
    }
  },
  { immediate: true },
)

// 响应列表轮询与 SSE 推送：当待生效版本切换完成、状态变化或收到该文档事件时自动刷新抽屉内容。
watch(
  () => [props.liveStatus, props.pendingVersion, props.refreshSeq] as const,
  (next, prev) => {
    if (!open.value || prev === undefined) return
    if (next[0] !== prev[0] || next[1] !== prev[1] || next[2] !== prev[2]) {
      void load()
    }
  },
)

/** 时间按本地时区显示成「YYYY-MM-DD HH:mm」；解析不了就原样回显。 */
function formatTime(value: string): string {
  const parsed = new Date(value)
  if (Number.isNaN(parsed.getTime())) return value
  const pad = (part: number): string => String(part).padStart(2, '0')
  return (
    `${parsed.getFullYear()}-${pad(parsed.getMonth() + 1)}-${pad(parsed.getDate())} ` +
    `${pad(parsed.getHours())}:${pad(parsed.getMinutes())}`
  )
}

function shortChecksum(value: string): string {
  return value.length > 8 ? `${value.slice(0, 8)}…` : value
}

async function toggleInspect(version: number, mode: 'preview' | 'diff'): Promise<void> {
  if (expandedVersion.value === version && expandedMode.value === mode) {
    expandedVersion.value = null
    return
  }
  expandedVersion.value = version
  expandedMode.value = mode
  if (!contentLoaded.value) {
    await load({ includeContent: true })
  }
}

function diffAgainstCurrent(item: DocumentVersionItem): LineDiffResult {
  const base = item.content ?? ''
  const target = currentItem.value?.content ?? ''
  return computeLineDiff(base, target)
}

function versionRole(item: DocumentVersionItem): 'current' | 'pending-failed' | 'pending' | 'archived' {
  if (item.version === currentVersion.value || item.status === 'current') return 'current'
  if (effectivePendingVersion.value === item.version) {
    return isPendingFailed.value ? 'pending-failed' : 'pending'
  }
  return 'archived'
}

const confirmOpen = ref(false)
const rollbackTargetVersion = ref<number | null>(null)
const rollingBack = ref(false)
const discardingPending = ref(false)

async function handleDiscardPending(): Promise<void> {
  const documentId = props.documentId
  if (documentId === null || discardingPending.value) return
  discardingPending.value = true
  try {
    const receipt = await discardPendingVersionConsole(documentId)
    ElMessage.success(
      `已取消待生效版本 v${receipt.discarded_version} 草稿，文档已恢复为当前在线 v${receipt.current_version}`,
    )
    emit('pendingDiscarded')
    await load()
  } catch (error) {
    ElMessage.error(errorText(error))
    await load()
  } finally {
    discardingPending.value = false
  }
}

const confirmTitle = computed(() =>
  rollbackTargetVersion.value === null
    ? '回滚版本'
    : `回滚到文档版本 v${rollbackTargetVersion.value}`,
)

const confirmMessage = computed(() => {
  const target = rollbackTargetVersion.value
  if (target === null || versions.value === null) return ''
  const from = versions.value.current_version
  return (
    `确认将文档回滚至 v${target}（当前在线版本为 v${from}）？该操作会影响所有调用方。\n` +
    `系统将在后台为 v${target} 重建索引，构建完成后自动无感切换生效；构建期间当前在线版本 v${from} 仍可正常检索。`
  )
})

function askRollback(item: DocumentVersionItem): void {
  rollbackTargetVersion.value = item.version
  confirmOpen.value = true
}

function closeConfirm(): void {
  confirmOpen.value = false
  rollbackTargetVersion.value = null
}

async function confirmRollback(): Promise<void> {
  const documentId = props.documentId
  const target = rollbackTargetVersion.value
  if (documentId === null || target === null) return
  rollingBack.value = true
  try {
    const receipt = await rollbackDocumentVersionConsole(documentId, target)
    ElMessage.success(
      `已提交回滚至 v${receipt.version}，后台正在构建索引，完成后将自动无感切换`,
    )
    closeConfirm()
    emit('rolledBack', receipt.version)
    await load()
  } catch (error) {
    ElMessage.error(errorText(error))
    await load()
  } finally {
    rollingBack.value = false
  }
}
</script>

<template>
  <el-drawer
    v-model="open"
    append-to-body
    size="min(780px, 92vw)"
    class="document-versions-drawer"
  >
    <template #header>
      <div class="flex flex-wrap items-start justify-between gap-3 pr-4">
        <div class="min-w-0">
          <h2 class="truncate text-[17px] font-semibold tracking-tight text-ink">
            {{ documentTitle }} · 版本历史
          </h2>
          <p class="mt-0.5 text-xs text-muted tabular-nums">
            <template v-if="currentVersion !== null">
              当前在线 v{{ currentVersion }} · 共保留 {{ items.length }} 个文档版本
            </template>
            <template v-else>按版本号倒序排列</template>
          </p>
        </div>
        <el-button
          type="primary"
          size="small"
          data-testid="drawer-upload-new-version"
          :disabled="busy === true || documentId === null"
          @click="emit('uploadNewVersion')"
        >
          + 上传新版本
        </el-button>
      </div>
    </template>

    <div class="space-y-3">
      <!-- 待生效 / 构建失败版本状态条 -->
      <div
        v-if="effectivePendingVersion !== null && isPendingFailed"
        role="alert"
        data-testid="pending-version-failed-bar"
        class="callout callout--fail flex flex-wrap items-center justify-between gap-2 text-xs"
      >
        <div class="min-w-0 flex-1">
          <p class="m-0 font-medium">
            待生效版本 v{{ effectivePendingVersion }} 构建失败
            <template v-if="currentVersion !== null">
              （当前线上仍由 v{{ currentVersion }} 正常服务检索）
            </template>
          </p>
          <p v-if="errorMessage" class="mt-1 m-0 opacity-90">{{ errorMessage }}</p>
        </div>
        <div class="flex shrink-0 items-center gap-1.5">
          <el-button
            size="small"
            type="danger"
            plain
            data-testid="retry-pending-version-btn"
            :disabled="busy === true || discardingPending"
            @click="emit('retryPending')"
          >
            重试构建
          </el-button>
          <el-button
            v-if="hasOnlineIndex && currentVersion !== null"
            size="small"
            plain
            data-testid="discard-pending-version-btn"
            :loading="discardingPending"
            :disabled="busy === true || discardingPending"
            @click="handleDiscardPending"
          >
            取消草稿
          </el-button>
        </div>
      </div>

      <div
        v-else-if="effectivePendingVersion !== null"
        role="status"
        data-testid="pending-version-building-bar"
        class="callout callout--warn text-xs"
      >
        待生效版本 v{{ effectivePendingVersion }} 正在后台构建索引，构建完成后自动无感切换
        <template v-if="currentVersion !== null">
          （当前线上仍由 v{{ currentVersion }} 正常服务检索）
        </template>
      </div>

      <p v-if="loading" class="py-8 text-center text-sm text-muted">正在读取版本历史…</p>

      <div v-else-if="loadError !== ''" role="alert" class="callout callout--fail">
        <p class="m-0">{{ loadError }}</p>
        <el-button class="mt-2" size="small" @click="load()">重试</el-button>
      </div>

      <p
        v-else-if="items.length === 0"
        class="rounded-control border border-line bg-surface-muted px-3 py-6 text-center text-sm text-muted"
      >
        这篇文档还没有历史版本记录（首次索引成功后会生成 v1）。
      </p>

      <ul v-else class="space-y-2.5" data-testid="version-timeline">
        <li
          v-for="item in items"
          :key="item.version"
          class="overflow-hidden rounded-control border border-line bg-surface"
          :data-testid="`version-item-${item.version}`"
        >
          <div class="flex flex-wrap items-center justify-between gap-3 px-3.5 py-2.5">
            <div class="flex flex-wrap items-center gap-2 text-xs">
              <span class="font-mono text-sm font-semibold text-ink tabular-nums">
                v{{ item.version }}
              </span>

              <span
                v-if="versionRole(item) === 'current'"
                class="inline-flex items-center rounded-pill border border-ok-border bg-ok-bg px-2 py-0.5 text-[11px] font-medium text-ok"
              >
                当前在线
              </span>
              <span
                v-else-if="versionRole(item) === 'pending-failed'"
                class="inline-flex items-center rounded-pill border border-fail-border bg-fail-bg px-2 py-0.5 text-[11px] font-medium text-fail"
              >
                待生效 · 失败
              </span>
              <span
                v-else-if="versionRole(item) === 'pending'"
                class="inline-flex items-center rounded-pill border border-indexing-border bg-indexing-bg px-2 py-0.5 text-[11px] font-medium text-indexing"
              >
                待生效 · 构建中
              </span>
              <span v-else class="text-muted">已归档</span>

              <span class="text-muted tabular-nums">{{ item.char_count }} 字符</span>
              <span class="font-mono text-muted" :title="item.checksum">
                {{ shortChecksum(item.checksum) }}
              </span>
              <span class="text-muted tabular-nums">{{ formatTime(item.created_at) }}</span>
            </div>

            <div class="flex flex-wrap items-center gap-1.5">
              <el-button
                link
                type="primary"
                size="small"
                :data-testid="`preview-btn-${item.version}`"
                @click="toggleInspect(item.version, 'preview')"
              >
                {{
                  expandedVersion === item.version && expandedMode === 'preview'
                    ? '收起正文'
                    : '预览正文'
                }}
              </el-button>

              <el-button
                v-if="versionRole(item) !== 'current'"
                link
                type="primary"
                size="small"
                :data-testid="`diff-btn-${item.version}`"
                @click="toggleInspect(item.version, 'diff')"
              >
                {{
                  expandedVersion === item.version && expandedMode === 'diff'
                    ? '收起对比'
                    : '对比当前'
                }}
              </el-button>

              <span v-if="versionRole(item) === 'current'" class="px-1 text-xs text-faint">—</span>
              <span v-else-if="busy === true" class="px-1 text-xs text-indexing">索引中</span>
              <el-button
                v-else
                link
                type="primary"
                size="small"
                :data-testid="`rollback-btn-${item.version}`"
                @click="askRollback(item)"
              >
                回滚到此版本
              </el-button>
            </div>
          </div>

          <!-- 展开区域：正文预览或行级 Diff -->
          <div
            v-if="expandedVersion === item.version"
            class="border-t border-line bg-surface-sunken px-3.5 py-3"
          >
            <p v-if="contentLoading" class="py-4 text-center text-xs text-muted">
              正在加载版本正文…
            </p>

            <template v-else-if="expandedMode === 'preview'">
              <pre
                data-testid="version-preview-content"
                class="max-h-72 overflow-auto whitespace-pre-wrap break-words font-mono text-[12px] leading-relaxed text-ink"
              >{{ item.content || '（空正文）' }}</pre>
            </template>

            <template v-else>
              <div
                v-if="currentVersion !== null"
                class="mb-2 flex items-center justify-between text-[11px] text-muted tabular-nums"
              >
                <span>对比：v{{ item.version }} → 当前在线 v{{ currentVersion }}</span>
                <span>
                  <span class="text-ok">+{{ diffAgainstCurrent(item).added }}</span>
                  <span class="mx-1.5 text-line-strong">/</span>
                  <span class="text-fail">-{{ diffAgainstCurrent(item).removed }}</span>
                </span>
              </div>
              <div
                data-testid="version-diff-view"
                class="max-h-72 overflow-auto rounded-small border border-line bg-surface font-mono text-[12px] leading-relaxed"
              >
                <div
                  v-for="(line, idx) in diffAgainstCurrent(item).lines"
                  :key="idx"
                  class="flex gap-2 px-2.5 py-0.5"
                  :class="{
                    'bg-ok-bg/70 text-ok': line.kind === 'added',
                    'bg-fail-bg/70 text-fail': line.kind === 'removed',
                    'text-ink': line.kind === 'equal',
                  }"
                >
                  <span class="w-4 shrink-0 select-none text-center opacity-70">
                    {{ line.kind === 'added' ? '+' : line.kind === 'removed' ? '-' : ' ' }}
                  </span>
                  <span class="min-w-0 flex-1 whitespace-pre-wrap break-words">{{ line.text }}</span>
                </div>
              </div>
            </template>
          </div>
        </li>
      </ul>
    </div>

    <template #footer>
      <div class="flex justify-end">
        <el-button @click="open = false">关闭</el-button>
      </div>
    </template>
  </el-drawer>

  <ConfirmDialog
    v-model="confirmOpen"
    :title="confirmTitle"
    :message="confirmMessage"
    confirm-text="确认回滚"
    danger
    :loading="rollingBack"
    @confirm="confirmRollback"
  />
</template>
