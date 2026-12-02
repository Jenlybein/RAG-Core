<script setup lang="ts">
/**
 * 更新文档弹窗（双 Tab：上传新文件 / 在线编辑正文）。
 *
 * 提交后走 `POST /console/documents/{id}/versions`，后台以零中断方式构建新版本，
 * 构建期间当前在线版本继续服务检索，构建成功后自动原子切换。
 */
import { ElMessage } from 'element-plus'
import { computed, ref, watch } from 'vue'

import { ApiError } from '../lib/envelope'
import { errorText } from '../lib/errorText'
import {
  createDocumentVersionConsole,
  fetchDocumentContentConsole,
} from '../services/consoleKb'
import type { DocumentVersionCreateReceipt } from '../types/document'

const open = defineModel<boolean>({ required: true })

const props = withDefaults(
  defineProps<{
    documentId: string | null
    documentTitle: string
    allowedFormats?: string[]
  }>(),
  {
    allowedFormats: () => ['markdown', 'text', 'docx', 'pdf', 'html'],
  },
)

const emit = defineEmits<{
  updated: [receipt: DocumentVersionCreateReceipt]
}>()

const FORMAT_BY_EXTENSION: Record<string, string> = {
  '.md': 'markdown',
  '.markdown': 'markdown',
  '.txt': 'text',
  '.docx': 'docx',
  '.pdf': 'pdf',
  '.html': 'html',
  '.htm': 'html',
}

const EXTENSIONS_BY_FORMAT: Record<string, string[]> = {
  markdown: ['.md', '.markdown'],
  text: ['.txt'],
  docx: ['.docx'],
  pdf: ['.pdf'],
  html: ['.html', '.htm'],
}

type UpdateTab = 'file' | 'text'

const activeTab = ref<UpdateTab>('file')
const selectedFile = ref<File | null>(null)
const fileError = ref('')
const textContent = ref('')
const textLoading = ref(false)
const textLoaded = ref(false)
const textLoadError = ref('')
const textTruncated = ref(false)
const textOriginalLength = ref(0)
const submitting = ref(false)
const submitNotice = ref('')

const acceptAttr = computed(() => {
  const exts = new Set<string>()
  for (const fmt of props.allowedFormats) {
    for (const ext of EXTENSIONS_BY_FORMAT[fmt] ?? []) {
      exts.add(ext)
    }
  }
  return Array.from(exts).join(',')
})

function extensionOf(filename: string): string {
  const idx = filename.lastIndexOf('.')
  return idx >= 0 ? filename.slice(idx).toLowerCase() : ''
}

function validateFile(file: File): string {
  const ext = extensionOf(file.name)
  const format = FORMAT_BY_EXTENSION[ext]
  if (!format) {
    return `不支持的文件扩展名「${ext || '无扩展名'}」，允许的格式：${props.allowedFormats.join('、')}`
  }
  if (props.allowedFormats.length > 0 && !props.allowedFormats.includes(format)) {
    return `当前知识库不接受 ${format} 格式，允许的格式：${props.allowedFormats.join('、')}`
  }
  return ''
}

function handleFileChange(event: Event): void {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0] ?? null
  submitNotice.value = ''
  if (file === null) {
    selectedFile.value = null
    fileError.value = ''
    return
  }
  const err = validateFile(file)
  fileError.value = err
  selectedFile.value = err === '' ? file : null
}

async function loadCurrentText(): Promise<void> {
  if (props.documentId === null || textLoaded.value || textLoading.value) return
  textLoading.value = true
  textLoadError.value = ''
  try {
    const data = await fetchDocumentContentConsole(props.documentId)
    textContent.value = data.content
    textTruncated.value = data.truncated
    textOriginalLength.value = data.length
    textLoaded.value = true
  } catch (error) {
    textLoadError.value = errorText(error)
  } finally {
    textLoading.value = false
  }
}

function resetState(): void {
  activeTab.value = 'file'
  selectedFile.value = null
  fileError.value = ''
  textContent.value = ''
  textLoading.value = false
  textLoaded.value = false
  textLoadError.value = ''
  textTruncated.value = false
  textOriginalLength.value = 0
  submitting.value = false
  submitNotice.value = ''
}

watch(
  () => [open.value, props.documentId] as const,
  ([isOpen]) => {
    if (isOpen) {
      resetState()
    }
  },
)

watch(activeTab, (tab) => {
  submitNotice.value = ''
  if (tab === 'text' && open.value) {
    void loadCurrentText()
  }
})

const canSubmit = computed(() => {
  if (submitting.value || props.documentId === null) return false
  if (activeTab.value === 'file') {
    return selectedFile.value !== null && fileError.value === ''
  }
  return !textLoading.value && textContent.value.trim() !== ''
})

async function submit(): Promise<void> {
  if (!canSubmit.value || props.documentId === null) return
  submitting.value = true
  submitNotice.value = ''
  try {
    const receipt =
      activeTab.value === 'file' && selectedFile.value !== null
        ? await createDocumentVersionConsole({
            document_id: props.documentId,
            file: selectedFile.value,
          })
        : await createDocumentVersionConsole({
            document_id: props.documentId,
            content: textContent.value,
          })
    ElMessage.success(
      `已提交新版本 v${receipt.version}，后台正在构建索引，构建期间旧在线版本仍可正常检索`,
    )
    emit('updated', receipt)
    open.value = false
  } catch (error) {
    if (error instanceof ApiError && error.code === 20031) {
      submitNotice.value = error.message
      ElMessage.info(error.message)
      return
    }
    ElMessage.error(errorText(error))
  } finally {
    submitting.value = false
  }
}
</script>

<template>
  <el-dialog
    v-model="open"
    append-to-body
    width="680px"
    :close-on-click-modal="false"
  >
    <template #header>
      <div class="pr-6">
        <h2 class="text-[17px] font-semibold tracking-tight text-ink">
          更新文档 · {{ documentTitle }}
        </h2>
        <p class="mt-0.5 text-xs text-muted">
          新版本在后台构建完成前，当前在线版本保持可检索，构建完成后自动无感切换。
        </p>
      </div>
    </template>

    <div class="space-y-4">
      <div
        role="tablist"
        aria-label="更新方式"
        class="inline-flex rounded-control border border-line bg-surface-muted p-0.5 text-xs"
      >
        <button
          type="button"
          role="tab"
          :aria-selected="activeTab === 'file'"
          data-testid="tab-upload-file"
          class="rounded-small px-3 py-1.5 font-medium transition-colors"
          :class="
            activeTab === 'file'
              ? 'bg-surface text-ink shadow-sm'
              : 'text-muted hover:text-ink'
          "
          @click="activeTab = 'file'"
        >
          上传新文件
        </button>
        <button
          type="button"
          role="tab"
          :aria-selected="activeTab === 'text'"
          data-testid="tab-edit-text"
          class="rounded-small px-3 py-1.5 font-medium transition-colors"
          :class="
            activeTab === 'text'
              ? 'bg-surface text-ink shadow-sm'
              : 'text-muted hover:text-ink'
          "
          @click="activeTab = 'text'"
        >
          在线编辑正文
        </button>
      </div>

      <!-- Tab 1: 上传新文件 -->
      <div v-if="activeTab === 'file'" class="space-y-3">
        <label
          class="flex cursor-pointer flex-col items-center justify-center gap-2 rounded-control border border-dashed border-line-strong bg-surface-muted/60 px-4 py-8 text-center transition-colors hover:border-accent hover:bg-surface-muted"
        >
          <input
            type="file"
            class="sr-only"
            data-testid="update-doc-file-input"
            :accept="acceptAttr"
            @change="handleFileChange"
          />
          <span class="text-sm font-medium text-ink">
            {{ selectedFile ? selectedFile.name : '点击选择新版本文件' }}
          </span>
          <span class="text-xs text-muted">
            支持格式：{{ allowedFormats.join('、') || '全部支持格式' }}
          </span>
          <span v-if="selectedFile" class="text-xs text-ok tabular-nums">
            已选文件 · {{ (selectedFile.size / 1024).toFixed(1) }} KB
          </span>
        </label>

        <p
          v-if="fileError !== ''"
          role="alert"
          data-testid="file-format-error"
          class="rounded-control border border-fail-border bg-fail-bg px-3 py-2 text-xs text-fail"
        >
          {{ fileError }}
        </p>
      </div>

      <!-- Tab 2: 在线编辑正文 -->
      <div v-else class="space-y-2.5">
        <p v-if="textLoading" class="py-8 text-center text-sm text-muted">正在加载当前版本正文…</p>

        <div v-else-if="textLoadError !== ''" role="alert" class="callout callout--fail">
          <p class="m-0">{{ textLoadError }}</p>
          <el-button class="mt-2" size="small" @click="loadCurrentText()">重试加载</el-button>
        </div>

        <template v-else>
          <div v-if="textTruncated" class="callout callout--warn text-xs">
            当前正文共 {{ textOriginalLength }} 字符，在线编辑器仅载入了前 {{ textContent.length }} 字符，建议改为上传完整文件。
          </div>
          <textarea
            v-model="textContent"
            rows="12"
            data-testid="update-doc-textarea"
            placeholder="请输入更新后的文档正文…"
            class="w-full rounded-control border border-line bg-surface-sunken p-3 font-mono text-[12.5px] leading-relaxed text-ink focus:border-accent focus:outline-none"
          />
          <div class="flex items-center justify-between text-xs text-muted tabular-nums">
            <span>在线编辑将作为 Markdown 正文提交新文档版本</span>
            <span>{{ textContent.length }} 字符</span>
          </div>
        </template>
      </div>

      <div
        v-if="submitNotice !== ''"
        role="status"
        data-testid="version-unchanged-notice"
        class="callout callout--warn text-xs"
      >
        {{ submitNotice }}
      </div>
    </div>

    <template #footer>
      <div class="flex justify-end gap-2">
        <el-button :disabled="submitting" @click="open = false">取消</el-button>
        <el-button
          type="primary"
          data-testid="update-doc-submit"
          :disabled="!canSubmit"
          :loading="submitting"
          @click="submit"
        >
          提交新版本
        </el-button>
      </div>
    </template>
  </el-dialog>
</template>
