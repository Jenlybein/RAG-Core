<script setup lang="ts">
/**
 * 「获取 Key」的两态弹窗：**警示态 → 展示态**，是明文在这一页唯一出现过的地方。
 *
 * 展示态锁死三条关闭路径（遮罩 / ESC / 右上角 X），避免尚未复制就误触关闭。
 * 明文由父组件通过 `plaintext` prop 传入，关闭即由父组件置空。
 */
import { ElMessage } from 'element-plus'
import { computed, onBeforeUnmount, ref, watch } from 'vue'

const open = defineModel<boolean>({ required: true })

const props = defineProps<{
  /**
   * `regenerate` = 重新生成（当前 Key 会进 24 小时过渡期，需要勾选确认）；
   * `issue` = 签发一把新的（不影响任何旧 Key，不需要勾选）。
   */
  mode: 'regenerate' | 'issue'
  /** 展示态的明文；`null` 表示还在警示态（或已关闭）。 */
  plaintext: string | null
  /** 请求在途：锁住警示态的确认按钮，避免连点发出两次轮换。 */
  loading?: boolean
}>()

const emit = defineEmits<{ cancel: []; confirm: []; debug: [] }>()

const showing = computed(() => props.plaintext !== null)
const acknowledging = ref(false)

/** 复制后的即时反馈；2 秒后回到「复制」。 */
const copied = ref(false)
let copyTimer: ReturnType<typeof setTimeout> | null = null

const confirmText = computed(() =>
  props.mode === 'regenerate' ? '重新生成新 Key' : '签发新 Key',
)

const confirmDisabled = computed(
  () => props.loading === true || (props.mode === 'regenerate' && !acknowledging.value),
)

const leadText = computed(() =>
  props.mode === 'regenerate'
    ? '已重新生成。下面是它唯一一次的展示：'
    : '已签发。下面是它唯一一次的展示：',
)

function resetCopyFeedback(): void {
  if (copyTimer !== null) {
    clearTimeout(copyTimer)
    copyTimer = null
  }
  copied.value = false
}

watch(open, (isOpen) => {
  if (!isOpen) {
    acknowledging.value = false
    resetCopyFeedback()
  }
})
watch(
  () => props.mode,
  () => {
    acknowledging.value = false
  },
)

onBeforeUnmount(resetCopyFeedback)

async function copyPlaintext(): Promise<void> {
  const value = props.plaintext
  if (value === null) return
  try {
    await navigator.clipboard.writeText(value)
    resetCopyFeedback()
    copied.value = true
    copyTimer = setTimeout(() => {
      copied.value = false
      copyTimer = null
    }, 2000)
  } catch {
    ElMessage.warning('复制失败，请手动全选复制')
  }
}

function selectAll(event: FocusEvent): void {
  const target = event.target
  if (target instanceof HTMLTextAreaElement) target.select()
}

function cancel(): void {
  emit('cancel')
}
</script>

<template>
  <el-dialog
    v-model="open"
    append-to-body
    title="获取 Key"
    width="560px"
    :close-on-click-modal="!showing && props.loading !== true"
    :close-on-press-escape="!showing && props.loading !== true"
    :show-close="!showing && props.loading !== true"
  >
    <Transition name="key-swap" mode="out-in">
      <!-- 警示态 -->
      <div
        v-if="!showing"
        key="warning"
        data-state="warning"
        class="space-y-3 text-sm leading-relaxed text-ink"
      >
        <p class="callout callout--warn m-0">
          这个 Key 只会显示这一次。关闭之后，平台不再保存它的明文，也无法再为你调取——请现在复制并妥善保管。
        </p>
        <template v-if="props.mode === 'regenerate'">
          <p class="m-0 text-muted">
            重新生成后，当前 Key 会变成过渡 Key：它仍然可用 24 小时，期间新旧两把都能通过校验，方便你把业务换过来。想让它提前失效，随时可以在列表里作废。
          </p>
          <p class="m-0 text-muted">
            过渡期只保留最近一把：24 小时内再点一次「获取 Key」，上一把过渡 Key 会立刻作废。
          </p>
          <div class="rounded-control border border-line bg-surface-muted px-3 py-2">
            <el-checkbox v-model="acknowledging">我知道当前 Key 会在 24 小时后失效</el-checkbox>
          </div>
        </template>
      </div>

      <!-- 展示态 -->
      <div v-else key="reveal" data-state="reveal" class="space-y-3 text-sm text-ink">
        <p class="m-0 font-medium">{{ leadText }}</p>
        <el-input
          :model-value="props.plaintext ?? ''"
          readonly
          type="textarea"
          :rows="3"
          class="font-mono"
          @focus="selectAll"
        />
        <div class="flex flex-wrap items-center justify-between gap-2">
          <p class="m-0 text-xs text-muted">关闭后无法再次查看。</p>
          <el-button size="small" type="primary" plain @click="copyPlaintext">
            <Transition name="label-fade" mode="out-in">
              <span :key="copied ? 'copied' : 'copy'">{{ copied ? '已复制' : '复制' }}</span>
            </Transition>
          </el-button>
        </div>
      </div>
    </Transition>

    <template #footer>
      <div class="flex flex-wrap justify-end gap-2">
        <el-button @click="cancel">关闭</el-button>
        <el-button
          v-if="!showing"
          type="primary"
          :disabled="confirmDisabled"
          :loading="props.loading === true"
          @click="emit('confirm')"
        >
          {{ confirmText }}
        </el-button>
        <el-button v-else type="primary" @click="emit('debug')">去调试台试用</el-button>
      </div>
    </template>
  </el-dialog>
</template>
