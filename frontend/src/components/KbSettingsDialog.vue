<script setup lang="ts">
/**
 * 知识库设置（基础信息 + 切块与索引设置）。
 *
 * - 基础信息（名称、描述、允许上传格式）：保存后即时生效，不需要重建确认，也不触发重建；
 * - 切块与索引设置（切块策略、切块窗口、切块重叠、节段上限）：改动任一项时展示影响预览并
 *   要求确认，保存后自动按篇投递待更新文档生成新的索引版本。
 */
import { computed, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'

import { errorText } from '../lib/errorText'
import { fetchKbSettingsPreview, updateKbSettingsConsole } from '../services/consoleKb'
import {
  KB_CHUNK_OVERLAP_DEFAULT,
  KB_CHUNK_OVERLAP_MIN,
  KB_CHUNK_SIZE_DEFAULT,
  KB_CHUNK_SIZE_MAX,
  KB_CHUNK_SIZE_MIN,
  KB_FORMATS,
  KB_SECTION_PART_DEFAULT,
  KB_SECTION_PART_MAX,
  KB_SECTION_PART_MIN,
  type KbFormat,
  type KbSettingsPreview,
  type KbSplitStrategy,
  type UpdateKbSettingsRequest,
} from '../types/knowledgeBase'

const FORMAT_LABELS: Record<KbFormat, string> = {
  markdown: 'Markdown（.md）',
  text: '纯文本（.txt）',
  docx: 'Word（.docx）',
  pdf: 'PDF（.pdf）',
  html: 'HTML（.html / .htm）',
}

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
/** 按将要保存的那份切块设置算出来的预览（确认态那几个数字用它，不用打开时那份）。 */
const confirmPreview = ref<KbSettingsPreview | null>(null)

const errors = ref<string[]>([])

const form = ref({
  name: '',
  description: '',
  allowedFormats: [...KB_FORMATS] as KbFormat[],
  splitStrategy: 'structure' as KbSplitStrategy,
  chunkSize: KB_CHUNK_SIZE_DEFAULT,
  chunkOverlap: KB_CHUNK_OVERLAP_DEFAULT,
  sectionPartMaxChars: KB_SECTION_PART_DEFAULT,
})

function sameFormats(a: readonly string[], b: readonly string[]): boolean {
  if (a.length !== b.length) return false
  const sortedA = [...a].sort()
  const sortedB = [...b].sort()
  return sortedA.every((item, index) => item === sortedB[index])
}

const basicInfoChanged = computed(() => {
  const current = preview.value
  if (current === null) return false
  const currentDesc = (current.description ?? '').trim()
  return (
    form.value.name.trim() !== current.name ||
    form.value.description.trim() !== currentDesc ||
    !sameFormats(form.value.allowedFormats, current.allowed_formats)
  )
})

const splitParamsChanged = computed(() => {
  const current = preview.value
  if (current === null) return false
  return (
    form.value.splitStrategy !== current.split_strategy ||
    form.value.chunkSize !== current.chunk_size ||
    form.value.chunkOverlap !== current.chunk_overlap ||
    form.value.sectionPartMaxChars !== current.section_part_max_chars
  )
})

const changed = computed(() => basicInfoChanged.value || splitParamsChanged.value)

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
      name: data.name,
      description: data.description ?? '',
      allowedFormats: data.allowed_formats.filter((item): item is KbFormat =>
        (KB_FORMATS as readonly string[]).includes(item),
      ),
      splitStrategy: data.split_strategy as KbSplitStrategy,
      chunkSize: data.chunk_size,
      chunkOverlap: data.chunk_overlap,
      sectionPartMaxChars: data.section_part_max_chars,
    }
  } catch (error) {
    errors.value = [errorText(error)]
  } finally {
    loading.value = false
  }
}

function validateForm(): string[] {
  const list: string[] = []
  if (form.value.name.trim() === '') {
    list.push('知识库名称不能为空')
  }
  if (form.value.allowedFormats.length === 0) {
    list.push('至少选择一种允许上传的文档格式')
  }
  if (
    !Number.isInteger(form.value.chunkSize) ||
    form.value.chunkSize < KB_CHUNK_SIZE_MIN ||
    form.value.chunkSize > KB_CHUNK_SIZE_MAX
  ) {
    list.push(`切块窗口必须在 ${KB_CHUNK_SIZE_MIN}～${KB_CHUNK_SIZE_MAX} token 之间`)
  }
  if (
    !Number.isInteger(form.value.chunkOverlap) ||
    form.value.chunkOverlap < KB_CHUNK_OVERLAP_MIN ||
    form.value.chunkOverlap >= form.value.chunkSize
  ) {
    list.push(`切块重叠必须满足 0 ≤ 切块重叠 < 切块窗口（当前上限 ${form.value.chunkSize - 1}）`)
  }
  if (
    !Number.isInteger(form.value.sectionPartMaxChars) ||
    form.value.sectionPartMaxChars < KB_SECTION_PART_MIN ||
    form.value.sectionPartMaxChars > KB_SECTION_PART_MAX
  ) {
    list.push(`节段上限必须在 ${KB_SECTION_PART_MIN}～${KB_SECTION_PART_MAX} 字之间`)
  }
  return list
}

function buildPayload(confirm: boolean): UpdateKbSettingsRequest {
  const payload: UpdateKbSettingsRequest = { confirm }
  if (basicInfoChanged.value) {
    payload.name = form.value.name.trim()
    payload.description = form.value.description.trim() || null
    payload.allowed_formats = [...form.value.allowedFormats]
  }
  if (splitParamsChanged.value) {
    payload.split_strategy = form.value.splitStrategy
    payload.chunk_size = form.value.chunkSize
    payload.chunk_overlap = form.value.chunkOverlap
    payload.section_part_max_chars = form.value.sectionPartMaxChars
  }
  return payload
}

async function handleSave(): Promise<void> {
  errors.value = []
  if (!changed.value) {
    errors.value = ['设置没有变化']
    return
  }
  const validationErrors = validateForm()
  if (validationErrors.length > 0) {
    errors.value = validationErrors
    return
  }
  const kbId = props.kbId
  if (kbId === null) return

  // 仅修改基础信息时即时保存，免二次确认、不触发重建
  if (!splitParamsChanged.value) {
    await submit(false)
    return
  }

  try {
    confirmPreview.value = await fetchKbSettingsPreview(kbId, {
      split_strategy: form.value.splitStrategy,
      chunk_size: form.value.chunkSize,
      chunk_overlap: form.value.chunkOverlap,
      section_part_max_chars: form.value.sectionPartMaxChars,
    })
  } catch (error) {
    confirmPreview.value = null
    errors.value = [`获取重建影响范围失败：${errorText(error)}`]
    return
  }
  confirming.value = true
}

async function submit(confirm: boolean): Promise<void> {
  const kbId = props.kbId
  if (kbId === null) return
  saving.value = true
  errors.value = []
  try {
    const receipt = await updateKbSettingsConsole(kbId, buildPayload(confirm))
    if (confirm) {
      const remainingNote =
        receipt.documents_dispatched < receipt.documents_total
          ? '，本次达到单批上限，可再次点击「重建」继续投递剩余待更新文档'
          : ''
      ElMessage.success(
        `已保存设置，已投递 ${receipt.documents_dispatched} / ${receipt.documents_total} 篇待更新文档生成新索引版本${remainingNote}`,
      )
    } else {
      ElMessage.success('基础信息已保存')
    }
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
    ? 'structure 按 Markdown 标题结构切块，非 Markdown 文档会在解析期规范化为 Markdown。'
    : 'size 按固定窗口切块，不识别标题与表格结构。',
)
</script>

<template>
  <el-dialog
    v-model="open"
    append-to-body
    title="知识库设置"
    width="660px"
    :close-on-click-modal="false"
    @closed="handleClosed"
  >
    <div v-if="loading" class="py-6 text-center text-sm text-muted">正在读取设置…</div>

    <el-form v-else label-position="top" class="space-y-4" @submit.prevent="handleSave">
      <!-- 区块一：基础信息（保存即时生效，不触发重建） -->
      <section class="space-y-1">
        <div class="mb-2 flex items-center justify-between border-b border-line pb-1.5">
          <h3 class="text-sm font-semibold text-ink">基础信息</h3>
          <span class="text-xs text-muted">修改后立即生效，不触发索引重建</span>
        </div>

        <el-form-item label="知识库名称" class="!mb-3">
          <el-input
            v-model="form.name"
            data-testid="kb-name-input"
            maxlength="255"
            placeholder="输入知识库名称"
            :disabled="confirming"
          />
        </el-form-item>

        <el-form-item label="描述" class="!mb-3">
          <el-input
            v-model="form.description"
            data-testid="kb-description-input"
            type="textarea"
            :rows="2"
            placeholder="可选：简要说明该知识库的业务范围"
            :disabled="confirming"
          />
        </el-form-item>

        <el-form-item label="允许上传格式" class="!mb-2">
          <el-checkbox-group v-model="form.allowedFormats" :disabled="confirming">
            <el-checkbox v-for="fmt in KB_FORMATS" :key="fmt" :value="fmt">
              {{ FORMAT_LABELS[fmt] }}
            </el-checkbox>
          </el-checkbox-group>
        </el-form-item>
      </section>

      <!-- 区块二：切块与索引设置（改动时触发索引版本重建） -->
      <section class="space-y-1">
        <div class="mb-2 flex items-center justify-between border-b border-line pb-1.5">
          <h3 class="text-sm font-semibold text-ink">切块与索引设置</h3>
          <span class="text-xs text-muted">修改后需确认并重建索引版本</span>
        </div>

        <el-form-item label="切块策略" class="!mb-3">
          <el-radio-group v-model="form.splitStrategy" :disabled="confirming">
            <el-radio value="structure">structure（按标题结构）</el-radio>
            <el-radio value="size">size（按固定窗口）</el-radio>
          </el-radio-group>
          <p class="mt-1 w-full text-xs text-muted">{{ strategyHint }}</p>
        </el-form-item>

        <div class="grid gap-4 sm:grid-cols-3">
          <el-form-item label="切块窗口（token）" class="!mb-3">
            <el-input-number
              v-model="form.chunkSize"
              data-testid="kb-chunk-size-input"
              class="!w-full"
              :min="KB_CHUNK_SIZE_MIN"
              :max="KB_CHUNK_SIZE_MAX"
              :step="64"
              controls-position="right"
              :disabled="confirming"
            />
            <p class="mt-1 w-full text-xs text-muted">默认 512 token。</p>
          </el-form-item>

          <el-form-item label="切块重叠（token）" class="!mb-3">
            <el-input-number
              v-model="form.chunkOverlap"
              data-testid="kb-chunk-overlap-input"
              class="!w-full"
              :min="KB_CHUNK_OVERLAP_MIN"
              :max="Math.max(0, form.chunkSize - 1)"
              :step="10"
              controls-position="right"
              :disabled="confirming"
            />
            <p class="mt-1 w-full text-xs text-muted">
              默认 50，需满足 0 ≤ 重叠 &lt; 切块窗口。
            </p>
          </el-form-item>

          <el-form-item label="节段上限（字）" class="!mb-3">
            <el-input-number
              v-model="form.sectionPartMaxChars"
              data-testid="kb-section-part-input"
              class="!w-full"
              :min="KB_SECTION_PART_MIN"
              :max="KB_SECTION_PART_MAX"
              :step="500"
              controls-position="right"
              :disabled="confirming"
            />
            <p class="mt-1 w-full text-xs text-muted">默认 2000 字。</p>
          </el-form-item>
        </div>

        <div class="callout callout--info text-xs">
          <p class="m-0">
            修改切块参数后，受影响的文档会逐篇重新排队切块与向量化；新索引版本建好后自动切换生效，重建期间原索引版本继续在线服务。
          </p>
        </div>
      </section>
    </el-form>

    <Transition name="panel-reveal">
      <div v-if="confirming" class="callout callout--warn mt-3">
        <p class="text-sm font-semibold">确认更新切块设置并重建索引版本</p>
        <p class="mt-1 text-xs leading-relaxed">
          将重嵌入
          <strong class="tabular-nums">{{ confirmPreview?.documents_to_rebuild ?? 0 }}</strong>
          篇待更新文档、重写
          <strong class="tabular-nums">{{ confirmPreview?.chunks_to_rebuild ?? 0 }}</strong>
          个切片；重建期间当前在线的索引版本继续服务，新索引版本逐篇建成后自动切换。单篇失败不影响其他文档，新设置会保留（不回滚）。
        </p>
      </div>
    </Transition>

    <div v-if="errors.length > 0" role="alert" class="callout callout--fail mt-3 text-xs">
      <p v-for="message in errors" :key="message" class="m-0">{{ message }}</p>
    </div>

    <template #footer>
      <div class="flex justify-end gap-2">
        <el-button @click="open = false">取消</el-button>
        <el-button v-if="confirming" :loading="saving" type="danger" @click="submit(true)">
          确认并重建
        </el-button>
        <el-button v-else type="primary" :loading="saving" :disabled="loading" @click="handleSave">
          保存
        </el-button>
      </div>
    </template>
  </el-dialog>
</template>
