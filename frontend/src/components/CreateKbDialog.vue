<script setup lang="ts">
/**
 * 「新建知识库」弹窗。
 *
 * 抽成组件而不是留在页面里：建库表单含策略选择、格式白名单与切块参数校验，
 * 把它和列表/详情的模板混在一个文件里，改一条校验规则就得在几百行模板中间找。
 * 弹窗只负责「填与提交」，成功与否由父组件通过 `created` 事件接管（刷新列表等）。
 *
 * 建库成功不直接关窗：就地切成「下一步」面板，让用户能一键继续上传到这个新库。
 */
import { ElMessage } from 'element-plus'
import { computed, nextTick, reactive, ref, watch } from 'vue'
import { z } from 'zod'

import { ApiError } from '../lib/envelope'
import { createKbConsole } from '../services/consoleKb'
import {
  KB_CHUNK_SIZE_DEFAULT,
  KB_CHUNK_SIZE_MAX,
  KB_CHUNK_SIZE_MIN,
  KB_FORMATS,
  KB_SECTION_PART_DEFAULT,
  KB_SECTION_PART_MAX,
  KB_SECTION_PART_MIN,
  KB_SPLIT_STRATEGIES,
  type CreatedKnowledgeBase,
  type CreateKnowledgeBaseRequest,
  type KbFormat,
  type KbSplitStrategy,
} from '../types/knowledgeBase'

/** 格式名是后端的 `FormatKind`；给用户看的始终是「文件类型 + 常见扩展名」。 */
const FORMAT_LABELS: Record<KbFormat, string> = {
  markdown: 'Markdown（.md / .markdown）',
  text: '纯文本（.txt）',
  docx: 'Word（.docx）',
  pdf: 'PDF（.pdf）',
  html: 'HTML（.html / .htm）',
}

const props = defineProps<{ modelValue: boolean }>()
const emit = defineEmits<{
  'update:modelValue': [value: boolean]
  /** 建库成功；父组件据此刷新列表。 */
  created: [kb: CreatedKnowledgeBase]
  /** 用户选择「继续上传」；父组件拿这个 id 打开上传弹窗。 */
  continueUpload: [kbId: string]
}>()

const open = computed({
  get: () => props.modelValue,
  set: (value: boolean) => emit('update:modelValue', value),
})

const form = reactive({
  name: '',
  description: '',
  splitStrategy: 'structure' as KbSplitStrategy,
  chunkSize: KB_CHUNK_SIZE_DEFAULT,
  sectionPartMaxChars: KB_SECTION_PART_DEFAULT,
})
// structure 与 size 均默认全开五种格式（#234），用户可按需收窄。
const allowedFormats = ref<KbFormat[]>([...KB_FORMATS])
const advancedPanels = ref<string[]>([])
const advancedAnchor = ref<HTMLElement | null>(null)
const formErrors = ref<string[]>([])
const creating = ref(false)
const created = ref<CreatedKnowledgeBase | null>(null)

const createFormSchema = z.object({
  name: z.string().trim().min(1, '知识库名称必填').max(255, '名称最多 255 个字符'),
  description: z.string().trim(),
  split_strategy: z.enum(KB_SPLIT_STRATEGIES),
  allowed_formats: z.array(z.enum(KB_FORMATS)).min(1, '至少保留一种格式'),
  chunk_size: z
    .number()
    .int('切块大小必须是整数')
    .min(KB_CHUNK_SIZE_MIN, `切块大小不能小于 ${KB_CHUNK_SIZE_MIN}`)
    .max(KB_CHUNK_SIZE_MAX, `切块大小不能大于 ${KB_CHUNK_SIZE_MAX}`),
  section_part_max_chars: z
    .number()
    .int('节段上限必须是整数')
    .min(KB_SECTION_PART_MIN, `节段上限不能小于 ${KB_SECTION_PART_MIN}`)
    .max(KB_SECTION_PART_MAX, `节段上限不能大于 ${KB_SECTION_PART_MAX}`),
})

function errorText(error: unknown): string {
  if (error instanceof ApiError) {
    return error.code === -1 ? error.message : `${error.message}（业务码 ${error.code}）`
  }
  return error instanceof Error ? error.message : String(error)
}

function reset(): void {
  form.name = ''
  form.description = ''
  form.splitStrategy = 'structure'
  form.chunkSize = KB_CHUNK_SIZE_DEFAULT
  form.sectionPartMaxChars = KB_SECTION_PART_DEFAULT
  allowedFormats.value = [...KB_FORMATS]
  advancedPanels.value = []
  formErrors.value = []
  created.value = null
}

watch(open, (value) => {
  if (value) reset()
})

function onAdvancedChange(active: unknown): void {
  const expanded = Array.isArray(active) ? active.includes('advanced') : active === 'advanced'
  if (!expanded) return
  void nextTick(() => {
    advancedAnchor.value?.scrollIntoView?.({ behavior: 'smooth', block: 'nearest' })
  })
}

async function submit(): Promise<void> {
  const parsed = createFormSchema.safeParse({
    name: form.name,
    description: form.description,
    split_strategy: form.splitStrategy,
    allowed_formats: allowedFormats.value,
    chunk_size: form.chunkSize,
    section_part_max_chars: form.sectionPartMaxChars,
  })
  if (!parsed.success) {
    formErrors.value = parsed.error.issues.map((issue) => issue.message)
    return
  }
  formErrors.value = []
  creating.value = true
  try {
    const payload: CreateKnowledgeBaseRequest = {
      name: parsed.data.name,
      split_strategy: parsed.data.split_strategy,
      allowed_formats: parsed.data.allowed_formats,
      chunk_size: parsed.data.chunk_size,
      section_part_max_chars: parsed.data.section_part_max_chars,
    }
    if (parsed.data.description !== '') payload.description = parsed.data.description

    created.value = await createKbConsole(payload)
    ElMessage.success(`知识库已创建：${created.value.name}`)
    emit('created', created.value)
  } catch (error) {
    formErrors.value = [errorText(error)]
  } finally {
    creating.value = false
  }
}

function continueUpload(): void {
  const kb = created.value
  if (kb === null) return
  open.value = false
  emit('continueUpload', kb.kb_id)
}
</script>

<template>
  <el-dialog
    v-model="open"
    append-to-body
    title="新建知识库"
    width="680px"
    :close-on-click-modal="false"
  >
    <!-- 成功后的下一步：不要求用户去别处复制那个 ID -->
    <div v-if="created !== null" class="callout callout--ok space-y-1.5">
      <p class="text-[15px] font-semibold">已创建：{{ created.name }}</p>
      <p class="break-words text-sm leading-relaxed text-ink">
        接收格式：{{ created.allowed_formats.join('、') || '（无）' }}。下一步可以直接上传文档。
      </p>
    </div>

    <el-form v-else label-position="top" class="space-y-1" @submit.prevent="submit">
      <div class="grid gap-4 sm:grid-cols-2">
        <el-form-item label="名称（必填）" class="!mb-2">
          <el-input
            v-model="form.name"
            maxlength="255"
            show-word-limit
            placeholder="例如：产品手册"
          />
        </el-form-item>

        <el-form-item label="描述（可选）" class="!mb-2">
          <el-input
            v-model="form.description"
            maxlength="500"
            placeholder="简述这个库存什么语料"
          />
        </el-form-item>
      </div>

      <el-form-item label="切块策略（必选）" class="!mb-2">
        <el-radio-group v-model="form.splitStrategy" class="grid w-full gap-2.5 sm:grid-cols-2">
          <label
            class="pressable flex cursor-pointer items-start gap-2.5 rounded-control border px-3 py-2.5 transition-colors duration-150"
            :class="
              form.splitStrategy === 'structure'
                ? 'border-accent bg-accent-soft/60'
                : 'border-line bg-surface-muted'
            "
          >
            <el-radio value="structure" class="!mr-0 !h-auto">
              <div class="whitespace-normal leading-snug">
                <p class="text-[13px] font-semibold text-ink">structure · 按标题结构切</p>
                <p class="mt-0.5 text-[11.5px] font-normal text-muted">
                  保留标题层级与段落边界，适合文档与手册
                </p>
              </div>
            </el-radio>
          </label>
          <label
            class="pressable flex cursor-pointer items-start gap-2.5 rounded-control border px-3 py-2.5 transition-colors duration-150"
            :class="
              form.splitStrategy === 'size'
                ? 'border-accent bg-accent-soft/60'
                : 'border-line bg-surface-muted'
            "
          >
            <el-radio value="size" class="!mr-0 !h-auto">
              <div class="whitespace-normal leading-snug">
                <p class="text-[13px] font-semibold text-ink">size · 按窗口大小切</p>
                <p class="mt-0.5 text-[11.5px] font-normal text-muted">
                  固定 token 窗口切分，适合日志或无标题文本
                </p>
              </div>
            </el-radio>
          </label>
        </el-radio-group>
      </el-form-item>

      <el-form-item label="语料格式（默认全开，至少保留一种）" class="!mb-2">
        <el-checkbox-group
          v-model="allowedFormats"
          class="flex flex-wrap gap-x-4 gap-y-1.5 rounded-control border border-line bg-surface-muted px-3 py-2"
        >
          <el-checkbox v-for="fmt in KB_FORMATS" :key="fmt" :value="fmt" class="!mr-0">
            {{ FORMAT_LABELS[fmt] }}
          </el-checkbox>
        </el-checkbox-group>
      </el-form-item>

      <div ref="advancedAnchor">
        <el-collapse v-model="advancedPanels" @change="onAdvancedChange">
          <el-collapse-item title="高级切块参数（可选）" name="advanced">
            <div class="grid gap-4 sm:grid-cols-2">
              <el-form-item label="切块大小（token）" class="!mb-0">
                <el-input-number
                  v-model="form.chunkSize"
                  class="!w-full"
                  controls-position="right"
                  :min="KB_CHUNK_SIZE_MIN"
                  :max="KB_CHUNK_SIZE_MAX"
                  :step="64"
                />
                <p class="mt-1 text-xs text-muted">
                  默认 {{ KB_CHUNK_SIZE_DEFAULT }}（≈ 768–983 汉字），范围
                  {{ KB_CHUNK_SIZE_MIN }}–{{ KB_CHUNK_SIZE_MAX }}。
                </p>
              </el-form-item>

              <el-form-item label="节段上限（字）" class="!mb-0">
                <el-input-number
                  v-model="form.sectionPartMaxChars"
                  class="!w-full"
                  controls-position="right"
                  :min="KB_SECTION_PART_MIN"
                  :max="KB_SECTION_PART_MAX"
                  :step="500"
                />
                <p class="mt-1 text-xs text-muted">
                  默认 {{ KB_SECTION_PART_DEFAULT }} 字，范围 {{ KB_SECTION_PART_MIN }}–{{
                    KB_SECTION_PART_MAX
                  }}，超限按块边界拆段。
                </p>
              </el-form-item>
            </div>
          </el-collapse-item>
        </el-collapse>
      </div>

      <div v-if="formErrors.length > 0" role="alert" class="callout callout--fail mt-3">
        <p v-for="message in formErrors" :key="message" class="m-0">{{ message }}</p>
      </div>
    </el-form>

    <template #footer>
      <div class="flex justify-end gap-2">
        <template v-if="created !== null">
          <el-button @click="open = false">完成</el-button>
          <el-button type="primary" @click="continueUpload">继续上传文档</el-button>
        </template>
        <template v-else>
          <el-button @click="open = false">取消</el-button>
          <el-button type="primary" :loading="creating" @click="submit">创建</el-button>
        </template>
      </div>
    </template>
  </el-dialog>
</template>
