<script setup lang="ts">
/**
 * 「这把 Key 能调哪些接口」+ 只读试跑。
 *
 * 1. 写操作只列出、不提供试跑；
 * 2. 需要库的那条（`/documents`）使用当前勾选的第一个库；
 * 3. 结果展示原样 JSON 供排障诊断。
 */
import { computed, ref } from 'vue'

import InfoHint from './InfoHint.vue'
import { ApiError } from '../lib/envelope'
import {
  fetchDataPlaneAuthMe,
  fetchDocumentList,
  fetchMyKnowledgeBases,
} from '../services/scopeService'
import {
  DATA_PLANE_ENDPOINTS,
  canTrial,
  type DataPlaneEndpoint,
  type TrialKind,
} from '../utils/dataPlaneEndpoints'
import { errorText } from '../utils/errorText'

const props = defineProps<{
  kbId: string | null
  hasKey: boolean
}>()

interface TrialState {
  loading: boolean
  error: string | null
  data: unknown
}

const trials = ref<Record<string, TrialState>>({})

function stateOf(key: string): TrialState {
  return trials.value[key] ?? { loading: false, error: null, data: null }
}

function endpointKey(endpoint: DataPlaneEndpoint): string {
  return `${endpoint.method} ${endpoint.path}`
}

async function runTrial(endpoint: DataPlaneEndpoint): Promise<void> {
  const kind = endpoint.trial
  if (kind === undefined) return
  const key = endpointKey(endpoint)
  trials.value = { ...trials.value, [key]: { loading: true, error: null, data: null } }
  try {
    const data = await callEndpoint(kind, props.kbId)
    trials.value = { ...trials.value, [key]: { loading: false, error: null, data } }
  } catch (error) {
    trials.value = {
      ...trials.value,
      [key]: { loading: false, error: errorText(error), data: null },
    }
  }
}

function callEndpoint(kind: TrialKind, kbId: string | null): Promise<unknown> {
  if (kind === 'knowledge-bases') return fetchMyKnowledgeBases()
  if (kind === 'auth-me') return fetchDataPlaneAuthMe()
  if (kbId === null || kbId === '') {
    return Promise.reject(new ApiError(-1, 'data', '', '这条试跑需要一个知识库 id'))
  }
  return fetchDocumentList(kbId)
}

function prettyJson(value: unknown): string {
  try {
    return JSON.stringify(value, null, 2)
  } catch {
    return String(value)
  }
}

function methodBadgeClass(method: string): string {
  if (method === 'GET') return 'border-ok-border bg-ok-bg text-ok'
  if (method === 'DELETE') return 'border-fail-border bg-fail-bg text-fail'
  return 'border-queued-border bg-queued-bg text-queued'
}

const rows = computed(() => DATA_PLANE_ENDPOINTS)
</script>

<template>
  <div class="space-y-3">
    <div class="flex flex-wrap items-center justify-between gap-2 text-xs text-muted">
      <span class="inline-flex items-center gap-1.5">
        <span>数据面端点清单</span>
        <InfoHint label="数据面鉴权与写操作说明" :max-width="300">
          使用 <code class="mono-tag">Authorization: Bearer</code> 传递当前 API Key 明文；写入类端点只列出不代跑，写操作请前往知识库管理页执行。
        </InfoHint>
      </span>
      <span class="text-faint">仅只读端点支持试跑</span>
    </div>

    <p v-if="!hasKey" class="callout callout--warn text-xs">
      先选一把 Key —— 这些接口的身份就是那把 Key。
    </p>

    <div class="overflow-x-auto rounded-control border border-line bg-surface">
      <table class="w-full border-collapse text-xs">
        <thead class="bg-surface-muted">
          <tr>
            <th class="border-b border-line px-3 py-2 text-left font-semibold text-muted">方法</th>
            <th class="border-b border-line px-3 py-2 text-left font-semibold text-muted">路径</th>
            <th class="border-b border-line px-3 py-2 text-left font-semibold text-muted">用途 / 限制</th>
            <th class="border-b border-line px-3 py-2 text-right font-semibold text-muted">操作</th>
          </tr>
        </thead>
        <tbody class="divide-y divide-line">
          <tr
            v-for="endpoint in rows"
            :key="endpointKey(endpoint)"
            class="align-top transition-colors duration-150 hover:bg-surface-muted/60"
          >
            <td class="px-3 py-2">
              <span
                class="inline-flex rounded-small border px-1.5 py-0.5 font-mono text-[11px] font-medium"
                :class="methodBadgeClass(endpoint.method)"
              >
                {{ endpoint.method }}
              </span>
            </td>
            <td class="px-3 py-2 font-mono text-xs text-ink">
              {{ endpoint.path }}
            </td>
            <td class="px-3 py-2">
              <div class="text-ink">{{ endpoint.purpose }}</div>
              <div class="mt-0.5 text-xs text-muted">限制：{{ endpoint.gate }}</div>
            </td>
            <td class="px-3 py-2 text-right whitespace-nowrap">
              <span v-if="endpoint.write === true" class="text-xs text-faint">写：不代跑</span>
              <template v-else-if="endpoint.trial !== undefined">
                <el-button
                  v-if="canTrial(endpoint, { kbId: props.kbId }) && hasKey"
                  link
                  type="primary"
                  size="small"
                  :loading="stateOf(endpointKey(endpoint)).loading"
                  @click="runTrial(endpoint)"
                >
                  试一下
                </el-button>
                <span v-else class="text-xs text-muted">
                  {{ endpoint.trialNeeds ?? '先选 Key' }}
                </span>
              </template>
              <span v-else class="text-xs text-faint">—</span>
            </td>
          </tr>
        </tbody>
      </table>
    </div>

    <!-- 试跑结果：原样 JSON -->
    <div
      v-for="endpoint in rows.filter((item) => item.trial !== undefined)"
      :key="`result-${endpointKey(endpoint)}`"
    >
      <template
        v-if="stateOf(endpointKey(endpoint)).data !== null || stateOf(endpointKey(endpoint)).error !== null"
      >
        <p class="mt-1 font-mono text-xs text-muted">
          {{ endpoint.method }} {{ endpoint.path }} 返回
        </p>
        <p
          v-if="stateOf(endpointKey(endpoint)).error !== null"
          role="alert"
          class="callout callout--fail mt-1 text-xs"
        >
          {{ stateOf(endpointKey(endpoint)).error }}
        </p>
        <pre
          v-else
          class="mt-1 max-h-56 overflow-auto rounded-control border border-line bg-surface-sunken p-3 font-mono text-xs leading-relaxed text-ink"
        >{{ prettyJson(stateOf(endpointKey(endpoint)).data) }}</pre>
      </template>
    </div>
  </div>
</template>
