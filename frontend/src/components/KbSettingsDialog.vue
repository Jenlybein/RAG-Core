<script setup lang="ts">
/**
 * 改知识库的切块设置（第 16 步 #207）。
 *
 * 打开时先读一次 `/settings/preview`，把「这次会重切多少篇、多少片」摆在确认按钮旁边；
 * 关闭时通过 `closed` 事件通知父组件重置 `kbId = null`，确保再次点击同一个知识库的设置
 * 能够重新触发加载并打开。
 */
import { computed, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'

import { errorText } from '../lib/errorText'
import { fetchKbSettingsPreview, updateKbSettingsConsole } from '../services/consoleKb'
import {
  KB_CHUNK_SIZE_MAX,
  KB_CHUNK_SIZE_MIN,
  KB_SECTION_PART_MAX,
  KB_SECTION_PART_MIN,
  type KbSettingsPreview,
  type KbSplitStrategy,
} from '../types/knowledgeBase'

const props = defineProps<{
  /** 打开时传库 id；`null` 表示关闭。 */
  kbId: string | null
}>()

const emit = defineEmits<{
  (event: 'updated', kbId: string): void
  (event: 'closed'): void
}>()

const open = ref(false)
const preview = ref<KbSettingsPreview | null>(null)
const loading = ref(false)
const saving = ref(false)
const confirming = ref(false)
/** 按将要保存的那份设置算出来的预览（确认态那几个数字用它，不用打开时那份）。 */
const confirmPreview = ref<KbSettingsPreview | null>(null)

const errors = ref<string[]>([])

const form = ref({
  splitStrategy: 'structure' as KbSplitStrategy,
  chunkSize: 512,
  sectionPartMaxChars: 2000,
})

const changed = computed(() => {
  const current = preview.value
  if (current === null) return false
  return (
    form.value.splitStrategy !== current.split_strategy ||
    form.value.chunkSize !== current.chunk_size ||
    form.value.sectionPartMaxChars !== current.section_part_max_chars
  )
})

watch(
  () => props.kbId,
  async (kbId) => {
    if (kbId === null) {
      open.value = false
      return
    }
    open.value = true
    confirming.value = false
    confirmPreview.value = null
    errors.value = []
    await load(kbId)
  },
)

function handleClosed(): void {
  confirming.value = false
  confirmPreview.value = null
  errors.value = []
  emit('closed')
}

async function load(kbId: string): Promise<void> {
  loading.value = true
  try {
    const data = await fetchKbSettingsPreview(kbId)
    preview.value = data
    form.value = {
      splitStrategy: data.split_strategy as KbSplitStrategy,
      chunkSize: data.chunk_size,
      sectionPartMaxChars: data.section_part_max_chars,
    }
  } catch (error) {
    errors.value = [errorText(error)]
  } finally {
    loading.value = false
  }
}

async function requestConfirm(): Promise<void> {
  errors.value = []
  if (!changed.value) {
    errors.value = ['设置没有变化']
    return
  }
  const kbId = props.kbId
  if (kbId === null) return
  try {
    confirmPreview.value = await fetchKbSettingsPreview(kbId, {
      split_strategy: form.value.splitStrategy,
      chunk_size: form.value.chunkSize,
      section_part_max_chars: form.value.sectionPartMaxChars,
    })
  } catch (error) {
    confirmPreview.value = null
    errors.value = [`取不到「这次会重切多少」：${errorText(error)}`]
    return
  }
  confirming.value = true
}

async function submit(): Promise<void> {
  const kbId = props.kbId
  if (kbId === null) return
  saving.value = true
  errors.value = []
  try {
    const receipt = await updateKbSettingsConsole(kbId, {
      split_strategy: form.value.splitStrategy,
      chunk_size: form.value.chunkSize,
      section_part_max_chars: form.value.sectionPartMaxChars,
      confirm: true,
    })
    const remainingNote =
      receipt.documents_dispatched < receipt.documents_total
        ? '，这次没投完，再点一次「重建」会接着投剩下的落后篇'
        : ''
    ElMessage.success(
      `已保存，重建已按篇排队：投递 ${receipt.documents_dispatched} / ${receipt.documents_total} 篇${remainingNote}`,
    )
    open.value = false
    emit('updated', kbId)
  } catch (error) {
    errors.value = [errorText(error)]
  } finally {
    saving.value = false
  }
}

const strategyHint = computed(() =>
  form.value.splitStrategy === 'structure'
    ? 'structure 按 Markdown 标题结构切，非 Markdown 文档会在解析期规范化为 Markdown；支持全部已接入格式。'
    : 'size 按窗口大小切，不认标题与表格；支持全部已接入格式。',
)
</script>

<template>
  <el-dialog
    v-model="open"
    append-to-body
    title="切块设置"
    width="620px"
    :close-on-click-modal="false"
    @closed="handleClosed"
  >
    <div v-if="loading" class="py-6 text-center text-sm text-muted">正在读取设置…</div>

    <el-form v-else label-position="top" class="space-y-1" @submit.prevent="requestConfirm">
      <el-form-item label="切块策略" class="!mb-3">
        <el-radio-group v-model="form.splitStrategy" :disabled="confirming">
          <el-radio value="structure">structure（按标题结构）</el-radio>
          <el-radio value="size">size（按窗口大小）</el-radio>
        </el-radio-group>
        <p class="mt-1 w-full text-xs text-muted">{{ strategyHint }}</p>
      </el-form-item>

      <div class="grid gap-4 sm:grid-cols-2">
        <el-form-item label="切块窗口（token）" class="!mb-3">
          <el-input-number
            v-model="form.chunkSize"
            class="!w-full"
            :min="KB_CHUNK_SIZE_MIN"
            :max="KB_CHUNK_SIZE_MAX"
            :step="64"
            controls-position="right"
            :disabled="confirming"
          />
          <p class="mt-1 w-full text-xs text-muted">
            默认 512 token ≈ 768–983 个汉字。structure 策略下它只是上限，改小可能看不出变化。
          </p>
        </el-form-item>

        <el-form-item label="节段上限（字）" class="!mb-3">
          <el-input-number
            v-model="form.sectionPartMaxChars"
            class="!w-full"
            :min="KB_SECTION_PART_MIN"
            :max="KB_SECTION_PART_MAX"
            :step="500"
            controls-position="right"
            :disabled="confirming"
          />
          <p class="mt-1 w-full text-xs text-muted">
            单个章节（h1～h3）超限时按块边界拆成多段（section_part），默认 2000。
          </p>
        </el-form-item>
      </div>

      <div class="callout callout--info text-xs">
        <p class="m-0">
          改完后会按新设置将全库文档逐篇重新排队重切；每篇的新产物建好即启用，旧产物在它落成前继续服务。
        </p>
      </div>
    </el-form>

    <Transition name="panel-reveal">
      <div v-if="confirming" class="callout callout--warn mt-3">
        <p class="text-sm font-semibold">改设置会触发全库重切</p>
        <p class="mt-1 text-xs leading-relaxed">
          将重嵌入
          <strong class="tabular-nums">{{ confirmPreview?.documents_to_rebuild ?? 0 }}</strong>
          篇文档、重写
          <strong class="tabular-nums">{{ confirmPreview?.chunks_to_rebuild ?? 0 }}</strong>
          个切片；重建期间旧索引继续服务，新产物逐篇建成后启用。某一篇失败不影响其它篇，设置会保留（不回滚）。
        </p>
      </div>
    </Transition>

    <div v-if="errors.length > 0" role="alert" class="callout callout--fail mt-3 text-xs">
      <p v-for="message in errors" :key="message" class="m-0">{{ message }}</p>
    </div>

    <template #footer>
      <div class="flex justify-end gap-2">
        <el-button @click="open = false">取消</el-button>
        <el-button v-if="confirming" :loading="saving" type="danger" @click="submit">
          确认并重建
        </el-button>
        <el-button v-else type="primary" :disabled="loading" @click="requestConfirm">保存</el-button>
      </div>
    </template>
  </el-dialog>
</template>
