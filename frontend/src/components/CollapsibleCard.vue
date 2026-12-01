<script setup lang="ts">
/**
 * 可折叠卡片：标题开关与操作槽并列，内容采用 CSS Grid 同步动画轨道（与箭头旋转联动）。
 */
import { ref } from 'vue'

const props = withDefaults(
  defineProps<{
    title: string
    subtitle?: string
    defaultOpen?: boolean
    summary?: string
  }>(),
  { subtitle: '', defaultOpen: true, summary: '' },
)

const open = ref(props.defaultOpen)
</script>

<template>
  <section class="card overflow-hidden">
    <header class="flex items-start justify-between gap-3 px-5 py-3.5">
      <button
        type="button"
        class="pressable flex min-w-0 items-start gap-2.5 text-left"
        :aria-expanded="open"
        @click="open = !open"
      >
        <span
          class="mt-0.5 shrink-0 text-[11px] leading-5 text-muted transition-transform duration-180 ease-ease-out-expo"
          :class="open ? 'rotate-90' : ''"
          aria-hidden="true"
          >▶</span
        >
        <span class="min-w-0">
          <span class="section-title block truncate">{{ title }}</span>
          <span v-if="subtitle" class="mt-0.5 block text-xs text-muted">{{ subtitle }}</span>
        </span>
      </button>

      <div class="flex shrink-0 flex-wrap items-center justify-end gap-2">
        <span v-if="!open && summary !== ''" class="chip">{{ summary }}</span>
        <slot name="actions" />
      </div>
    </header>

    <div class="accordion-grid" :class="{ 'is-open': open }" :aria-hidden="!open">
      <div class="accordion-inner">
        <div v-show="open" class="border-t border-line px-5 py-4">
          <slot />
        </div>
      </div>
    </div>
  </section>
</template>
