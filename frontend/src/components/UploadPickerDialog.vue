<script setup lang="ts">
/**
 * 「上传文档」弹窗：只负责选（选库 + 选文件/拖拽），上传编排交给调用方。
 */
import { computed, ref, watch } from 'vue'

import type { UploadFileItem } from '../composables/useUploadDocuments'
import { isSupportedUploadFile } from '../utils/file'

export interface KbOption {
  value: string
  label: string
}

const props = defineProps<{
  modelValue: boolean
  /** 可选的知识库清单。 */
  kbOptions: KbOption[]
  /** 预选的库（来自「上传到这个库」或刚建好的库）。 */
  presetKbId?: string
}>()

const emit = defineEmits<{
  'update:modelValue': [value: boolean]
  upload: [kbId: string, files: UploadFileItem[]]
}>()

const open = computed({
  get: () => props.modelValue,
  set: (value: boolean) => emit('update:modelValue', value),
})

const kbId = ref('')
const fileInput = ref<HTMLInputElement | null>(null)
const folderInput = ref<HTMLInputElement | null>(null)
const pendingFiles = ref<UploadFileItem[]>([])
const filteredCount = ref(0)
const dragging = ref(false)

/** 预选的库优先；没预选且只有一个库时直接选上。 */
function syncSelection(): void {
  const preset = props.presetKbId?.trim() ?? ''
  if (preset !== '') {
    kbId.value = preset
    return
  }
  if (kbId.value.trim() === '' && props.kbOptions.length === 1) {
    kbId.value = props.kbOptions[0].value
  }
}

const options = computed<KbOption[]>(() => {
  const list = [...props.kbOptions]
  const current = kbId.value.trim()
  if (current !== '' && !list.some((option) => option.value === current)) {
    list.push({ value: current, label: `${current}（不在清单中）` })
  }
  return list
})

watch(open, (value) => {
  if (!value) {
    pendingFiles.value = []
    filteredCount.value = 0
    dragging.value = false
    return
  }
  filteredCount.value = 0
  pendingFiles.value = []
  dragging.value = false
  syncSelection()
})

function fileNameOf(file: File): string {
  return file.webkitRelativePath || file.name
}

function fileExtBadge(name: string): string {
  const idx = name.lastIndexOf('.')
  if (idx < 0) return 'FILE'
  return name.slice(idx + 1).toUpperCase().slice(0, 6)
}

function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) return '—'
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`
}

function applyPickedFiles(picked: File[], mode: 'replace' | 'append'): void {
  const supported = picked.filter(isSupportedUploadFile)
  filteredCount.value = picked.length - supported.length
  const next = supported.map((file) => ({ file, fileName: fileNameOf(file) }))
  if (mode === 'replace') {
    pendingFiles.value = next
    return
  }
  const existing = new Set(pendingFiles.value.map((item) => item.fileName))
  const merged = [...pendingFiles.value]
  for (const item of next) {
    if (!existing.has(item.fileName)) {
      merged.push(item)
      existing.add(item.fileName)
    }
  }
  pendingFiles.value = merged
}

function onPickFiles(event: Event): void {
  const input = event.target as HTMLInputElement
  applyPickedFiles(Array.from(input.files ?? []), 'replace')
  input.value = ''
}

function onDropFiles(event: DragEvent): void {
  dragging.value = false
  const files = Array.from(event.dataTransfer?.files ?? [])
  if (files.length === 0) return
  applyPickedFiles(files, 'append')
}

function removeFile(index: number): void {
  pendingFiles.value = pendingFiles.value.filter((_, idx) => idx !== index)
}

function clearFiles(): void {
  pendingFiles.value = []
  filteredCount.value = 0
}

const totalSize = computed(() =>
  pendingFiles.value.reduce((sum, item) => sum + (item.file.size || 0), 0),
)

const canSubmit = computed(() => kbId.value.trim() !== '' && pendingFiles.value.length > 0)

function start(): void {
  if (!canSubmit.value) return
  const target = kbId.value.trim()
  const batch = [...pendingFiles.value]
  open.value = false
  emit('upload', target, batch)
}

/**
 * 目录选择是浏览器扩展属性，函数 ref 必须同时写进 `folderInput`。
 */
function bindFolderInput(element: unknown): void {
  const input = element instanceof HTMLInputElement ? element : null
  folderInput.value = input
  if (input !== null) input.setAttribute('webkitdirectory', '')
}
</script>

<template>
  <el-dialog
    v-model="open"
    append-to-body
    title="上传文档"
    width="640px"
    :close-on-click-modal="false"
  >
    <div class="space-y-4">
      <div>
        <label class="field-label mb-1.5 block">上传到哪个知识库</label>
        <el-select v-model="kbId" filterable placeholder="选一个知识库" class="w-full">
          <el-option
            v-for="option in options"
            :key="option.value"
            :label="option.label"
            :value="option.value"
          />
        </el-select>
        <p class="mt-1.5 text-xs text-muted">
          文档必须落在一个已存在的知识库里；清单里没有的库不可以传。
        </p>
      </div>

      <div>
        <label class="field-label mb-1.5 block">选择语料</label>
        <div
          class="rounded-control border-2 border-dashed p-5 text-center transition-colors duration-150"
          :class="
            dragging
              ? 'border-accent bg-accent-soft/50'
              : 'border-line bg-surface-muted/70'
          "
          @dragover.prevent="dragging = true"
          @dragenter.prevent="dragging = true"
          @dragleave.prevent="dragging = false"
          @drop.prevent="onDropFiles"
        >
          <p class="text-sm font-medium text-ink">拖拽文件到此处，或从本地选取</p>
          <p class="mt-1 text-xs text-muted">
            支持 .md / .markdown / .txt / .docx / .pdf / .html / .htm
          </p>
          <div class="mt-3 flex flex-wrap items-center justify-center gap-2">
            <el-button @click="fileInput?.click()">选择文件</el-button>
            <el-button @click="folderInput?.click()">选择文件夹</el-button>
          </div>
        </div>
        <input
          ref="fileInput"
          class="hidden"
          type="file"
          multiple
          accept=".md,.markdown,.txt,.docx,.pdf,.html,.htm"
          @change="onPickFiles"
        />
        <input
          :ref="(el) => bindFolderInput(el)"
          class="hidden"
          type="file"
          multiple
          accept=".md,.markdown,.txt,.docx,.pdf,.html,.htm"
          @change="onPickFiles"
        />
      </div>

      <div v-if="filteredCount > 0" class="callout callout--warn text-xs">
        已过滤 {{ filteredCount }} 个文件（隐藏文件，或扩展名不在支持列表）
      </div>

      <div class="overflow-hidden rounded-control border border-line bg-surface">
        <div class="flex items-center justify-between border-b border-line bg-surface-muted px-3 py-2">
          <span class="text-xs font-semibold text-ink">待上传清单</span>
          <div class="flex items-center gap-3 text-xs text-muted tabular-nums">
            <span>共 {{ pendingFiles.length }} 个</span>
            <span v-if="pendingFiles.length > 0">{{ formatBytes(totalSize) }}</span>
            <button
              v-if="pendingFiles.length > 0"
              type="button"
              class="pressable text-xs text-fail hover:underline"
              @click="clearFiles"
            >
              清空
            </button>
          </div>
        </div>
        <ul v-if="pendingFiles.length > 0" class="max-h-52 divide-y divide-line overflow-auto">
          <li
            v-for="(item, index) in pendingFiles"
            :key="`${index}-${item.fileName}`"
            class="flex items-center justify-between gap-2 px-3 py-2 text-sm text-ink"
          >
            <div class="flex min-w-0 items-center gap-2">
              <span class="mono-tag shrink-0 text-[10.5px]">{{ fileExtBadge(item.fileName) }}</span>
              <span class="truncate">{{ item.fileName }}</span>
            </div>
            <div class="flex shrink-0 items-center gap-3">
              <span class="text-xs text-muted tabular-nums">{{ formatBytes(item.file.size) }}</span>
              <button
                type="button"
                class="pressable rounded-small px-1.5 py-0.5 text-xs text-muted transition-colors duration-150 hover:bg-fail-bg hover:text-fail"
                :aria-label="`移除 ${item.fileName}`"
                @click="removeFile(index)"
              >
                移除
              </button>
            </div>
          </li>
        </ul>
        <p v-else class="px-3 py-4 text-center text-xs text-faint">
          还没选择文件。选文件夹时隐藏文件会被自动过滤。
        </p>
      </div>
    </div>

    <template #footer>
      <div class="flex justify-end gap-2">
        <el-button @click="open = false">取消</el-button>
        <el-button type="primary" :disabled="!canSubmit" @click="start">
          开始上传（{{ pendingFiles.length }} 个）
        </el-button>
      </div>
    </template>
  </el-dialog>
</template>
