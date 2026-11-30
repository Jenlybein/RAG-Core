<script setup lang="ts">
/**
 * 改知识库的切块设置（第 16 步 #207）。
 *
 * 这个弹窗的重点不是表单，而是**说清代价**：切块参数是索引期旋钮，改完必须重切整库
 * （全库重嵌入 + 重写 ES）。所以打开时先读一次 `/settings/preview`，把「这次会重切
 * 多少篇、多少片」摆在确认按钮旁边——让人对着一个「确定要重建吗？」点确定，等于把
 * 几分钟到几十分钟的 Worker 变成盲盒。
 *
 * 第 17 步·最后一批：索引产物下放到篇级后，**库级构建 / 生效版本那一层没有了**，所以这里
 * 不再显示「生效版本用的是哪套参数」与「当前设置与生效版本不一致」——那两句话的参照物
 * （库的生效版本参数快照）已经退场。改设置的后果变成「按当前设置把全库文档逐篇重新排队
 * 重切」，弹窗只说这件事与量。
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

const emit = defineEmits<{ (event: 'updated', kbId: string): void }>()

const open = ref(false)
const preview = ref<KbSettingsPreview | null>(null)
const loading = ref(false)
const saving = ref(false)
const confirming = ref(false)
/** 按**将要保存的那份设置**算出来的预览（确认弹窗上那几个数字用它，不用打开时那份）。 */
const confirmPreview = ref<KbSettingsPreview | null>(null)

const errors = ref<string[]>([])

const form = ref({
  splitStrategy: 'structure' as KbSplitStrategy,
  chunkSize: 512,
  sectionPartMaxChars: 2000,
})

/** 改了什么：只有真的变了才值得写一行「将重建」，否则一次打开就显示几十篇很吓人。 */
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
  // 确认弹窗上的数字必须是「按**这份**设置保存会重切几篇」：改设置之后每篇的指纹都必然
  // 变，按打开时那份（当前设置）算出来是 0，而 0 会被读成「这次改动什么都不做」。
  // 取不到就退回打开时那份，并说明原因——不知情的确认比多一次请求更危险。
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
      // 唯一的确认就是在上面那个 `confirming` 分支里点的这一下。
      confirm: true,
    })
    // 回执里没有「构建版本」：改设置现在也是按篇投递重切，只说投了多少、还差多少。
    // ``documents_total`` 是**产物落后的篇数**，两个数不等只表示这次没投完（撞上限，或个别篇
    // 刚被别处投走）——说清「再点一次会接着投」，否则用户会以为剩下的篇被漏了，
    // 或者以为还要点若干次。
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

/** 两种策略均支持全部已接入格式（非 Markdown 文档在解析期规范化为 Markdown）。 */
const strategyHint = computed(() =>
  form.value.splitStrategy === 'structure'
    ? 'structure 按 Markdown 标题结构切，非 Markdown 文档会在解析期规范化为 Markdown；支持全部已接入格式。'
    : 'size 按窗口大小切，不认标题与表格；支持全部已接入格式。',
)
</script>

<template>
  <el-dialog v-model="open" append-to-body title="切块设置" width="620px" :close-on-click-modal="false">
    <div v-if="loading" class="py-6 text-center text-sm text-muted">正在读取设置…</div>

    <el-form v-else label-position="top" @submit.prevent="requestConfirm">
      <el-form-item label="切块策略">
        <el-radio-group v-model="form.splitStrategy" :disabled="confirming">
          <el-radio value="structure">structure</el-radio>
          <el-radio value="size">size</el-radio>
        </el-radio-group>
        <p class="mt-1 w-full text-xs text-muted">{{ strategyHint }}</p>
      </el-form-item>

      <el-form-item label="切块窗口（token）">
        <el-input-number
          v-model="form.chunkSize"
          :min="KB_CHUNK_SIZE_MIN"
          :max="KB_CHUNK_SIZE_MAX"
          :step="64"
          controls-position="right"
          :disabled="confirming"
        />
        <p class="mt-1 w-full text-xs text-muted">
          默认 512 token ≈ 768–983 个汉字。structure 策略下它只是**上限**，改小可能看不出变化。
        </p>
      </el-form-item>

      <el-form-item label="节段上限（字）">
        <el-input-number
          v-model="form.sectionPartMaxChars"
          :min="KB_SECTION_PART_MIN"
          :max="KB_SECTION_PART_MAX"
          :step="500"
          controls-position="right"
          :disabled="confirming"
        />
        <p class="mt-1 w-full text-xs text-muted">
          单个章节（h1～h3）超过这个字数时，在块边界拆成多段（section_part）。它是「一条结果不会上万字」的根，
          默认 2000。
        </p>
      </el-form-item>

      <!--
        改设置没有「生效版本参数」可比了（库级版本层已退场），所以这里只说清代价：
        这次会把库里**当前可切**的文档逐篇重新排队重切，旧产物继续服务到新的落成为止。
      -->
      <div class="rounded-md bg-slate-50 px-3 py-2 text-xs text-slate-600">
        <p>
          改完之后会按新设置把全库文档逐篇重新排队重切；每一篇的新产物建好即生效，
          旧的产物在它落成之前继续服务。
        </p>
      </div>
    </el-form>

    <!-- 第二步：确认。这里才出现「会重建多少」——第一步不该被这堆数字淹没。 -->
    <div v-if="confirming" class="mt-3 rounded-md border border-amber-200 bg-amber-50 p-3">
      <p class="text-sm font-semibold text-amber-800">改设置会触发全库重切</p>
      <p class="mt-1 w-full text-xs leading-relaxed text-amber-700">
        将重嵌入 {{ confirmPreview?.documents_to_rebuild ?? 0 }} 篇文档、重写
        {{ confirmPreview?.chunks_to_rebuild ?? 0 }} 个切片；重建期间旧索引继续服务，新产物逐篇建成后生效。
        某一篇失败不影响其它篇，设置会留着（不回滚）。
      </p>
    </div>

    <p v-for="message in errors" :key="message" class="mt-2 text-xs text-rose-600">
      {{ message }}
    </p>

    <template #footer>
      <div class="flex justify-end gap-2">
        <el-button @click="open = false">取消</el-button>
        <el-button v-if="confirming" :loading="saving" type="danger" @click="submit">
          确认并重建
        </el-button>
        <el-button v-else type="primary" @click="requestConfirm">保存</el-button>
      </div>
    </template>
  </el-dialog>
</template>
