<script setup lang="ts">
/**
 * 全局轻量信息提示（圆圈 ⓘ）：
 * 悬停或键盘聚焦时通过 Teleport 挂到 body 展开气泡，永不被 overflow: hidden 容器裁切。
 */
withDefaults(
  defineProps<{
    text?: string
    label?: string
    placement?: 'top' | 'bottom' | 'left' | 'right'
    maxWidth?: number
  }>(),
  {
    text: '',
    label: '查看说明',
    placement: 'top',
    maxWidth: 260,
  },
)
</script>

<template>
  <el-tooltip
    :placement="placement"
    effect="light"
    :teleported="true"
    :trigger="['hover', 'focus']"
    :show-after="80"
    :hide-after="60"
    popper-class="info-hint-popper"
    :popper-style="{ maxWidth: `${maxWidth}px` }"
  >
    <template #content>
      <div class="info-hint-content">
        <slot>{{ text }}</slot>
      </div>
    </template>

    <button
      type="button"
      class="info-hint-trigger"
      :aria-label="label"
      @click.stop
    >
      <svg class="info-hint-icon" viewBox="0 0 16 16" fill="none" aria-hidden="true">
        <circle cx="8" cy="8" r="6.5" stroke="currentColor" stroke-width="1.3" />
        <path d="M8 7.2V11.2" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" />
        <circle cx="8" cy="4.9" r="0.85" fill="currentColor" />
      </svg>
    </button>
  </el-tooltip>
</template>

<style scoped>
.info-hint-trigger {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 16px;
  height: 16px;
  padding: 0;
  border: 0;
  border-radius: 9999px;
  background: transparent;
  color: rgb(var(--c-muted) / 0.55);
  vertical-align: middle;
  flex-shrink: 0;
  transition: color 150ms ease, opacity 150ms ease;
}

.info-hint-icon {
  width: 14px;
  height: 14px;
  display: block;
}

@media (hover: hover) and (pointer: fine) {
  .info-hint-trigger:hover {
    color: rgb(var(--c-ink));
  }
}

.info-hint-trigger:focus-visible {
  color: rgb(var(--c-ink));
}

.info-hint-content {
  font-size: 12px;
  line-height: 1.55;
  color: rgb(var(--c-ink));
}

@media (prefers-reduced-motion: reduce) {
  .info-hint-trigger {
    transition: none;
  }
}
</style>
