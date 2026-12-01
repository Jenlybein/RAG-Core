<script setup lang="ts">
/**
 * 主题三态开关：跟随系统 / 浅色 / 深色。
 * 补齐 1.8px 统一描边与跨标签 storage 同步。
 */
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'

import { readMode, setMode, THEME_STORAGE_KEY, type ThemeMode } from '../lib/theme'

const mode = ref<ThemeMode>(readMode())

interface Option {
  value: ThemeMode
  label: string
}

const options: readonly Option[] = [
  { value: 'auto', label: '跟随系统' },
  { value: 'light', label: '浅色' },
  { value: 'dark', label: '深色' },
]

function pick(next: ThemeMode): void {
  mode.value = next
  setMode(next)
}

function onStorage(event: StorageEvent): void {
  if (event.key === THEME_STORAGE_KEY) {
    mode.value = readMode()
  }
}

onMounted(() => window.addEventListener('storage', onStorage))
onBeforeUnmount(() => window.removeEventListener('storage', onStorage))

const current = computed(() => options.find((option) => option.value === mode.value) ?? options[0])
</script>

<template>
  <div class="theme-switch" role="group" :aria-label="`主题：${current.label}`">
    <button
      v-for="option in options"
      :key="option.value"
      type="button"
      class="theme-opt"
      :class="{ 'is-on': mode === option.value }"
      :aria-pressed="mode === option.value"
      :title="option.label"
      @click="pick(option.value)"
    >
      <svg
        v-if="option.value === 'auto'"
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        stroke-width="1.8"
        aria-hidden="true"
      >
        <circle cx="12" cy="12" r="8" />
        <path d="M12 4a8 8 0 0 1 0 16z" fill="currentColor" stroke="none" />
      </svg>
      <svg
        v-else-if="option.value === 'light'"
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        stroke-width="1.8"
        stroke-linecap="round"
        aria-hidden="true"
      >
        <circle cx="12" cy="12" r="4.2" />
        <path
          d="M12 3v2.2M12 18.8V21M3 12h2.2M18.8 12H21M5.6 5.6l1.6 1.6M16.8 16.8l1.6 1.6M18.4 5.6l-1.6 1.6M7.2 16.8l-1.6 1.6"
        />
      </svg>
      <svg
        v-else
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        stroke-width="1.8"
        stroke-linecap="round"
        stroke-linejoin="round"
        aria-hidden="true"
      >
        <path d="M20 14.2A8.4 8.4 0 1 1 9.8 3.8 6.8 6.8 0 0 0 20 14.2z" />
      </svg>
    </button>
  </div>
</template>
