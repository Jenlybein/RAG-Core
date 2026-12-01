<script setup lang="ts">
/**
 * 一篇文档的版本列表 + 回滚（调试台，`GET/POST /console/documents/{id}/versions...`）。
 *
 * - 回滚必须先确认，且明说「会影响所有调用方」；
 * - 当前稿不给回滚按钮（后端会回 20032）；
 * - 文档正在索引（busy === true）不给回滚按钮（后端会回 20025）。
 */
import { ElMessage } from 'element-plus'
import { computed, ref, watch } from 'vue'

import { errorText } from '../lib/errorText'
import {
  fetchDocumentVersionsConsole,
  rollbackDocumentVersionConsole,
} from '../services/consoleKb'
import type { DocumentVersionItem, DocumentVersionList } from '../types/document'
import ConfirmDialog from './ConfirmDialog.vue'

const open = defineModel<boolean>({ required: true })

const props = defineProps<{
  /** 要看哪篇文档；为 null 时弹窗里是空态（页面还没选中文档）。 */
  documentId: string | null
  /** 标题（文档 title）：弹窗头直接显示，便于确认自己点的是哪一篇。 */
  documentTitle: string
  /** 文档此刻正在索引（`status=3`）：回滚会被后端拒绝（20025）。 */
  busy?: boolean
}>()

const emit = defineEmits<{
  /** 回滚受理后通知页面刷新。 */
  rolledBack: [version: number]
}>()

const versions = ref<DocumentVersionList | null>(null)
const loading = ref(false)
const loadError = ref('')

const items = computed<DocumentVersionItem[]>(() => versions.value?.items ?? [])
const currentVersion = computed(() => versions.value?.current_version ?? null)

async function load(): Promise<void> {
  const documentId = props.documentId
  if (documentId === null) {
    versions.value = null
    return
  }
  loading.value = true
  loadError.value = ''
  try {
    versions.value = await fetchDocumentVersionsConsole(documentId)
  } catch (error) {
    loadError.value = errorText(error)
    versions.value = null
  } finally {
    loading.value = false
  }
}

watch(
  () => [open.value, props.documentId] as const,
  ([isOpen]) => {
    if (isOpen) void load()
  },
  { immediate: true },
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

const confirmOpen = ref(false)
const pendingVersion = ref<number | null>(null)
const rollingBack = ref(false)

const confirmTitle = computed(() =>
  pendingVersion.value === null ? '回滚版本' : `回滚到第 ${pendingVersion.value} 稿`,
)

const confirmMessage = computed(() => {
  const target = pendingVersion.value
  if (target === null || versions.value === null) return ''
  const from = versions.value.current_version
  return (
    `回滚会把当前稿从第 ${from} 稿切到第 ${target} 稿，并且会影响所有调用方：` +
    `整个租户的检索立刻改为命中第 ${target} 稿的内容。\n` +
    '回滚不产生新稿次，但会投递一次重建；在重建完成之前，这篇文档可能暂时检索不到。'
  )
})

function askRollback(item: DocumentVersionItem): void {
  pendingVersion.value = item.version
  confirmOpen.value = true
}

function closeConfirm(): void {
  confirmOpen.value = false
  pendingVersion.value = null
}

async function confirmRollback(): Promise<void> {
  const documentId = props.documentId
  const target = pendingVersion.value
  if (documentId === null || target === null) return
  rollingBack.value = true
  try {
    const receipt = await rollbackDocumentVersionConsole(documentId, target)
    ElMessage.success(`已回滚到第 ${receipt.version} 稿，正在后台重建索引`)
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
  <el-dialog v-model="open" append-to-body width="760px" :close-on-click-modal="false">
    <template #header>
      <div class="pr-6">
        <h2 class="text-[17px] font-semibold tracking-tight text-ink">
          {{ documentTitle }} · 版本
        </h2>
        <p class="mt-0.5 text-xs text-muted">
          <template v-if="currentVersion !== null">
            当前稿是第 {{ currentVersion }} 稿 · 共 {{ items.length }} 稿
          </template>
          <template v-else>按稿号倒序，现在这一稿在最前</template>
        </p>
      </div>
    </template>

    <div class="space-y-3">
      <p v-if="loading" class="py-8 text-center text-sm text-muted">正在读取版本…</p>

      <div v-else-if="loadError !== ''" role="alert" class="callout callout--fail">
        <p class="m-0">{{ loadError }}</p>
        <el-button class="mt-2" size="small" @click="load()">重试</el-button>
      </div>

      <p
        v-else-if="items.length === 0"
        class="rounded-control border border-line bg-surface-muted px-3 py-6 text-center text-sm text-muted"
      >
        这篇文档还没有版本行（索引成功之后才会有第一稿）。
      </p>

      <div v-else class="overflow-hidden rounded-control border border-line bg-surface">
        <table class="w-full border-collapse text-xs">
          <thead class="bg-surface-muted">
            <tr>
              <th class="border-b border-line px-3 py-2 text-left font-semibold text-muted">
                稿号
              </th>
              <th class="border-b border-line px-3 py-2 text-left font-semibold text-muted">
                状态
              </th>
              <th class="border-b border-line px-3 py-2 text-right font-semibold text-muted">
                字符数
              </th>
              <th class="border-b border-line px-3 py-2 text-left font-semibold text-muted">
                校验和
              </th>
              <th class="border-b border-line px-3 py-2 text-left font-semibold text-muted">
                时间
              </th>
              <th class="border-b border-line px-3 py-2 text-right font-semibold text-muted">
                操作
              </th>
            </tr>
          </thead>
          <tbody class="divide-y divide-line">
            <tr
              v-for="item in items"
              :key="item.version"
              class="align-middle transition-colors duration-150 hover:bg-surface-muted/60"
            >
              <td class="px-3 py-2.5 font-mono font-medium text-ink tabular-nums">
                v{{ item.version }}
              </td>
              <td class="px-3 py-2.5">
                <span
                  v-if="item.status === 'current'"
                  class="inline-flex items-center rounded-pill border border-ok-border bg-ok-bg px-2 py-0.5 text-[11px] font-medium text-ok"
                >
                  当前
                </span>
                <span v-else class="text-muted">归档</span>
              </td>
              <td class="px-3 py-2.5 text-right text-ink tabular-nums">
                {{ item.char_count }} 字符
              </td>
              <td
                class="px-3 py-2.5 font-mono text-muted"
                :title="item.checksum"
              >
                {{ shortChecksum(item.checksum) }}
              </td>
              <td class="px-3 py-2.5 text-muted tabular-nums">
                {{ formatTime(item.created_at) }}
              </td>
              <td class="px-3 py-2.5 text-right">
                <span v-if="item.status === 'current'" class="text-xs text-faint">—</span>
                <span v-else-if="busy === true" class="text-xs text-indexing">索引中</span>
                <el-button v-else link type="primary" size="small" @click="askRollback(item)">
                  回滚到此稿
                </el-button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>

    <template #footer>
      <div class="flex justify-end">
        <el-button @click="open = false">关闭</el-button>
      </div>
    </template>
  </el-dialog>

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
