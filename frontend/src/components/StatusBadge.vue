<script setup lang="ts">
/**
 * 四态徽章：`status` → 文案 / 颜色的唯一入口。
 * 失败可展开详情触发器改为原生 `<button type="button">` 确保键盘可达，报错正文走语义 `text-fail`。
 */
import { computed } from 'vue'

import { DOCUMENT_STATUS } from '../utils/documentStatus'

interface StatusStyle {
  text: string
  background: string
  color: string
}

const props = defineProps<{
  status: number
  errorMessage?: string | null
}>()

const STATUS_STYLES: Record<number, StatusStyle> = {
  [DOCUMENT_STATUS.SUCCESS]: {
    text: '成功',
    background: 'rgb(var(--c-ok-bg))',
    color: 'rgb(var(--c-ok))',
  },
  [DOCUMENT_STATUS.FAILED]: {
    text: '失败',
    background: 'rgb(var(--c-fail-bg))',
    color: 'rgb(var(--c-fail))',
  },
  [DOCUMENT_STATUS.PROCESSING]: {
    text: '索引中',
    background: 'rgb(var(--c-indexing-bg))',
    color: 'rgb(var(--c-indexing))',
  },
  [DOCUMENT_STATUS.QUEUED]: {
    text: '排队中',
    background: 'rgb(var(--c-queued-bg))',
    color: 'rgb(var(--c-queued))',
  },
}
const UNKNOWN_STYLE: StatusStyle = {
  text: '未知',
  background: 'rgb(var(--c-unknown-bg))',
  color: 'rgb(var(--c-unknown))',
}

const badgeStyle = computed(() => STATUS_STYLES[props.status] ?? UNKNOWN_STYLE)

const detail = computed(() => {
  if (props.status !== DOCUMENT_STATUS.FAILED) return null
  const message = props.errorMessage?.trim()
  return message ? message : null
})
</script>

<template>
  <el-popover v-if="detail !== null" trigger="click" placement="top" :width="340">
    <template #reference>
      <button
        type="button"
        class="pressable inline-flex items-center gap-1 rounded-pill px-2.5 py-0.5 text-xs font-medium"
        :style="{ backgroundColor: badgeStyle.background, color: badgeStyle.color }"
      >
        {{ badgeStyle.text }}
        <span class="text-xs font-normal opacity-80">详情</span>
      </button>
    </template>
    <p class="m-0 whitespace-pre-wrap break-words text-xs leading-relaxed text-fail">
      {{ detail }}
    </p>
  </el-popover>

  <span
    v-else
    class="inline-flex items-center rounded-pill px-2.5 py-0.5 text-xs font-medium"
    :style="{ backgroundColor: badgeStyle.background, color: badgeStyle.color }"
  >
    {{ badgeStyle.text }}
  </span>
</template>
