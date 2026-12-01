<script setup lang="ts">
/**
 * 单把 Key 用量下钻页（第 14 步 #203）。
 *
 * 与租户总览页共用 `UsageMetricsBoard`，挂载面包屑导航、可复制掩码/ID 徽章与直达 `/keys?key_id=...` 入口。
 */
import { useQuery } from '@tanstack/vue-query'
import { ElMessage } from 'element-plus'
import { computed, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import PageHeader from '../components/PageHeader.vue'
import UsageMetricsBoard from '../components/UsageMetricsBoard.vue'
import { fetchTenantUsage, usageQueryKey } from '../services/usageService'
import { USAGE_WINDOWS, type UsageWindow } from '../types/usage'
import { errorText } from '../utils/errorText'

const route = useRoute()
const router = useRouter()
const keyId = computed(() => String(route.params.keyId ?? '').trim())
const window = ref<UsageWindow>('1d')
const copied = ref(false)

const query = useQuery({
  queryKey: computed(() => usageQueryKey('key', window.value, keyId.value)),
  queryFn: () => fetchTenantUsage(window.value, keyId.value),
  enabled: computed(() => keyId.value !== ''),
})

const data = computed(() => query.data.value ?? null)
const loadError = computed(() => (query.isError.value ? errorText(query.error.value) : ''))

const matchedKeyRow = computed(
  () => data.value?.keys.find((row) => row.keyId === keyId.value) ?? null,
)

const keyDisplayName = computed(() => {
  const label = matchedKeyRow.value?.label?.trim()
  if (label) return label
  if (keyId.value === '') return '单把 Key'
  return keyId.value.length > 12 ? `${keyId.value.slice(0, 8)}…` : keyId.value
})

const keyBadgeText = computed(() => matchedKeyRow.value?.masked ?? keyId.value)

const breadcrumbs = computed(() => [
  { label: '用量总览', to: '/usage' },
  { label: keyDisplayName.value },
])

async function copyKeyBadge(): Promise<void> {
  if (keyBadgeText.value === '') return
  try {
    await navigator.clipboard.writeText(keyBadgeText.value)
    copied.value = true
    ElMessage.success('已复制 Key 标识')
    setTimeout(() => {
      copied.value = false
    }, 1800)
  } catch {
    ElMessage.warning('复制失败，请手动复制')
  }
}

function goEditPolicy(): void {
  if (keyId.value === '') return
  void router.push({ path: '/keys', query: { key_id: keyId.value } })
}
</script>

<template>
  <section class="space-y-5">
    <PageHeader
      :title="keyDisplayName"
      :breadcrumbs="breadcrumbs"
      subtitle="单把 API Key 的调用量、成功率与延迟趋势"
    >
      <template #badge>
        <button
          v-if="keyBadgeText !== ''"
          type="button"
          class="pressable mono-tag inline-flex items-center gap-1.5 text-xs transition-colors duration-150 hover:border-accent hover:text-accent"
          :title="`点击复制：${keyBadgeText}`"
          @click="copyKeyBadge"
        >
          <span>{{ keyBadgeText }}</span>
          <span class="text-[11px] text-faint">{{ copied ? '已复制' : '复制' }}</span>
        </button>
      </template>

      <template #actions>
        <el-radio-group v-model="window" size="small">
          <el-radio-button v-for="item in USAGE_WINDOWS" :key="item.value" :value="item.value">
            {{ item.label }}
          </el-radio-button>
        </el-radio-group>
        <el-button size="small" :loading="query.isFetching.value" @click="query.refetch()">
          刷新
        </el-button>
        <el-button
          v-if="keyId !== ''"
          size="small"
          type="primary"
          plain
          @click="goEditPolicy"
        >
          编辑密钥配置
        </el-button>
      </template>
    </PageHeader>

    <div v-if="keyId === ''" role="alert" class="callout callout--warn">
      缺少 key_id 参数，请从用量总览重新进入。
    </div>

    <div v-else-if="loadError !== ''" role="alert" class="callout callout--fail">
      {{ loadError }}
    </div>

    <UsageMetricsBoard
      v-else
      :data="data"
      :loading="query.isPending.value"
      empty-text="这个窗口内这把 Key 没有调用。"
    />
  </section>
</template>
